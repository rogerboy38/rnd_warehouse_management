"""How the confirmation workflow and its rights reach a site, DB-free.

1. The asserter (`pp_workflow.assert_workflow`, `enable`, `disable`) against an in-memory site that also holds the
   rnd "Work Order Scheduling" workflow: what it writes, what it never touches, that it re-runs without a write.
2. The spec through Frappe 16.17.5's REAL Workflow controller: `validate_docstatus`, `set_active` (whose SQL is
   caught) and `update_default_workflow_status` together with this app's `map_existing_plans`, both run on an
   SQLite table of plans: counts, and `modified` unchanged.
3. The confirmers' rows on Production Plan through Frappe's real permission functions (test_t528_planner_rights'
   in-memory site) and the effective rights through Frappe's real `get_role_permissions`.
4. The Spanish rows of the workflow's names and sentences.

Run with `python -m pytest tests/test_t528_install.py` from the repository root.
"""

import csv
import json
import os
import re
import sqlite3
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
APP = os.path.join(ROOT, "rnd_warehouse_management")

import frappe  # noqa: E402
from frappe.workflow.doctype.workflow.workflow import Workflow  # noqa: E402

from rnd_warehouse_management.rnd_warehouse_management import perm_rows  # noqa: E402
from rnd_warehouse_management.rnd_warehouse_management import pp_workflow as W  # noqa: E402

ES = os.path.join(APP, "translations", "es.csv")


def ident(text, *a, **k):
    return text


# ---------------------------------------------------------------------------------------------------------------
# 1. the asserter
# ---------------------------------------------------------------------------------------------------------------

WO_WORKFLOW = {
    "doctype": "Workflow",
    "name": "Work Order Scheduling",
    "workflow_name": "Work Order Scheduling",
    "document_type": "Work Order",
    "is_active": 1,
    "workflow_state_field": "workflow_state",
    "states": [{"state": "Draft", "doc_status": "0", "allow_edit": "Planeacion"}],
    "transitions": [{"state": "Draft", "action": "Schedule", "next_state": "Scheduled", "allowed": "Planeacion"}],
}


class Rec(frappe._dict):
    """A record of the in-memory site; insert / save write it back and are counted."""

    def insert(self, ignore_permissions=False):
        self._site.put(self, "insert")
        return self

    def save(self, ignore_permissions=False):
        self._site.put(self, "save")
        return self

    def set(self, key, value):
        self[key] = value

    def validate_fieldtype_change(self):  # Property Setter: a DocType property, no field type to compare
        pass

    def update(self, d):
        dict.update(self, d)
        return self


