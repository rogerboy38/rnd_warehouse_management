"""TASKS-537, the owner's ruling on the second read's SF2 ("create the missing row"): after every move of a plan
(a transition, a send-back, a reset) its Workflow Action rows are kept as Frappe keeps them on a FIRST visit of a
state, also on a later visit, which Frappe's own `process_workflow_actions` skips
(`is_workflow_action_already_created` counts Completed rows).

On test_t528_pp_workflow's harness (Frappe 16.17.5's real workflow and document code) with Frappe's REAL
`process_workflow_actions` as the "*" on_update hook, `update_completed_workflow_actions`, `get_allowed_roles`,
`get_next_possible_transitions` and `create_workflow_actions_for_roles`; the rows in memory (Frappe's one qb join
`get_workflow_action_by_role` and its one qb UPDATE replayed on them). `enable` (the promoted plans) is in
test_t538_one_confirmation, on SQLite.

Run with `python -m pytest tests/test_t537_sf2_action_rows.py` from the repository root.
"""

import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import frappe  # noqa: E402
from test_t528_pp_workflow import WA_MODULE, Site, W  # noqa: E402
from test_t532_reset_on_edit import Said, by_rest  # noqa: E402

MM, PL = "Manufacturing Manager", "Planeacion"
PROCESS = WA_MODULE + ".process_workflow_actions"
OURS = "rnd_warehouse_management.rnd_warehouse_management.pp_workflow.on_update"


class FrappeSite(Site):
    """Site with Frappe's own "*" on_update hook (`process_workflow_actions`) after this app's, as `Document.hook`
    composes them (the DocType's handlers, then "*"); `frappe_first` puts Frappe's before ours instead."""

    def __init__(self, frappe_first=False, **k):
        super().__init__(**k)
        events = self.doc_events[W.DOCTYPE]
        if frappe_first:
            events["on_update"] = [PROCESS, *events["on_update"]]
        else:
            self.doc_events["*"] = {"on_update": [PROCESS]}
        self.mails = []

    def exists(self, what, *a, **k):  # frappe.db.exists({...}): is_workflow_action_already_created
        assert isinstance(what, dict) and what["doctype"] == "Workflow Action", what
        keys = {f: v for f, v in what.items() if f != "doctype"}
        return any(all(a.get(f) == v for f, v in keys.items()) for a in self.actions)

    def __enter__(self):
        super().__enter__()
        frappe.db.exists.side_effect = self.exists
        self.more = [
            mock.patch(WA_MODULE + ".clear_doctype_notifications", lambda doctype: None),
            mock.patch(WA_MODULE + ".enqueue", side_effect=lambda *a, **k: self.mails.append((a, k))),
        ]
        for p in self.more:
            p.start()
        return self

    def __exit__(self, *exc):
        for p in reversed(self.more):
            p.stop()
        return super().__exit__(*exc)

    def open_rows(self, name):
        return sorted(
            (a["workflow_state"], tuple(sorted(a["roles"])))
            for a in self.actions
            if a["reference_name"] == name and a["status"] == "Open"
        )

    def listed_to(self, role):
        """Frappe's list rule (get_permission_query_conditions): Open rows naming one of the user's roles."""
        return sorted(a["reference_name"] for a in self.actions if a["status"] == "Open" and role in a["roles"])


def requested(s):
    name = s.add(owner="u-planner")
    s.act("u-planner", name, W.REQUEST)
    return name


class TestTheFirstVisitIsAsFrappeMakesIt(unittest.TestCase):
    def test_the_request_gives_production_one_open_row_and_no_duplicate(self):
        for frappe_first in (False, True):
            with self.subTest(frappe_first=frappe_first), FrappeSite(frappe_first=frappe_first) as s:
                name = requested(s)
                self.assertEqual(s.open_rows(name), [(W.AWAIT_PRODUCTION, (MM,))])
                self.assertEqual(len([a for a in s.actions if a["workflow_state"] == W.AWAIT_PRODUCTION]), 1)

    def test_frappe_alone_makes_the_same_row_on_a_first_visit(self):
        """The reference: this app's hook off for the moves (the module's own step replaced by nothing)."""
        with FrappeSite() as s, mock.patch.object(W, "keep_actions_current", lambda doc, stored: None):
            name = requested(s)
            self.assertEqual(s.open_rows(name), [(W.AWAIT_PRODUCTION, (MM,))])

    def test_the_confirmation_completes_productions_row_and_opens_confirmed_for_both(self):
        with FrappeSite() as s:
            name = requested(s)
            s.act("u-prod", name, W.CONFIRM_PRODUCTION)
            self.assertEqual(s.open_rows(name), [(W.CONFIRMED, (MM, PL))])
            (done,) = [a for a in s.actions if a["workflow_state"] == W.AWAIT_PRODUCTION]
            self.assertEqual(
                (done["status"], done["completed_by"], done["completed_by_role"]), ("Completed", "u-prod", MM)
            )

    def test_the_submit_leaves_no_open_row(self):
        with FrappeSite() as s:
            name = requested(s)
            s.act("u-prod", name, W.CONFIRM_PRODUCTION)
            s.act("u-planner", name, W.SUBMIT)
            self.assertEqual(s.open_rows(name), [])
            (done,) = [a for a in s.actions if a["workflow_state"] == W.CONFIRMED]
            self.assertEqual((done["completed_by"], done["completed_by_role"]), ("u-planner", PL))


