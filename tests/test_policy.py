"""All 1024 inputs, so these are complete checks of the rule and not samples."""
import itertools
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from policy import Facts, may_merge, reasons  # noqa: E402

ALL = [Facts(*v) for v in itertools.product([False, True], repeat=len(Facts._fields))]


class Policy(unittest.TestCase):
    def test_every_input(self):
        self.assertEqual(len(ALL), 1024)
        for f in ALL:
            if may_merge(f):
                self.assertTrue(f.checks_green and f.clean and f.under_limit, f)
                self.assertFalse(f.draft or f.held, f)
                self.assertTrue(f.owner_approved or (f.auto_bumps and f.safe_bump) or (f.auto_own and f.own_fix), f)

    def test_reasons_agree_with_the_rule(self):
        for f in ALL:
            self.assertEqual(may_merge(f), not reasons(f), f)

    def test_something_can_merge(self):
        # approved: all 16 settings of the last four facts; not approved: the 7 with a full pair
        self.assertEqual(sum(map(may_merge, ALL)), 23)


if __name__ == "__main__":
    unittest.main()