class RecordSite:
    def __init__(self, records=(), pp_fields=(), core_track_changes=0):
        self.records = {}
        self.writes = []
        self.defaults = {}
        self.core_track_changes = core_track_changes  # what the DocType JSON says (ERPNext 16.17.0: not set)
        self.pp_fields = set(pp_fields)
        for r in records:
            r = json.loads(json.dumps(r))
            self.records[(r["doctype"], r["name"])] = r

    def key_name(self, doc):
        if doc.get("name"):
            return doc["name"]
        dt = doc["doctype"]
        if dt == "Workflow":
            return doc["workflow_name"]
        if dt == "Workflow State":
            return doc["workflow_state_name"]
        if dt == "Workflow Action Master":
            return doc["workflow_action_name"]
        if dt == "Custom Field":
            return f"{doc['dt']}-{doc['fieldname']}"
        if dt == "Version":  # autoname hash; TASKS-541 item 4: enable's record of a move made by UPDATE
            return f"VER-{sum(1 for d, _n in self.records if d == 'Version') + 1:03d}"
        if dt == "Property Setter":  # PropertySetter.autoname
            return f"{doc['doc_type']}-{doc.get('field_name') or doc.get('row_name') or 'main'}-{doc['property']}"
        raise AssertionError(dt)

    def put(self, doc, how):
        data = {k: v for k, v in doc.items() if not k.startswith("_") and k != "flags"}
        data["name"] = self.key_name(data)
        if data["doctype"] == "Workflow" and data.get("is_active"):
            # Frappe's Workflow.set_active: other workflows OF THE SAME DocType are switched off
            for (dt, _n), r in self.records.items():
                if dt == "Workflow" and r["document_type"] == data["document_type"] and r["name"] != data["name"]:
                    r["is_active"] = 0
        self.records[(data["doctype"], data["name"])] = json.loads(json.dumps(data))
        self.writes.append((how, data["doctype"], data["name"]))

    def set_value(self, dt, name, field, value=None, update_modified=True, **k):
        self.records[(dt, name)][field] = value
        self.writes.append(("set_value", dt, name, field, value, update_modified))

    def find(self, dt, filters):
        if isinstance(filters, str):
            return self.records.get((dt, filters))
        for (d, _n), r in self.records.items():
            if d == dt and all(r.get(k) == v for k, v in filters.items()):
                return r
        return None

    # --- frappe's calls
    ROLES = {"Planeacion", "Manufacturing Manager", "Quality Engineer", "Quality Manager", "Manufacturing User"}

    def exists(self, dt, name=None):
        if dt == "DocType":
            return True
        if dt == "Role":
            return name in self.ROLES
        return bool(self.find(dt, name if name is not None else {}))

    def get_value(self, dt, filters, fields=None, as_dict=False, **k):
        if dt == "DefaultValue":  # perm_rows.stored_default: the stored global default, read from the database
            assert filters["parent"] == "__default" and fields == "defvalue", (filters, fields)
            return self.defaults.get(filters["defkey"])
        r = self.find(dt, filters)
        if not r:
            return None
        if isinstance(fields, (list, tuple)):
            return frappe._dict({f: r.get(f) for f in fields}) if as_dict else tuple(r.get(f) for f in fields)
        return r.get(fields)

    def get_doc(self, *args, **kwargs):
        if isinstance(args[0], dict):
            doc = Rec(json.loads(json.dumps(args[0])))
        else:
            doc = Rec(json.loads(json.dumps(self.records[(args[0], args[1])])))
        doc["_site"] = self
        doc["flags"] = frappe._dict()
        return doc

    def delete_doc(self, dt, name, **k):
        del self.records[(dt, name)]
        self.writes.append(("delete", dt, name))

    def get_all(self, dt, filters=None, pluck=None, fields=None, **k):
        rows = [
            r
            for (d, _n), r in self.records.items()
            if d == dt and all(r.get(a) == b for a, b in (filters or {}).items() if not isinstance(b, list))
        ]
        return [r[pluck] for r in rows] if pluck else rows

    def meta(self, dt):
        """Frappe's meta: the DocType's own track_changes, overridden by a Property Setter of it."""
        site = self
        track = self.core_track_changes
        setter = self.find(
            "Property Setter", {"doc_type": dt, "doctype_or_field": "DocType", "property": "track_changes"}
        )
        if setter:
            track = int(setter["value"])

        def get_field(f):  # the DocType's fields, and a Custom Field once inserted (Frappe's meta merges them)
            return f in site.pp_fields or bool(site.find("Custom Field", {"dt": dt, "fieldname": f}))

        return frappe._dict(get_field=get_field, track_changes=track)

    def patch(self):
        db = mock.MagicMock()
        db.exists.side_effect = self.exists
        db.get_value.side_effect = self.get_value
        db.has_column.return_value = False
        db.get_default.side_effect = lambda key: self.defaults.get(key)
        db.set_default.side_effect = lambda key, value: self.defaults.__setitem__(key, value)
        db.set_value.side_effect = self.set_value  # TASKS-544 item 5: the flag of the workflow's Custom Fields
        return [
            mock.patch.object(frappe, "db", db),
            mock.patch.object(frappe, "delete_doc", side_effect=self.delete_doc),
            mock.patch(
                "frappe.defaults.clear_default", side_effect=lambda key=None, parent=None: self.defaults.pop(key, None)
            ),
            mock.patch.object(frappe, "get_doc", side_effect=self.get_doc),
            mock.patch.object(frappe, "get_all", side_effect=self.get_all),
            mock.patch.object(frappe, "get_meta", side_effect=self.meta),
            mock.patch.object(frappe, "clear_cache", lambda **k: None),
            mock.patch("frappe.cache_manager.clear_defaults_cache", lambda user=None: None),
            mock.patch.object(W, "say", lambda text: None),
            # Workflow Action rows need frappe.qb on a database: tested on test_t537_workflow_actions' SQLite site
            mock.patch.object(
                W, "tidy_workflow_actions", lambda close_all=False, quiet=False: {"closed": [], "removed": []}
            ),
        ]

    def __enter__(self):
        self.patchers = self.patch()
        for p in self.patchers:
            p.start()
        return self

    def __exit__(self, *exc):
        for p in reversed(self.patchers):
            p.stop()
        return False

    def wf(self):
        return self.records.get(("Workflow", W.WORKFLOW))


