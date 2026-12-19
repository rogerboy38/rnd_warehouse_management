"""TASKS-544 item 6: `status` shows what `enable` would open: the number of draft plans with no Open Workflow Action of
the state they will be in after enable, no age limit. Checked against what `enable` then opens, on the transactional
site of test_t534_ghost_rights (its Workflow Action tables are SQLite, so the count is the real query).

Run with `python -m pytest tests/test_t544_would_open.py` from the repository root.
"""

import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from test_t528_planner_rights import PP_JSON  # noqa: E402
from test_t534_ghost_rights import GhostSite  # noqa: E402
from test_t537_workflow_actions import add_action  # noqa: E402

from rnd_warehouse_management.rnd_warehouse_management import pp_workflow as W  # noqa: E402

KEY = "plans_enable_would_give_an_open_row"
PLANS = [
    ("PP-9999-001", 0, None, "2016-01-04 08:00:00", None),  # ten years old: no age limit
    ("PP-9999-002", 0, W.DRAFT, "2026-12-02 08:00:00", None),
    ("PP-9999-003", 0, W.CONFIRMED, "2026-12-03 08:00:00", "u-prod"),
    ("PP-9999-004", 0, W.AWAIT_PRODUCTION, "2026-12-04 08:00:00", None),
    ("PP-9999-005", 0, W.AWAIT_QUALITY, "2026-12-05 08:00:00", "u-prod"),
    ("PP-9999-006", 1, W.SUBMITTED, "2026-12-06 08:00:00", "u-prod"),
    ("PP-9999-007", 2, W.CANCELLED, "2026-12-07 08:00:00", "u-prod"),
]


def quiet(fn):
    with mock.patch.object(W, "say"):
        return fn()


def set_state(site, name, state):
    site.sqlite.con.execute("update `tabProduction Plan` set workflow_state = ? where name = ?", (state, name))


@unittest.skipUnless(os.path.exists(PP_JSON), "the bench's ERPNext source is not here")
class TestStatusCountsWhatEnableOpens(unittest.TestCase):
    def check(self, site, want):
        said = quiet(W.status)[KEY]
        opened = quiet(W.enable)["workflow_actions"]["opened"]
        self.assertEqual((said, len(opened)), (want, want), opened)
        return opened

    def test_from_off_every_draft_however_old(self):
        with GhostSite(plans=PLANS) as site:
            opened = self.check(site, 5)
            self.assertIn("PP-9999-001", opened)
            self.check(site, 0)  # a second enable opens none, and status says so

    def test_from_off_a_row_of_the_old_state_does_not_count(self):
        with GhostSite(plans=PLANS) as site:
            add_action(site, "WA-9999-1", "PP-9999-004", W.AWAIT_PRODUCTION, "Open", ["Manufacturing Manager"])
            add_action(site, "WA-9999-2", "PP-9999-002", W.DRAFT, "Open", ["Planeacion"])  # Draft stays Draft
            self.check(site, 4)

    def test_while_on_states_kept_and_awaiting_quality_to_confirmed(self):
        with GhostSite(plans=PLANS) as site:
            quiet(W.enable)
            set_state(site, "PP-9999-002", W.AWAIT_PRODUCTION)  # moved by an UPDATE: no row of its new state
            set_state(site, "PP-9999-003", W.AWAIT_QUALITY)  # left by the two-step version: to Confirmed
            set_state(site, "PP-9999-004", "Some Old State")  # to Draft, which it has an Open row of
            opened = self.check(site, 2)
            self.assertEqual(sorted(opened), ["PP-9999-002", "PP-9999-003"])

    def test_after_disable_every_draft_again(self):
        with GhostSite(plans=PLANS) as site:
            quiet(W.enable)
            quiet(W.disable)
            self.check(site, 5)


if __name__ == "__main__":
    unittest.main()
