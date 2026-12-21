"""Count the skills that live job posts ask for, from employers' public career feeds.

  radar.py scan      read the feeds, compare with the last scan and with your evidence file
  radar.py new       list CVs, certificates and notes that changed since the last `new --accept`

Uses only feeds that employers publish for machines (Greenhouse, Ashby, Lever). It does not touch
sites that refuse automated reading. Output goes to ~/.axxess-daily/career, never to this repository.
"""
import argparse
import datetime as dt
import gzip
import hashlib
import html
import json
import re
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent))
from daily import HOME, config  # noqa: E402

OUT = HOME / "career"
SCAN_SECONDS = 75  # for the whole scan; a feed still arriving then is reported as not read
ROLES = [
    ("FDE", r"forward[- ]deployed|deployment (engineer|strategist)|applied ai engineer"),
    ("Architect", r"solutions? architect|ai architect"),
    ("Solutions", r"solutions? (engineer|consultant)|(sales|implementation|customer|integration) engineer"),
]
NOT_IC = r"\bintern\b|manager|director|head of|\bvp\b|recruit"
SKILLS = {
    "Python": r"python", "TypeScript/JS": r"typescript|javascript|node\.js|\breact\b", "SQL": r"\bsql\b|postgres",
    "APIs/integration": r"\bapis?\b|integrations?\b", "LLM/GenAI": r"\bllms?\b|generative|genai|large language",
    "Agents": r"\bagents?\b|agentic", "RAG/retrieval": r"\brag\b|retrieval", "Evaluation": r"\bevals?\b|evaluation",
    "Prompting": r"prompt", "MCP": r"\bmcp\b|model context protocol", "Fine-tuning": r"fine[- ]?tun",
    "AWS": r"\baws\b|amazon web", "Azure": r"azure", "GCP": r"\bgcp\b|google cloud", "Kubernetes": r"kubernetes|\bk8s\b",
    "Docker": r"docker|containeri[sz]", "Terraform/IaC": r"terraform|infrastructure[- ]as[- ]code",
    "CI/CD": r"ci/cd|continuous (integration|deployment|delivery)", "Kafka/events": r"kafka|event[- ]driven",
    "Airflow/dbt/ETL": r"airflow|\bdbt\b|\betl\b|data pipelines?", "Spark/Databricks": r"\bspark\b|databricks",
    "Snowflake": r"snowflake", "MongoDB/NoSQL": r"mongodb|nosql", "Observability": r"observab|monitoring",
    "Security": r"security", "Compliance": r"complian|regulat", "SSO/SAML/OAuth": r"\bsaml\b|\bsso\b|single sign|\boauth",
    "Customer-facing": r"(customer|client)[- ]facing|(directly|closely) with (our )?(enterprise )?(customers|clients)",
    "Stakeholders/exec": r"stakeholder|executive|c-level|c-suite", "Discovery/scoping": r"discovery|scoping|requirements gathering",
    "Demo/POC/pilot": r"\bdemos?\b|proofs?[- ]of[- ]concept|\bpocs?\b|prototyp|\bpilots?\b",
    "CRM/Salesforce": r"salesforce|\bcrm\b", "Business value": r"\broi\b|business (value|outcomes|impact)|measurable", "Travel": r"\btravel",
}
INDIA = r"india|bengaluru|bangalore|mumbai|delhi|gurugram|gurgaon|hyderabad|pune|noida|chennai"


def text(s):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.unescape(html.unescape(s or ""))))


def role_of(title):
    t = title.lower()
    return None if re.search(NOT_IC, t) else next((r for r, p in ROLES if re.search(p, t)), None)


def parse(kind, company, data):
    """Matching posts of one feed, as small rows: the job text is counted here and not kept."""
    rows, jobs = [], data if isinstance(data, list) else data.get("jobs", [])
    for j in jobs:
        title = j.get("title") or j.get("text") or ""
        role = role_of(title)
        if not role:
            continue
        if kind == "g":
            where, url, body = (j.get("location") or {}).get("name"), j.get("absolute_url"), text(j.get("content"))
        elif kind == "a":
            where, url, body = j.get("location"), j.get("jobUrl"), j.get("descriptionPlain") or ""
        else:
            where, url = (j.get("categories") or {}).get("location"), j.get("hostedUrl")
            body = " ".join([j.get("descriptionPlain") or "", *(text(x.get("content")) for x in j.get("lists", [])), j.get("additionalPlain") or ""])
        if len(body) < 600:
            continue
        low = body.lower()
        rows.append({"company": company, "title": title, "role": role, "where": where or "", "url": url or "",
                     "india": bool(re.search(INDIA, (where or "").lower())), "skills": [k for k, p in SKILLS.items() if re.search(p, low)]})
    return len(jobs), rows


def download(url, until):
    """Body of one feed. The time limit covers the whole download: a slow trickle never trips a socket timeout."""
    left = until - time.monotonic()
    if left <= 0:
        raise TimeoutError("out of time")
    with urlopen(Request(url, headers={"Accept-Encoding": "gzip", "User-Agent": "career-radar"}), timeout=min(left, 20)) as r:  # noqa: S310
        parts = []
        while chunk := r.read1(65536):
            parts.append(chunk)
            if time.monotonic() > until:
                raise TimeoutError("out of time")
        raw = b"".join(parts)
        return gzip.decompress(raw) if r.headers.get("Content-Encoding") == "gzip" else raw


