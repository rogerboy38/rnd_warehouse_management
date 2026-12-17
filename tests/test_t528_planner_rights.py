"""The Planner role (Planeacion) reads Sales Order and AMB Plan Work Order Defaults (owner's ruling, point 1), DB-free.

Frappe 16.17.5's REAL `setup_custom_perms`, `copy_perms`, `add_permission` and `update_custom_docperm` run (their
database reads and writes answered by an in-memory Custom DocPerm table, the standard rows read from the DocType
JSONs); the effective rights come from Frappe's REAL `get_role_permissions` on the rows `Meta.set_custom_permissions`
would use. Both cases: Custom DocPerm rows already in force, and none. Stubbed: `validate_permissions_for_doctype`
(it loads the DocType record; the rows here are plain read/write).

Run with `python -m pytest tests/test_t528_planner_rights.py` from the repository root.
"""

import configparser
import importlib
import json
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
APP = os.path.join(ROOT, "rnd_warehouse_management")

import frappe  # noqa: E402
import frappe.permissions as perms  # noqa: E402

from rnd_warehouse_management.rnd_warehouse_management import perm_rows  # noqa: E402

PATCH = importlib.import_module("rnd_warehouse_management.patches.v2_4.planner_read_rights")
ERP = "/home/frappe/frappe-bench/apps/erpnext/erpnext"
SO_JSON = ERP + "/selling/doctype/sales_order/sales_order.json"
PP_JSON = ERP + "/manufacturing/doctype/production_plan/production_plan.json"
MR_JSON = ERP + "/stock/doctype/material_request/material_request.json"  # TASKS-532 ruling 74
IG_JSON = ERP + "/setup/doctype/item_group/item_group.json"
PPA_JSON = (  # TASKS-534: the plant record W4 reads (amb_w_tds)
    "/home/frappe/frappe-bench/apps/amb_w_tds/amb_w_tds/amb_w_tds/doctype/production_plant_amb/production_plant_amb.json"
)
DEFAULTS_JSON = os.path.join(
    APP, "rnd_warehouse_management", "doctype", "amb_plan_work_order_defaults", "amb_plan_work_order_defaults.json"
)

FLAGS = perm_rows.FLAGS
CUSTOM_DOCPERM_JSON = "/home/frappe/frappe-bench/apps/frappe/frappe/core/doctype/custom_docperm/custom_docperm.json"
# what Document._set_defaults gives a Custom DocPerm saved without a flag: the DocType's REAL defaults (read 1, export 1)
REAL_DEFAULTS = {
    f["fieldname"]: int(f.get("default") or 0)
    for f in json.load(open(CUSTOM_DOCPERM_JSON))["fields"]
    if f["fieldtype"] == "Check"
}


def json_rows(path, doctype):
    rows = json.load(open(path))["permissions"]
    return [
        dict(
            {f: int(r.get(f) or 0) for f in FLAGS},
            role=r["role"],
            permlevel=int(r.get("permlevel") or 0),
            if_owner=int(r.get("if_owner") or 0),
            parent=doctype,
        )
        for r in rows
    ]