class TestTheAsserter(unittest.TestCase):
    def test_a_new_site_gets_the_record_inactive_and_the_work_order_workflow_is_untouched(self):
        with RecordSite([WO_WORKFLOW, {"doctype": "Workflow State", "name": "Draft", "style": "Inverse"}]) as site:
            self.assertTrue(W.assert_workflow())
            wf = site.wf()
            self.assertEqual(wf["is_active"], 0)
            self.assertEqual(wf["document_type"], "Production Plan")
            self.assertEqual(W.differs(Rec(wf)), [])
            self.assertEqual(site.records[("Workflow", "Work Order Scheduling")], WO_WORKFLOW)
            self.assertNotIn(("save", "Workflow", "Work Order Scheduling"), site.writes)
            # masters: only the missing ones; an existing master keeps its own style
            self.assertEqual(site.records[("Workflow State", "Draft")]["style"], "Inverse")
            self.assertNotIn(("insert", "Workflow State", "Draft"), site.writes)
            made = {n for how, dt, n in site.writes if dt == "Workflow State"}
            self.assertEqual(made, set(W.STATES) - {"Draft"})
            self.assertEqual({n for how, dt, n in site.writes if dt == "Workflow Action Master"}, set(W.ACTIONS))
            cf = site.records[("Custom Field", "Production Plan-amb_production_confirmed_by")]
            self.assertEqual(
                (cf["fieldtype"], cf["options"], cf["hidden"], cf["read_only"], cf["no_copy"]),
                ("Link", "User", 1, 1, 1),
            )
            self.assertNotIn("module", cf)  # never exported by this app's Custom Field fixture (module RND)

    def test_it_re_runs_without_a_write(self):
        with RecordSite([WO_WORKFLOW]) as site:
            W.assert_workflow()
            site.writes.clear()
            self.assertTrue(W.assert_workflow())
            self.assertEqual(site.writes, [])

    def test_a_changed_record_is_put_back_and_its_switch_kept(self):
        for active in (0, 1):
            with self.subTest(active=active), RecordSite([WO_WORKFLOW]) as site:
                W.assert_workflow()
                wf = site.wf()
                wf["is_active"] = active
                wf["transitions"][1]["allow_self_approval"] = 1  # self-approval switched on by hand
                site.writes.clear()
                self.assertEqual(W.differs(Rec(wf)), ["transitions"])
                W.assert_workflow()
                self.assertEqual(site.writes, [("save", "Workflow", W.WORKFLOW)])
                self.assertEqual(W.differs(Rec(site.wf())), [])
                self.assertEqual(site.wf()["is_active"], active)
                self.assertEqual(site.records[("Workflow", "Work Order Scheduling")], WO_WORKFLOW)

    def test_a_record_of_that_name_for_another_doctype_is_not_touched(self):
        other = dict(WO_WORKFLOW, name=W.WORKFLOW, workflow_name=W.WORKFLOW)
        with RecordSite([other]) as site:
            self.assertFalse(W.assert_workflow())
            self.assertEqual(site.writes, [])
            self.assertEqual(site.records[("Workflow", W.WORKFLOW)], other)

    def test_a_field_of_that_name_that_is_not_ours_stops_it(self):
        bad = {
            "doctype": "Custom Field",
            "name": "Production Plan-amb_production_confirmed_by",
            "dt": "Production Plan",
            "fieldname": W.CONFIRMER_FIELD,
            "fieldtype": "Data",
            "options": None,
        }
        for records, fields in (([bad], ()), ([], (W.CONFIRMER_FIELD,))):
            with self.subTest(fields=fields), RecordSite(records, pp_fields=fields) as site:
                self.assertFalse(W.assert_workflow())
                self.assertEqual(site.writes, [])

    def test_enable_refuses_while_another_workflow_is_active_on_the_plan(self):
        theirs = dict(WO_WORKFLOW, name="Site PP Flow", workflow_name="Site PP Flow", document_type="Production Plan")
        with RecordSite([WO_WORKFLOW, theirs]) as site, mock.patch.object(W.perm_rows, "grant") as grant:
            W.enable()
            self.assertEqual(site.writes, [])
            grant.assert_not_called()
            self.assertEqual(site.records[("Workflow", "Site PP Flow")]["is_active"], 1)

    def test_enable_then_disable(self):
        with (
            RecordSite([WO_WORKFLOW]) as site,
            mock.patch.object(W.perm_rows, "grant") as grant,
            mock.patch.object(W.perm_rows, "revoke") as revoke,
        ):
            W.enable()
            grant.assert_called_once_with(W.RIGHTS_KEY, "Production Plan", W.CONFIRMER_RIGHTS, say=W.say)
            self.assertEqual(site.wf()["is_active"], 1)
            self.assertEqual(site.records[("Workflow", "Work Order Scheduling")]["is_active"], 1)
            W.enable()  # again: nothing more
            self.assertEqual(grant.call_count, 2)
            W.disable()
            revoke.assert_called_once_with(W.RIGHTS_KEY, say=W.say)
            self.assertEqual(site.wf()["is_active"], 0)
            self.assertEqual(W.differs(Rec(site.wf())), [])

    def test_enable_resets_the_drafts_only_when_the_switch_was_off(self):
        # a disable/enable cycle keeps no confirmation; enable re-run while on keeps the ones given under the workflow
        with (
            RecordSite([WO_WORKFLOW]),
            mock.patch.object(W.perm_rows, "grant"),
            mock.patch.object(W.perm_rows, "revoke"),
            mock.patch.object(W, "map_existing_plans", return_value={}) as mapping,
        ):
            W.enable()
            W.enable()
            W.disable()
            W.enable()
            self.assertEqual(
                [c.kwargs for c in mapping.call_args_list],
                [{"reset_drafts": True}, {"reset_drafts": False}, {"reset_drafts": True}],
            )

    def test_status_flags_a_box_ticked_or_unticked_in_the_desk(self):
        with RecordSite([WO_WORKFLOW]) as site, mock.patch.object(W.perm_rows, "grant"):
            W.assert_workflow()
            self.assertIsNone(W.status()["box_and_rights_disagree"])  # off, no rights: agree
            site.records[("Workflow", W.WORKFLOW)]["is_active"] = 1  # ticked in the desk, no enable
            said = W.status()["box_and_rights_disagree"]
            self.assertIn("active box and rights disagree", said)
            self.assertIn("fails closed", said)
            self.assertIn("use enable / disable", said)
            site.defaults[W.RIGHTS_KEY] = json.dumps({"Production Plan": {"copied": [], "added": ["cdp-1"]}})
            self.assertIsNone(W.status()["box_and_rights_disagree"])  # on, rights granted: agree
            site.records[("Workflow", W.WORKFLOW)]["is_active"] = 0  # unticked in the desk, no disable
            said = W.status()["box_and_rights_disagree"]
            self.assertIn("active box and rights disagree", said)
            self.assertIn("still in force", said)

    def test_the_rights_it_grants_are_read_and_write_for_the_confirming_role_only(self):
        # ruling 81: Production alone confirms; no Quality right on the plan from this app
        self.assertEqual(W.CONFIRMER_RIGHTS, (("Manufacturing Manager", ("read", "write")),))


TRACK = {"doc_type": "Production Plan", "doctype_or_field": "DocType", "property": "track_changes"}


