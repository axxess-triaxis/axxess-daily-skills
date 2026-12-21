"""Shared helper for the daily skills. Standard library and the `gh` CLI only.

  daily.py lock SKILL [--wait MINUTES]      one run at a time, across all three skills
  daily.py unlock SKILL
  daily.py prs                              snapshot of open PRs, review threads, findings, issues
  daily.py alerts                           open Dependabot alerts, grouped by the upgrade that fixes them
  daily.py own REPO NUMBER                  register a PR this run opened, at its current commit
  daily.py merge REPO NUMBER [--real]       the only way a skill may merge; dry run unless --real
  daily.py dismiss REPO ALERT REASON COMMENT [--real]
  daily.py log SKILL MODE SUMMARY           one line in runs.jsonl

Private state (config, logs, reports) lives in ~/.axxess-daily, never in this repository.
"""
import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from policy import Facts, may_merge, reasons  # noqa: E402

HOME = Path(os.environ.get("AXXESS_DAILY_HOME") or Path.home() / ".axxess-daily")
STALE_LOCK_SECONDS = 4 * 3600
SETTLE_SECONDS = 600  # checks register one by one, so an early "all green" may be missing the tests
SEVERITY = ["critical", "high", "medium", "low"]
DISMISS = {"fix_started", "inaccurate", "no_bandwidth", "not_used", "tolerable_risk"}
DEFAULTS = {
    "owner": "", "skip_repos": [], "hold": [], "approved": [],
    "auto_merge_safe_bumps": False, "auto_merge_own_fixes": False, "deploys_on_merge": [],
    "max_merges_per_day": 3, "max_deploying_merges_per_day": 1,
    "max_prs_per_run": 5, "max_alert_groups_per_run": 3, "min_package_age_days": 7,
}


def config():
    path = HOME / "config.json"
    if not path.exists():
        sys.exit(f"No config at {path}. Copy config.example.json there and fill it in.")
    given = json.loads(path.read_text(encoding="utf8"))
    unknown = set(given) - set(DEFAULTS) - {"career"}
    if unknown:
        sys.exit(f"Unknown config keys: {sorted(unknown)}")
    return {**DEFAULTS, **given}


def gh(*args, check=True):
    r = subprocess.run(["gh", *args], capture_output=True, text=True, encoding="utf8", errors="replace", timeout=90)
    if check and r.returncode:
        raise RuntimeError((r.stderr or r.stdout).strip()[-300:])
    return r.stdout


def api(path):
    """All pages of a REST list."""
    pages = json.loads(gh("api", "--paginate", "--slurp", path))
    return [x for page in pages for x in page]


def graphql(query, **variables):
    args = ["api", "graphql", "-f", f"query={query}"]
    for k, v in variables.items():
        args += ["-F" if isinstance(v, int) else "-f", f"{k}={v}"]
    return json.loads(gh(*args))["data"]


def repos(cfg):
    rows = json.loads(gh("repo", "list", cfg["owner"], "-L", "200", "--source", "--no-archived", "--json", "name,visibility"))
    return [r["name"] for r in rows if r["name"] not in cfg["skip_repos"]]


def each(fn, items):
    """Run fn over items in parallel; a failure becomes a named error and is never read as 'clean'."""
    def safe(x):
        try:
            return x, fn(x), None
        except Exception as e:  # noqa: BLE001
            return x, None, str(e)[:200]
    with ThreadPoolExecutor(6) as pool:
        return list(pool.map(safe, items))


# ---------------------------------------------------------------- pull requests

PR_FIELDS = """number title url isDraft mergeable mergeStateStatus headRefOid headRefName baseRefName
author{login} createdAt
reviewThreads(first:100){totalCount nodes{isResolved isOutdated path line comments(first:1){nodes{author{login} body url}}}}
commits(last:1){nodes{commit{statusCheckRollup{contexts(first:100){totalCount nodes{__typename
 ...on CheckRun{name status conclusion startedAt detailsUrl} ...on StatusContext{context state targetUrl}}}}}}}"""


