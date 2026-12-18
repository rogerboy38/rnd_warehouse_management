"""TASKS-541 item 2: the deploy-before-enable window. The new files' hooks run over the two-step record an earlier
version's `enable` stored (Awaiting Quality, Confirm Quality), until `enable` runs again. Awaiting Quality is in
WAITING: an edit there resets the plan, a transition carrying a watched edit is refused. On a one-step site nothing
changes (no plan reaches Awaiting Quality). On the plan harness of test_t528_pp_workflow.

Item 3 and item 5 (`enable` opens the missing Draft rows and counts them in its printed line) are at the end, on the
transactional site of test_t534_ghost_rights.

Run with `python -m pytest tests/test_t541_window.py` from the repository root.
"""

import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import frappe  # noqa: E402
import frappe.model.workflow as fw  # noqa: E402
from test_t528_pp_workflow import Row, Site, W, rest_put  # noqa: E402
from test_t528_planner_rights import PP_JSON  # noqa: E402
from test_t534_ghost_rights import GhostSite  # noqa: E402
from test_t537_workflow_actions import open_rows, plan_state  # noqa: E402
from two_step_record import two_step_record  # noqa: E402

QE, MM, PL = "Quality Engineer", "Manufacturing Manager", "Planeacion"


def window_site():
    """One-step hooks over the e12b11a record (Quality Engineer), with the rights that version recorded."""
    rec = two_step_record(QE, 1, W.WORKFLOW, W.SPEC_FIELDS)
    workflow = frappe._dict(
        rec,
        states=[Row(r) for r in rec["states"]],
        transitions=[Row(t, transition_tasks=None) for t in rec["transitions"]],
    )
    rows = [frappe._dict(role=r, permlevel=0, if_owner=0, read=1, write=1) for r in (MM, QE)]
    return Site(workflow=workflow, extra_rows=rows)


def in_quality(s):
    """A plan the earlier version moved: requested by u-planner, confirmed by Production (u-prod)."""
    return s.add(owner="u-planner", state=W.AWAIT_QUALITY, by="u-prod")


class TestTheWindowIsClosed(unittest.TestCase):
    def test_confirm_production_into_awaiting_quality_is_refused(self):
        with window_site() as s:
            name = s.add(owner="u-planner", state=W.AWAIT_PRODUCTION)
            with self.assertRaises(fw.WorkflowPermissionError):
                s.act("u-prod", name, W.CONFIRM_PRODUCTION)
            self.assertEqual(s.row(name)["workflow_state"], W.AWAIT_PRODUCTION)

    def test_confirm_quality_carrying_a_watched_edit_is_refused(self):
        with window_site() as s:
            name = in_quality(s)
            s.as_user("u-qual")
            with self.assertRaises(fw.WorkflowPermissionError) as caught:
                rest_put(name, {"workflow_state": W.CONFIRMED, "reserve_stock": 1})
            self.assertIn("cannot change in the same save", str(caught.exception))
            self.assertEqual((s.row(name)["workflow_state"], s.row(name)["reserve_stock"]), (W.AWAIT_QUALITY, 0))

    def test_an_edit_in_awaiting_quality_sends_the_plan_back_to_draft(self):
        for user in ("u-planner", "u-qual"):
            with self.subTest(user=user), window_site() as s, mock.patch.object(frappe, "msgprint"):
                name = in_quality(s)
                s.as_user(user)
                rest_put(name, {"reserve_stock": 1})
                self.assertEqual(
                    (s.row(name)["workflow_state"], s.row(name)[W.CONFIRMER_FIELD], s.row(name)["reserve_stock"]),
                    (W.DRAFT, None, 1),
                )

    def test_confirm_quality_alone_passes_but_never_by_the_requester(self):
        with window_site() as s:
            name = in_quality(s)
            s.act("u-qual", name, "Confirm Quality")
            self.assertEqual(s.row(name)["workflow_state"], W.CONFIRMED)
        with window_site() as s:
            name = s.add(owner="u-planner2", state=W.AWAIT_QUALITY, by="u-prod", requested_by="u-all")
            with self.assertRaises(fw.WorkflowPermissionError):  # ruling 84, read through the Awaiting Quality row
                s.act("u-all", name, "Confirm Quality")
            self.assertEqual(s.row(name)["workflow_state"], W.AWAIT_QUALITY)


