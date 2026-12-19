"""Owner ruling in the TASKS-544 session, "Lock the workflow too": while the lock holds (the workflow on, or its
install recorded; never inside this module's own writes), Workflow doc events refuse (a) unticking Is Active on this
module's record, (b) another Production Plan workflow saved active, (c) deleting the record, (d) changing its
document_type or workflow_state_field, (e) renaming it. Other edits pass. `enable` / `disable` write it inside the
mark. Reader SF-B: the install record lost while the box is on lifts neither lock.

Run with `python -m pytest tests/test_t544_workflow_lock.py` from the repository root.
"""

import csv
import json
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import frappe  # noqa: E402
from test_t528_install import WO_WORKFLOW, RecordSite  # noqa: E402
from test_t544_setter_lock import Setter, quiet, saved, throw, tr, track  # noqa: E402

from rnd_warehouse_management import hooks  # noqa: E402
from rnd_warehouse_management.rnd_warehouse_management import pp_workflow as W  # noqa: E402

MODULE = "rnd_warehouse_management.rnd_warehouse_management.pp_workflow."
OURS = dict(
    doctype="Workflow",
    name=W.WORKFLOW,
    document_type=W.DOCTYPE,
    workflow_state_field="workflow_state",
    is_active=1,
    send_email_alert=0,
)
OTHER = dict(OURS, name="Another Plan Workflow", is_active=0)


def wf(data, **change):
    """A Workflow as the doc events see it: `change` applied to the stored `data` (a save), or a new one."""
    return Setter(dict(data, **change), before=Setter(data))


def new(data):
    return Setter(dict(data))


class Locked(unittest.TestCase):
    """The lock holding: on (box ticked), install recorded."""

    on, stored = True, '{"Production Plan": {}}'

    def setUp(self):
        for p in (
            mock.patch.object(W, "is_on", return_value=self.on),
            mock.patch.object(W.perm_rows, "stored_default", return_value=self.stored),
            mock.patch.object(frappe, "throw", throw),
            mock.patch.object(W, "_", side_effect=tr),
        ):
            p.start()
            self.addCleanup(p.stop)

    def refused(self, call, *args):
        with self.assertRaises(frappe.PermissionError) as e:
            call(*args)
        self.assertIn("A user with the role System Manager must run disable first.", str(e.exception))
        self.assertIn("[es]The workflow", str(e.exception))


class TestTheHooks(unittest.TestCase):
    def test_hooks_py_wires_the_three_events(self):
        events = hooks.doc_events["Workflow"]
        self.assertEqual(
            events,
            {
                "before_validate": MODULE + "workflow_before_validate",
                "on_trash": MODULE + "workflow_on_trash",
                "before_rename": MODULE + "workflow_before_rename",
            },
        )

    def test_the_spanish_row(self):
        path = os.path.join(os.path.dirname(HERE), "rnd_warehouse_management", "translations", "es.csv")
        keys = {r[0]: r[1] for r in csv.reader(open(path, encoding="utf-8"))}
        self.assertEqual(keys[W.WORKFLOW_LOCK_TEXT].count("{"), 2)


class TestTheWorkflowLock(Locked):
    def test_a_unticking_is_active(self):
        self.refused(W.workflow_before_validate, wf(OURS, is_active=0))

    def test_a_an_inactive_record_saved_inactive_passes_and_ticking_passes(self):
        W.workflow_before_validate(wf(dict(OURS, is_active=0)))
        W.workflow_before_validate(wf(dict(OURS, is_active=0), is_active=1))

    def test_b_another_production_plan_workflow_active(self):
        self.refused(W.workflow_before_validate, new(dict(OTHER, is_active=1)))  # inserted active
        self.refused(W.workflow_before_validate, wf(OTHER, is_active=1))  # saved active
        self.refused(
            W.workflow_before_validate,
            wf(dict(OTHER, document_type="Work Order"), document_type=W.DOCTYPE, is_active=1),
        )  # moved onto Production Plan, active

    def test_b_inactive_or_of_another_doctype_passes(self):
        W.workflow_before_validate(new(OTHER))
        W.workflow_before_validate(wf(OTHER, workflow_name="x"))
        W.workflow_before_validate(new(dict(WO_WORKFLOW, is_active=1)))

    def test_c_deleting_it(self):
        self.refused(W.workflow_on_trash, Setter(OURS))
        W.workflow_on_trash(Setter(OTHER))

    def test_d_document_type_or_state_field(self):
        self.refused(W.workflow_before_validate, wf(OURS, document_type="Work Order"))
        self.refused(W.workflow_before_validate, wf(OURS, workflow_state_field="other_state"))

    def test_d_other_edits_pass(self):
        W.workflow_before_validate(wf(OURS, send_email_alert=1, transitions=[], states=[]))

    def test_e_renaming_it_or_another_into_its_name(self):
        self.refused(W.workflow_before_rename, Setter(OURS), "before_rename", W.WORKFLOW, "Renamed", False)
        self.refused(W.workflow_before_rename, Setter(OTHER), "before_rename", OTHER["name"], W.WORKFLOW, True)
        W.workflow_before_rename(Setter(OTHER), "before_rename", OTHER["name"], "Renamed", False)

    def test_inside_this_modules_own_writes_all_pass(self):
        with W.setter_writes():
            W.workflow_before_validate(wf(OURS, is_active=0))
            W.workflow_on_trash(Setter(OURS))
            W.workflow_before_rename(Setter(OURS), "before_rename", W.WORKFLOW, "Renamed", False)


