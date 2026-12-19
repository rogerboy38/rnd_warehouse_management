"""TASKS-544 second read, three should-fix points.

SF1: a Version row that parses as a JSON object of the wrong shape counts as unreadable (item 1), never raises.
SF2: the lock on the Track Changes setting holds while the install is recorded, not only while the box is on; only
     `disable` lifts it. With the lock holding, an edit made while the box is off is recorded and ruling 84 catches
     its author after the box is back on.
SF3: a cancel on a site where a workflow field is missing from the meta is refused loud, as a state move is.

Run with `python -m pytest tests/test_t544_should_fix.py` from the repository root.
"""

import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import frappe  # noqa: E402
import frappe.model.workflow as fw  # noqa: E402
from test_t528_install import WO_WORKFLOW, RecordSite  # noqa: E402
from test_t528_pp_workflow import Site, W  # noqa: E402
from test_t541_ruling84 import edit, requested  # noqa: E402
from test_t544_setter_lock import Setter, quiet, saved, throw, tr, track  # noqa: E402

SHAPES = {
    "changed not a list": '{"changed": 5}',
    "changed holding a number": '{"changed": [1]}',
    "added holding a number": '{"added": [7]}',
    "changed holding [null]": '{"changed": [[null]]}',
    "row_changed a string": '{"row_changed": "po_items"}',
    "removed holding an empty list": '{"removed": [[]]}',
    "changed holding a dict": '{"changed": [{"workflow_state": 1}]}',
}


class TestSF1AWrongShapeIsUnreadable(unittest.TestCase):
    def test_readable_says_no_to_each_shape_and_yes_to_frappes_own(self):
        import json

        for label, data in SHAPES.items():
            with self.subTest(shape=label):
                self.assertFalse(W.readable(json.loads(data)))
        for data in (
            {},
            {"changed": [["workflow_state", "Draft", "Awaiting Production"]]},
            {"added": [["po_items", {"name": "x"}]], "row_changed": [["po_items", 0, "x", [["qty", 1, 2]]]]},
            {"changed": None, "comment": "free text"},
        ):
            with self.subTest(data=data):
                self.assertTrue(W.readable(data))

    def test_its_owner_is_refused_another_confirms(self):
        for label, data in SHAPES.items():
            with self.subTest(shape=label), Site() as s:
                name = requested(s, owner="u-planner2", requester="u-planner")
                s.put_version(name, "u-all", [])
                s.record[-1]["data"] = data
                with self.assertRaises(fw.WorkflowPermissionError) as caught:
                    s.act("u-all", name, W.CONFIRM_PRODUCTION)
                self.assertIn("a record that cannot be read", str(caught.exception))
                s.act("u-prod", name, W.CONFIRM_PRODUCTION)
                self.assertEqual(s.row(name)["workflow_state"], W.CONFIRMED)

    def test_the_way_out_works_with_a_ghost_owner(self):
        for label, data in SHAPES.items():
            with self.subTest(shape=label), Site() as s:
                name = requested(s, owner="u-planner2", requester="u-planner")
                s.put_version(name, "u-deleted", [])
                s.record[-1]["data"] = data
                with self.assertRaises(fw.WorkflowPermissionError):
                    s.act("u-prod", name, W.CONFIRM_PRODUCTION)
                s.act("u-prod", name, W.SEND_BACK)
                s.act("u-planner", name, W.REQUEST)
                s.act("u-prod", name, W.CONFIRM_PRODUCTION)
                self.assertEqual(s.row(name)["workflow_state"], W.CONFIRMED)


RECORD = '{"Production Plan": {"copied": [], "added": ["cdp-1"]}}'


