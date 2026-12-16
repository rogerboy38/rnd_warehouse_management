"""TASKS-532: ruling 73 (an edit after a confirmation sends the plan back to Draft) and ruling 75 (Quality Engineer
gives the Quality confirmation), on the plan harness of test_t528_pp_workflow (Frappe 16.17.5's REAL workflow,
document, Version get_diff and save_version code; the database stubbed).

Run with `python -m pytest tests/test_t532_reset_on_edit.py` from the repository root.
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
from test_t528_pp_workflow import USERS, Site, W, bulk, form_save, frappe_client, rest_put  # noqa: E402

from frappe.core.doctype.data_import import importer as data_import  # noqa: E402
from frappe.core.doctype.version.version import Version  # noqa: E402

USERS.setdefault("u-qm", {"Quality Manager"})


class Said:
    """frappe.msgprint, caught."""

    def __init__(self):
        self.calls = []

    def __call__(self, msg, *a, **k):
        if "went back to Draft" in str(msg):  # the form's own "Saved" alert is not ours
            self.calls.append((msg, k))


def at(s, state, owner="u-planner"):
    """A plan in `state`, its confirmations given by u-prod (and u-qual) the workflow's way."""
    name = s.add(owner=owner)
    s.act(owner, name, W.REQUEST)
    if state in (W.AWAIT_QUALITY, W.CONFIRMED):
        s.act("u-prod", name, W.CONFIRM_PRODUCTION)
    if state == W.CONFIRMED:
        s.act("u-qual", name, W.CONFIRM_QUALITY)
    assert s.row(name)["workflow_state"] == state
    return name


def by_form(s, name):
    form_save.savedocs(json.dumps(dict(s.row(name), doctype=W.DOCTYPE, reserve_stock=1)), "Save")


def by_rest(s, name):
    rest_put(name, {"reserve_stock": 1})


def by_set_value(s, name):
    frappe_client.set_value(W.DOCTYPE, name, "reserve_stock", 1)


def by_client_save(s, name):
    frappe_client.save(json.dumps(dict(s.row(name), doctype=W.DOCTYPE, for_warehouse="Almacen 9999 - X")))


def by_bulk_edit(s, name):
    failed = bulk.submit_cancel_or_update_docs(W.DOCTYPE, json.dumps([name]), "update", {"reserve_stock": 1})
    if failed:
        raise frappe.ValidationError(f"bulk failed: {failed}")


def by_data_import(s, name):
    # Importer.update_record as Frappe 16.17.5 has it: get_doc twice, update, get_diff, save with updater_reference
    fake = frappe._dict(doctype=W.DOCTYPE, data_import=frappe._dict(doctype="Data Import", name="DI-9999"))
    with (
        mock.patch.object(data_import, "get_id_field", return_value=frappe._dict(fieldname="name")),
        mock.patch.object(data_import, "_", side_effect=lambda text, *a, **k: text),
    ):
        data_import.Importer.update_record(fake, frappe._dict(name=name, include_safety_stock=1))


def by_server_row_change(s, name):
    doc = frappe.get_doc(W.DOCTYPE, name)
    doc.po_items[0].planned_qty = "55"
    doc.save()


def by_server_ignore_validate(s, name):
    doc = frappe.get_doc(W.DOCTYPE, name)
    doc.combine_items = 1
    doc.flags.ignore_validate = True
    doc.save()


ROUTES = {
    "form": by_form,
    "REST update": by_rest,
    "frappe.client.set_value": by_set_value,
    "frappe.client.save": by_client_save,
    "list bulk edit": by_bulk_edit,
    "Data Import update": by_data_import,
    "server save, a row changed": by_server_row_change,
    "server save under ignore_validate": by_server_ignore_validate,
}