class TestTrackChanges(unittest.TestCase):
    """C2 reads Version rows: `enable` turns Track Changes on with a Property Setter, Frappe's own
    `make_property_setter` (its record insert answered by the in-memory site), and `disable` takes exactly it back."""

    def setter(self, site):
        return site.find("Property Setter", TRACK)

    def test_enable_turns_it_on_and_disable_restores_off(self):
        with (
            RecordSite([WO_WORKFLOW]) as site,
            mock.patch.object(W.perm_rows, "grant"),
            mock.patch.object(W.perm_rows, "revoke"),
        ):
            self.assertFalse(W.track_changes_on())
            out = W.enable()
            ps = self.setter(site)
            self.assertEqual(
                (ps["value"], ps["property_type"], ps["name"]), ("1", "Check", "Production Plan-main-track_changes")
            )
            self.assertEqual(site.defaults[W.TRACK_KEY], ps["name"])
            self.assertTrue(out["track_changes"] and W.track_changes_on())
            out = W.disable()
            self.assertIsNone(self.setter(site))
            self.assertNotIn(W.TRACK_KEY, site.defaults)
            self.assertFalse(out["track_changes"])

    def test_idempotent(self):
        with RecordSite([WO_WORKFLOW]) as site, mock.patch.object(W.perm_rows, "grant"):
            W.enable()
            W.enable()
            self.assertEqual(len([w for w in site.writes if w[1] == "Property Setter"]), 1)
            W.turn_on_track_changes()
            self.assertEqual(len([w for w in site.writes if w[1] == "Property Setter"]), 1)

    def test_a_sites_own_setter_is_left_and_not_recorded(self):
        for value in ("1",):  # "0": enable refuses (SF-b, TestTrackChangesOff)
            own = dict(
                TRACK,
                doctype="Property Setter",
                name="Production Plan-main-track_changes",
                value=value,
                property_type="Check",
            )
            with (
                self.subTest(value=value),
                RecordSite([WO_WORKFLOW, own]) as site,
                mock.patch.object(W.perm_rows, "grant"),
                mock.patch.object(W.perm_rows, "revoke"),
            ):
                W.enable()
                self.assertEqual(self.setter(site), own)
                self.assertNotIn(W.TRACK_KEY, site.defaults)
                W.disable()
                self.assertEqual(self.setter(site), own)
                self.assertFalse([w for w in site.writes if w[1] == "Property Setter"])

    def test_core_on_still_gets_this_modules_setter(self):
        """TASKS-544 item 2: whatever the DocType's own value, `enable` keeps a setter of its own saying 1."""
        with (
            RecordSite([WO_WORKFLOW], core_track_changes=1) as site,
            mock.patch.object(W.perm_rows, "grant"),
            mock.patch.object(W.perm_rows, "revoke"),
        ):
            W.enable()
            ps = self.setter(site)
            self.assertEqual((ps["value"], int(ps["is_system_generated"])), ("1", 1))
            self.assertEqual(site.defaults[W.TRACK_KEY], ps["name"])
            self.assertTrue(W.track_changes_on())
            W.disable()
            self.assertIsNone(self.setter(site))
            self.assertTrue(W.track_changes_on())  # the DocType's own value


class TestTrackChangesOff(unittest.TestCase):
    """SF-b (TASKS-541 second read): ruling 84 needs the Version rows. While a Property Setter keeps Track Changes off
    on the plan, `enable` does nothing and says why and who acts (bilingual, by role); `status` reports it."""

    OWN_OFF = dict(
        TRACK,
        doctype="Property Setter",
        name="Production Plan-main-track_changes",
        value="0",
        property_type="Check",
    )

    def enable(self):
        said = []
        es = lambda text, *a, **k: f"[es]{text}" if k.get("lang") == "es" else text  # noqa: E731
        with mock.patch.object(W, "say", side_effect=said.append), mock.patch.object(W, "_", side_effect=es):
            out = W.enable()
        return out, said

    def assert_refused(self, site, said, out, setter, setter_es=None):
        text = W.TRACK_OFF_ENABLE_TEXT.format(setter, "System Manager")
        es = f"[es]{W.TRACK_OFF_ENABLE_TEXT}".format(setter_es or setter, "[es]System Manager")
        self.assertIn(es + " / " + text, said)
        self.assertFalse(out["track_changes"])
        self.assertEqual(site.writes, [])  # nothing done: no record, no grant, no setter

    def test_a_sites_own_setter_off_at_enable(self):
        with RecordSite([WO_WORKFLOW, dict(self.OWN_OFF)]) as site, mock.patch.object(W.perm_rows, "grant") as grant:
            out, said = self.enable()
            self.assert_refused(site, said, out, self.OWN_OFF["name"])
            grant.assert_not_called()
            self.assertIsNone(site.find("Workflow", W.WORKFLOW))

    def test_turned_off_later_in_customize_form(self):
        with RecordSite([WO_WORKFLOW]) as site, mock.patch.object(W.perm_rows, "grant"):
            self.enable()
            ps = site.find("Property Setter", TRACK)
            ps["value"] = "0"  # Customize Form edits this module's setter
            site.writes = []
            out, said = self.enable()
            self.assert_refused(site, said, out, ps["name"])
            self.assertFalse(W.status()["track_changes"])

    def test_unticked_in_customize_form_deletes_this_modules_setter(self):
        """The site run (TASKS-541): Customize Form's untick (save_customization) DELETES this module's setter,
        because the DocType's own track_changes is 0; the record of it stays. Its exact effect, here."""
        with RecordSite([WO_WORKFLOW]) as site, mock.patch.object(W.perm_rows, "grant"):
            self.enable()
            ps = site.find("Property Setter", TRACK)
            del site.records[("Property Setter", ps["name"])]
            self.assertFalse(W.track_changes_on())
            site.writes = []
            out, said = self.enable()
            gone = W.RECORDED_DELETED.format(ps["name"])  # the text says the setter is gone
            self.assertEqual(gone, "Production Plan-main-track_changes, recorded, now deleted")
            self.assert_refused(site, said, out, gone, "[es]" + gone)
            st = W.status()
            self.assertIsNone(st["track_changes_setter_of_this_module"])  # never names a setter that is gone
            self.assertEqual(st["track_changes_setter_recorded_but_missing"], ps["name"])

    def test_status_names_this_modules_setter_while_it_exists(self):
        with RecordSite([WO_WORKFLOW]) as site, mock.patch.object(W.perm_rows, "grant"):
            self.enable()
            st = W.status()
            name = site.find("Property Setter", TRACK)["name"]
            self.assertEqual(
                (st["track_changes_setter_of_this_module"], st["track_changes_setter_recorded_but_missing"]),
                (name, None),
            )

    def test_off_without_a_setter_enable_turns_it_on(self):
        with RecordSite([WO_WORKFLOW]) as site, mock.patch.object(W.perm_rows, "grant"):
            out, _said = self.enable()
            self.assertTrue(out["track_changes"])
            self.assertIsNotNone(site.find("Workflow", W.WORKFLOW))


