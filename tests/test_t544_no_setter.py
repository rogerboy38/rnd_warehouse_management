"""TASKS-544 item 2: no setter, no confirmation; `enable` always keeps a Track Changes setter of its own saying 1.

The confirmation on the plan harness of test_t528_pp_workflow; `enable` on the record site of test_t528_install.

Run with `python -m pytest tests/test_t544_no_setter.py` from the repository root.
"""

import csv
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import frappe.model.workflow as fw  # noqa: E402
from test_t528_install import TRACK, WO_WORKFLOW, RecordSite  # noqa: E402
from test_t528_pp_workflow import Site, W  # noqa: E402
from test_t541_ruling84 import requested  # noqa: E402

SETTER = "Production Plan-main-track_changes"


def tr(text, *a, **k):
    return f"[es]{text}" if k.get("lang") == "es" else text


class TestNoSetterNoConfirmation(unittest.TestCase):
    def test_refused_with_track_changes_on_by_the_doctypes_own_value(self):
        with Site() as s:
            name = requested(s, owner="u-planner2", requester="u-planner")
            s.track_setter = None  # the DocType's own value keeps Track Changes on; no setter
            with mock.patch.object(W, "_", side_effect=tr), self.assertRaises(fw.WorkflowPermissionError) as e:
                s.act("u-prod", name, W.CONFIRM_PRODUCTION)
            self.assertEqual(
                str(e.exception),
                f"[es]{W.NO_SETTER_TEXT}".format(
                    name, "[es]System Manager", "[es]Manufacturing Manager", "[es]Planeacion"
                )
                + " / "
                + W.NO_SETTER_TEXT.format(name, "System Manager", "Manufacturing Manager", "Planeacion"),
            )
            self.assertEqual(s.row(name)["workflow_state"], W.AWAIT_PRODUCTION)

    def test_a_setter_saying_0_counts_the_same(self):
        """VM3 must-not 2(b): with the DocType's own value 1, Customize Form's untick writes a setter "0" (its re-tick
        deletes it). Read from the setter row, not from the cached meta that may still say on."""
        for value in ("0", 0, "", None):
            with self.subTest(value=value), Site() as s:
                name = requested(s, owner="u-planner2", requester="u-planner")
                s.track_setter = dict(creation=0, modified=0, value=value)  # the meta still says on
                with self.assertRaises(fw.WorkflowPermissionError) as e:
                    s.act("u-prod", name, W.CONFIRM_PRODUCTION)
                self.assertIn("not held on by its own setting", str(e.exception))
                self.assertEqual(s.row(name)["workflow_state"], W.AWAIT_PRODUCTION)

    def test_a_setter_saying_1_passes(self):
        with Site() as s:
            name = requested(s, owner="u-planner2", requester="u-planner")
            s.track_setter = dict(creation=0, modified=0, value=1)
            s.act("u-prod", name, W.CONFIRM_PRODUCTION)
            self.assertEqual(s.row(name)["workflow_state"], W.CONFIRMED)

    def test_the_way_out_enable_restores_the_setter_then_a_new_request(self):
        with Site() as s:
            name = requested(s, owner="u-planner2", requester="u-planner")
            s.track_setter = None
            s.retick_track_changes()  # enable makes the setter again: newer than the request
            with self.assertRaises(fw.WorkflowPermissionError):
                s.act("u-prod", name, W.CONFIRM_PRODUCTION)  # the setter-time check
            s.act("u-prod", name, W.SEND_BACK)
            s.act("u-planner", name, W.REQUEST)
            s.act("u-prod", name, W.CONFIRM_PRODUCTION)
            self.assertEqual(s.row(name)["workflow_state"], W.CONFIRMED)

    def test_spanish_row(self):
        path = os.path.join(os.path.dirname(HERE), "rnd_warehouse_management", "translations", "es.csv")
        keys = {r[0]: r[1] for r in csv.reader(open(path, encoding="utf-8"))}
        self.assertEqual(keys[W.NO_SETTER_TEXT].count("{"), 4)


def quiet_enable():
    with mock.patch.object(W, "say"), mock.patch.object(W, "_", side_effect=tr):
        return W.enable()


class TestEnableKeepsASetterOfItsOwn(unittest.TestCase):
    def test_the_recorded_setter_deleted_while_the_doctype_says_1_is_made_again(self):
        with RecordSite([WO_WORKFLOW], core_track_changes=1) as site, mock.patch.object(W.perm_rows, "grant"):
            quiet_enable()
            del site.records[("Property Setter", SETTER)]  # a trusted power (frappe.db.delete)
            quiet_enable()
            ps = site.find("Property Setter", TRACK)
            self.assertEqual((ps["value"], int(ps["is_system_generated"])), ("1", 1))
            self.assertEqual(site.defaults[W.TRACK_KEY], SETTER)

    def test_a_setter_of_the_site_saying_1_is_left_and_a_stale_record_cleared(self):
        own = dict(TRACK, doctype="Property Setter", name=SETTER, value="1", property_type="Check")
        own["is_system_generated"] = 0  # made in Customize Form
        with RecordSite([WO_WORKFLOW, own]) as site, mock.patch.object(W.perm_rows, "grant"):
            site.defaults[W.TRACK_KEY] = SETTER  # an earlier enable's record; Customize Form re-made it since
            quiet_enable()
            self.assertEqual(site.find("Property Setter", TRACK), own)
            self.assertNotIn(W.TRACK_KEY, site.defaults)

    def test_a_second_enable_writes_nothing(self):
        for core in (0, 1):
            with (
                self.subTest(core=core),
                RecordSite([WO_WORKFLOW], core_track_changes=core) as site,
                mock.patch.object(W.perm_rows, "grant"),
            ):
                quiet_enable()
                site.writes = []
                quiet_enable()
                self.assertEqual(site.writes, [])


if __name__ == "__main__":
    unittest.main()
