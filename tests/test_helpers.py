import datetime as dt
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
os.environ["AXXESS_DAILY_HOME"] = tempfile.mkdtemp()
import daily  # noqa: E402
import radar  # noqa: E402


def msg(title, *kinds):
    return title + "\n---\nupdated-dependencies:\n" + "".join(f"- dependency-name: x\n  update-type: version-update:semver-{k}\n" for k in kinds)


def pr(*runs, total=None):
    nodes = [{"__typename": "CheckRun", "name": f"c{i}", "status": s, "conclusion": c} for i, (s, c) in enumerate(runs)]
    return {"commits": {"nodes": [{"commit": {"statusCheckRollup": {"contexts": {"totalCount": total or len(nodes), "nodes": nodes}}}}]}}


class Bumps(unittest.TestCase):
    def test_kinds(self):
        self.assertTrue(daily.bump_kind([msg("Bump x from 1.2.3 to 1.3.0", "minor")]))
        self.assertTrue(daily.bump_kind([msg("Bump x from 0.2.3 to 0.2.4", "patch")]))
        self.assertFalse(daily.bump_kind([msg("Bump x from 0.2.3 to 0.3.0", "minor")]))
        self.assertFalse(daily.bump_kind([msg("Bump the g group", "patch", "major")]))
        self.assertFalse(daily.bump_kind(["Bump x from 1 to 2"]))
        self.assertFalse(daily.bump_kind([msg("Bump two", "patch") + "- dependency-name: y\n"]))


class Checks(unittest.TestCase):
    def test_states(self):
        ok, skip, bad, run = ("COMPLETED", "SUCCESS"), ("COMPLETED", "SKIPPED"), ("COMPLETED", "FAILURE"), ("IN_PROGRESS", None)
        self.assertTrue(daily.checks(pr(ok, skip))[0])
        self.assertFalse(daily.checks(pr(skip))[0])
        self.assertFalse(daily.checks(pr(ok, bad))[0])
        self.assertFalse(daily.checks(pr(ok, run))[0])
        self.assertFalse(daily.checks(pr(ok, ("COMPLETED", "CANCELLED")))[0])
        self.assertFalse(daily.checks(pr(ok, total=150))[0])
        self.assertFalse(daily.checks({"commits": {"nodes": [{"commit": {"statusCheckRollup": None}}]}})[0])


class Settled(unittest.TestCase):
    def test_waits_for_late_checks(self):
        p = pr(("COMPLETED", "SUCCESS"), ("COMPLETED", "SUCCESS"))
        nodes = p["commits"]["nodes"][0]["commit"]["statusCheckRollup"]["contexts"]["nodes"]
        at = dt.datetime(2026, 1, 1, 12, 0, tzinfo=dt.timezone.utc)
        self.assertFalse(daily.settled(p, at))
        nodes[0]["startedAt"], nodes[1]["startedAt"] = "2026-01-01T11:55:00Z", "2026-01-01T11:59:00Z"
        self.assertFalse(daily.settled(p, at))
        self.assertTrue(daily.settled(p, at + dt.timedelta(minutes=5)))


class Locked(unittest.TestCase):
    def test_ranges(self):
        for v, rng, inside in [("13.0.0", "< 13.0.0", False), ("12.3", "<= 12.3.0", True), ("7.5.24", ">= 7.5.22, < 8.0.0", True),
                               ("8.3.7", ">= 8.3.0, < 8.3.7", False), ("2.0.0", "= 2.0.0", True), ("1.0.0-beta", "< 0.5", True), ("9.0", "~ 3", True)]:
            self.assertEqual(daily.in_range(v, rng), inside, (v, rng))

    def test_lock_files(self):
        self.assertEqual(daily.locked("b/uv.lock", '[[package]]\nname = "Pillow"\nversion = "13.0.0"\n'), {"pillow": {"13.0.0"}})
        npm = json.dumps({"packages": {"": {"version": "1.0.0"}, "node_modules/a": {"version": "1.2.0"}, "node_modules/b/node_modules/@x/a": {"version": "3.0.0"}}})
        self.assertEqual(daily.locked("package-lock.json", npm), {"a": {"1.2.0"}, "@x/a": {"3.0.0"}})
        pnpm = "overrides:\n  tar@<7.5.24: 7.5.24\n\npackages:\n\n  '@x/a@1.0.0':\n    resolution: {}\n\n  tar@7.5.24:\n    resolution: {}\n\nsnapshots:\n\n  tar@7.5.24(peer@1.0.0):\n    dependencies: {}\n"
        self.assertEqual(daily.locked("pnpm-lock.yaml", pnpm), {"@x/a": {"1.0.0"}, "tar": {"7.5.24"}})
        self.assertIsNone(daily.locked("package.json", "{}"))


class Lock(unittest.TestCase):
    def test_one_at_a_time(self):
        daily.cmd_lock(None, NS(skill="a", wait=0))
        with self.assertRaises(SystemExit):
            daily.cmd_lock(None, NS(skill="b", wait=0.001))
        daily.cmd_unlock(None, NS(skill="b"))
        self.assertTrue((daily.HOME / "run.lock").exists())
        old = time.time() - daily.STALE_LOCK_SECONDS - 5
        os.utime(daily.HOME / "run.lock", (old, old))
        daily.cmd_lock(None, NS(skill="b", wait=0.001))
        daily.cmd_unlock(None, NS(skill="b"))
        self.assertFalse((daily.HOME / "run.lock").exists())


class Dismiss(unittest.TestCase):
    def test_needs_a_real_reason(self):
        for reason, comment in [("fixed", "one two three four five six seven eight"), ("not_used", "not used")]:
            with self.assertRaises(SystemExit):
                daily.cmd_dismiss({}, NS(repo="r", alert=1, reason=reason, comment=comment, real=True))


class Radar(unittest.TestCase):
    def test_roles_and_text(self):
        self.assertEqual(radar.role_of("Senior Forward Deployed Engineer"), "FDE")
        self.assertIsNone(radar.role_of("Manager, Solutions Architects"))
        body = "&lt;p&gt;Python and Kubernetes&lt;/p&gt; " + "word " * 200
        n, rows = radar.parse("g", "co", {"jobs": [{"title": "Solutions Architect", "content": body, "location": {"name": "Pune"}, "absolute_url": "u"}, {"title": "Chef"}]})
        self.assertEqual((n, len(rows), rows[0]["skills"], rows[0]["india"]), (2, 1, ["Python", "Kubernetes"], True))


    def test_a_missed_feed_is_not_a_trend(self):
        job = lambda c, *s: {"company": c, "skills": list(s)}  # noqa: E731
        old = {"read": ["a", "b"], "jobs": [job("a", "Python"), job("b", "Azure")]}
        self.assertEqual(radar.changes([job("a", "Python")], ["a"], old)["Python"], 0)
        self.assertIsNone(radar.changes([job("c", "Python")], ["c"], old))

    def test_time_limit(self):
        with self.assertRaises(TimeoutError):
            radar.download("https://example.invalid", 0)


class Public(unittest.TestCase):
    def test_example_config_is_accepted(self):
        example = json.loads((Path(__file__).resolve().parents[1] / "config.example.json").read_text(encoding="utf8"))
        self.assertFalse(set(example) - set(daily.DEFAULTS) - {"career"})
        self.assertFalse(example["auto_merge_safe_bumps"] or example["auto_merge_own_fixes"])


if __name__ == "__main__":
    unittest.main()
