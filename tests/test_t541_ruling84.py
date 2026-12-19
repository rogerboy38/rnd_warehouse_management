"""TASKS-541 item 1, ruling 84: Confirm Production is refused to the user who made the plan's latest Request
Confirmation and to the author of the latest change to its watched fields or tables, both read from the plan's
Version rows; a missing record fails closed. On the plan harness of test_t528_pp_workflow (Frappe 16.17.5's REAL
workflow, document, Version get_diff and save_version code; Track Changes on, as `enable` sets it).

Run with `python -m pytest tests/test_t541_ruling84.py` from the repository root.
"""

import json
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import frappe  # noqa: E402
import frappe.model.workflow as fw  # noqa: E402
from test_t528_pp_workflow import Site, W, frappe_client, rest_put  # noqa: E402


def by_button(s, user, name):
    s.act(user, name, W.CONFIRM_PRODUCTION)


def by_rest(s, user, name):
    s.as_user(user)
    rest_put(name, {"workflow_state": W.CONFIRMED, W.CONFIRMER_FIELD: user})


def by_set_value(s, user, name):
    s.as_user(user)
    frappe_client.set_value(W.DOCTYPE, name, {"workflow_state": W.CONFIRMED, W.CONFIRMER_FIELD: user})


def by_bulk_approval(s, user, name):
    """Frappe's bulk approval of the list (under 20 names: run at once); it catches each failure and logs it."""
    s.as_user(user)
    logs = []
    with mock.patch.object(fw, "print_workflow_log", side_effect=lambda *a: logs.append(a)):
        fw._bulk_workflow_action([name], W.DOCTYPE, W.CONFIRM_PRODUCTION)
    if s.row(name)["workflow_state"] != W.CONFIRMED:
        raise fw.WorkflowPermissionError(f"bulk refused: {logs}")


ROUTES = {"button": by_button, "REST save": by_rest, "set_value": by_set_value, "bulk approval": by_bulk_approval}


def requested(s, owner="u-planner2", requester="u-all"):
    name = s.add(owner=owner)
    s.act(requester, name, W.REQUEST)
    assert s.row(name)["workflow_state"] == W.AWAIT_PRODUCTION
    return name


def edit(s, user, name, data=None):
    s.as_user(user)
    rest_put(name, data or {"reserve_stock": 1})