class TestALaterVisitGetsItsRowAgain(unittest.TestCase):
    def test_re_request_after_a_send_back(self):
        for at in (W.AWAIT_PRODUCTION, W.CONFIRMED):
            with self.subTest(sent_back_from=at), FrappeSite() as s:
                name = requested(s)
                if at == W.CONFIRMED:
                    s.act("u-prod", name, W.CONFIRM_PRODUCTION)
                s.act("u-prod", name, W.SEND_BACK)
                self.assertEqual(s.open_rows(name), [(W.DRAFT, (PL,))])  # the Planner's row: request it again
                self.assertEqual(s.listed_to(MM), [])
                s.act("u-planner", name, W.REQUEST)
                self.assertEqual(s.open_rows(name), [(W.AWAIT_PRODUCTION, (MM,))])
                self.assertEqual(s.listed_to(MM), [name])  # back in Production's list
                s.act("u-prod2", name, W.CONFIRM_PRODUCTION)
                self.assertEqual(s.open_rows(name), [(W.CONFIRMED, (MM, PL))])
                self.assertEqual(s.mails, [])  # insert only, no mail (send_email_alert 0)

    def test_re_request_after_a_reset(self):
        with FrappeSite() as s:
            name = requested(s)
            s.act("u-prod", name, W.CONFIRM_PRODUCTION)
            s.as_user("u-planner")
            with mock.patch.object(frappe, "msgprint", Said()):
                by_rest(s, name)  # ruling 73: back to Draft
            self.assertEqual(s.row(name)["workflow_state"], W.DRAFT)
            self.assertEqual(s.open_rows(name), [(W.DRAFT, (PL,))])
            s.act("u-planner", name, W.REQUEST)
            self.assertEqual(s.open_rows(name), [(W.AWAIT_PRODUCTION, (MM,))])
            self.assertEqual(s.listed_to(MM), [name])

    def test_a_reset_gives_the_planner_an_open_draft_row_when_draft_was_visited_before(self):
        """S5 (delta read): a plan created through the form has Frappe's Draft row from its first save (Completed at
        the request), so Frappe's own step skips Draft on the reset; the Planner's Open Draft row comes from this
        module only. By REST and by a plain server save with a watched change."""
        for route in ("REST", "server save"):
            with self.subTest(route=route), FrappeSite() as s:
                s.as_user("u-planner")
                doc = s.new_doc(W.DOCTYPE)
                doc.insert()  # Frappe's first visit of Draft: its row for Planeacion
                name = doc.name
                self.assertEqual(s.open_rows(name), [(W.DRAFT, (PL,))])
                s.act("u-planner", name, W.REQUEST)
                s.act("u-prod", name, W.CONFIRM_PRODUCTION)
                self.assertEqual(s.open_rows(name), [(W.CONFIRMED, (MM, PL))])
                s.as_user("u-planner")
                with mock.patch.object(frappe, "msgprint", Said()):
                    if route == "REST":
                        by_rest(s, name)
                    else:
                        plan = frappe.get_doc(W.DOCTYPE, name)
                        plan.reserve_stock = 1
                        plan.save()
                self.assertEqual(s.row(name)["workflow_state"], W.DRAFT)
                self.assertEqual(s.open_rows(name), [(W.DRAFT, (PL,))])
                self.assertEqual(s.listed_to(PL), [name])
                self.assertEqual(len([a for a in s.actions if a["workflow_state"] == W.DRAFT]), 2)  # Frappe's + ours

    def test_without_it_frappe_alone_shows_the_plan_to_nobody(self):
        """Red proof of the ruling's premise: the same send-back and re-request with this module's step off."""
        with FrappeSite() as s, mock.patch.object(W, "keep_actions_current", lambda doc, stored: None):
            name = requested(s)
            s.act("u-prod", name, W.SEND_BACK)
            # the source row stays Open (Frappe returns early: a Draft row exists); close it as the old code did
            for a in s.actions:
                a["status"] = "Completed"
            s.act("u-planner", name, W.REQUEST)
            self.assertEqual(s.open_rows(name), [])
            self.assertEqual(s.listed_to(MM), [])

    def test_a_plain_save_makes_no_row(self):
        with FrappeSite() as s:
            name = requested(s)
            before = [dict(a) for a in s.actions]
            s.as_user("u-planner")
            doc = frappe.get_doc(W.DOCTYPE, name)
            doc.status = "Draft"
            doc.save()
            self.assertEqual(s.actions, before)

    def test_the_switch_off_makes_no_row(self):
        with FrappeSite(active=False) as s:
            name = s.add(owner="u-planner", state=W.CONFIRMED, by="u-prod")
            s.as_user("u-prod")
            doc = frappe.get_doc(W.DOCTYPE, name)
            doc.workflow_state = W.DRAFT
            doc.save()
            self.assertEqual(s.inserted, [])


if __name__ == "__main__":
    unittest.main()