class TestTheSpecPassesFrappesOwnWorkflowController(unittest.TestCase):
    def fake(self):
        return frappe._dict(
            document_type="Production Plan",
            workflow_state_field="workflow_state",
            is_active=1,
            states=[frappe._dict(r) for r in W.spec_states()],
            transitions=[frappe._dict(r, idx=i + 1) for i, r in enumerate(W.spec_transitions())],
        )

    def test_validate_docstatus(self):
        with mock.patch.object(frappe, "_", side_effect=ident):
            Workflow.validate_docstatus(self.fake())  # raises on a cancelled-state transition or 1 -> 0

    def test_set_active_switches_off_only_workflows_of_the_production_plan(self):
        db = mock.MagicMock()
        with mock.patch.object(frappe, "db", db):
            Workflow.set_active(self.fake())
        ((sql, args),) = [c.args for c in db.sql.call_args_list]
        self.assertIn("`document_type`=%s", sql)
        self.assertEqual(args, "Production Plan")


class SqlitePlans:
    """`tabProduction Plan` in SQLite; frappe.db.sql runs there (`%s` becomes `?`)."""

    def __init__(self, rows):
        self.con = sqlite3.connect(":memory:")
        self.con.execute(
            "create table `tabProduction Plan` (name text, docstatus int, workflow_state text, modified text,"
            " amb_production_confirmed_by text)"
        )
        rows = [tuple(r) + (None,) * (5 - len(r)) for r in rows]
        self.con.executemany("insert into `tabProduction Plan` values (?, ?, ?, ?, ?)", rows)
        # TASKS-544 item 6: status reads the Open Workflow Action rows (empty here; test_t534_ghost_rights fills them)
        self.con.execute(
            "create table if not exists `tabWorkflow Action` (name text, reference_doctype text, reference_name text,"
            " workflow_state text, status text, completed_by text, completed_by_role text, modified text,"
            " modified_by text, user text)"
        )
        self.versions = []  # TASKS-541 item 4: the Version rows enable inserts (frappe.get_doc(...).insert())

    def version_doc(self, data):
        assert data["doctype"] == "Version", data
        site = self

        class Inserted(frappe._dict):
            def insert(self, ignore_permissions=False):
                site.versions.append((self.ref_doctype, self.docname, json.loads(self.data)))
                return self

        return Inserted(data)

    def moves(self):
        """(docname, changed) of each Version row, and every one marked as enable's."""
        assert all(d["updater_reference"] == W.ENABLE_REFERENCE for _dt, _n, d in self.versions)
        assert all(dt == "Production Plan" for dt, _n, _d in self.versions)
        return [(n, d["changed"]) for _dt, n, d in self.versions]

    def sql(self, query, values=()):
        if isinstance(values, dict):  # pymysql's named style; a tuple value becomes `(v1, v2, ...)`
            args = []

            def put(m):
                v = values[m.group(1)]
                if isinstance(v, (tuple, list)):
                    args.extend(v)
                    return "(" + ", ".join("?" * len(v)) + ")"
                args.append(v)
                return "?"

            return self.con.execute(re.sub(r"%\((\w+)\)s", put, query), args).fetchall()
        if isinstance(values, str):
            values = (values,)
        return self.con.execute(query.replace("%s", "?"), tuple(values)).fetchall()

    def all(self):
        return self.con.execute(
            "select name, docstatus, workflow_state, modified from `tabProduction Plan` order by name"
        ).fetchall()


def plans():
    rows, n = [], 0
    for docstatus, state, count in (
        (0, None, 7),
        (0, "", 1),
        (1, None, 5),
        (2, None, 3),
        (0, "Awaiting Quality", 1),  # a draft in the state ruling 81 removed: no state of the workflow, to Draft
        (1, "Awaiting Quality", 1),  # submitted while the switch was off
        (0, "Cancelled", 1),  # an amended copy made while the switch was off
        (1, "Submitted", 2),
    ):
        for _i in range(count):
            n += 1
            rows.append((f"PP-9999-{n:03d}", docstatus, state, f"2026-01-{n:02d} 08:00:00"))
    return rows


class FakeWorkflow:
    """What `Workflow.update_default_workflow_status` reads of its record."""

    document_type = "Production Plan"
    workflow_state_field = "workflow_state"

    def get(self, key):
        return [frappe._dict(r) for r in W.spec_states()] if key == "states" else None


