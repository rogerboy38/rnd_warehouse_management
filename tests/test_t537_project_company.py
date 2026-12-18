"""TASKS-537 item 4, ruling 79: Project and Company are watched; and the owner's ruling on the second read's SF1:
`get_items_from` is watched too. A change to any of them after a confirmation sends the plan back to Draft (any
route); inside a save that changes the state it is refused. On test_t528_pp_workflow's harness (Frappe 16.17.5's real workflow and document code).

Run with `python -m pytest tests/test_t537_project_company.py` from the repository root.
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
from test_t528_pp_workflow import Site, W, bulk, form_save, frappe_client, rest_put  # noqa: E402
from test_t532_reset_on_edit import Said, at  # noqa: E402

NEW = {"project": "PROJ-9999-0001", "company": "Compania Prueba 9999", "get_items_from": "Material Request"}
OLD = {"project": None, "company": None, "get_items_from": "Sales Order"}  # as Site.add stores them
LABEL = {"project": "Project", "company": "Company", "get_items_from": "Get Items From"}
FIELDS = tuple(NEW)


def by_form(s, name, field):
    form_save.savedocs(json.dumps(dict(s.row(name), doctype=W.DOCTYPE, **{field: NEW[field]})), "Save")


def by_rest(s, name, field):
    rest_put(name, {field: NEW[field]})


def by_set_value(s, name, field):
    frappe_client.set_value(W.DOCTYPE, name, field, NEW[field])


def by_bulk_edit(s, name, field):
    failed = bulk.submit_cancel_or_update_docs(W.DOCTYPE, json.dumps([name]), "update", {field: NEW[field]})
    if failed:
        raise frappe.ValidationError(f"bulk failed: {failed}")


def by_server(s, name, field):
    doc = frappe.get_doc(W.DOCTYPE, name)
    doc.set(field, NEW[field])
    doc.save()


ROUTES = {"form": by_form, "REST": by_rest, "set_value": by_set_value, "bulk edit": by_bulk_edit, "server": by_server}


class TestProjectAndCompanyAreWatched(unittest.TestCase):
    def test_the_definition(self):
        self.assertEqual(W.WATCHED_FIELDS["project"], "Project")
        self.assertEqual(W.WATCHED_FIELDS["company"], "Company")
        self.assertEqual(W.WATCHED_FIELDS["get_items_from"], "Get Items From")
        self.assertEqual(len(W.WATCHED_FIELDS), 14)

    def test_a_change_after_a_confirmation_resets_by_every_route_in_every_waiting_state(self):
        for field in FIELDS:
            for state in ("Awaiting Production", "Confirmed"):  # the waiting states of ruling 81
                for label, route in ROUTES.items():
                    with self.subTest(field=field, state=state, route=label), Site() as s:
                        name = at(s, state)
                        s.as_user("u-planner")
                        said = Said()
                        with mock.patch.object(frappe, "msgprint", said):
                            route(s, name, field)
                        row = s.row(name)
                        self.assertEqual((row["workflow_state"], row[W.CONFIRMER_FIELD]), (W.DRAFT, None))
                        self.assertEqual(row[field], NEW[field])
                        self.assertEqual(len(said.calls), 1)
                        label_en = LABEL[field]
                        self.assertIn(f": {label_en} changed after the confirmation", str(said.calls[0][0]))

    def test_the_same_change_on_a_draft_is_a_plain_edit(self):
        for field in FIELDS:
            with self.subTest(field=field), Site() as s:
                name = s.add()
                s.as_user("u-planner")
                with mock.patch.object(frappe, "msgprint", Said()) as said:
                    by_rest(s, name, field)
                self.assertEqual((s.row(name)["workflow_state"], s.row(name)[field]), (W.DRAFT, NEW[field]))
                self.assertEqual(said.calls, [])

    def test_inside_a_save_that_changes_the_state_it_is_refused(self):
        moves = (
            (W.AWAIT_PRODUCTION, "u-prod", {"workflow_state": W.CONFIRMED, W.CONFIRMER_FIELD: "u-prod"}),
            (W.CONFIRMED, "u-planner", {"workflow_state": W.SUBMITTED, "docstatus": 1}),
            (W.AWAIT_PRODUCTION, "u-prod", {"workflow_state": W.DRAFT, W.CONFIRMER_FIELD: None}),  # a send-back
            (W.CONFIRMED, "u-prod", {"workflow_state": W.DRAFT, W.CONFIRMER_FIELD: None}),  # a send-back
        )
        for field in FIELDS:
            for state, user, move in moves:
                for route in ("rest", "form", "server"):
                    with self.subTest(field=field, state=state, route=route), Site() as s:
                        name = at(s, state)
                        s.as_user(user)
                        with self.assertRaises(fw.WorkflowPermissionError) as caught:
                            if route == "rest":
                                rest_put(name, dict(move, **{field: NEW[field]}))
                            elif route == "form":
                                action = "Submit" if move.get("docstatus") else "Save"
                                data = dict(s.row(name), doctype=W.DOCTYPE, **move)
                                data[field] = NEW[field]
                                form_save.savedocs(json.dumps(data), action)
                            else:
                                doc = frappe.get_doc(W.DOCTYPE, name)
                                doc.update(move)
                                doc.set(field, NEW[field])
                                doc.submit() if move.get("docstatus") else doc.save()
                        label_en = LABEL[field]
                        self.assertIn(f": {label_en} cannot change in the same save", str(caught.exception))
                        row = s.row(name)
                        self.assertEqual((row["workflow_state"], row[field]), (state, OLD[field]))

    def test_switching_get_items_from_on_a_confirmed_plan_resets_it(self):
        """The second read's case: a Sales Order plan, confirmed, switched to Material Request before the submit."""
        with Site() as s:
            name = at(s, W.CONFIRMED)
            s.as_user("u-planner")
            with mock.patch.object(frappe, "msgprint", Said()) as said:
                rest_put(name, {"get_items_from": "Material Request"})
            self.assertEqual((s.row(name)["workflow_state"], s.row(name)[W.CONFIRMER_FIELD]), (W.DRAFT, None))
            self.assertEqual(len(said.calls), 1)
            with self.assertRaises(fw.WorkflowTransitionError):
                s.act("u-planner", name, W.SUBMIT)


if __name__ == "__main__":
    unittest.main()