class PermSite:
    """DocPerm (standard, from the DocType JSONs) and Custom DocPerm, in memory; Frappe's real permission functions."""

    ROLES = {
        "Planeacion",
        "Sales User",
        "Sales Manager",
        "Maintenance User",
        "Accounts User",
        "Stock User",
        "System Manager",
        "Manufacturing Manager",
        "Manufacturing User",
        "Quality Manager",
        "Quality Engineer",
        "RND Manager",
        "System RND",
    }

    def __init__(self, custom=None):
        self.standard = {}
        if os.path.exists(SO_JSON):
            self.standard["Sales Order"] = json_rows(SO_JSON, "Sales Order")
        if os.path.exists(PP_JSON):
            self.standard["Production Plan"] = json_rows(PP_JSON, "Production Plan")
        for doctype, path in (
            ("Material Request", MR_JSON),
            ("Item Group", IG_JSON),
            ("Production Plant AMB", PPA_JSON),
        ):
            if os.path.exists(path):
                self.standard[doctype] = json_rows(path, doctype)
        self.standard["AMB Plan Work Order Defaults"] = json_rows(DEFAULTS_JSON, "AMB Plan Work Order Defaults")
        self.custom = {}
        self.n = 0
        self.defaults = {}
        for row in custom or []:
            self._add(dict(row))
        self.inserts = 0

    def _add(self, row):
        self.n += 1
        row.setdefault("name", f"cdp-{self.n}")
        for f in FLAGS:
            row[f] = int(row.get(f) or 0)
        row["permlevel"] = int(row.get("permlevel") or 0)
        row["if_owner"] = int(row.get("if_owner") or 0)
        self.custom[row["name"]] = row
        return row["name"]

    def match(self, r, filters):
        if isinstance(filters, str):  # by name
            return r.get("name") == filters
        for k, v in (filters or {}).items():
            if isinstance(v, list) and v[0] == "in":
                if r.get(k) not in v[1]:
                    return False
            elif r.get(k) != v:
                return False
        return True

    # --- frappe
    def exists(self, dt, filters=None):
        if dt == "DocType":
            return filters in self.standard
        if dt == "Role":
            return filters in self.ROLES
        if dt == "Custom DocPerm":
            if isinstance(filters, str):
                return filters in self.custom
            return any(self.match(r, filters) for r in self.custom.values())
        raise AssertionError(dt)

    def get_value(self, dt, filters, fields=None, as_dict=False, **k):
        if dt == "DefaultValue":  # perm_rows.stored_default: the stored global default, read from the database
            assert filters["parent"] == "__default" and fields == "defvalue", (filters, fields)
            return self.defaults.get(filters["defkey"])
        assert dt == "Custom DocPerm"
        found = [r for r in self.custom.values() if self.match(r, filters)]
        if not found:
            return None
        r = found[0]
        if fields is None:
            return r["name"]
        if isinstance(fields, (list, tuple)):
            return frappe._dict({f: r.get(f) for f in fields}) if as_dict else tuple(r.get(f) for f in fields)
        return r.get(fields)

    def get_all(self, dt, filters=None, fields=None, pluck=None, **k):
        src = self.custom.values() if dt == "Custom DocPerm" else [r for rows in self.standard.values() for r in rows]
        rows = [frappe._dict(r) for r in src if self.match(r, filters)]
        return [r[pluck] for r in rows] if pluck else rows

    def new_doc(self, dt):
        assert dt == "Custom DocPerm"
        return self.Doc(self, {})

    class Doc(frappe._dict):
        def __init__(self, site, data):
            super().__init__(data)
            self["_site"] = site

        def update(self, d):
            for k, v in dict(d).items():
                if k not in ("name", "doctype") or k == "name" and "name" not in self:
                    self[k] = v
            return self

        def insert(self, ignore_permissions=False):
            site = self["_site"]
            data = {k: v for k, v in self.items() if not k.startswith("_") and k not in ("__islocal", "doctype")}
            data.pop("name", None)
            for f, v in REAL_DEFAULTS.items():  # Document._set_defaults
                if data.get(f) is None:
                    data[f] = v
            self["name"] = site._add(data)
            site.inserts += 1
            return self

        def save(self, ignore_permissions=False):
            site = self["_site"]
            if self.get("__islocal") or not self.get("name"):
                return self.insert()
            data = {k: v for k, v in self.items() if not k.startswith("_") and k != "doctype"}
            site.custom[self["name"]].update(data)
            return self

    def get_doc(self, *args, **kwargs):
        if isinstance(args[0], dict):
            return self.Doc(self, args[0])
        assert args[0] == "Custom DocPerm"
        return self.Doc(self, dict(self.custom[args[1]]))

    def delete_doc(self, dt, name, **k):
        del self.custom[name]

    def effective(self, doctype, role):
        """Frappe's real `get_role_permissions` on the rows Meta.set_custom_permissions would use."""
        custom = [frappe._dict(r) for r in self.custom.values() if r["parent"] == doctype]
        rows = custom or [frappe._dict(r) for r in self.standard[doctype]]
        frappe.local.role_permissions = {}
        user = f"u-{role}"
        with (
            mock.patch.object(frappe, "get_roles", return_value=[role, "All", "Guest"]),
            mock.patch.object(perms, "get_doctype_ptype_map", return_value={}),
        ):
            got = perms.get_role_permissions(frappe._dict(name=doctype, permissions=rows), user)
        return {f for f in FLAGS if got.get(f)}

    def __enter__(self):
        db = mock.MagicMock()
        db.exists.side_effect = self.exists
        db.get_value.side_effect = self.get_value
        db.get_default.side_effect = lambda key: self.defaults.get(key)
        db.set_default.side_effect = lambda key, value: self.defaults.__setitem__(key, value)
        self.saved_local = (getattr(frappe.local, "role_permissions", None), getattr(frappe.local, "flags", None))
        frappe.local.flags = frappe._dict()
        self.patchers = [
            mock.patch.object(frappe, "db", db),
            mock.patch.object(frappe, "get_all", side_effect=self.get_all),
            mock.patch.object(frappe, "new_doc", side_effect=self.new_doc),
            mock.patch.object(frappe, "get_doc", side_effect=self.get_doc),
            mock.patch.object(frappe, "delete_doc", side_effect=self.delete_doc),
            mock.patch.object(frappe, "clear_cache", lambda **k: None),
            mock.patch.object(frappe, "msgprint", lambda *a, **k: None),
            mock.patch("frappe.cache_manager.clear_defaults_cache", lambda user=None: None),
            mock.patch(
                "frappe.defaults.clear_default", side_effect=lambda key=None, parent=None: self.defaults.pop(key, None)
            ),
            # loads the DocType record and checks the rule set; it needs a site (the rows here are plain read/write)
            mock.patch("frappe.core.doctype.doctype.doctype.validate_permissions_for_doctype", lambda *a, **k: None),
        ]
        for p in self.patchers:
            p.start()
        return self

    def __exit__(self, *exc):
        for p in reversed(self.patchers):
            p.stop()
        frappe.local.role_permissions, frappe.local.flags = self.saved_local
        return False

    def exact(self, doctype, role):
        """The level-0, if-owner-off rows of `role`: every flag."""
        return [
            {f: r[f] for f in ("permlevel", "if_owner", *FLAGS)}
            for r in self.custom.values()
            if r["parent"] == doctype and r["role"] == role and r["permlevel"] == 0 and r["if_owner"] == 0
        ]

    def rows(self, doctype):
        return sorted(
            (r["role"], r["permlevel"], r["if_owner"], tuple(f for f in FLAGS if r[f]))
            for r in self.custom.values()
            if r["parent"] == doctype
        )