class TestExistingPlans(unittest.TestCase):
    def run_install(self, rows):
        site = SqlitePlans(rows)
        db = mock.MagicMock()
        db.sql.side_effect = site.sql
        db.has_column.return_value = True
        with mock.patch.object(frappe, "db", db), mock.patch.object(frappe, "get_doc", side_effect=site.version_doc):
            fake = FakeWorkflow()
            Workflow.update_default_workflow_status(fake)  # what Frappe runs on every save of the Workflow
            mapped = W.map_existing_plans()
            again = W.map_existing_plans()
        return site, mapped, again

    def test_frappe_alone_maps_the_empty_ones_by_docstatus_to_the_first_state(self):
        site = SqlitePlans(plans())
        db = mock.MagicMock()
        db.sql.side_effect = site.sql
        with mock.patch.object(frappe, "db", db):
            fake = FakeWorkflow()
            Workflow.update_default_workflow_status(fake)
        got = {}
        for _n, ds, st, _m in site.all():
            got[(ds, st)] = got.get((ds, st), 0) + 1
        self.assertEqual(
            got,
            {
                (0, "Draft"): 8,
                (1, "Submitted"): 7,
                (2, "Cancelled"): 3,
                (0, "Awaiting Quality"): 1,
                (1, "Awaiting Quality"): 1,
                (0, "Cancelled"): 1,
            },
        )

    def test_re_enable_every_draft_back_to_draft_and_no_confirmer_kept(self):
        rows = [
            ("PP-9999-001", 0, "Awaiting Production", "2026-01-01 08:00:00", None),
            ("PP-9999-002", 0, "Awaiting Quality", "2026-01-02 08:00:00", "u-prod"),
            ("PP-9999-003", 0, "Confirmed", "2026-01-03 08:00:00", "u-prod"),
            ("PP-9999-004", 0, "Draft", "2026-01-04 08:00:00", "u-prod"),  # a confirmer written while off
            ("PP-9999-005", 0, "Draft", "2026-01-05 08:00:00", None),  # nothing to do
            ("PP-9999-006", 0, None, "2026-01-06 08:00:00", None),
            ("PP-9999-007", 1, "Confirmed", "2026-01-07 08:00:00", "u-prod"),  # submitted while off
            ("PP-9999-008", 1, "Submitted", "2026-01-08 08:00:00", "u-prod"),
            ("PP-9999-009", 2, "Awaiting Quality", "2026-01-09 08:00:00", None),
        ]
        site = SqlitePlans(rows)
        db = mock.MagicMock()
        db.sql.side_effect = site.sql
        db.has_column.return_value = True
        with mock.patch.object(frappe, "db", db), mock.patch.object(frappe, "get_doc", side_effect=site.version_doc):
            mapped = W.map_existing_plans(reset_drafts=True)
            again = W.map_existing_plans(reset_drafts=True)
        got = site.con.execute(
            "select name, docstatus, workflow_state, modified, amb_production_confirmed_by from `tabProduction Plan`"
            " order by name"
        ).fetchall()
        self.assertEqual(
            [(n, ds, st, by) for n, ds, st, _m, by in got],
            [
                ("PP-9999-001", 0, "Draft", None),
                ("PP-9999-002", 0, "Draft", None),
                ("PP-9999-003", 0, "Draft", None),
                ("PP-9999-004", 0, "Draft", None),
                ("PP-9999-005", 0, "Draft", None),
                ("PP-9999-006", 0, "Draft", None),
                ("PP-9999-007", 1, "Submitted", "u-prod"),  # as now; the agent tells them apart by time
                ("PP-9999-008", 1, "Submitted", "u-prod"),
                ("PP-9999-009", 2, "Cancelled", None),
            ],
        )
        self.assertEqual([m for *_x, m, _b in got], [r[3] for r in rows])  # `modified` untouched
        self.assertEqual(mapped, {"Draft": 5, "Submitted": 1, "Cancelled": 1})  # the read-back counts them
        self.assertEqual(again, {"Draft": 0, "Submitted": 0, "Cancelled": 0})
        # TASKS-541 item 4: one Version row per plan moved, as save_version would write it, marked as enable's
        self.assertEqual(
            site.moves(),
            [
                ("PP-9999-001", [["workflow_state", "Awaiting Production", "Draft"]]),
                (
                    "PP-9999-002",
                    [["workflow_state", "Awaiting Quality", "Draft"], ["amb_production_confirmed_by", "u-prod", ""]],
                ),
                (
                    "PP-9999-003",
                    [["workflow_state", "Confirmed", "Draft"], ["amb_production_confirmed_by", "u-prod", ""]],
                ),
                ("PP-9999-004", [["amb_production_confirmed_by", "u-prod", ""]]),  # its state was Draft already
                ("PP-9999-006", [["workflow_state", "", "Draft"]]),
                ("PP-9999-007", [["workflow_state", "Confirmed", "Submitted"]]),
                ("PP-9999-009", [["workflow_state", "Awaiting Quality", "Cancelled"]]),
            ],
        )

    def test_without_the_reset_a_waiting_draft_keeps_its_state_and_confirmer(self):
        rows = [
            ("PP-9999-001", 0, "Confirmed", "2026-01-01 08:00:00", "u-prod"),
            ("PP-9999-002", 0, "Awaiting Production", "2026-01-02 08:00:00", None),
        ]
        site = SqlitePlans(rows)
        db = mock.MagicMock()
        db.sql.side_effect = site.sql
        db.has_column.return_value = True
        with mock.patch.object(frappe, "db", db), mock.patch.object(frappe, "get_doc", side_effect=site.version_doc):
            self.assertEqual(W.map_existing_plans(), {"Draft": 0, "Submitted": 0, "Cancelled": 0})
        self.assertEqual(
            site.con.execute(
                "select workflow_state, amb_production_confirmed_by from `tabProduction Plan` order by name"
            ).fetchall(),
            [("Confirmed", "u-prod"), ("Awaiting Production", None)],
        )

    def test_the_mapping_alone_would_send_awaiting_quality_to_draft_so_enable_promotes_first(self):
        """Ruling 81: Awaiting Quality is no state of the workflow; the mapping sends a draft in it to Draft. `enable`
        moves it to Confirmed BEFORE the mapping (TestEnableOverTheTwoStepVersion in test_t538_one_confirmation)."""
        rows = [("PP-9999-001", 0, "Awaiting Quality", "2026-01-01 08:00:00", "u-prod")]
        site = SqlitePlans(rows)
        db = mock.MagicMock()
        db.sql.side_effect = site.sql
        db.has_column.return_value = True
        with mock.patch.object(frappe, "db", db), mock.patch.object(frappe, "get_doc", side_effect=site.version_doc):
            self.assertEqual(W.promote_awaiting_quality(), ["PP-9999-001"])
            self.assertEqual(W.map_existing_plans(), {"Draft": 0, "Submitted": 0, "Cancelled": 0})
            self.assertEqual(W.promote_awaiting_quality(), [])
        self.assertEqual(site.moves(), [("PP-9999-001", [["workflow_state", "Awaiting Quality", "Confirmed"]])])
        self.assertEqual(
            site.con.execute(
                "select workflow_state, amb_production_confirmed_by, modified from `tabProduction Plan`"
            ).fetchall(),
            [("Confirmed", "u-prod", "2026-01-01 08:00:00")],
        )

    def test_enable_reports_before_after_and_its_own_rows_truthfully(self):
        # the real-site run: Frappe's Workflow.on_update maps the empty states first (its own UPDATE), so this
        # module's own pass changes few rows; enable must print the states before and after, and its own count apart
        sqlite = SqlitePlans(plans())
        column = []  # the workflow_state column exists once Frappe's Workflow.on_update has made it
        said = []
        with (
            RecordSite([WO_WORKFLOW]) as site,
            mock.patch.object(W.perm_rows, "grant"),
            mock.patch.object(W, "say", side_effect=said.append),
        ):
            frappe.db.sql.side_effect = sqlite.sql
            frappe.db.has_column.side_effect = lambda dt, field: bool(column)
            put = site.put

            def put_and_on_update(doc, how):
                put(doc, how)
                if doc["doctype"] == "Workflow" and doc.get("name", doc.get("workflow_name")) == W.WORKFLOW:
                    column.append(1)
                    Workflow.update_default_workflow_status(FakeWorkflow())  # Frappe's own, on every save

            site.put = put_and_on_update
            out = W.enable()
        self.assertEqual(out["plans_before_enable"], [(0, "", 10), (1, "", 8), (2, "", 3)])
        self.assertEqual(out["plans_after_enable"], [(0, "Draft", 10), (1, "Submitted", 8), (2, "Cancelled", 3)])
        # Frappe filled the 16 empty ones; this module's own pass: the waiting draft and the amended
        # "Cancelled" draft back to Draft, the plan submitted in Awaiting Quality to Submitted
        self.assertEqual(out["rows_changed_by_this_module"], {"Draft": 2, "Submitted": 1, "Cancelled": 0})
        text = "\n".join(said)
        self.assertIn("plans before enable (docstatus, state, plans): [(0, '', 10), (1, '', 8), (2, '', 3)]", text)
        self.assertIn(
            "plans after enable (docstatus, state, plans): [(0, 'Draft', 10), (1, 'Submitted', 8), (2, 'Cancelled', 3)]",
            text,
        )
        self.assertIn("rows changed by this module's own pass: {'Draft': 2, 'Submitted': 1, 'Cancelled': 0}", text)

    def test_every_plan_gets_its_state_counted_and_modified_unchanged(self):
        before = plans()
        site, mapped, again = self.run_install(before)
        after = site.all()
        self.assertEqual(
            [(n, m) for n, _d, _s, m in after], [(n, m) for n, _d, _s, m in before]
        )  # `modified` as it was
        got = {}
        for _n, ds, st, _m in after:
            got[(ds, st)] = got.get((ds, st), 0) + 1
        self.assertEqual(got, {(0, "Draft"): 10, (1, "Submitted"): 8, (2, "Cancelled"): 3})
        self.assertEqual(mapped, {"Draft": 2, "Submitted": 1, "Cancelled": 0})  # what Frappe's own step left over
        self.assertEqual(again, {"Draft": 0, "Submitted": 0, "Cancelled": 0})