class TestTheRequesterCannotConfirm(unittest.TestCase):
    def test_vm3_case_planner_and_manager_who_did_not_create_it_by_every_route(self):
        for route, act in ROUTES.items():
            with self.subTest(route=route), Site() as s:
                name = requested(s, owner="u-planner2", requester="u-all")
                with self.assertRaises(fw.WorkflowPermissionError) as caught:
                    act(s, "u-all", name)
                self.assertIn("you requested its confirmation", str(caught.exception))
                self.assertEqual(
                    (s.row(name)["workflow_state"], s.row(name)[W.CONFIRMER_FIELD]), (W.AWAIT_PRODUCTION, None)
                )
                act(s, "u-prod", name)  # another user with the role: the normal two-person path
                self.assertEqual(
                    (s.row(name)["workflow_state"], s.row(name)[W.CONFIRMER_FIELD]), (W.CONFIRMED, "u-prod")
                )

    def test_administrator_who_requested_it_neither(self):
        for route, act in ROUTES.items():
            with self.subTest(route=route), Site() as s:
                name = requested(s, owner="u-planner", requester="Administrator")
                with self.assertRaises(fw.WorkflowPermissionError):
                    act(s, "Administrator", name)
                self.assertEqual(s.row(name)["workflow_state"], W.AWAIT_PRODUCTION)

    def test_no_rule_on_submit_the_requester_submits_after_another_user_confirms(self):
        with Site() as s:
            name = requested(s, owner="u-planner2", requester="u-all")
            s.act("u-prod", name, W.CONFIRM_PRODUCTION)
            s.act("u-all", name, W.SUBMIT)  # the requester holds Planeacion
            self.assertEqual((s.row(name)["workflow_state"], s.row(name)["docstatus"]), (W.SUBMITTED, 1))

    def test_a_confirmer_holding_planeacion_may_submit(self):
        with Site() as s:
            name = requested(s, owner="u-planner2", requester="u-planner")
            s.act("u-all", name, W.CONFIRM_PRODUCTION)  # u-all neither created, requested nor edited it
            s.act("u-all", name, W.SUBMIT)
            self.assertEqual((s.row(name)["workflow_state"], s.row(name)[W.CONFIRMER_FIELD]), (W.SUBMITTED, "u-all"))

    def test_the_latest_request_counts_after_a_send_back(self):
        with Site() as s:
            name = requested(s, owner="u-planner2", requester="u-all")
            s.act("u-prod", name, W.SEND_BACK)
            s.act("u-planner", name, W.REQUEST)  # a new round
            s.act("u-all", name, W.CONFIRM_PRODUCTION)  # u-all requested only the earlier round
            self.assertEqual(s.row(name)["workflow_state"], W.CONFIRMED)
        with Site() as s:
            name = requested(s, owner="u-planner2", requester="u-planner")
            s.act("u-prod", name, W.SEND_BACK)
            s.act("u-all", name, W.REQUEST)
            with self.assertRaises(fw.WorkflowPermissionError):
                s.act("u-all", name, W.CONFIRM_PRODUCTION)
            self.assertEqual(s.row(name)["workflow_state"], W.AWAIT_PRODUCTION)

    def test_the_row_read_is_the_newest_version_moving_workflow_state(self):
        with Site() as s:
            name = requested(s, owner="u-planner2", requester="u-all")
            (row,) = [r for r in s.record if r["docname"] == name]
            self.assertEqual(row["owner"], "u-all")
            self.assertEqual(json.loads(row["data"])["changed"], [["workflow_state", W.DRAFT, W.AWAIT_PRODUCTION]])
            self.assertEqual(W.latest_requester(W.plan_record(name), W.AWAIT_PRODUCTION), "u-all")


class TestTheLatestEditorCannotConfirm(unittest.TestCase):
    def test_the_author_of_the_latest_watched_change_by_every_route(self):
        for route, act in ROUTES.items():
            with self.subTest(route=route), Site() as s:
                name = s.add(owner="u-planner2")
                edit(s, "u-all", name)  # a watched field, in Draft
                s.act("u-planner", name, W.REQUEST)
                with self.assertRaises(fw.WorkflowPermissionError) as caught:
                    act(s, "u-all", name)
                self.assertIn("you made the latest change to Reserve Stock", str(caught.exception))
                self.assertEqual(s.row(name)["workflow_state"], W.AWAIT_PRODUCTION)
                act(s, "u-prod", name)
                self.assertEqual(s.row(name)["workflow_state"], W.CONFIRMED)

    def test_a_table_row_change_counts(self):
        with Site() as s:
            name = s.add(owner="u-planner2")
            s.as_user("u-all")
            doc = frappe.get_doc(W.DOCTYPE, name)
            doc.po_items[0].planned_qty = "55"
            doc.save()
            s.act("u-planner", name, W.REQUEST)
            with self.assertRaises(fw.WorkflowPermissionError) as caught:
                s.act("u-all", name, W.CONFIRM_PRODUCTION)
            self.assertIn("Assembly Items", str(caught.exception))

    def test_only_the_latest_change_counts_and_an_unwatched_change_none(self):
        with Site() as s:
            name = s.add(owner="u-planner2")
            edit(s, "u-all", name)
            edit(s, "u-planner", name, {"for_warehouse": "Almacen 9999 - X"})  # the latest watched change
            s.act("u-planner2", name, W.REQUEST)
            s.act("u-all", name, W.CONFIRM_PRODUCTION)
            self.assertEqual(s.row(name)["workflow_state"], W.CONFIRMED)

    def test_production_who_edited_after_a_send_back(self):
        with Site() as s:
            name = requested(s, owner="u-planner", requester="u-planner")
            s.act("u-prod", name, W.SEND_BACK)
            edit(s, "u-prod", name)  # Production holds write on the plan
            s.act("u-planner", name, W.REQUEST)
            with self.assertRaises(fw.WorkflowPermissionError):
                s.act("u-prod", name, W.CONFIRM_PRODUCTION)
            s.act("u-prod2", name, W.CONFIRM_PRODUCTION)
            self.assertEqual(s.row(name)[W.CONFIRMER_FIELD], "u-prod2")

    def test_an_edit_while_waiting_resets_and_its_author_cannot_confirm_the_new_request(self):
        with Site() as s:
            name = requested(s, owner="u-planner2", requester="u-planner")
            edit(s, "u-all", name)  # ruling 73: back to Draft
            self.assertEqual(s.row(name)["workflow_state"], W.DRAFT)
            s.act("u-planner", name, W.REQUEST)
            with self.assertRaises(fw.WorkflowPermissionError):
                s.act("u-all", name, W.CONFIRM_PRODUCTION)