def checks(pr):
    """(green, failing names, pending names). No checks, or more than one page, is not green."""
    roll = pr["commits"]["nodes"][0]["commit"]["statusCheckRollup"]
    if not roll:
        return False, [], []
    ctx, bad, wait, good = roll["contexts"], [], [], 0
    for c in ctx["nodes"]:
        run = c["__typename"] == "CheckRun"
        name = c["name"] if run else c["context"]
        state = (c["conclusion"] if c["status"] == "COMPLETED" else "PENDING") if run else c["state"]
        if state in ("PENDING", "EXPECTED"):
            wait.append(name)
        elif state == "SUCCESS":
            good += 1
        elif state not in ("NEUTRAL", "SKIPPED"):
            bad.append(name)
    whole = ctx["totalCount"] == len(ctx["nodes"])
    return bool(good) and whole and not bad and not wait, sorted(set(bad)), sorted(set(wait))


def settled(pr, now=None):
    """True once the first check started long enough ago for every other check to have appeared."""
    roll = pr["commits"]["nodes"][0]["commit"]["statusCheckRollup"]
    starts = [c["startedAt"] for c in (roll or {"contexts": {"nodes": []}})["contexts"]["nodes"] if c.get("startedAt")]
    if not starts:
        return False
    first = dt.datetime.fromisoformat(min(starts).replace("Z", "+00:00"))
    return ((now or dt.datetime.now(dt.timezone.utc)) - first).total_seconds() >= SETTLE_SECONDS


def sonar_open(owner):
    """Open SonarCloud issues per public project; anonymous and read-only."""
    from urllib.request import urlopen
    url = f"https://sonarcloud.io/api/issues/search?organization={owner}&resolved=false&ps=1&facets=projects"
    with urlopen(url, timeout=40) as r:  # noqa: S310 - fixed https host
        facet = json.load(r)["facets"][0]["values"]
    return {v["val"].removeprefix(owner + "_"): v["count"] for v in facet}


def cmd_prs(cfg, _):
    owner = cfg["owner"]

    def one(name):
        q = f"query($o:String!,$n:String!){{repository(owner:$o,name:$n){{pullRequests(states:OPEN,first:50){{nodes{{{PR_FIELDS}}}}}}}}}"
        out = {"prs": graphql(q, o=owner, n=name)["repository"]["pullRequests"]["nodes"]}
        out["issues"] = [i["html_url"] for i in api(f"repos/{owner}/{name}/issues?state=open&per_page=100") if "pull_request" not in i]
        try:
            out["codeql"] = [{"n": a["number"], "sev": a["rule"].get("security_severity_level") or a["rule"]["severity"], "rule": a["rule"]["id"], "path": a["most_recent_instance"]["location"]["path"], "line": a["most_recent_instance"]["location"]["start_line"]} for a in api(f"repos/{owner}/{name}/code-scanning/alerts?state=open&per_page=100")]
        except RuntimeError as e:
            out["codeql_unread"] = str(e)[:120]
        return out

    with ThreadPoolExecutor(1) as side:
        sonar_job = side.submit(sonar_open, owner)
        rows = each(one, repos(cfg))
        try:
            sonar = sonar_job.result()
        except Exception as e:  # noqa: BLE001
            sonar = {"unread": str(e)[:120]}
    save("prs", {"repos": {n: r for n, r, e in rows if r}, "errors": {n: e for n, _, e in rows if e}, "sonar": sonar})
    for n, r, e in rows:
        if e:
            print(f"{n}: NOT READ - {e}")
            continue
        tail = "CodeQL not readable" if "codeql_unread" in r else f"CodeQL {len(r['codeql'])}"
        if r["prs"] or r["issues"] or r.get("codeql") or sonar.get(n):
            print(f"\n{n}: {len(r['prs'])} PRs, {len(r['issues'])} issues, {tail}, Sonar {sonar.get(n, 'none listed')}")
        failing = Counter(c for p in r["prs"] for c in checks(p)[1])
        for p in r["prs"]:
            green, bad, wait = checks(p)
            open_threads = Counter((t["comments"]["nodes"][0]["author"] or {}).get("login", "?") for t in p["reviewThreads"]["nodes"] if not t["isResolved"] and t["comments"]["nodes"])
            state = "green" if green else f"failing {len(bad)}, pending {len(wait)}"
            print(f"  #{p['number']} {'DRAFT ' if p['isDraft'] else ''}{(p['author'] or {}).get('login')} | {p['mergeable']} {p['mergeStateStatus']} | {state} | threads {dict(open_threads)} | {p['title'][:70]}")
        shared = [f"{c} ({k} PRs)" for c, k in failing.most_common() if k > 2]
        if shared:
            print("  shared failures, fix once on the default branch first:", "; ".join(shared))