# ---------------------------------------------------------------------------------------------------------------
# 3. rights rows
# ---------------------------------------------------------------------------------------------------------------

# ---------------------------------------------------------------------------------------------------------------
# 3. the confirmers' rows on the Production Plan (the in-memory permission site of test_t528_planner_rights)
# ---------------------------------------------------------------------------------------------------------------

from test_t528_planner_rights import PP_JSON, QUIET, PermSite  # noqa: E402


@unittest.skipUnless(os.path.exists(PP_JSON), "the bench's ERPNext source is not here")
class TestTheConfirmersRowsOnTheProductionPlan(unittest.TestCase):
    def test_standard_rows_give_the_confirmers_nothing(self):
        with PermSite() as site:
            self.assertEqual(site.effective("Production Plan", "Manufacturing Manager"), set())
            self.assertEqual(site.effective("Production Plan", "Quality Engineer"), set())

    def test_grant_gives_read_and_write_only_and_keeps_the_manufacturing_user(self):
        with PermSite() as site:
            mu = site.effective("Production Plan", "Manufacturing User")
            perm_rows.grant(W.RIGHTS_KEY, "Production Plan", W.CONFIRMER_RIGHTS, **QUIET)
            self.assertEqual(site.effective("Production Plan", "Manufacturing Manager"), {"read", "write"})
            for role in ("Quality Engineer", "Quality Manager", "Planeacion"):
                self.assertEqual(site.effective("Production Plan", role), set())  # ruling 81: no Quality right
            self.assertEqual(site.effective("Production Plan", "Manufacturing User"), mu)
            perm_rows.grant(W.RIGHTS_KEY, "Production Plan", W.CONFIRMER_RIGHTS, **QUIET)
            self.assertEqual(len(site.rows("Production Plan")), len(site.standard["Production Plan"]) + 1)
            perm_rows.revoke(W.RIGHTS_KEY, **QUIET)
            self.assertEqual(site.rows("Production Plan"), [])  # back on the standard rows

    def test_the_confirmer_rows_are_exactly_read_and_write_every_other_flag_0(self):
        from test_t528_planner_rights import FLAGS

        with PermSite() as site:
            perm_rows.grant(W.RIGHTS_KEY, "Production Plan", W.CONFIRMER_RIGHTS, **QUIET)
            self.assertEqual(
                site.exact("Production Plan", "Manufacturing Manager"),
                [dict({f: 0 for f in FLAGS}, permlevel=0, if_owner=0, read=1, write=1)],
            )

    def test_an_existing_confirmer_row_gets_only_what_it_lacks_and_revoke_takes_only_that_back(self):
        from test_t528_planner_rights import FLAGS

        mine = dict(parent="Production Plan", role="Manufacturing Manager", read=1, print=1)
        with PermSite([mine]) as site:
            perm_rows.grant(W.RIGHTS_KEY, "Production Plan", W.CONFIRMER_RIGHTS, **QUIET)
            self.assertEqual(
                site.exact("Production Plan", "Manufacturing Manager"),
                [dict({f: 0 for f in FLAGS}, permlevel=0, if_owner=0, read=1, write=1, print=1)],
            )
            perm_rows.revoke(W.RIGHTS_KEY, **QUIET)
            self.assertEqual(
                site.exact("Production Plan", "Manufacturing Manager"),
                [dict({f: 0 for f in FLAGS}, permlevel=0, if_owner=0, read=1, print=1)],
            )

    def test_write_lands_on_the_new_row_not_on_an_if_owner_row_of_the_same_role(self):
        owner_row = dict(parent="Production Plan", role="Manufacturing Manager", read=1, if_owner=1)
        with PermSite([owner_row]) as site:
            perm_rows.grant(W.RIGHTS_KEY, "Production Plan", W.CONFIRMER_RIGHTS, **QUIET)
            self.assertIn(("Manufacturing Manager", 0, 1, ("read",)), site.rows("Production Plan"))
            self.assertIn(("Manufacturing Manager", 0, 0, ("read", "write")), site.rows("Production Plan"))

    def test_a_missing_role_gets_no_row(self):
        with PermSite() as site:
            site.ROLES = PermSite.ROLES - {"Manufacturing Manager"}
            perm_rows.grant(W.RIGHTS_KEY, "Production Plan", W.CONFIRMER_RIGHTS, **QUIET)
            self.assertNotIn("Manufacturing Manager", {r[0] for r in site.rows("Production Plan")})


