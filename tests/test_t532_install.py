"""TASKS-532 install side: ruling 75 (`enable` over an earlier 63837e7 install that was enabled with Quality Manager;
since ruling 81, TASKS-538, no Quality role is needed nor kept) and ruling 74 (Planeacion reads Material Request and Item
Group: patch planner_read_rights_2). On the in-memory sites of test_t528_install (records) and
test_t528_planner_rights (Frappe's real permission functions on a Custom DocPerm table with the real defaults).

Run with `python -m pytest tests/test_t532_install.py` from the repository root.
"""

import configparser
import importlib
import json
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import frappe  # noqa: E402
from test_t528_install import WO_WORKFLOW, FakeWorkflow, RecordSite, SqlitePlans, Workflow  # noqa: E402
from test_t528_planner_rights import APP, FLAGS, IG_JSON, MR_JSON, QUIET, SO_CUSTOM, PermSite  # noqa: E402
from two_step_record import E12B11A_RIGHTS, two_step_record  # noqa: E402

from rnd_warehouse_management.rnd_warehouse_management import perm_rows  # noqa: E402
from rnd_warehouse_management.rnd_warehouse_management import pp_workflow as W  # noqa: E402

PATCH2 = importlib.import_module("rnd_warehouse_management.patches.v2_4.planner_read_rights_2")
PATCH1 = importlib.import_module("rnd_warehouse_management.patches.v2_4.planner_read_rights")
OLD_RIGHTS = (("Manufacturing Manager", ("read", "write")), ("Quality Manager", ("read", "write")))  # 63837e7


def exactly(**on):
    return [dict({f: 0 for f in FLAGS}, permlevel=0, if_owner=0, **on)]


def old_workflow(active=1, quality_role="Quality Manager"):
    """The Workflow record as 63837e7's enable left it (Quality Manager on the Quality step and its send-back), or
    e12b11a's (Quality Engineer)."""
    return two_step_record(quality_role, active, W.WORKFLOW, W.SPEC_FIELDS)


class TestEnableNeedsTheRoles(unittest.TestCase):
    def test_without_manufacturing_manager_enable_refuses_and_changes_nothing(self):
        said = []
        with (
            RecordSite([WO_WORKFLOW]) as site,
            mock.patch.object(W.perm_rows, "grant") as grant,
            mock.patch.object(W.perm_rows, "take_back_roles") as take_back,
            mock.patch.object(W, "turn_on_track_changes") as track,
            mock.patch.object(W, "map_existing_plans") as mapping,
            mock.patch.object(W, "say", side_effect=said.append),
        ):
            site.ROLES = RecordSite.ROLES - {"Manufacturing Manager"}
            W.enable()
            self.assertEqual(site.writes, [])  # no Workflow, no master, no Custom Field
            for step in (grant, take_back, track, mapping):
                step.assert_not_called()
            self.assertEqual(site.defaults, {})
        self.assertTrue(any("Manufacturing Manager do not exist on this site: nothing done" in t for t in said))

    def test_the_roles_checked_are_the_planner_and_production(self):
        for missing in ("Planeacion", "Manufacturing Manager"):
            with (
                self.subTest(missing=missing),
                RecordSite([WO_WORKFLOW]) as site,
                mock.patch.object(W.perm_rows, "grant"),
            ):
                site.ROLES = RecordSite.ROLES - {missing}
                W.enable()
                self.assertEqual(site.writes, [])
        for gone in ({"Quality Manager"}, {"Quality Engineer"}, {"Quality Manager", "Quality Engineer"}):
            with (
                self.subTest(gone=gone),
                RecordSite([WO_WORKFLOW]) as site,
                mock.patch.object(W.perm_rows, "grant"),
            ):
                site.ROLES = RecordSite.ROLES - gone  # not needed any more (ruling 81)
                W.enable()
                self.assertEqual(site.wf()["is_active"], 1)