def bump_kind(messages):
    """True when every update Dependabot lists is patch or minor (a 0.x minor counts as major)."""
    kinds, zero = [], False
    for m in messages:
        kinds += re.findall(r"update-type:\s*version-update:semver-(\w+)", m)
        zero |= bool(re.search(r"(?i)\bfrom 0\.(\d+)\S* to (?!0\.\1\b)", m))
    listed = sum(len(re.findall(r"dependency-name:", m)) for m in messages)
    return bool(kinds) and len(kinds) == listed and not zero and set(kinds) <= {"patch", "minor"}


def cmd_own(cfg, a):
    """Only for a PR on a daily/ branch of the repository itself, whose commits are all the owner's."""
    full = f"repos/{cfg['owner']}/{a.repo}/pulls/{a.number}"
    pr = json.loads(gh("api", full))
    if pr["state"] != "open" or not pr["head"]["ref"].startswith("daily/") or (pr["head"]["repo"] or {}).get("full_name") != f"{cfg['owner']}/{a.repo}":
        sys.exit("Not registered: only an open PR on a daily/ branch of the repository itself can be a run's own fix.")
    if any((c["author"] or {}).get("login") != cfg["owner"] for c in api(full + "/commits?per_page=100")):
        sys.exit("Not registered: it has commits by someone else.")
    write_log("own", "real", f"{a.repo}#{a.number}@{pr['head']['sha']}")
    print(f"registered {a.repo}#{a.number} at {pr['head']['sha'][:9]}")


def facts(cfg, repo, number):
    owner = cfg["owner"]
    q = f"query($o:String!,$n:String!,$k:Int!){{repository(owner:$o,name:$n){{pullRequest(number:$k){{state {PR_FIELDS}}}}}}}"
    pr = graphql(q, o=owner, n=repo, k=number)["repository"]["pullRequest"]
    if pr["state"] != "OPEN":
        sys.exit(f"{repo} {number} is {pr['state']}, nothing to do.")
    commits = api(f"repos/{owner}/{repo}/pulls/{number}/commits?per_page=100")
    by_bot = all((c["author"] or {}).get("login") == "dependabot[bot]" and c["commit"]["verification"]["verified"] for c in commits)
    today, log = dt.date.today().isoformat(), read_log()
    done = [r for r in log if r["skill"] == "merge" and r["date"] == today and r["mode"] == "real"]
    limit = len(done) < cfg["max_merges_per_day"]
    if repo in cfg["deploys_on_merge"]:
        limit = limit and sum(r.get("deploys", False) for r in done) < cfg["max_deploying_merges_per_day"]
    key = f"{repo}#{number}"
    deploys = repo in cfg["deploys_on_merge"]
    return pr, Facts(
        checks_green=checks(pr)[0] and settled(pr), draft=pr["isDraft"],
        clean=pr["mergeable"] == "MERGEABLE" and pr["mergeStateStatus"] == "CLEAN",
        held=repo in cfg["hold"] or key in cfg["hold"], under_limit=limit,
        owner_approved=f"{key}@{pr['headRefOid']}" in cfg["approved"],
        auto_bumps=cfg["auto_merge_safe_bumps"] and not deploys,
        safe_bump=by_bot and bump_kind([c["commit"]["message"] for c in commits]),
        auto_own=cfg["auto_merge_own_fixes"] and not deploys,
        own_fix=any(r["skill"] == "own" and r["summary"] == f"{key}@{pr['headRefOid']}" for r in log))


def cmd_merge(cfg, a):
    pr, f = facts(cfg, a.repo, a.number)
    name = f"{a.repo}#{a.number}"
    if not may_merge(f):
        print(f"WAIT {name}: {'; '.join(reasons(f))}")
        return
    if not a.real:
        print(f"WOULD MERGE {name} at {pr['headRefOid'][:9]}")
        return
    gh("pr", "merge", str(a.number), "-R", f"{cfg['owner']}/{a.repo}", "--squash", "--match-head-commit", pr["headRefOid"])
    write_log("merge", "real", name, deploys=a.repo in cfg["deploys_on_merge"])
    print(f"MERGED {name}")