QUIET = dict(say=lambda text: None)
SO_CUSTOM = [  # a site where Sales Order already runs on Custom DocPerm rows (shapes as a site holds them)
    dict(parent="Sales Order", role="Sales User", read=1, write=1, create=1, submit=1),
    dict(parent="Sales Order", role="Sales Manager", read=1, write=1, create=1, submit=1, cancel=1),
    dict(parent="Sales Order", role="Stock User", read=1),
]


@unittest.skipUnless(os.path.exists(SO_JSON), "the bench's ERPNext source is not here")
class TestPlannerReadsTheTwoDocTypes(unittest.TestCase):
    def test_no_custom_rows_today_the_standard_rows_are_kept_and_one_read_row_added(self):
        for doctype in PATCH.DOCTYPES:
            with self.subTest(doctype=doctype), PermSite() as site, mock.patch.object(PATCH, "say", lambda t: None):
                standard_roles = {r["role"] for r in site.standard[doctype]}
                before = {role: site.effective(doctype, role) for role in standard_roles}
                self.assertEqual(site.effective(doctype, "Planeacion"), set())
                PATCH.execute()
                self.assertEqual(
                    {role: site.effective(doctype, role) for role in standard_roles}, before
                )  # nobody lost
                self.assertEqual(site.effective(doctype, "Planeacion"), {"read"})  # read only
                ours = [r for r in site.custom.values() if r["parent"] == doctype and r["role"] == "Planeacion"]
                self.assertEqual(
                    [(r["permlevel"], r["if_owner"], tuple(f for f in FLAGS if r[f])) for r in ours],
                    [(0, 0, ("read",))],
                )
                self.assertEqual(
                    len([r for r in site.custom.values() if r["parent"] == doctype]), len(site.standard[doctype]) + 1
                )

    def test_the_two_doctypes_and_read_only(self):
        self.assertEqual(PATCH.DOCTYPES, ("Sales Order", "AMB Plan Work Order Defaults"))
        with PermSite(SO_CUSTOM) as site, mock.patch.object(PATCH, "say", lambda t: None):
            PATCH.execute()
            self.assertEqual(site.effective("Sales Order", "Planeacion"), {"read"})
            self.assertEqual(site.effective("AMB Plan Work Order Defaults", "Planeacion"), {"read"})
            self.assertEqual(
                site.effective("AMB Plan Work Order Defaults", "Manufacturing Manager"), {"read", "write", "create"}
            )

    def test_custom_rows_in_force_nothing_copied_one_row_added_the_rest_unchanged(self):
        with PermSite(SO_CUSTOM) as site, mock.patch.object(PATCH, "say", lambda t: None):
            before = site.rows("Sales Order")
            PATCH.execute()
            after = site.rows("Sales Order")
            self.assertEqual(sorted(set(after) - set(before)), [("Planeacion", 0, 0, ("read",))])
            self.assertEqual(len(after), len(before) + 1)
            self.assertEqual(site.effective("Sales Order", "Sales User"), {"read", "write", "create", "submit"})

    def test_idempotent_and_an_existing_planner_row_is_left_as_it_is(self):
        mine = dict(parent="Sales Order", role="Planeacion", read=1, report=1, print=1)
        with PermSite([*SO_CUSTOM, mine]) as site, mock.patch.object(PATCH, "say", lambda t: None):
            PATCH.execute()
            once = site.rows("Sales Order")
            PATCH.execute()
            self.assertEqual(site.rows("Sales Order"), once)
            self.assertIn(("Planeacion", 0, 0, ("read", "report", "print")), once)
            self.assertEqual(len([r for r in once if r[0] == "Planeacion"]), 1)

    def test_the_planner_rows_are_exactly_read_every_other_flag_0(self):
        for custom in ([], SO_CUSTOM):
            with self.subTest(custom=bool(custom)), PermSite(custom) as site:
                with mock.patch.object(PATCH, "say", lambda t: None):
                    PATCH.execute()
                for doctype in PATCH.DOCTYPES:
                    self.assertEqual(
                        site.exact(doctype, "Planeacion"),
                        [dict({f: 0 for f in FLAGS}, permlevel=0, if_owner=0, read=1)],
                    )
                    self.assertEqual(site.effective(doctype, "Planeacion"), {"read"})

    def test_the_harness_has_the_real_defaults_add_permission_alone_gives_export(self):
        # why the flags are set exactly: Frappe's add_permission on its own makes a row with read AND export
        self.assertEqual((REAL_DEFAULTS["read"], REAL_DEFAULTS["export"]), (1, 1))
        with PermSite(SO_CUSTOM) as site:
            perms.add_permission("Sales Order", "Planeacion", 0, "read")
            self.assertEqual(site.effective("Sales Order", "Planeacion"), {"read", "export"})

    def test_r22_an_existing_planner_row_without_read_gets_read_and_keeps_its_flags(self):
        mine = dict(parent="Sales Order", role="Planeacion", read=0, report=1, print=1)
        with PermSite([*SO_CUSTOM, mine]) as site, mock.patch.object(PATCH, "say", lambda t: None):
            PATCH.execute()
            self.assertEqual(
                site.exact("Sales Order", "Planeacion"),
                [dict({f: 0 for f in FLAGS}, permlevel=0, if_owner=0, read=1, report=1, print=1)],
            )
            PATCH.execute()  # idempotent
            self.assertEqual(len(site.exact("Sales Order", "Planeacion")), 1)
            PATCH.rollback()  # the read it added is taken back; the row and its own flags stay
            self.assertEqual(
                site.exact("Sales Order", "Planeacion"),
                [dict({f: 0 for f in FLAGS}, permlevel=0, if_owner=0, report=1, print=1)],
            )

    def test_rollback_removes_exactly_what_it_added(self):
        with PermSite(SO_CUSTOM) as site, mock.patch.object(PATCH, "say", lambda t: None):
            before = site.rows("Sales Order")
            PATCH.execute()
            PATCH.rollback()
            self.assertEqual(site.rows("Sales Order"), before)
            self.assertEqual(site.rows("AMB Plan Work Order Defaults"), [])  # the copy, untouched, went too
            self.assertEqual(site.defaults, {})

    def test_rollback_keeps_the_copy_when_a_person_added_a_row_since(self):
        with PermSite() as site, mock.patch.object(PATCH, "say", lambda t: None):
            PATCH.execute()
            site._add(dict(parent="Sales Order", role="Accounts User", read=1, report=1))
            PATCH.rollback()
            self.assertNotIn("Planeacion", {r[0] for r in site.rows("Sales Order")})
            self.assertIn(("Accounts User", 0, 0, ("read", "report")), site.rows("Sales Order"))
            self.assertEqual(len(site.rows("Sales Order")), len(site.standard["Sales Order"]) + 1)

    def test_the_patch_is_listed_after_the_model_sync(self):
        parser = configparser.ConfigParser(allow_no_value=True, delimiters="\n")
        parser.optionxform = str
        parser.read(os.path.join(APP, "patches.txt"))
        self.assertIn("rnd_warehouse_management.patches.v2_4.planner_read_rights", list(parser["post_model_sync"]))
        self.assertEqual(PATCH.PATCH_NAME, "rnd_warehouse_management.patches.v2_4.planner_read_rights")


if __name__ == "__main__":
    unittest.main()