# ---------------------------------------------------------------------------------------------------------------
# 4. translations of the workflow
# ---------------------------------------------------------------------------------------------------------------


def es_rows():
    return {r[0]: r[1] for r in csv.reader(open(ES, encoding="utf-8")) if r}


class TestWorkflowTranslations(unittest.TestCase):
    OURS = (
        "Awaiting Production",
        "Request Confirmation",
        "Confirm Production",
        "Send Back",
        "Production Plan Confirmation",
        "Production confirmed by",
    )
    # ruling 81 removed them from the workflow; their masters stay (and old Versions and comments name the state),
    # so their rows stay
    KEPT = ("Awaiting Quality", "Confirm Quality")
    GENERIC = ("Draft", "Submitted", "Cancelled", "Confirmed", "Submit", "Cancel")

    def test_each_name_of_ours_has_a_spanish_row_and_no_generic_word_has_one(self):
        rows = es_rows()
        for text in self.OURS + self.KEPT:
            self.assertTrue(rows.get(text), text)
        for text in self.GENERIC:
            self.assertNotIn(text, rows)

    def test_every_sentence_of_the_module_has_a_row(self):
        src = open(os.path.join(APP, "rnd_warehouse_management", "pp_workflow.py"), encoding="utf-8").read()
        sentences = set()
        for m in re.finditer(r'_\(\s*((?:"[^"]*"\s*)+)\)', src):
            sentences.add("".join(re.findall(r'"([^"]*)"', m.group(1))))
        self.assertGreaterEqual(len(sentences), 4)
        rows = es_rows()
        self.assertEqual(sorted(s for s in sentences if s not in rows), [])

    def test_names_used_by_the_spec_are_these(self):
        self.assertEqual(
            set(W.ACTIONS) - set(self.GENERIC),
            {"Request Confirmation", "Confirm Production", "Send Back"},
        )
        self.assertEqual(set(W.STATES) - set(self.GENERIC), {"Awaiting Production"})

    def test_no_sentence_of_the_module_or_its_spanish_row_names_quality(self):  # ruling 81
        src = open(os.path.join(APP, "rnd_warehouse_management", "pp_workflow.py"), encoding="utf-8").read()
        sentences = set()
        for m in re.finditer(r'_\(\s*((?:"[^"]*"\s*)+)\)', src):
            sentences.add("".join(re.findall(r'"([^"]*)"', m.group(1))))
        rows = es_rows()
        for text in sentences:
            self.assertNotIn("Quality", text)
            self.assertNotIn("Calidad", rows[text])


if __name__ == "__main__":
    unittest.main()
