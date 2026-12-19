"""TASKS-544 item 1: an unreadable Version row no longer strands a plan. It counts as a watched edit by its owner and
reading goes on; an owner that is empty or names no User fails closed for that plan only while the row is newer than
the round's request. On the plan harness of test_t528_pp_workflow (Frappe 16.17.5's real workflow and save code).

Run with `python -m pytest tests/test_t544_unreadable_row.py` from the repository root.
"""

import csv
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import frappe.model.workflow as fw  # noqa: E402
from test_t528_pp_workflow import Site, W  # noqa: E402
from test_t541_ruling84 import requested  # noqa: E402

BAD = {"not JSON": "{not json", "JSON that is not an object": "[1, 2]", "NULL": None}


def unreadable(s, name, owner, data):
    s.put_version(name, owner, [])
    s.record[-1]["data"] = data


class TestAnUnreadableRowCountsAsAnEditByItsOwner(unittest.TestCase):
    def test_its_owner_cannot_confirm_another_can(self):
        for label, data in BAD.items():
            with self.subTest(data=label), Site() as s:
                name = requested(s, owner="u-planner2", requester="u-planner")
                unreadable(s, name, "u-all", data)
                with self.assertRaises(fw.WorkflowPermissionError) as caught:
                    s.act("u-all", name, W.CONFIRM_PRODUCTION)
                self.assertIn("you made the latest change to a record that cannot be read", str(caught.exception))
                self.assertEqual(s.row(name)["workflow_state"], W.AWAIT_PRODUCTION)
                s.act("u-prod", name, W.CONFIRM_PRODUCTION)  # the plan is not stranded
                self.assertEqual(s.row(name)["workflow_state"], W.CONFIRMED)

    def test_reading_goes_on_past_it(self):
        """An unreadable row older than the request: the request is still found and read."""
        with Site() as s:
            name = s.add(owner="u-planner2")
            unreadable(s, name, "u-planner2", "{not json")
            s.act("u-all", name, W.REQUEST)
            with self.assertRaises(fw.WorkflowPermissionError) as caught:
                s.act("u-all", name, W.CONFIRM_PRODUCTION)
            self.assertIn("you requested its confirmation", str(caught.exception))
            s.act("u-prod", name, W.CONFIRM_PRODUCTION)
            self.assertEqual(s.row(name)["workflow_state"], W.CONFIRMED)

    def test_the_order_is_kept(self):
        with Site() as s:
            name = requested(s, owner="u-planner2", requester="u-planner")
            unreadable(s, name, "u-all", None)
            record = W.plan_record(name)
            self.assertEqual([(o, d is None) for o, d, _at in record], [("u-all", True), ("u-planner", False)])


class TestAnOwnerNobodyCanBe(unittest.TestCase):
    def test_empty_or_deleted_owner_newer_than_the_request_fails_closed_then_the_way_out(self):
        for owner in ("", None, "u-deleted"):
            with self.subTest(owner=owner), Site() as s:
                name = requested(s, owner="u-planner2", requester="u-planner")
                unreadable(s, name, owner, "{not json")
                for user in ("u-prod", "u-prod2", "u-all"):
                    with self.assertRaises(fw.WorkflowPermissionError) as caught:
                        s.act(user, name, W.CONFIRM_PRODUCTION)
                    self.assertIn("cannot be read and names no existing user", str(caught.exception))
                self.assertEqual(s.row(name)["workflow_state"], W.AWAIT_PRODUCTION)
                s.act("u-prod", name, W.SEND_BACK)
                s.act("u-planner", name, W.REQUEST)  # newer than the row
                s.act("u-prod", name, W.CONFIRM_PRODUCTION)
                self.assertEqual(s.row(name)["workflow_state"], W.CONFIRMED)

    def test_older_than_the_request_it_stops_nobody(self):
        with Site() as s:
            name = s.add(owner="u-planner2")
            unreadable(s, name, "u-deleted", None)
            s.act("u-planner", name, W.REQUEST)
            s.act("u-prod", name, W.CONFIRM_PRODUCTION)
            self.assertEqual(s.row(name)["workflow_state"], W.CONFIRMED)

    def test_the_message_both_languages_by_role(self):
        def tr(text, *a, **k):
            return f"[es]{text}" if k.get("lang") == "es" else text

        with Site() as s:
            name = requested(s, owner="u-planner2", requester="u-planner")
            unreadable(s, name, "", None)
            with mock.patch.object(W, "_", side_effect=tr), self.assertRaises(fw.WorkflowPermissionError) as e:
                s.act("u-prod", name, W.CONFIRM_PRODUCTION)
        self.assertEqual(
            str(e.exception),
            f"[es]{W.UNREADABLE_TEXT}".format(name, "[es]Manufacturing Manager", "[es]Planeacion")
            + " / "
            + W.UNREADABLE_TEXT.format(name, "Manufacturing Manager", "Planeacion"),
        )

    def test_spanish_rows(self):
        path = os.path.join(os.path.dirname(HERE), "rnd_warehouse_management", "translations", "es.csv")
        keys = {r[0]: r[1] for r in csv.reader(open(path, encoding="utf-8"))}
        for text in (W.UNREADABLE, W.UNREADABLE_TEXT):
            self.assertIn(text, keys)
            self.assertEqual(keys[text].count("{"), text.count("{"))


if __name__ == "__main__":
    unittest.main()