class TestTheBoxOffInstallRecorded(Locked):
    on = False  # the box unticked by a direct write, or the lock found off: the record keeps it

    def test_still_locked(self):
        self.refused(W.workflow_on_trash, Setter(OURS))
        self.refused(W.workflow_before_validate, new(dict(OTHER, is_active=1)))


class TestSFBTheRecordLostWhileOn(Locked):
    """Reader SF-B: a Custom Field on System Settings named after the record lets SystemSettings.set_defaults
    (system_settings.py:208-213) overwrite or delete it. With the box locked on, both locks still hold."""

    stored = None

    def test_both_locks_hold(self):
        self.refused(W.workflow_before_validate, wf(OURS, is_active=0))
        self.refused(W.workflow_on_trash, Setter(OURS))
        with self.assertRaises(frappe.PermissionError):
            W.property_setter_on_trash(track())
        with self.assertRaises(frappe.PermissionError):
            W.property_setter_before_validate(saved({"value": "0"}))


class TestAfterDisableNothingIsLocked(Locked):
    on, stored = False, None

    def test_lifted(self):
        W.workflow_before_validate(wf(OURS, is_active=0))
        W.workflow_on_trash(Setter(OURS))
        W.workflow_before_rename(Setter(OURS), "before_rename", W.WORKFLOW, "Renamed", False)
        W.workflow_before_validate(new(dict(OTHER, is_active=1)))


class WorkflowLockedSite(RecordSite):
    """The record site with the Workflow doc event before_validate run on every insert and save, as Frappe does."""

    def put(self, doc, how):
        if doc.get("doctype") == "Workflow":
            name = doc.get("name") or doc.get("workflow_name")
            stored = self.records.get(("Workflow", name))
            data = {k: v for k, v in doc.items() if not k.startswith("_") and k != "flags"}
            W.workflow_before_validate(
                Setter(dict(data, name=name), before=Setter(json.loads(json.dumps(stored))) if stored else None)
            )
        return super().put(doc, how)


class TestEnableAndDisableWriteThroughTheLock(unittest.TestCase):
    def test_disable_switches_it_off_and_enable_on_again(self):
        with (
            WorkflowLockedSite([WO_WORKFLOW]) as site,
            mock.patch.object(W.perm_rows, "grant"),
            mock.patch.object(W.perm_rows, "revoke"),
            mock.patch.object(W, "is_on", return_value=True),  # the lock holding throughout
            mock.patch.object(frappe, "throw", throw),
            mock.patch.object(W, "_", side_effect=tr),
        ):
            quiet(W.enable)
            self.assertEqual(site.records[("Workflow", W.WORKFLOW)]["is_active"], 1)
            quiet(W.disable)
            self.assertEqual(site.records[("Workflow", W.WORKFLOW)]["is_active"], 0)
            quiet(W.enable)
            self.assertEqual(site.records[("Workflow", W.WORKFLOW)]["is_active"], 1)
            with self.assertRaises(frappe.PermissionError):  # the same save outside the mark
                doc = site.get_doc("Workflow", W.WORKFLOW)
                doc["is_active"] = 0
                site.put(doc, "save")


if __name__ == "__main__":
    unittest.main()