class TestAnEditCostsTheConfirmations(unittest.TestCase):
    def test_every_route_in_every_waiting_state_sends_the_plan_back_to_draft(self):
        self.assertEqual(W.WAITING, (W.AWAIT_PRODUCTION, W.AWAIT_QUALITY, W.CONFIRMED))
        for state in ("Awaiting Production", "Awaiting Quality", "Confirmed"):  # spelled out, not read from W
            for label, route in ROUTES.items():
                with self.subTest(state=state, route=label), Site() as s:
                    name = at(s, state)
                    s.as_user("u-planner")  # ruling 61: the Planner may still edit
                    said = Said()
                    with mock.patch.object(frappe, "msgprint", said):
                        route(s, name)
                    row = s.row(name)
                    self.assertEqual((row["workflow_state"], row[W.CONFIRMER_FIELD]), (W.DRAFT, None))
                    self.assertEqual(len(said.calls), 1)
                    self.assertIn(f"Production Plan {name} went back to Draft", said.calls[0][0])

    def test_a_confirmer_editing_by_rest_while_waiting_sends_it_back_too(self):  # point 2
        for user, state in (("u-prod", W.AWAIT_QUALITY), ("u-qual", W.AWAIT_QUALITY), ("u-qual", W.CONFIRMED)):
            with self.subTest(user=user, state=state), Site() as s:
                name = at(s, state)
                s.as_user(user)
                with mock.patch.object(frappe, "msgprint", Said()):
                    rest_put(name, {"for_warehouse": "Almacen 9999 - X"})
                self.assertEqual((s.row(name)["workflow_state"], s.row(name)[W.CONFIRMER_FIELD]), (W.DRAFT, None))
                self.assertEqual(s.row(name)["for_warehouse"], "Almacen 9999 - X")  # the edit itself is kept

    def test_both_confirmations_must_be_given_again_after_a_reset(self):
        with Site() as s:
            name = at(s, W.CONFIRMED)
            s.as_user("u-planner")
            with mock.patch.object(frappe, "msgprint", Said()):
                by_rest(s, name)
            with self.assertRaises(fw.WorkflowTransitionError):
                s.act("u-planner", name, W.SUBMIT)
            s.act("u-planner", name, W.REQUEST)
            with self.assertRaises(fw.WorkflowTransitionError):
                s.act("u-qual", name, W.CONFIRM_QUALITY)
            s.act("u-prod2", name, W.CONFIRM_PRODUCTION)
            s.act("u-qual", name, W.CONFIRM_QUALITY)
            s.act("u-planner", name, W.SUBMIT)
            self.assertEqual((s.row(name)["workflow_state"], s.row(name)["docstatus"]), (W.SUBMITTED, 1))

    def test_each_kind_of_table_change_resets(self):
        def add_row(doc):
            doc.po_items.append(type(doc.po_items[0])({"name": "row-2", "item_code": "ITEM-9999-B"}))

        def remove_row(doc):
            doc.po_items.pop()

        def change_row(doc):
            doc.po_items[0].item_code = "ITEM-9999-C"

        for change in (add_row, remove_row, change_row):
            with self.subTest(change=change.__name__), Site() as s:
                name = at(s, W.AWAIT_QUALITY)
                s.as_user("u-planner")
                doc = frappe.get_doc(W.DOCTYPE, name)
                change(doc)
                with mock.patch.object(frappe, "msgprint", Said()):
                    doc.save()
                self.assertEqual(s.row(name)["workflow_state"], W.DRAFT)

    def test_a_save_that_changes_nothing_watched_does_not_reset(self):
        with Site() as s:
            name = at(s, W.AWAIT_QUALITY)
            s.as_user("u-planner")
            said = Said()
            with mock.patch.object(frappe, "msgprint", said):
                rest_put(name, {"status": "In Process"})  # not watched, and a real change
                form_save.savedocs(json.dumps(dict(s.row(name), doctype=W.DOCTYPE)), "Save")  # nothing changed
                rest_put(name, {"reserve_stock": 0})  # watched, same value
            self.assertEqual(
                (s.row(name)["workflow_state"], s.row(name)[W.CONFIRMER_FIELD]), (W.AWAIT_QUALITY, "u-prod")
            )
            self.assertEqual(said.calls, [])

    def test_a_save_that_is_a_workflow_transition_does_not_reset_itself(self):
        with Site() as s:
            name = at(s, W.AWAIT_PRODUCTION)
            s.as_user("u-prod")
            with mock.patch.object(frappe, "msgprint", Said()) as said:
                # the Production confirmation by REST, no edit
                rest_put(name, {"workflow_state": W.AWAIT_QUALITY, W.CONFIRMER_FIELD: "u-prod"})
                s.act("u-qual", name, W.CONFIRM_QUALITY)  # apply_workflow: a transition, no reset
            self.assertEqual(s.row(name)["workflow_state"], W.CONFIRMED)
            self.assertEqual(said.calls, [])

    def test_no_reset_in_draft_after_submit_or_with_the_switch_off(self):
        with Site() as s:
            name = s.add(owner="u-planner")
            s.as_user("u-planner")
            with mock.patch.object(frappe, "msgprint", Said()) as said:
                by_rest(s, name)
            self.assertEqual((s.row(name)["workflow_state"], s.row(name)["reserve_stock"]), (W.DRAFT, 1))
            self.assertEqual(said.calls, [])
        with Site(active=False) as s:
            name = s.add(owner="u-planner", state=W.AWAIT_QUALITY, by="u-prod")
            s.as_user("u-planner")
            by_rest(s, name)
            self.assertEqual(
                (s.row(name)["workflow_state"], s.row(name)[W.CONFIRMER_FIELD]), (W.AWAIT_QUALITY, "u-prod")
            )

    def test_the_message_is_in_spanish_and_english(self):
        calls = []

        def tr(text, *a, **k):
            calls.append((text, k.get("lang")))
            return f"[es]{text}" if k.get("lang") == "es" else text

        with Site() as s:
            name = at(s, W.AWAIT_QUALITY)
            s.as_user("u-planner")
            said = Said()
            with mock.patch.object(frappe, "msgprint", said), mock.patch.object(W, "_", side_effect=tr):
                rest_put(name, {"reserve_stock": 1, "for_warehouse": "Almacen 9999 - X"})
        msg, kw = said.calls[0]
        self.assertIn((W.RESET_TEXT, "es"), calls)
        self.assertEqual(
            msg,
            f"[es]{W.RESET_TEXT}".format(name, "[es]Reserve Stock, [es]For Warehouse")
            + "<br>"
            + W.RESET_TEXT.format(name, "Reserve Stock, For Warehouse"),
        )
        self.assertEqual(kw["title"], f"[es]{W.WORKFLOW} / {W.WORKFLOW}")
        rows = open(os.path.join(os.path.dirname(HERE), "rnd_warehouse_management", "translations", "es.csv")).read()
        self.assertIn('"' + W.RESET_TEXT + '",', rows)