def fetch(line, until):
    name, url = line.split()
    kind, company = name.split("_", 1)
    try:
        return company, *parse(kind, company, json.loads(download(url, until))), None
    except Exception as e:  # noqa: BLE001
        return company, 0, [], str(e)[:80]


def shares(rows):
    c = Counter(s for r in rows for s in r["skills"])
    return {k: round(100 * c[k] / len(rows)) if rows else 0 for k in SKILLS}


def changes(rows, read, old):
    """Change in share per skill, only over employers read in both scans, so a missed feed is not a trend."""
    both = set(read) & set(old.get("read", []))
    now, then = [r for r in rows if r["company"] in both], [r for r in old["jobs"] if r["company"] in both]
    if not now or not then:
        return None
    a, b = shares(now), shares(then)
    return {k: a[k] - b[k] for k in SKILLS}


def cmd_scan(cfg, _):
    lines = [x for x in (Path(__file__).parent / "feeds.txt").read_text(encoding="utf8").splitlines() if x.strip()]
    until = time.monotonic() + SCAN_SECONDS
    with ThreadPoolExecutor(12) as pool:
        got = list(pool.map(lambda x: fetch(x, until), lines))
    rows, seen = [], set()
    for _, _, found, _ in got:
        for r in found:
            if (r["company"], r["title"]) not in seen:
                seen.add((r["company"], r["title"]))
                rows.append(r)
    OUT.mkdir(parents=True, exist_ok=True)
    before = sorted(p for p in OUT.glob("scan-*.json") if p.stem != f"scan-{dt.date.today()}")
    old = json.loads(before[-1].read_text(encoding="utf8")) if before else None
    failed = {c: e for c, _, _, e in got if e}
    cols = {"All": rows, **{r: [x for x in rows if x["role"] == r] for r, _ in ROLES}, "India": [x for x in rows if x["india"]]}
    table = {k: shares(v) for k, v in cols.items()}
    read = sorted(c for c, _, _, e in got if not e)
    moved = changes(rows, read, old) if old else None
    result = {"date": str(dt.date.today()), "read": read, "feeds": len(lines), "failed": failed, "posts_read": sum(n for _, n, _, _ in got),
              "sizes": {k: len(v) for k, v in cols.items()}, "shares": table, "jobs": rows}
    path = OUT / f"scan-{dt.date.today()}.json"
    path.write_text(json.dumps(result), encoding="utf8")
    evidence = json.loads((OUT / "evidence.json").read_text(encoding="utf8")) if (OUT / "evidence.json").exists() else {}
    print(f"feeds {len(lines) - len(failed)}/{len(lines)} read, posts {result['posts_read']}, matching roles {result['sizes']}")
    if failed:
        print("not read:", ", ".join(failed))
    if len(failed) > len(lines) // 4:
        print("WARNING: more than a quarter of the feeds failed; do not report changes from this scan.")
    print("skill | " + " | ".join(cols) + " | change | you")
    for k in sorted(SKILLS, key=lambda s: -table["All"][s]):
        change = f"{moved[k]:+d}" if moved else "no comparison"
        print(f"{k} | " + " | ".join(str(table[c][k]) for c in cols) + f" | {change} | {evidence.get(k, {}).get('level', 'NOT ASSESSED')}")
    gaps = [k for k in SKILLS if evidence.get(k, {}).get("level") in ("gap", "partial")]
    print("gaps by demand:", ", ".join(f"{k} {table['All'][k]}% ({evidence[k]['level']})" for k in sorted(gaps, key=lambda s: -table["All"][s])))
    known = {j["url"] for j in old["jobs"]} if old else set()
    fresh = [r for r in rows if r["india"] and r["url"] not in known]
    print(f"India posts new since last scan: {len(fresh)}")
    for r in fresh[:15]:
        print(f"  {r['company']} | {r['title'][:70]} | {r['where'][:35]} | {r['url']}")
    print("details:", path)


def cmd_new(cfg, a):
    manifest = OUT / "materials.json"
    old = json.loads(manifest.read_text(encoding="utf8")) if manifest.exists() else {}
    now, missing = {}, []
    for folder in cfg.get("career", {}).get("watch", []):
        root = Path(folder).expanduser()
        if not root.exists():
            missing.append(str(root))
            continue
        for p in root.rglob("*"):
            if p.is_file() and p.stat().st_size < 30_000_000 and ".git" not in p.parts and ".before-" not in p.name:
                now[str(p)] = hashlib.sha256(p.read_bytes()).hexdigest()
    print("new or changed:", *([p for p, h in now.items() if old.get(p) != h] or ["nothing"]), sep="\n  ")
    if missing:
        print("folders not found:", *missing, sep="\n  ")
    if a.accept:
        OUT.mkdir(parents=True, exist_ok=True)
        manifest.write_text(json.dumps(now, indent=1), encoding="utf8")
        print("accepted")


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf8")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("cmd", choices=["scan", "new"])
    p.add_argument("--accept", action="store_true", help="with `new`: remember the current files as handled")
    a = p.parse_args()
    {"scan": cmd_scan, "new": cmd_new}[a.cmd](config(), a)


if __name__ == "__main__":
    main()