class TestReEnableOverAnEarlierInstall(unittest.TestCase):
    """A site on 63837e7 (Quality Manager) or e12b11a (Quality Engineer), enabled: the Quality rows recorded, the
    two-step record, a plan waiting in Awaiting Quality. `enable` of this head (ruling 81) takes the Quality rows back,
    puts the record right, and moves that plan to Confirmed."""

    def test_the_quality_rows_back_manufacturing_manager_untouched(self):
        for old_rights in (OLD_RIGHTS, E12B11A_RIGHTS):
            with self.subTest(quality=old_rights[1][0]), PermSite() as site:
                self.check_take_back(site, old_rights)

    def check_take_back(self, site, old_rights):
        perm_rows.grant(W.RIGHTS_KEY, "Production Plan", old_rights, **QUIET)  # what the earlier enable did
        standard_copy = sorted(r for r in site.rows("Production Plan") if r[0] == "Manufacturing User")
        mm_before = site.exact("Production Plan", "Manufacturing Manager")
        mm_names = sorted(n for n, r in site.custom.items() if r["role"] == "Manufacturing Manager")
        perm_rows.take_back_roles(
            W.RIGHTS_KEY, "Production Plan", keep={role for role, _r in W.CONFIRMER_RIGHTS}, **QUIET
        )
        perm_rows.grant(W.RIGHTS_KEY, "Production Plan", W.CONFIRMER_RIGHTS, **QUIET)
        self.assertEqual(site.exact("Production Plan", "Quality Manager"), [])
        self.assertEqual(site.exact("Production Plan", "Quality Engineer"), [])
        self.assertEqual(site.exact("Production Plan", "Manufacturing Manager"), mm_before)
        # the very same row: not taken back and made again
        self.assertEqual(sorted(n for n, r in site.custom.items() if r["role"] == "Manufacturing Manager"), mm_names)
        self.assertEqual(sorted(r for r in site.rows("Production Plan") if r[0] == "Manufacturing User"), standard_copy)
        record = json.loads(site.defaults[W.RIGHTS_KEY])["Production Plan"]
        roles = sorted(site.custom[n]["role"] for n in record["added"])
        self.assertEqual(roles, ["Manufacturing Manager"])
        perm_rows.revoke(W.RIGHTS_KEY, **QUIET)  # disable afterwards: back on the standard rows
        self.assertEqual(site.rows("Production Plan"), [])

    def test_a_raised_quality_manager_row_loses_only_the_flag_the_earlier_grant_added(self):
        mine = dict(parent="Production Plan", role="Quality Manager", read=1, print=1)
        with PermSite([mine]) as site:
            perm_rows.grant(W.RIGHTS_KEY, "Production Plan", OLD_RIGHTS, **QUIET)  # raised write on her row
            self.assertEqual(site.exact("Production Plan", "Quality Manager"), exactly(read=1, write=1, print=1))
            perm_rows.take_back_roles(
                W.RIGHTS_KEY, "Production Plan", keep={role for role, _r in W.CONFIRMER_RIGHTS}, **QUIET
            )
            self.assertEqual(
                site.exact("Production Plan", "Quality Manager"), exactly(read=1, print=1)
            )  # her row stays
            self.assertEqual(json.loads(site.defaults[W.RIGHTS_KEY])["Production Plan"].get("raised"), {})

    def test_take_back_with_nothing_recorded_does_nothing(self):
        with PermSite(SO_CUSTOM) as site:
            before = site.rows("Sales Order")
            self.assertEqual(perm_rows.take_back_roles(W.RIGHTS_KEY, "Production Plan", keep=set(), **QUIET), 0)
            self.assertEqual(site.rows("Sales Order"), before)
            self.assertEqual(site.defaults, {})

    def test_enable_puts_the_record_right_in_place_keeps_the_box_and_moves_awaiting_quality_to_confirmed(self):
        for quality in ("Quality Manager", "Quality Engineer"):
            with self.subTest(quality=quality):
                self.check_enable(quality)

    def check_enable(self, quality):
        rows = [
            ("PP-9999-001", 0, "Awaiting Quality", "2026-12-01 08:00:00", "u-prod"),
            ("PP-9999-002", 0, "Confirmed", "2026-12-02 08:00:00", "u-prod"),
            ("PP-9999-003", 0, "Draft", "2026-12-03 08:00:00", None),
            ("PP-9999-004", 1, "Submitted", "2026-12-04 08:00:00", "u-prod"),
        ]
        sqlite = SqlitePlans(rows)
        calls = []
        with (
            RecordSite([WO_WORKFLOW, old_workflow(active=1, quality_role=quality)]) as site,
            mock.patch.object(W.perm_rows, "grant", side_effect=lambda *a, **k: calls.append(("grant", a[2]))),
            mock.patch.object(
                W.perm_rows, "take_back_roles", side_effect=lambda *a, **k: calls.append(("take_back", k["keep"]))
            ),
        ):
            frappe.db.sql.side_effect = sqlite.sql
            frappe.db.has_column.return_value = True
            frappe.db.has_column.side_effect = None
            put = site.put

            def put_and_on_update(doc, how):
                put(doc, how)
                if doc["doctype"] == "Workflow" and doc.get("document_type") == "Production Plan":
                    Workflow.update_default_workflow_status(FakeWorkflow())  # Frappe's own, on every save

            site.put = put_and_on_update
            out = W.enable()
            wf = site.wf()
            self.assertEqual(W.differs(frappe._dict(wf)), [])  # one confirmation, no Quality role, no Awaiting Quality
            self.assertNotIn(W.AWAIT_QUALITY, {r["state"] for r in wf["states"]})
            self.assertFalse({t["allowed"] for t in wf["transitions"]} & set(W.FORMER_QUALITY))
            self.assertEqual(wf["is_active"], 1)
            self.assertEqual([w for w in site.writes if w[1] == "Workflow"], [("save", "Workflow", W.WORKFLOW)])
            self.assertEqual(calls, [("take_back", {"Manufacturing Manager"}), ("grant", W.CONFIRMER_RIGHTS)])
        got = sqlite.con.execute(
            "select name, docstatus, workflow_state, modified, amb_production_confirmed_by from `tabProduction Plan`"
            " order by name"
        ).fetchall()
        # the plan waiting in Awaiting Quality is Confirmed, `modified` and its confirmer kept; nothing else moves
        self.assertEqual(got, [("PP-9999-001", 0, "Confirmed", "2026-12-01 08:00:00", "u-prod")] + rows[1:])
        self.assertEqual(out["moved_from_awaiting_quality"], ["PP-9999-001"])
        self.assertEqual(out["rows_changed_by_this_module"], {"Draft": 0, "Submitted": 0, "Cancelled": 0})
        self.assertEqual(
            out["plans_before_enable"],
            [(0, "Awaiting Quality", 1), (0, "Confirmed", 1), (0, "Draft", 1), (1, "Submitted", 1)],
        )
        self.assertEqual(out["plans_after_enable"], [(0, "Confirmed", 2), (0, "Draft", 1), (1, "Submitted", 1)])