class TestNoEditInTheSaveThatMovesItOn(unittest.TestCase):  # SF1 (the second read's Z1, Z2)
    def test_z1_submit_with_an_unconfirmed_edit_is_refused(self):
        with Site() as s:
            name = at(s, W.CONFIRMED)
            s.as_user("u-planner")
            with self.assertRaises(fw.WorkflowPermissionError) as caught:
                rest_put(name, {"docstatus": 1, "workflow_state": W.SUBMITTED, "reserve_stock": 1})
            self.assertIn("cannot change in the same save that changes its state from Confirmed", str(caught.exception))
            row = s.row(name)
            self.assertEqual((row["docstatus"], row["workflow_state"], row["reserve_stock"]), (0, W.CONFIRMED, 0))

    def test_z2_quality_cannot_confirm_her_own_edit(self):
        with Site() as s:
            name = at(s, W.AWAIT_QUALITY)
            s.as_user("u-qual")
            with self.assertRaises(fw.WorkflowPermissionError):
                rest_put(name, {"workflow_state": W.CONFIRMED, "for_warehouse": "Almacen 9999 - X"})
            self.assertEqual((s.row(name)["workflow_state"], s.row(name)["for_warehouse"]), (W.AWAIT_QUALITY, None))

    def test_every_forward_move_with_an_edit_is_refused_by_every_saving_route(self):
        moves = (
            (W.AWAIT_PRODUCTION, "u-prod", {"workflow_state": W.AWAIT_QUALITY, W.CONFIRMER_FIELD: "u-prod"}),
            (W.AWAIT_QUALITY, "u-qual", {"workflow_state": W.CONFIRMED}),
            (W.CONFIRMED, "u-planner", {"workflow_state": W.SUBMITTED, "docstatus": 1}),
            # the owner's ruling covers a send-back too: two separate saves
            (W.AWAIT_QUALITY, "u-qual", {"workflow_state": W.DRAFT, W.CONFIRMER_FIELD: None}),
            (W.CONFIRMED, "u-prod", {"workflow_state": W.DRAFT, W.CONFIRMER_FIELD: None}),
        )
        for state, user, move in moves:
            for route in ("rest", "form", "ignore_validate", "row"):
                with self.subTest(state=state, route=route), Site() as s:
                    name = at(s, state)
                    s.as_user(user)
                    with self.assertRaises(fw.WorkflowPermissionError):
                        if route == "rest":
                            rest_put(name, dict(move, combine_items=1))
                        elif route == "form":
                            action = "Submit" if move.get("docstatus") else "Save"
                            form_save.savedocs(
                                json.dumps(dict(s.row(name), doctype=W.DOCTYPE, combine_items=1, **move)), action
                            )
                        else:
                            doc = frappe.get_doc(W.DOCTYPE, name)
                            doc.update(move)
                            if route == "row":
                                doc.po_items[0].planned_qty = "77"
                            else:
                                doc.combine_items = 1
                                doc.flags.ignore_validate = True
                            doc.submit() if move.get("docstatus") else doc.save()
                    self.assertEqual(s.row(name)["workflow_state"], state)

    def test_a_send_back_without_an_edit_passes_and_the_edit_after_it_is_a_plain_draft_edit(self):
        with Site() as s:
            name = at(s, W.CONFIRMED)
            s.as_user("u-qual")
            rest_put(name, {"workflow_state": W.DRAFT, W.CONFIRMER_FIELD: None})
            s.as_user("u-planner")
            with mock.patch.object(frappe, "msgprint", Said()) as said:
                rest_put(name, {"reserve_stock": 1})
            self.assertEqual((s.row(name)["workflow_state"], s.row(name)["reserve_stock"]), (W.DRAFT, 1))
            self.assertEqual(said.calls, [])

    def test_the_same_moves_without_an_edit_pass_and_the_action_button_is_unaffected(self):
        with Site() as s:
            name = at(s, W.AWAIT_PRODUCTION)
            s.as_user("u-prod")
            rest_put(name, {"workflow_state": W.AWAIT_QUALITY, W.CONFIRMER_FIELD: "u-prod"})
            # the workflow button: apply_workflow reloads the plan from the database, client edits never reach it
            doc = frappe.get_doc(W.DOCTYPE, name)
            doc.combine_items = 1
            s.as_user("u-qual")
            fw.apply_workflow(doc, W.CONFIRM_QUALITY)
            self.assertEqual((s.row(name)["workflow_state"], s.row(name)["combine_items"]), (W.CONFIRMED, 0))
            s.act("u-planner", name, W.SUBMIT)
            self.assertEqual(s.row(name)["workflow_state"], W.SUBMITTED)

    def test_the_message_is_in_spanish_and_english(self):
        calls = []

        def tr(text, *a, **k):
            calls.append((text, k.get("lang")))
            return f"[es]{text}" if k.get("lang") == "es" else text

        with Site() as s:
            name = at(s, W.AWAIT_QUALITY)
            s.as_user("u-qual")
            with mock.patch.object(W, "_", side_effect=tr), self.assertRaises(fw.WorkflowPermissionError) as caught:
                rest_put(name, {"workflow_state": W.CONFIRMED, "reserve_stock": 1})
        self.assertIn((W.EDIT_WITH_ACTION_TEXT, "es"), calls)
        self.assertIn(
            f"[es]{W.EDIT_WITH_ACTION_TEXT}".format(name, "[es]Reserve Stock", "[es]Awaiting Quality")
            + " / "
            + W.EDIT_WITH_ACTION_TEXT.format(name, "Reserve Stock", "Awaiting Quality"),
            str(caught.exception),
        )
        rows = open(os.path.join(os.path.dirname(HERE), "rnd_warehouse_management", "translations", "es.csv")).read()
        self.assertIn('"' + W.EDIT_WITH_ACTION_TEXT + '",', rows)