class TestAMissingRecordFailsClosed(unittest.TestCase):
    def assert_closed(self, s, name, user="u-prod"):
        with self.assertRaises(fw.WorkflowPermissionError) as caught:
            s.act(user, name, W.CONFIRM_PRODUCTION)
        self.assertIn("the record of who requested its confirmation is missing", str(caught.exception))
        self.assertEqual(s.row(name)["workflow_state"], W.AWAIT_PRODUCTION)

    def test_no_version_at_all(self):
        for route, act in ROUTES.items():
            with self.subTest(route=route), Site() as s:
                name = s.add(state=W.AWAIT_PRODUCTION, requested_by=False)
                with self.assertRaises(fw.WorkflowPermissionError):
                    act(s, "u-prod", name)
                self.assertEqual(s.row(name)["workflow_state"], W.AWAIT_PRODUCTION)

    def test_the_request_row_deleted(self):
        with Site() as s:
            name = requested(s)
            s.record[:] = [r for r in s.record if r["docname"] != name]
            self.assert_closed(s, name)

    def test_moved_by_update_after_a_send_back_the_old_request_does_not_count(self):
        with Site() as s:
            name = requested(s, requester="u-planner")
            s.act("u-prod", name, W.SEND_BACK)
            s.store[name]["workflow_state"] = W.AWAIT_PRODUCTION  # an UPDATE: no row
            self.assert_closed(s, name)

    def test_an_unreadable_request_row(self):
        """TASKS-544 item 1: the request row itself cannot be read: no request found, so the record is missing (the
        way out writes a readable request); before TASKS-544 any unreadable row made the whole record missing."""
        with Site() as s:
            name = requested(s, requester="u-planner")
            s.record[-1]["data"] = "{not json"
            self.assert_closed(s, name)

    def test_the_way_out_send_back_and_request_again(self):
        with Site() as s:
            name = s.add(state=W.AWAIT_PRODUCTION, requested_by=False)
            self.assert_closed(s, name)
            s.act("u-prod", name, W.SEND_BACK)
            s.act("u-planner", name, W.REQUEST)
            s.act("u-prod", name, W.CONFIRM_PRODUCTION)
            self.assertEqual(s.row(name)["workflow_state"], W.CONFIRMED)

    def test_enables_own_rows_are_no_request(self):
        with Site() as s:
            name = s.add(state=W.AWAIT_PRODUCTION, requested_by=False)
            s.put_version(
                name, "Administrator", [["workflow_state", "", W.DRAFT]], updater_reference=W.ENABLE_REFERENCE
            )
            s.store[name]["workflow_state"] = W.AWAIT_PRODUCTION
            self.assert_closed(s, name)


def track_changes_off(s):
    """Customize Form unticks Track Changes: no Version from now on (save_version returns at once)."""
    s.track_changes = 0
    s.meta.track_changes = 0
    frappe.local.flags.in_install = "rnd_test"