# ---------------------------------------------------------------- Dependabot alerts

def version(v):
    """Sortable key for a plain release number; None for anything else, so odd versions stay 'vulnerable'."""
    m = re.fullmatch(r"v?(\d+(?:\.\d+)*)", v.strip())
    if not m:
        return None
    n = [int(x) for x in m[1].split(".")]
    while n and n[-1] == 0:
        n.pop()
    return n


def in_range(v, rng):
    """True when v is inside an advisory range such as '>= 7.0.0, < 7.3.8', or when that can't be decided."""
    have = version(v)
    for part in rng.split(","):
        op, _, edge = part.strip().partition(" ")
        want = version(edge)
        if have is None or want is None or op not in ("<", "<=", ">", ">=", "="):
            return True
        if not {"<": have < want, "<=": have <= want, ">": have > want, ">=": have >= want, "=": have == want}[op]:
            return False
    return True


def locked(path, body):
    """{package: versions} from a lock file, or None when the format is not known."""
    out, name = defaultdict(set), Path(path).name
    if name == "uv.lock":
        for m in re.finditer(r'(?m)^\[\[package\]\]\r?\nname = "([^"]+)"\r?\nversion = "([^"]+)"', body):
            out[m[1].lower()].add(m[2])
    elif name == "package-lock.json":
        for k, v in json.loads(body).get("packages", {}).items():
            if "node_modules/" in k and v.get("version"):
                out[(v.get("name") or k.rsplit("node_modules/", 1)[1]).lower()].add(v["version"])
    elif name == "pnpm-lock.yaml":
        for m in re.finditer(r"(?m)^  '?/?((?:@[^@/\s']+/)?[^@/\s'()]+)@(\d[^:'()\s]*)[^\n]*:", body):
            out[m[1].lower()].add(m[2])
    return dict(out) if out else None


def cmd_alerts(cfg, _):
    owner = cfg["owner"]
    rows = each(lambda n: api(f"repos/{owner}/{n}/dependabot/alerts?state=open&per_page=100"), repos(cfg))
    groups, total = defaultdict(list), Counter()
    for n, alerts, _err in rows:
        for x in alerts or []:
            total[x["security_advisory"]["severity"]] += 1
            v = x["security_vulnerability"]
            groups[(n, x["dependency"]["package"]["ecosystem"], x["dependency"]["package"]["name"].lower(), x["dependency"]["manifest_path"])].append(
                {"n": x["number"], "sev": x["security_advisory"]["severity"], "range": v["vulnerable_version_range"],
                 "fix": (v["first_patched_version"] or {}).get("identifier"), "scope": x["dependency"]["scope"], "ghsa": x["security_advisory"]["ghsa_id"]})
    wanted = sorted({(k[0], k[3]) for k in groups})
    locks = {k: locked(k[1], body) if body else None for k, body, _ in
             each(lambda k: gh("api", f"repos/{owner}/{k[0]}/contents/{k[1]}", "-H", "Accept: application/vnd.github.raw"), wanted)}
    stale = Counter()
    for (repo, _eco, pkg, path), v in groups.items():
        have = sorted((locks[(repo, path)] or {}).get(pkg, []))
        for x in v:
            x["locked"] = have
            x["already_fixed"] = bool(have) and not any(in_range(h, x["range"]) for h in have)
            stale[repo] += x["already_fixed"]
    ranked = sorted(groups.items(), key=lambda g: (min(SEVERITY.index(x["sev"]) for x in g[1]), -len(g[1])))
    save("alerts", {"total": total, "errors": {n: e for n, _, e in rows if e},
                    "groups": [{"repo": k[0], "ecosystem": k[1], "package": k[2], "manifest": k[3], "alerts": v} for k, v in ranked]})
    print(f"open: {sum(total.values())} {dict(total)} in {len(groups)} upgrade groups")
    for n, _, e in rows:
        if e:
            print(f"{n}: NOT READ - {e}")
    for (repo, eco, pkg, path), v in ranked:
        sev = Counter(x["sev"] for x in v)
        print(f"{repo} | {eco} {pkg} | {path} | {dict(sev)} | fixes {sorted({x['fix'] or 'none' for x in v})} | {v[0]['scope']} | locked {v[0]['locked'] or 'unknown'}" + (f" | {done}/{len(v)} ALREADY FIXED on the default branch" if (done := sum(x["already_fixed"] for x in v)) else ""))
    if sum(stale.values()):
        print("already fixed on the default branch, alert still open:", dict(+stale))