class TestAMissingRecordInTheWindowFailsClosed(unittest.TestCase):
    """Ruling 84 through Awaiting Quality: the newest move must be the one into the stored state, and the move before
    the Awaiting Quality rows must be the request (into Awaiting Production)."""

    def assert_closed(self, s, name):
        with self.assertRaises(fw.WorkflowPermissionError) as caught:
            s.act("u-qual", name, "Confirm Quality")
        self.assertIn("the record of who requested its confirmation is missing", str(caught.exception))
        self.assertEqual(s.row(name)["workflow_state"], W.AWAIT_QUALITY)

    def test_the_move_into_awaiting_quality_has_no_row(self):
        with window_site() as s:
            name = s.add(owner="u-planner", state=W.AWAIT_PRODUCTION)  # its request row only
            s.store[name].update({"workflow_state": W.AWAIT_QUALITY, W.CONFIRMER_FIELD: "u-prod"})  # an UPDATE
            self.assert_closed(s, name)

    def test_before_awaiting_quality_a_move_that_is_no_request(self):
        with window_site() as s:
            name = s.add(owner="u-planner", requested_by=False)
            s.put_version(name, "u-planner", [["workflow_state", W.CONFIRMED, W.DRAFT]])
            s.put_version(name, "u-prod", [["workflow_state", W.AWAIT_PRODUCTION, W.AWAIT_QUALITY]])
            s.store[name].update({"workflow_state": W.AWAIT_QUALITY, W.CONFIRMER_FIELD: "u-prod"})
            self.assert_closed(s, name)


class TestNothingChangesOnAOneStepSite(unittest.TestCase):
    def test_no_state_or_transition_reaches_awaiting_quality(self):
        self.assertNotIn(W.AWAIT_QUALITY, {r["state"] for r in W.spec_states()})
        self.assertNotIn(W.AWAIT_QUALITY, {t["next_state"] for t in W.spec_transitions()})

    def test_the_other_waiting_states_behave_as_before(self):
        for state in (W.AWAIT_PRODUCTION, W.CONFIRMED):
            with self.subTest(state=state), Site() as s, mock.patch.object(frappe, "msgprint"):
                name = s.add(owner="u-planner", state=state, by="u-prod" if state == W.CONFIRMED else None)
                s.as_user("u-planner")
                rest_put(name, {"reserve_stock": 1})
                self.assertEqual(s.row(name)["workflow_state"], W.DRAFT)


@unittest.skipUnless(os.path.exists(PP_JSON), "the bench's ERPNext source is not here")
class TestEnableOpensTheDraftRows(unittest.TestCase):
    """Item 3: `enable` opens the missing Open row of every draft plan, Draft included (Request Confirmation, for
    Planeacion), by Frappe's create_workflow_actions_for_roles; none twice. Item 5: its printed line counts them."""

    PLANS = [
        ("PP-9999-001", 0, None, "2026-12-01 08:00:00", None),
        ("PP-9999-002", 0, W.DRAFT, "2026-12-02 08:00:00", None),
        ("PP-9999-003", 0, W.CONFIRMED, "2026-12-03 08:00:00", "u-prod"),
        ("PP-9999-004", 1, W.SUBMITTED, "2026-12-04 08:00:00", "u-prod"),
    ]

    def run_enable(self, site):
        said = []
        with mock.patch.object(W, "say", side_effect=said.append):
            out = W.enable()
        return out, said

    def test_first_enable_then_a_second_then_disable_and_enable(self):
        site = GhostSite(plans=self.PLANS)
        with site:
            out, said = self.run_enable(site)
            want = [(f"PP-9999-00{i}", W.DRAFT, [PL]) for i in (1, 2, 3)]  # from off: every draft to Draft
            self.assertEqual(sorted(open_rows(site).values()), want)
            self.assertEqual(out["workflow_actions"]["opened"], ["PP-9999-001", "PP-9999-002", "PP-9999-003"])
            self.assertIn(
                "Workflow Action: 0 Open row(s) closed, 0 role(s) no longer acting removed, 3 Open row(s) opened", said
            )
            first = open_rows(site)
            out, said = self.run_enable(site)  # a second enable: no duplicate
            self.assertEqual(open_rows(site), first)
            self.assertEqual(out["workflow_actions"]["opened"], [])
            self.assertIn(
                "Workflow Action: 0 Open row(s) closed, 0 role(s) no longer acting removed, 0 Open row(s) opened", said
            )
            with mock.patch.object(W, "say"):
                W.disable()
            self.assertEqual(open_rows(site), {})
            out, said = self.run_enable(site)  # disable -> enable: one new Draft row each
            self.assertEqual(sorted(open_rows(site).values()), want)
            self.assertEqual(len(out["workflow_actions"]["opened"]), 3)
            self.assertEqual(plan_state(site, "PP-9999-003"), W.DRAFT)

    def test_no_mail(self):
        site = GhostSite(plans=self.PLANS)
        with site, mock.patch("frappe.sendmail") as mail, mock.patch("frappe.enqueue") as queued:
            self.run_enable(site)
        mail.assert_not_called()
        queued.assert_not_called()

    def test_disable_alone_prints_its_line_without_an_opened_count(self):
        site = GhostSite(plans=self.PLANS)
        with site:
            self.run_enable(site)
            said = []
            with mock.patch.object(W, "say", side_effect=said.append):
                W.disable()
            line = [t for t in said if t.startswith("Workflow Action:")]
            self.assertEqual(line, ["Workflow Action: 3 Open row(s) closed, 0 role(s) no longer acting removed"])


if __name__ == "__main__":
    unittest.main()
