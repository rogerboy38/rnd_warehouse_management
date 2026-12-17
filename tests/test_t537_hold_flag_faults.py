"""TASKS-537 item 6: `hold_flag_permlevel` reads its record from the database (`perm_rows.stored_default`) and its
`execute` / `rollback` roll back and drop the cached defaults on a fault (`perm_rows.undo_on_fault`), as the other
patches since TASKS-534. Faults injected after every write, on test_t534_ghost_rights' transactional site (the defaults
cache survives a rollback; Frappe's REAL `setup_custom_perms` and Custom DocPerm insert), Warehouse's standard rows
read from ERPNext's DocType JSON.

Run with `python -m pytest tests/test_t537_hold_flag_faults.py` from the repository root.
"""

import importlib
import json
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import frappe  # noqa: E402
from test_t528_planner_rights import ERP, json_rows  # noqa: E402
from test_t534_ghost_rights import GhostSite, run_with_fault  # noqa: E402

P = importlib.import_module("rnd_warehouse_management.patches.v2_4.hold_flag_permlevel")
WH_JSON = ERP + "/stock/doctype/warehouse/warehouse.json"
FIELD = {
    "doctype": "Custom Field",
    "name": "Warehouse-custom_qc_hold",
    "dt": "Warehouse",
    "fieldname": "custom_qc_hold",
    "permlevel": 1,
}
SHADOW = [  # a site whose Warehouse already runs on Custom DocPerm rows (TEST and prod do)
    dict(parent="Warehouse", role="Stock User", read=1),
    dict(parent="Warehouse", role="Planeacion", read=1),
    dict(parent="Warehouse", role="Quality Manager", read=1),
]


def make(custom=None):
    def site():
        s = GhostSite(records=(FIELD,), custom=custom)
        s.perm.standard["Warehouse"] = json_rows(WH_JSON, "Warehouse")
        s.perm.ROLES = s.perm.ROLES | {"Item Manager", "Purchase User"}
        return s

    return site


def quiet():
    return mock.patch.object(P, "_say", lambda text: None)


def level1(site):
    return sorted(
        (r["role"], r["read"], r["write"])
        for r in site.perm.custom.values()
        if r["parent"] == "Warehouse" and r["permlevel"] == 1
    )


@unittest.skipUnless(os.path.exists(WH_JSON), "the bench's ERPNext source is not here")
class TestTheHoldFlagPatchUnderAFault(unittest.TestCase):
    def check(self, make_site, prepare, command, after):
        site = make_site()
        with site, quiet():
            prepare(site)
            site.commit()
            site.writes = []
            command()
            total = len(site.writes)
        self.assertGreater(total, 2)
        for k in range(1, total + 1):
            with self.subTest(cut_after_write=k, of=total):
                with quiet():
                    site, before, raised = run_with_fault(make_site, prepare, command, k)
                self.assertTrue(raised)
                with site, quiet():
                    self.assertEqual(site.state(), before)  # the rollback undid every write
                    self.assertEqual(frappe.db.get_default(P.STATE_KEY), site.stored.get(P.STATE_KEY))  # no ghost
                    after(site)

    def test_execute_cut_at_every_write_then_the_next_run_is_exact(self):
        for custom in (None, SHADOW):

            def after(site):
                P.execute()
                record = json.loads(site.stored[P.STATE_KEY])
                self.assertTrue(all(n in site.perm.custom for n in record["added"]), record)
                self.assertEqual(
                    sorted(site.perm.custom[n]["role"] for n in record["added"]),
                    sorted(r for r, _rd, _w in level1(site)),
                )  # the record names exactly the level-1 rows that exist, none twice
                self.assertIn(("Quality Manager", 1, 1), level1(site))
                self.assertIn(("System Manager", 1, 1), level1(site))

            with self.subTest(shadow=bool(custom)):
                self.check(make(custom), lambda site: None, P.execute, after)

    def test_rollback_cut_at_every_write_then_the_next_run_takes_everything_back(self):
        for custom in (None, SHADOW):

            def after(site, custom=custom):
                self.assertTrue(level1(site))  # the patch's rows are still there, recorded
                P.rollback()
                self.assertEqual(level1(site), [])
                self.assertNotIn(P.STATE_KEY, site.stored)
                if custom is None:  # the copy it made goes too: back on the standard rows
                    self.assertEqual([r for r in site.perm.custom.values() if r["parent"] == "Warehouse"], [])

            with self.subTest(shadow=bool(custom)):
                self.check(make(custom), lambda site: P.execute(), P.rollback, after)

    def test_a_stale_cache_does_not_drive_it(self):
        """The record in the cache but not in the database (a rollback the patch never saw): execute writes a new
        record of what exists, and rollback with nothing stored removes no row."""
        site = make()()
        with site, quiet():
            P.execute()
            frappe.db.get_default(P.STATE_KEY)
            site.rollback()
            self.assertIsNotNone(frappe.db.get_default(P.STATE_KEY))  # the ghost
            self.assertEqual(level1(site), [])
            P.rollback()  # nothing stored: nothing removed, says so
            self.assertEqual([r for r in site.perm.custom.values()], [])
            P.execute()
            record = json.loads(site.stored[P.STATE_KEY])
            self.assertEqual(
                sorted(site.perm.custom[n]["role"] for n in record["added"]), sorted(r for r, _a, _b in level1(site))
            )

    def test_both_are_guarded_and_neither_reads_the_cache(self):
        self.assertTrue(hasattr(P.execute, "__wrapped__") and hasattr(P.rollback, "__wrapped__"))
        site = make()()
        with site, quiet():
            P.execute()
            P.rollback()
            frappe.db.get_default.assert_not_called()


if __name__ == "__main__":
    unittest.main()