class TestTrackChangesTurnedOffAfterARecordedRequest(unittest.TestCase):
    """D-SF1 (TASKS-541 delta read): the moves and edits after Track Changes went off write no row, so the old rows
    name the wrong requester or editor; every confirmation is refused while it is off."""

    def assert_refused(self, s, user, name):
        with self.assertRaises(fw.WorkflowPermissionError) as caught:
            s.act(user, name, W.CONFIRM_PRODUCTION)
        self.assertIn("Track Changes is off on Production Plan", str(caught.exception))
        self.assertEqual(s.row(name)["workflow_state"], W.AWAIT_PRODUCTION)

    def test_a_self_request_after_it_went_off(self):
        with Site() as s:
            name = s.add(owner="u-planner2")
            s.act("u-planner", name, W.REQUEST)  # recorded
            track_changes_off(s)
            s.act("u-prod", name, W.SEND_BACK)  # not recorded
            s.act("u-all", name, W.REQUEST)  # not recorded: the record still names u-planner
            self.assert_refused(s, "u-all", name)

    def test_the_last_editor_after_it_went_off(self):
        with Site() as s, mock.patch.object(frappe, "msgprint"):
            name = s.add(owner="u-planner2")
            s.act("u-planner", name, W.REQUEST)  # recorded
            track_changes_off(s)
            edit(s, "u-prod", name)  # not recorded; back to Draft
            s.act("u-planner", name, W.REQUEST)  # not recorded
            self.assert_refused(s, "u-prod", name)

    def test_nobody_confirms_while_it_is_off(self):
        with Site() as s:
            name = requested(s, owner="u-planner2", requester="u-planner")  # recorded, a clean request
            track_changes_off(s)
            self.assert_refused(s, "u-prod", name)


def track_changes_back_on(s, created=True):
    """Customize Form ticks it again: Frappe makes the setter anew (same name, new creation) or changes it."""
    s.track_changes = 1
    s.meta.track_changes = 1
    frappe.local.flags.in_install = None
    s.retick_track_changes(created=created)


class TestTheSetterTimeCheck(unittest.TestCase):
    """Owner ruling "Setter-time check": Confirm Production is refused while the Track Changes Property Setter was
    created or modified at or after the round's request row: the record since that request may be incomplete."""

    def the_sites_sequence(self, s, created=True):
        name = s.add(owner="u-planner2")
        s.act("u-planner", name, W.REQUEST)  # 1. recorded
        track_changes_off(s)  # 2. unticked
        s.act("u-prod", name, W.SEND_BACK)  # 3. not recorded
        s.act("u-all", name, W.REQUEST)  # not recorded
        track_changes_back_on(s, created=created)  # 4. ticked again
        return name

    def test_the_site_run_sequence_is_refused(self):
        for created in (True, False):  # made anew (creation), or only changed (modified)
            with self.subTest(created=created), Site() as s:
                name = self.the_sites_sequence(s, created)
                with self.assertRaises(fw.WorkflowPermissionError) as caught:
                    s.act("u-all", name, W.CONFIRM_PRODUCTION)  # 5.
                self.assertIn("was changed after its confirmation was requested", str(caught.exception))
                self.assertEqual(s.row(name)["workflow_state"], W.AWAIT_PRODUCTION)

    def test_a_request_after_the_retick_passes(self):
        with Site() as s:
            name = self.the_sites_sequence(s)
            s.act("u-prod", name, W.SEND_BACK)  # the way out, now recorded
            s.act("u-planner", name, W.REQUEST)  # newer than the setter
            s.act("u-all", name, W.CONFIRM_PRODUCTION)
            self.assertEqual(s.row(name)["workflow_state"], W.CONFIRMED)
        with Site() as s:
            name = self.the_sites_sequence(s)
            s.act("u-prod", name, W.SEND_BACK)
            s.act("u-all", name, W.REQUEST)  # the both-roles user's own request, now recorded
            with self.assertRaises(fw.WorkflowPermissionError) as caught:
                s.act("u-all", name, W.CONFIRM_PRODUCTION)
            self.assertIn("you requested its confirmation", str(caught.exception))

    def test_a_setter_older_than_the_request_changes_nothing(self):
        with Site() as s:
            s.retick_track_changes()  # enable's setter, made before the plan
            name = requested(s, owner="u-planner2", requester="u-planner")
            s.act("u-all", name, W.CONFIRM_PRODUCTION)
            self.assertEqual(s.row(name)["workflow_state"], W.CONFIRMED)