@unittest.skipUnless(os.path.exists(MR_JSON) and os.path.exists(IG_JSON), "the bench's ERPNext source is not here")
class TestPlannerReadsMaterialRequestAndItemGroup(unittest.TestCase):  # ruling 74
    def test_the_two_doctypes(self):
        self.assertEqual(PATCH2.DOCTYPES, ("Material Request", "Item Group"))
        self.assertNotEqual(PATCH2.KEY, PATCH1.KEY)

    def test_exactly_read_both_cases_and_nobody_loses(self):
        mr_custom = [
            dict(parent="Material Request", role="Stock User", read=1, write=1, create=1, submit=1),
            dict(parent="Material Request", role="Purchase User", read=1, write=1),
        ]
        for custom in ([], mr_custom):
            with self.subTest(custom=bool(custom)), PermSite(custom) as site:
                with mock.patch.object(PATCH2, "say", lambda t: None):
                    before = {
                        dt: {r["role"]: site.effective(dt, r["role"]) for r in site.standard[dt]}
                        for dt in PATCH2.DOCTYPES
                    }
                    other = {dt: site.rows(dt) for dt in PATCH2.DOCTYPES}
                    PATCH2.execute()
                for dt in PATCH2.DOCTYPES:
                    self.assertEqual(site.exact(dt, "Planeacion"), exactly(read=1))
                    self.assertEqual(site.effective(dt, "Planeacion"), {"read"})
                    if not other[dt]:  # the standard rows were copied first: every role keeps its rights
                        self.assertEqual({role: site.effective(dt, role) for role in before[dt]}, before[dt])
                    else:  # rows in force: only one row added
                        self.assertEqual(sorted(set(site.rows(dt)) - set(other[dt])), [("Planeacion", 0, 0, ("read",))])

    def test_idempotent_add_only_and_rollback_removes_only_its_own(self):
        mine = dict(parent="Item Group", role="Planeacion", read=0, report=1, print=1)
        with (
            PermSite([mine]) as site,
            mock.patch.object(PATCH2, "say", lambda t: None),
            mock.patch.object(PATCH1, "say", lambda t: None),
        ):
            PATCH1.execute()  # the TASKS-528 patch ran before on this site
            PATCH2.execute()
            once = {dt: site.rows(dt) for dt in (*PATCH1.DOCTYPES, *PATCH2.DOCTYPES)}
            PATCH2.execute()
            self.assertEqual({dt: site.rows(dt) for dt in once}, once)
            self.assertEqual(site.exact("Item Group", "Planeacion"), exactly(read=1, report=1, print=1))  # R22
            with mock.patch.object(frappe.db, "delete"):
                PATCH2.rollback()
            self.assertEqual(site.exact("Item Group", "Planeacion"), exactly(report=1, print=1))
            self.assertEqual(site.rows("Material Request"), [])  # its copy, untouched, went too
            for dt in PATCH1.DOCTYPES:  # the other patch's rows stay
                self.assertEqual(site.exact(dt, "Planeacion"), exactly(read=1))
            self.assertIn(PATCH1.KEY, site.defaults)
            self.assertNotIn(PATCH2.KEY, site.defaults)

    def test_a_patch_of_its_own_after_the_first(self):
        parser = configparser.ConfigParser(allow_no_value=True, delimiters="\n")
        parser.optionxform = str
        parser.read(os.path.join(APP, "patches.txt"))
        lines = list(parser["post_model_sync"])
        self.assertEqual(lines.index(PATCH2.PATCH_NAME), lines.index(PATCH1.PATCH_NAME) + 1)
        self.assertEqual(PATCH2.PATCH_NAME, "rnd_warehouse_management.patches.v2_4.planner_read_rights_2")


if __name__ == "__main__":
    unittest.main()