class TestTheResetTidiesUp(unittest.TestCase):
    def test_the_open_workflow_actions_of_the_old_state_are_closed_the_frappe_way(self):  # SF2
        with Site() as s:
            name = at(s, W.AWAIT_QUALITY)
            s.actions = [
                # what Frappe's process_workflow_actions left: Draft's action completed, Awaiting Quality's Open
                dict(
                    name="WA-1",
                    reference_doctype=W.DOCTYPE,
                    reference_name=name,
                    workflow_state=W.DRAFT,
                    status="Completed",
                    roles={"Planeacion"},
                ),
                dict(
                    name="WA-2",
                    reference_doctype=W.DOCTYPE,
                    reference_name=name,
                    workflow_state=W.AWAIT_QUALITY,
                    status="Open",
                    roles={"Quality Engineer", "Manufacturing Manager"},
                ),
                dict(  # an Open action of another state of this plan (Draft's): not the reset's to close
                    name="WA-4",
                    reference_doctype=W.DOCTYPE,
                    reference_name=name,
                    workflow_state=W.DRAFT,
                    status="Open",
                    roles={"Planeacion"},
                ),
                dict(
                    name="WA-3",
                    reference_doctype=W.DOCTYPE,
                    reference_name="PP-9999-OTHER",
                    workflow_state=W.AWAIT_QUALITY,
                    status="Open",
                    roles={"Quality Engineer"},
                ),
            ]
            s.as_user("u-planner")
            with mock.patch.object(frappe, "msgprint", Said()):
                by_rest(s, name)
            got = {a["name"]: (a["status"], a.get("completed_by"), a.get("completed_by_role")) for a in s.actions}
            self.assertEqual(
                got,
                {
                    "WA-1": ("Completed", None, None),
                    "WA-2": ("Completed", "u-planner", "Manufacturing Manager"),  # Frappe: the first permitted role
                    "WA-3": ("Open", None, None),  # another plan's
                    "WA-4": ("Open", None, None),
                },
            )

    def test_no_reset_no_action_closed(self):
        with Site() as s:
            name = at(s, W.AWAIT_QUALITY)
            s.actions = [
                dict(
                    name="WA-2",
                    reference_doctype=W.DOCTYPE,
                    reference_name=name,
                    workflow_state=W.AWAIT_QUALITY,
                    status="Open",
                    roles={"Quality Engineer"},
                ),
            ]
            s.as_user("u-planner")
            rest_put(name, {"status": "In Process"})
            self.assertEqual(s.actions[0]["status"], "Open")

    def test_the_reset_leaves_modified_as_the_save_set_it(self):  # Q05
        with Site() as s:
            name = at(s, W.CONFIRMED)
            s.as_user("u-planner")
            ticks = s.n
            with mock.patch.object(frappe, "msgprint", Said()):
                by_rest(s, name)  # one save: one db_update, one new `modified`
            self.assertEqual(s.row(name)["workflow_state"], W.DRAFT)
            self.assertEqual(s.n, ticks + 1)
            self.assertEqual(s.row(name)["modified"], f"2026-12-16 10:00:{ticks + 1:02d}.000000")


