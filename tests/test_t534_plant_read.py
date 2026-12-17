"""TASKS-534, the owner's "Add the read": Planeacion READS Production Plant AMB (amb_w_tds), read only, by its own
add-only patch `planner_read_rights_3`, the same way as `planner_read_rights_2`. On test_t528_planner_rights'
in-memory site: Frappe 16.17.5's REAL `setup_custom_perms`, `add_permission`, `update_custom_docperm` on a Custom
DocPerm table with the real defaults; the standard rows read from amb_w_tds' DocType JSON on the bench's tree.

Run with `python -m pytest tests/test_t534_plant_read.py` from the repository root.
"""

import configparser
import importlib
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import frappe  # noqa: E402
from test_t528_planner_rights import APP, FLAGS, IG_JSON, MR_JSON, PPA_JSON, PermSite  # noqa: E402

PATCH1 = importlib.import_module("rnd_warehouse_management.patches.v2_4.planner_read_rights")
PATCH2 = importlib.import_module("rnd_warehouse_management.patches.v2_4.planner_read_rights_2")
PATCH3 = importlib.import_module("rnd_warehouse_management.patches.v2_4.planner_read_rights_3")
PLANT = "Production Plant AMB"
# amb_w_tds' production_plant_amb.json (bench tree): four roles, each read write create delete report export print
# email share at level 0
STANDARD_ROLES = ["Manufacturing Manager", "RND Manager", "System Manager", "System RND"]
FULL = ("read", "write", "create", "delete", "report", "export", "print", "email", "share")


def exactly(**on):
    return [dict({f: 0 for f in FLAGS}, permlevel=0, if_owner=0, **on)]


def quiet():
    return mock.patch.object(PATCH3, "say", lambda t: None)


@unittest.skipUnless(os.path.exists(PPA_JSON), "the bench's amb_w_tds source is not here")
class TestPlannerReadsTheProductionPlant(unittest.TestCase):
    def test_the_doctype_its_record_and_the_standard_rows_it_starts_from(self):
        self.assertEqual(PATCH3.DOCTYPES, (PLANT,))
        self.assertEqual(PATCH3.KEY, "rnd_planner_read_docperms_3")
        self.assertEqual(len({PATCH1.KEY, PATCH2.KEY, PATCH3.KEY}), 3)
        site = PermSite()
        self.assertEqual(sorted(r["role"] for r in site.standard[PLANT]), STANDARD_ROLES)
        for r in site.standard[PLANT]:
            self.assertEqual(tuple(f for f in FLAGS if r[f]), tuple(f for f in FLAGS if f in FULL))
        self.assertEqual(site.effective(PLANT, "Planeacion"), set())  # today: no read

    def test_no_custom_rows_today_the_standard_rows_are_copied_and_planeacion_gets_exactly_read(self):
        with PermSite() as site, quiet():
            before = {role: site.effective(PLANT, role) for role in STANDARD_ROLES}
            PATCH3.execute()
            self.assertEqual(site.exact(PLANT, "Planeacion"), exactly(read=1))
            self.assertEqual(site.effective(PLANT, "Planeacion"), {"read"})
            self.assertEqual({role: site.effective(PLANT, role) for role in STANDARD_ROLES}, before)  # nobody loses
            self.assertEqual(
                site.rows(PLANT),
                sorted(
                    [(role, 0, 0, tuple(f for f in FLAGS if f in FULL)) for role in STANDARD_ROLES]
                    + [("Planeacion", 0, 0, ("read",))]
                ),
            )

    def test_custom_rows_in_force_only_one_row_is_added(self):
        custom = [
            dict(parent=PLANT, role="System Manager", read=1, write=1, create=1, delete=1),
            dict(parent=PLANT, role="Manufacturing Manager", read=1),
        ]
        with PermSite(custom) as site, quiet():
            other = site.rows(PLANT)
            PATCH3.execute()
            self.assertEqual(sorted(set(site.rows(PLANT)) - set(other)), [("Planeacion", 0, 0, ("read",))])
            self.assertTrue(set(other) <= set(site.rows(PLANT)))
            self.assertEqual(site.exact(PLANT, "Planeacion"), exactly(read=1))

    def test_idempotent_add_only_and_rollback_removes_only_its_own(self):
        mine = dict(parent=PLANT, role="Planeacion", read=0, print=1)
        with (
            PermSite([mine]) as site,
            quiet(),
            mock.patch.object(PATCH1, "say", lambda t: None),
            mock.patch.object(PATCH2, "say", lambda t: None),
        ):
            PATCH1.execute()
            if os.path.exists(MR_JSON) and os.path.exists(IG_JSON):
                PATCH2.execute()
            PATCH3.execute()
            once = {dt: site.rows(dt) for dt in site.standard}
            PATCH3.execute()
            self.assertEqual({dt: site.rows(dt) for dt in once}, once)
            self.assertEqual(site.exact(PLANT, "Planeacion"), exactly(read=1, print=1))  # her row: read added only
            with mock.patch.object(frappe.db, "delete") as delete:
                PATCH3.rollback()
            delete.assert_called_once_with("Patch Log", {"patch": PATCH3.PATCH_NAME})
            self.assertEqual(site.exact(PLANT, "Planeacion"), exactly(print=1))
            self.assertNotIn(PATCH3.KEY, site.defaults)
            for dt in PATCH1.DOCTYPES:  # the other patches' rows and records stay
                self.assertEqual(site.exact(dt, "Planeacion"), exactly(read=1))
            self.assertIn(PATCH1.KEY, site.defaults)
            if os.path.exists(MR_JSON) and os.path.exists(IG_JSON):
                self.assertIn(PATCH2.KEY, site.defaults)
                for dt in PATCH2.DOCTYPES:
                    self.assertEqual(site.exact(dt, "Planeacion"), exactly(read=1))

    def test_rollback_after_a_fresh_copy_puts_the_plant_back_on_its_standard_rows(self):
        with PermSite() as site, quiet(), mock.patch.object(frappe.db, "delete"):
            PATCH3.execute()
            PATCH3.rollback()
            self.assertEqual(site.rows(PLANT), [])
            self.assertEqual(site.effective(PLANT, "Planeacion"), set())

    def test_a_site_without_amb_w_tds_is_left_as_it_is(self):
        with PermSite() as site, quiet():
            del site.standard[PLANT]
            self.assertEqual(PATCH3.execute(), [])
            self.assertEqual(site.custom, {})

    def test_after_planner_read_rights_2_in_post_model_sync(self):
        parser = configparser.ConfigParser(allow_no_value=True, delimiters="\n")
        parser.optionxform = str
        parser.read(os.path.join(APP, "patches.txt"))
        lines = list(parser["post_model_sync"])
        self.assertEqual(lines.index(PATCH3.PATCH_NAME), lines.index(PATCH2.PATCH_NAME) + 1)
        self.assertEqual(PATCH3.PATCH_NAME, "rnd_warehouse_management.patches.v2_4.planner_read_rights_3")

    def test_both_commands_are_guarded(self):
        for fn in (PATCH3.execute, PATCH3.rollback):
            self.assertTrue(hasattr(fn, "__wrapped__"), fn)


if __name__ == "__main__":
    unittest.main()