class TestTheMessages(unittest.TestCase):
    def tr(self, text, *a, **k):
        return f"[es]{text}" if k.get("lang") == "es" else text

    def caught(self, s, user, name):
        with mock.patch.object(W, "_", side_effect=self.tr), self.assertRaises(fw.WorkflowPermissionError) as e:
            s.act(user, name, W.CONFIRM_PRODUCTION)
        return str(e.exception)

    def test_both_languages_by_role_never_by_name(self):
        with Site() as s:
            name = requested(s, owner="u-planner2", requester="u-all")
            self.assertEqual(
                self.caught(s, "u-all", name),
                f"[es]{W.REQUESTER_TEXT}".format(name, "[es]Manufacturing Manager")
                + " / "
                + W.REQUESTER_TEXT.format(name, "Manufacturing Manager"),
            )
            other = s.add(owner="u-planner2")
            edit(s, "u-all", other)
            s.act("u-planner", other, W.REQUEST)
            self.assertEqual(
                self.caught(s, "u-all", other),
                f"[es]{W.EDITOR_TEXT}".format(other, "[es]Reserve Stock", "[es]Manufacturing Manager")
                + " / "
                + W.EDITOR_TEXT.format(other, "Reserve Stock", "Manufacturing Manager"),
            )
            lost = s.add(state=W.AWAIT_PRODUCTION, requested_by=False)
            text = self.caught(s, "u-prod", lost)
            self.assertEqual(
                text,
                f"[es]{W.NO_RECORD_TEXT}".format(lost, "[es]Manufacturing Manager", "[es]Planeacion")
                + " / "
                + W.NO_RECORD_TEXT.format(lost, "Manufacturing Manager", "Planeacion"),
            )
            for msg in (text,):
                for user in ("u-all", "u-prod", "u-planner", "u-planner2"):
                    self.assertNotIn(user, msg)

    def test_track_changes_off_names_the_cause_and_who_turns_it_on(self):
        """SF-b: with Track Changes off nothing records a request, so the way out alone would never work."""
        with Site(track_changes=0) as s:
            name = s.add(owner="u-planner2")
            s.act("u-planner", name, W.REQUEST)
            self.assertEqual(
                self.caught(s, "u-prod", name),
                f"[es]{W.TRACK_OFF_TEXT}".format(
                    name, "[es]System Manager", "[es]Manufacturing Manager", "[es]Planeacion"
                )
                + " / "
                + W.TRACK_OFF_TEXT.format(name, "System Manager", "Manufacturing Manager", "Planeacion"),
            )
        with Site(track_changes=1) as s:  # on: today's way out, not the Track Changes text
            lost = s.add(state=W.AWAIT_PRODUCTION, requested_by=False)
            self.assertNotIn("Track Changes", self.caught(s, "u-prod", lost))

    def test_the_setter_time_message(self):
        with Site() as s:
            name = TestTheSetterTimeCheck().the_sites_sequence(s)
            self.assertEqual(
                self.caught(s, "u-all", name),
                f"[es]{W.SETTER_NEWER_TEXT}".format(name, "[es]Manufacturing Manager", "[es]Planeacion")
                + " / "
                + W.SETTER_NEWER_TEXT.format(name, "Manufacturing Manager", "Planeacion"),
            )

    def test_every_text_has_its_spanish_row(self):
        path = os.path.join(os.path.dirname(HERE), "rnd_warehouse_management", "translations", "es.csv")
        import csv

        keys = {r[0]: r[1] for r in csv.reader(open(path, encoding="utf-8"))}
        for text in (
            W.REQUESTER_TEXT,
            W.EDITOR_TEXT,
            W.NO_RECORD_TEXT,
            W.TRACK_OFF_TEXT,
            W.TRACK_OFF_ENABLE_TEXT,
            W.SETTER_NEWER_TEXT,
            W.RECORDED_DELETED,
        ):
            self.assertIn(text, keys)
            self.assertEqual(keys[text].count("{"), text.count("{"))


if __name__ == "__main__":
    unittest.main()