class TestWhatTheRecordsShowForAReset(unittest.TestCase):
    """The shape the agent reads: one Version row by the editor, no Workflow comment."""

    def test_the_version_row_and_no_workflow_comment(self):
        with Site(track_changes=1) as s:
            name = at(s, W.AWAIT_QUALITY)
            comments = len(s.comments)
            s.as_user("u-planner")
            caught = []
            with (
                mock.patch.object(frappe, "msgprint", Said()),
                mock.patch.object(
                    Version, "insert", lambda v, **k: caught.append((frappe.session.user, v.docname, v.get_data()))
                ),
            ):
                rest_put(name, {"reserve_stock": 1})
            self.assertEqual(len(caught), 1)  # one save, one Version
            editor, docname, data = caught[0]
            self.assertEqual((editor, docname), ("u-planner", name))  # Version.owner = the editor
            self.assertEqual(
                sorted(tuple(c) for c in data["changed"]),
                sorted(
                    [
                        ("reserve_stock", 0, 1),
                        ("workflow_state", "Awaiting Quality", "Draft"),
                        (W.CONFIRMER_FIELD, "u-prod", ""),
                    ]
                ),
            )
            self.assertEqual((data["added"], data["removed"], data["row_changed"]), ([], [], []))
            self.assertEqual(s.comments[comments:], [])  # no "Workflow" comment: not apply_workflow

    def test_a_row_change_shows_as_row_changed(self):
        with Site(track_changes=1) as s:
            name = at(s, W.CONFIRMED)
            versions = len(s.versions)
            s.as_user("u-planner")
            with mock.patch.object(frappe, "msgprint", Said()):
                by_server_row_change(s, name)
            ((_dt, _n, data),) = s.versions[versions:]
            self.assertEqual([r[0] for r in data["row_changed"]], ["po_items"])
            self.assertIn(("workflow_state", "Confirmed", "Draft"), [tuple(c) for c in data["changed"]])