def cmd_dismiss(cfg, a):
    if a.reason not in DISMISS:
        sys.exit(f"Reason must be one of {sorted(DISMISS)}")
    if len(a.comment.split()) < 8 or len(a.comment) > 280:
        sys.exit("The comment must give the evidence: at least 8 words, at most 280 characters.")
    if not a.real:
        print(f"WOULD DISMISS {a.repo} alert {a.alert}: {a.reason}: {a.comment}")
        return
    gh("api", "-X", "PATCH", f"repos/{cfg['owner']}/{a.repo}/dependabot/alerts/{a.alert}",
       "-f", "state=dismissed", "-f", f"dismissed_reason={a.reason}", "-f", f"dismissed_comment={a.comment}")
    write_log("dismiss", "real", f"{a.repo} alert {a.alert}: {a.reason}: {a.comment}")
    print("dismissed")


# ---------------------------------------------------------------- lock, log, files

def save(kind, data):
    folder = HOME / "snapshots"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{dt.date.today()}-{kind}.json"
    path.write_text(json.dumps(data, indent=1), encoding="utf8")
    print(f"details: {path}")


def read_log():
    path = HOME / "runs.jsonl"
    return [json.loads(x) for x in path.read_text(encoding="utf8").splitlines() if x] if path.exists() else []


def write_log(skill, mode, summary, **more):
    HOME.mkdir(parents=True, exist_ok=True)
    now = dt.datetime.now().astimezone()
    row = {"date": now.date().isoformat(), "at": now.isoformat(timespec="seconds"), "skill": skill, "mode": mode, "summary": summary, **more}
    with (HOME / "runs.jsonl").open("a", encoding="utf8") as f:
        f.write(json.dumps(row) + "\n")


def cmd_lock(_, a):
    HOME.mkdir(parents=True, exist_ok=True)
    path = HOME / "run.lock"
    if path.exists() and time.time() - path.stat().st_mtime > STALE_LOCK_SECONDS:
        print("removing a lock older than 4 hours:", path.read_text(encoding="utf8"))
        path.unlink()
    until = time.monotonic() + 60 * a.wait
    while True:
        try:
            with path.open("x", encoding="utf8") as f:
                f.write(a.skill)
            print("locked")
            return
        except FileExistsError:
            if time.monotonic() >= until:
                print("BUSY: another run holds the lock.")
                sys.exit(3)
            time.sleep(min(15, max(0.05, until - time.monotonic())))


def cmd_unlock(_, a):
    path = HOME / "run.lock"
    if path.exists() and path.read_text(encoding="utf8") == a.skill:
        path.unlink()
        print("unlocked")
    else:
        print("no lock held by", a.skill)


def cmd_log(_, a):
    write_log(a.skill, a.mode, a.summary)


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf8")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = p.add_subparsers(dest="cmd", required=True)
    for name, fn, args in [
        ("lock", cmd_lock, ["skill"]), ("unlock", cmd_unlock, ["skill"]), ("prs", cmd_prs, []), ("alerts", cmd_alerts, []),
        ("own", cmd_own, ["repo", "number"]), ("merge", cmd_merge, ["repo", "number"]), ("dismiss", cmd_dismiss, ["repo", "alert", "reason", "comment"]),
        ("log", cmd_log, ["skill", "mode", "summary"])]:
        q = s.add_parser(name)
        for x in args:
            q.add_argument(x, type=int if x in ("number", "alert") else str)
        if name == "lock":
            q.add_argument("--wait", type=float, default=0)
        if name in ("merge", "dismiss"):
            q.add_argument("--real", action="store_true")
        q.set_defaults(fn=fn, needs_config=name in ("prs", "alerts", "own", "merge", "dismiss"))
    a = p.parse_args()
    a.fn(config() if a.needs_config else None, a)


if __name__ == "__main__":
    main()