class TestSF2TheLockFollowsTheInstall(unittest.TestCase):
    def locked(self, active, stored):
        with (
            mock.patch.object(W, "is_on", return_value=active),
            mock.patch.object(W.perm_rows, "stored_default", return_value=stored),
            mock.patch.object(frappe, "throw", throw),
            mock.patch.object(W, "_", side_effect=tr),
        ):
            try:
                W.property_setter_on_trash(track())
                W.property_setter_before_validate(saved({"value": "0"}))
            except frappe.PermissionError:
                return True
        return False

    def test_the_box_off_or_another_workflow_active_or_the_record_deleted_keeps_the_lock(self):
        # is_on() is False in each of the three: get_workflow_name no longer names this module's workflow
        self.assertTrue(self.locked(active=False, stored=RECORD))

    def test_an_unreadable_install_record_keeps_it(self):
        self.assertTrue(self.locked(active=False, stored="{not json"))

    def test_neither_on_nor_recorded_lifts_it(self):
        self.assertFalse(self.locked(active=False, stored=None))
        self.assertTrue(self.locked(active=True, stored=None))

    def test_disable_clears_the_record_and_the_lock_lifts(self):
        with (
            RecordSite([WO_WORKFLOW]) as site,
            mock.patch.object(
                W.perm_rows, "grant", side_effect=lambda key, *a, **k: site.defaults.update({key: RECORD})
            ),
        ):
            quiet(W.enable)
            site.records[("Workflow", W.WORKFLOW)]["is_active"] = 0  # unticked in the desk
            with mock.patch.object(W, "is_on", return_value=False):
                self.assertTrue(W._locked())
                quiet(W.disable)  # the real revoke clears the record
                self.assertNotIn(W.RIGHTS_KEY, site.defaults)
                self.assertFalse(W._locked())

    def test_with_the_lock_holding_ruling_84_catches_an_edit_made_while_the_box_was_off(self):
        """The attack of the second read: the box unticked, Track Changes cannot be unticked (refused), so the
        both-roles user's edit writes its Version row; back on, that user cannot confirm, another can."""
        with Site() as s, mock.patch.object(W.perm_rows, "_load", return_value={"Production Plan": {}}):
            name = requested(s, owner="u-planner2", requester="u-planner")
            s.active = False  # the box unticked by a System Manager
            with mock.patch.object(W, "_", side_effect=tr), self.assertRaises(frappe.PermissionError):
                W.property_setter_on_trash(Setter(track()))  # Customize Form's untick: refused
            edit(s, "u-all", name)  # recorded: Track Changes is still on
            self.assertEqual(s.row(name)["workflow_state"], W.AWAIT_PRODUCTION)  # box off: no reset (reported)
            s.active = True  # re-activated
            with self.assertRaises(fw.WorkflowPermissionError) as caught:
                s.act("u-all", name, W.CONFIRM_PRODUCTION)
            self.assertIn("you made the latest change", str(caught.exception))
            s.act("u-prod", name, W.CONFIRM_PRODUCTION)
            self.assertEqual(s.row(name)["workflow_state"], W.CONFIRMED)


class Plan(dict):
    """A plan as before_cancel sees it: get / set."""

    def set(self, key, value):
        self[key] = value

    @property
    def name(self):
        return self["name"]


class TestSF3ACancelWithAFieldMissing(unittest.TestCase):
    def cancel(self, fields):
        doc = Plan(doctype=W.DOCTYPE, name="PP-9999-001", workflow_state=W.SUBMITTED)
        meta = frappe._dict(get_field=lambda f: f in fields)
        with (
            mock.patch.object(W, "is_on", return_value=True),
            mock.patch.object(frappe, "get_meta", return_value=meta),
            mock.patch.object(frappe, "throw", throw),
            mock.patch.object(W, "_", side_effect=tr),
        ):
            W.before_cancel(doc)
        return doc

    def test_refused_with_either_field_missing(self):
        for missing in W.WORKFLOW_FIELDS:
            with self.subTest(missing=missing):
                with self.assertRaises(fw.WorkflowPermissionError) as e:
                    self.cancel(set(W.WORKFLOW_FIELDS) - {missing})
                self.assertIn(f"the field {missing} of the confirmation workflow is missing", str(e.exception))

    def test_with_both_the_state_is_cancelled(self):
        self.assertEqual(self.cancel(set(W.WORKFLOW_FIELDS))["workflow_state"], W.CANCELLED)


if __name__ == "__main__":
    unittest.main()