class TestQualityEngineerGivesTheQualityConfirmation(unittest.TestCase):  # ruling 75
    def test_quality_engineer_confirms_and_sends_back(self):
        with Site() as s:
            name = at(s, W.CONFIRMED)
            s.act("u-qual", name, W.SEND_BACK)
            self.assertEqual(s.row(name)["workflow_state"], W.DRAFT)

    def test_quality_manager_can_neither_confirm_nor_send_back(self):
        # also on a site where Quality Manager can read and write the plan (its own rows): the workflow names it nowhere
        qm_rows = [
            frappe._dict(role=role, permlevel=0, if_owner=0, read=1, write=1)
            for role in ("Manufacturing Manager", "Quality Engineer", "Quality Manager")
        ]
        for rows in (None, qm_rows):
            with self.subTest(qm_has_rights=bool(rows)), Site(extra_rows=rows) as s:
                name = at(s, W.AWAIT_QUALITY)
                for action in (W.CONFIRM_QUALITY, W.SEND_BACK):
                    # without rights Frappe's get_transitions refuses it the read; with them there is no transition
                    with self.assertRaises((fw.WorkflowTransitionError, frappe.PermissionError)):
                        s.act("u-qm", name, action)
                if rows:
                    s.as_user("u-qm")
                    self.assertEqual(fw.get_transitions(frappe.get_doc(W.DOCTYPE, name)), [])
                self.assertEqual(s.row(name)["workflow_state"], W.AWAIT_QUALITY)

    def test_the_rest_of_the_quality_step_stays(self):
        with Site() as s:
            name = at(s, W.AWAIT_QUALITY, owner="u-all")  # the creator holds Quality Engineer
            with self.assertRaises(frappe.ValidationError):
                s.act("u-all", name, W.CONFIRM_QUALITY)
        with Site() as s:
            name = s.add(owner="u-planner")
            s.act("u-planner", name, W.REQUEST)
            s.act("u-both", name, W.CONFIRM_PRODUCTION)
            with self.assertRaises(frappe.ValidationError):
                s.act("u-both", name, W.CONFIRM_QUALITY)  # not the Production confirmer


if __name__ == "__main__":
    unittest.main()
