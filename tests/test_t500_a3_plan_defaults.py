"""TASKS-500 item A3, DB-free: the plant defaults of a Work Order made by a Production Plan.

1. Where it runs. The installed ERPNext's `ProductionPlan.create_work_order` sets `ignore_validate` and
   `ignore_mandatory` and calls `insert()`; Frappe's REAL `Document.insert` (its DB, permission and naming steps
   stubbed, its event sequence and hook composer real) then runs `before_insert`, `before_validate`, `after_insert`,
   `on_update`, `on_change` and skips `validate` and `before_save`; through this app's hooks.py the plan-defaults
   hooks are reached and this app's Work Order `before_save` is not.
2. What it does: `apply_plant_defaults` with an in-memory site.
Run with `python -m pytest tests/test_t500_a3_plan_defaults.py` from the repository root.
"""

import ast
import importlib
import os
import sys
import unittest
from unittest import mock

import frappe

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from rnd_warehouse_management.rnd_warehouse_management import plan_defaults as pd  # noqa: E402
from rnd_warehouse_management.rnd_warehouse_management.doctype.amb_plan_work_order_defaults import (  # noqa: E402
    amb_plan_work_order_defaults as settings_mod,
)

hooks = importlib.import_module("rnd_warehouse_management.hooks")
PLAN_FILE = "/home/frappe/frappe-bench/apps/erpnext/erpnext/manufacturing/doctype/production_plan/production_plan.py"
PKG = os.path.join(ROOT, "rnd_warehouse_management", "rnd_warehouse_management")


def handlers(doctype, event):
    paths = hooks.doc_events.get(doctype, {}).get(event, [])
    return paths if isinstance(paths, list) else [paths]


# ---------------------------------------------------------------------------------------------------------------
# 1. Where it runs
# ---------------------------------------------------------------------------------------------------------------


@unittest.skipUnless(os.path.exists(PLAN_FILE), "the bench's ERPNext source is not here")
class TestThePlanInsertsWithValidationSkipped(unittest.TestCase):
    def test_create_work_order_sets_both_flags_then_inserts(self):
        tree = ast.parse(open(PLAN_FILE).read())
        (fn,) = [
            n
            for c in ast.walk(tree)
            if isinstance(c, ast.ClassDef) and c.name == "ProductionPlan"
            for n in c.body
            if isinstance(n, ast.FunctionDef) and n.name == "create_work_order"
        ]
        src = ast.unparse(fn)
        flags_at = src.index("wo.flags.ignore_validate = True")
        self.assertLess(src.index("wo.flags.ignore_mandatory = True"), src.index("wo.insert()"))
        self.assertLess(flags_at, src.index("wo.insert()"))
        self.assertNotIn("ignore_permissions", src)  # the plan inserts under the user's own create right


class Probe(frappe.model.document.Document):
    """A Work Order for Frappe's real insert: no meta, no DB."""

    def __init__(self, ignore_validate):
        self.__dict__.update(
            doctype="Work Order",
            name="WO-9999",
            production_plan="PP-9999",
            flags=frappe._dict(ignore_validate=ignore_validate, ignore_mandatory=True),
            _action="save",
            meta=frappe._dict(issingle=0, is_virtual=0, track_seen=0),
            _table_fieldnames=(),
        )


class TestFrappeRunsTheseEvents(unittest.TestCase):
    """Frappe's own `Document.insert`, `run_before_save_methods`, `run_post_save_methods`, `run_method` and hook
    composer; only the steps that need a site are stubbed."""

    STUBBED = (
        "_set_defaults",
        "set_user_and_timestamp",
        "set_docstatus",
        "check_permission",
        "check_if_latest",
        "_validate_links",
        "set_new_name",
        "set_parent_in_children",
        "validate_higher_perm_levels",
        "_validate",
        "db_insert",
        "reset_computed_child_tables",
        "clear_cache",
        "notify_update",
        "save_version",
        "reset_seen",
        "set_title_field",
        "run_notifications",
    )

    def insert(self, ignore_validate, doc_events):
        calls = []

        def spy(path):
            def handler(doc, method, *a, **k):
                calls.append((method, path))

            return handler

        doc = Probe(ignore_validate)
        patches = [
            mock.patch.object(frappe.model.document.Document, n, lambda self, *a, **k: None) for n in self.STUBBED
        ]
        patches += [
            mock.patch.object(frappe.model.document.Document, "get_all_children", lambda self, *a, **k: []),
            mock.patch.object(frappe.model.document, "relink_mismatched_files", lambda doc: None),
            mock.patch.object(frappe.model.document, "update_global_search", lambda doc: None),
            mock.patch.object(frappe.model.document, "run_webhooks", lambda doc, method: None),
            mock.patch.object(frappe.model.document, "run_server_script_for_doc_event", lambda doc, method: None),
            mock.patch.object(frappe, "get_doc_hooks", return_value=doc_events),
            mock.patch.object(frappe, "get_attr", side_effect=spy),
            mock.patch.object(frappe, "db", mock.MagicMock(_disable_transaction_control=0)),
        ]
        had_flags = hasattr(frappe.local, "flags")
        old_flags = getattr(frappe.local, "flags", None)
        # in_install: skips only the "follow created documents" read at the end of insert (it needs a site)
        frappe.local.flags = frappe._dict(currently_saving=[], in_install=True)
        for p in patches:
            p.start()
        try:
            frappe.model.document.Document.insert(doc)
        finally:
            for p in reversed(patches):
                p.stop()
            if had_flags:
                frappe.local.flags = old_flags
            else:
                del frappe.local.flags
        return calls

    @staticmethod
    def as_frappe_reads(doc_events):
        """frappe.get_doc_hooks() gives every event a list of handler paths."""
        return {
            dt: {ev: (p if isinstance(p, list) else [p]) for ev, p in events.items()}
            for dt, events in doc_events.items()
        }

    EVERY = {
        "Work Order": {
            e: [f"spy.{e}"]
            for e in (
                "before_insert",
                "before_validate",
                "validate",
                "before_save",
                "after_insert",
                "on_update",
                "on_change",
            )
        }
    }

    def test_with_ignore_validate(self):
        events = [m for m, _p in self.insert(True, self.EVERY)]
        self.assertEqual(events, ["before_insert", "before_validate", "after_insert", "on_update", "on_change"])

    def test_positive_control_without_the_flag_validate_and_before_save_run(self):
        events = [m for m, _p in self.insert(False, self.EVERY)]
        self.assertEqual(
            events,
            ["before_insert", "before_validate", "validate", "before_save", "after_insert", "on_update", "on_change"],
        )

    def test_through_this_apps_hooks_the_plan_hooks_run_and_before_save_does_not(self):
        calls = self.insert(True, self.as_frappe_reads(hooks.doc_events))
        paths = [p for _m, p in calls]
        self.assertIn("rnd_warehouse_management.rnd_warehouse_management.plan_defaults.before_insert", paths)
        self.assertIn("rnd_warehouse_management.rnd_warehouse_management.plan_defaults.after_insert", paths)
        self.assertNotIn("rnd_warehouse_management.rnd_warehouse_management.work_order.before_save", paths)
        self.assertIn(
            "rnd_warehouse_management.rnd_warehouse_management.work_order.before_save",
            [p for _m, p in self.insert(False, self.as_frappe_reads(hooks.doc_events))],
        )


class TestHooksPy(unittest.TestCase):
    def test_before_insert_keeps_the_amend_hook_first_and_adds_the_plan_hook(self):
        self.assertEqual(
            handlers("Work Order", "before_insert"),
            [
                "rnd_warehouse_management.rnd_warehouse_management.workflow_utils.reset_workflow_state_on_amend",
                "rnd_warehouse_management.rnd_warehouse_management.plan_defaults.before_insert",
            ],
        )
        self.assertEqual(
            handlers("Work Order", "after_insert"),
            ["rnd_warehouse_management.rnd_warehouse_management.plan_defaults.after_insert"],
        )

    def test_the_contract_for_a4(self):
        import inspect

        mod = importlib.import_module("rnd_warehouse_management.rnd_warehouse_management.plan_defaults")
        self.assertEqual(list(inspect.signature(mod.apply_plant_defaults).parameters), ["work_order", "reason"])


# ---------------------------------------------------------------------------------------------------------------
# 2. What it does
# ---------------------------------------------------------------------------------------------------------------


class WO(dict):
    """A Work Order as the hook sees it."""

    def __init__(self, new=True, ignore_validate=True, **values):
        base = dict(
            production_item="ITEM-MIX",
            company="CO",
            production_plan="PP-1",
            source_warehouse="FG-DEFAULT",
            wip_warehouse="WIP-DEFAULT",
            fg_warehouse="FG-DEFAULT",
            skip_transfer=0,
            project=None,
            production_plant_amb=None,
            required_items=[frappe._dict(source_warehouse="FG-DEFAULT"), frappe._dict(source_warehouse="OTHER")],
            operations=[frappe._dict(skip_material_transfer=0)],
        )
        base.update(values)
        super().__init__(base)
        self._new = new
        self.flags = frappe._dict(ignore_validate=ignore_validate)
        self.add_comment = mock.MagicMock()

    def __getattr__(self, k):
        if k in self:
            return self[k]
        raise AttributeError(k)

    def set(self, k, v):
        self[k] = v

    def is_new(self):
        return self._new


def row(plant_code="Mix", **kw):
    r = dict.fromkeys(pd.ROW_FIELDS)
    r.update(
        plant_code=plant_code,
        production_plant="PLANT-1",
        source_warehouse="MIX-SRC",
        wip_warehouse="MIX-WIP",
        fg_warehouse="MIX-FG",
        skip_material_transfer=0,
    )
    r.update(kw)
    return frappe._dict(r)


class Site:
    def __init__(
        self, rows=(), items=None, wo_has_plant=True, item_has_plant=True, plans=None, orders=None, companies=None
    ):
        self.rows = list(rows)
        self.items = items if items is not None else {"ITEM-MIX": {"item_group": "Powders", pd.ITEM_PLANT_FIELD: "Mix"}}
        self.wo_has_plant, self.item_has_plant = wo_has_plant, item_has_plant
        self.plans = plans or {"PP-1": "PROJ-PLAN"}
        self.orders = orders or {}
        self.companies = companies or {}

    def frappe(self):
        f = mock.MagicMock()
        f.session.user = "planner@example.invalid"
        f.db.exists.return_value = True
        f.get_all.side_effect = lambda dt, **k: [frappe._dict(r) for r in self.rows]

        def get_meta(dt):
            m = mock.MagicMock()
            m.has_field.side_effect = lambda fn: (
                self.wo_has_plant if dt == "Work Order" else self.item_has_plant if dt == "Item" else True
            )
            return m

        f.get_meta.side_effect = get_meta

        def get_value(dt, name, field=None, as_dict=False):
            if dt == "Item":
                v = self.items.get(name)
                return None if v is None else {k: v.get(k) for k in field}
            if dt == "Production Plan":
                return self.plans.get(name)
            if dt == "Sales Order":
                return self.orders.get(name)
            if dt == "Warehouse":
                return self.companies.get(name, "CO")
            raise AssertionError((dt, name, field))

        f.db.get_value.side_effect = get_value
        return f

    def run(self, wo, fn=None):
        f = self.frappe()
        with (
            mock.patch.object(pd, "frappe", f),
            mock.patch.object(pd, "_", lambda x: x),
            mock.patch.object(
                pd, "_company_defaults", lambda company: {"wip_warehouse": "WIP-DEFAULT", "fg_warehouse": "FG-DEFAULT"}
            ),
        ):
            out = (fn or pd.before_insert)(wo, "before_insert")
            pd.after_insert(wo, "after_insert")
        return out

    def apply(self, wo, reason="test"):
        f = self.frappe()
        with (
            mock.patch.object(pd, "frappe", f),
            mock.patch.object(pd, "_", lambda x: x),
            mock.patch.object(
                pd, "_company_defaults", lambda company: {"wip_warehouse": "WIP-DEFAULT", "fg_warehouse": "FG-DEFAULT"}
            ),
        ):
            return pd.apply_plant_defaults(wo, reason)


def comment(wo):
    assert wo.add_comment.call_count == 1, wo.add_comment.call_args_list
    kind, text = wo.add_comment.call_args[0]
    assert kind == "Info"
    return text


class TestOff(unittest.TestCase):
    def test_an_empty_table_changes_nothing_and_writes_nothing(self):
        wo = WO()
        before = dict(wo)
        self.assertEqual(Site(rows=()).run(wo), [])
        self.assertEqual(dict(wo), before)
        wo.add_comment.assert_not_called()

    def test_an_empty_table_even_for_an_item_with_no_plant_code(self):
        wo = WO(production_item="ITEM-A")
        self.assertEqual(Site(rows=(), items={"ITEM-A": {"item_group": "Powders"}}).run(wo), [])
        wo.add_comment.assert_not_called()

    def test_the_settings_doctype_not_installed_yet(self):
        f = Site().frappe()
        f.db.exists.return_value = False
        with mock.patch.object(pd, "frappe", f):
            self.assertEqual(pd.plant_rows(), [])
        f.get_all.assert_not_called()

    def test_a_manual_order_and_a_later_save_are_not_touched(self):
        site = Site(rows=[row()])
        manual = WO(ignore_validate=False)
        self.assertIsNone(site.run(manual))
        self.assertEqual(manual.fg_warehouse, "FG-DEFAULT")
        no_plan = WO(production_plan=None)
        self.assertIsNone(site.run(no_plan))
        manual.add_comment.assert_not_called()
        no_plan.add_comment.assert_not_called()


class TestAPlanMadeOrder(unittest.TestCase):
    def test_plant_project_and_warehouses_from_the_row(self):
        wo = WO()
        got = Site(rows=[row()]).run(wo)
        self.assertEqual(got, ["project", "production_plant_amb", "source_warehouse", "fg_warehouse", "wip_warehouse"])
        self.assertEqual(
            (wo.project, wo.production_plant_amb, wo.source_warehouse, wo.wip_warehouse, wo.fg_warehouse),
            ("PROJ-PLAN", "PLANT-1", "MIX-SRC", "MIX-WIP", "MIX-FG"),
        )
        # the required items that carried the plan's source warehouse follow; one a person set stays
        self.assertEqual([r.source_warehouse for r in wo.required_items], ["MIX-SRC", "OTHER"])
        text = comment(wo)
        for part in (
            "made by Production Plan PP-1",
            "planner@example.invalid",
            "fg_warehouse: FG-DEFAULT -> MIX-FG",
            "production_plant_amb: (empty) -> PLANT-1",
            "project: (empty) -> PROJ-PLAN",
        ):
            self.assertIn(part, text)

    def test_the_comment_is_written_after_insert_once(self):
        wo = WO()
        site = Site(rows=[row()])
        f = site.frappe()
        with (
            mock.patch.object(pd, "frappe", f),
            mock.patch.object(pd, "_", lambda x: x),
            mock.patch.object(
                pd, "_company_defaults", lambda c: {"wip_warehouse": "WIP-DEFAULT", "fg_warehouse": "FG-DEFAULT"}
            ),
        ):
            pd.before_insert(wo, "before_insert")
            wo.add_comment.assert_not_called()  # the order has no row yet
            pd.after_insert(wo, "after_insert")
            pd.after_insert(wo, "after_insert")
        self.assertEqual(wo.add_comment.call_count, 1)

    def test_a_saved_order_gets_its_comment_at_once(self):
        wo = WO(new=False)
        Site(rows=[row()]).apply(wo, "formula release")
        self.assertIn("formula release", comment(wo))

    def test_a_persons_values_are_never_overwritten(self):
        wo = WO(
            source_warehouse="PICKED-SRC",
            wip_warehouse="PICKED-WIP",
            fg_warehouse="PICKED-FG",
            project="PROJ-SET",
            production_plant_amb="PLANT-SET",
        )
        got = Site(rows=[row()]).run(wo)
        self.assertEqual(got, [])
        self.assertEqual(
            (wo.project, wo.production_plant_amb, wo.source_warehouse, wo.wip_warehouse, wo.fg_warehouse),
            ("PROJ-SET", "PLANT-SET", "PICKED-SRC", "PICKED-WIP", "PICKED-FG"),
        )
        wo.add_comment.assert_not_called()

    def test_empty_fields_count_as_the_plans_default(self):
        wo = WO(source_warehouse=None, wip_warehouse=None, fg_warehouse=None)
        Site(rows=[row()]).run(wo)
        self.assertEqual((wo.source_warehouse, wo.wip_warehouse, wo.fg_warehouse), ("MIX-SRC", "MIX-WIP", "MIX-FG"))

    def test_a_sub_assembly_order_gets_the_plans_project(self):
        wo = WO(production_plan_sub_assembly_item="ROW-SUB", sales_order="SO-1")
        Site(rows=[row()], orders={"SO-1": "PROJ-SO"}).run(wo)
        self.assertEqual(wo.project, "PROJ-PLAN")

    def test_without_a_plan_project_the_sales_orders(self):
        wo = WO(sales_order="SO-1")
        Site(rows=[row()], plans={"PP-1": None}, orders={"SO-1": "PROJ-SO"}).run(wo)
        self.assertEqual(wo.project, "PROJ-SO")

    def test_an_item_with_no_plant_code_is_reported_not_guessed(self):
        wo = WO(production_item="ITEM-A")
        got = Site(rows=[row()], items={"ITEM-A": {"item_group": "Powders", pd.ITEM_PLANT_FIELD: None}}).run(wo)
        self.assertEqual(got, ["project"])
        self.assertEqual((wo.production_plant_amb, wo.fg_warehouse), (None, "FG-DEFAULT"))
        self.assertIn("item ITEM-A has no Plant Code", comment(wo))

    def test_no_row_for_the_plant_is_reported(self):
        wo = WO(project="P")
        self.assertEqual(Site(rows=[row("Dry")]).run(wo), [])
        self.assertIn("no row of AMB Plan Work Order Defaults is for plant Mix", comment(wo))

    def test_the_plant_code_matches_without_case_or_spaces(self):
        wo = WO(project="P")
        Site(rows=[row(" mix ")]).run(wo)
        self.assertEqual(wo.fg_warehouse, "MIX-FG")


class TestWhichRow(unittest.TestCase):
    def rows(self):
        return [
            row(fg_warehouse="GENERAL-FG"),
            row(item_group="Powders", fg_warehouse="GROUP-FG", production_plant=None),
            row(item_code="ITEM-MIX", fg_warehouse="ITEM-FG", production_plant=None),
        ]

    def test_item_before_group_before_general(self):
        wo = WO(project="P")
        Site(rows=self.rows()).run(wo)
        self.assertEqual(wo.fg_warehouse, "ITEM-FG")
        wo = WO(project="P")
        Site(rows=self.rows()[:2]).run(wo)
        self.assertEqual(wo.fg_warehouse, "GROUP-FG")
        wo = WO(project="P", production_item="ITEM-OTHER")
        Site(rows=self.rows(), items={"ITEM-OTHER": {"item_group": "Liquids", pd.ITEM_PLANT_FIELD: "Mix"}}).run(wo)
        self.assertEqual(wo.fg_warehouse, "GENERAL-FG")

    def test_a_specific_row_with_no_plant_record_takes_the_plants_general_one(self):
        wo = WO(project="P")
        Site(rows=self.rows()).run(wo)
        self.assertEqual(wo.production_plant_amb, "PLANT-1")

    def test_two_rows_at_one_level_apply_nothing(self):
        wo = WO(project="P")
        self.assertEqual(Site(rows=[row(), row(fg_warehouse="OTHER-FG")]).run(wo), [])
        self.assertEqual(wo.fg_warehouse, "FG-DEFAULT")
        self.assertIn("2 rows of AMB Plan Work Order Defaults match plant Mix", comment(wo))

    def test_an_item_row_for_another_item_does_not_match(self):
        wo = WO(project="P")
        Site(rows=[row(item_code="ITEM-X")]).run(wo)
        self.assertEqual(wo.fg_warehouse, "FG-DEFAULT")


class TestWarehouseRules(unittest.TestCase):
    def test_skip_material_transfer_leaves_wip_and_flags_operations_when_tracked(self):
        wo = WO(project="P", track_semi_finished_goods=1)
        got = Site(rows=[row(skip_material_transfer=1)]).run(wo)
        self.assertIn("skip_transfer", got)
        self.assertNotIn("wip_warehouse", got)
        self.assertEqual((wo.skip_transfer, wo.wip_warehouse), (1, "WIP-DEFAULT"))
        self.assertEqual(wo.operations[0].skip_material_transfer, 1)

    def test_skip_without_tracking_leaves_operations(self):
        wo = WO(project="P")
        Site(rows=[row(skip_material_transfer=1)]).run(wo)
        self.assertEqual(wo.operations[0].skip_material_transfer, 0)

    def test_a_warehouse_of_another_company_is_not_set(self):
        wo = WO(project="P")
        got = Site(rows=[row()], companies={"MIX-FG": "OTHER-CO"}).run(wo)
        self.assertNotIn("fg_warehouse", got)
        self.assertEqual(wo.fg_warehouse, "FG-DEFAULT")
        self.assertIn("warehouse MIX-FG does not belong to company CO", comment(wo))

    def test_an_empty_warehouse_in_the_row_sets_nothing(self):
        wo = WO(project="P")
        got = Site(rows=[row(source_warehouse=None, wip_warehouse=None, fg_warehouse=None)]).run(wo)
        self.assertEqual(got, ["production_plant_amb"])

    def test_a_site_whose_work_order_has_no_plant_field(self):
        wo = WO(project="P")
        got = Site(rows=[row()], wo_has_plant=False).run(wo)
        self.assertNotIn("production_plant_amb", got)
        self.assertIn("the Work Order has no field Production Plant AMB", comment(wo))

    def test_the_row_names_no_plant_record(self):
        wo = WO(project="P")
        Site(rows=[row(production_plant=None)]).run(wo)
        self.assertIn("the row for plant Mix names no Production Plant AMB", comment(wo))


class TestTheSettingsForm(unittest.TestCase):
    def validate(self, rows):
        doc = mock.MagicMock()
        doc.get.side_effect = (
            lambda k: [frappe._dict(r, idx=i + 1) for i, r in enumerate(rows)] if k == "plants" else None
        )
        f = mock.MagicMock()
        f.throw.side_effect = RuntimeError
        with mock.patch.object(settings_mod, "frappe", f), mock.patch.object(settings_mod, "_", lambda x: x):
            settings_mod.AMBPlanWorkOrderDefaults.validate(doc)

    def test_item_and_group_together_are_refused(self):
        with self.assertRaises(RuntimeError):
            self.validate([row(item_code="I", item_group="G")])

    def test_two_rows_for_the_same_target_are_refused(self):
        with self.assertRaises(RuntimeError):
            self.validate([row(), row(" MIX")])
        self.validate([row(), row(item_group="G"), row("Dry")])


class TestTheDocTypes(unittest.TestCase):
    def load(self, folder):
        import json

        return json.load(open(os.path.join(PKG, "doctype", folder, folder + ".json")))

    def test_the_single_and_its_table(self):
        single, child = self.load("amb_plan_work_order_defaults"), self.load("amb_plan_work_order_plant")
        self.assertEqual((single["name"], single.get("issingle")), (pd.SETTINGS, 1))
        (table,) = [f for f in single["fields"] if f["fieldname"] == pd.TABLE]
        self.assertEqual((table["fieldtype"], table["options"]), ("Table", pd.ROW))
        self.assertEqual((child["name"], child.get("istable")), (pd.ROW, 1))
        self.assertEqual(
            [f["fieldname"] for f in child["fields"] if f["fieldtype"] != "Column Break"], list(pd.ROW_FIELDS)
        )
        for doc in (single, child):
            self.assertEqual(doc["module"], "RND Warehouse Management")


if __name__ == "__main__":
    unittest.main()


class TestSpanish(unittest.TestCase):
    """Every sentence of A3 has a row in translations/es.csv."""

    def test_every_new_sentence_has_a_spanish_row(self):
        import csv

        app = os.path.join(ROOT, "rnd_warehouse_management")
        keys = {r[0]: r[1] for r in csv.reader(open(os.path.join(app, "translations", "es.csv"), encoding="utf-8"))}
        sources = [
            os.path.join(PKG, "plan_defaults.py"),
            os.path.join(PKG, "doctype", "amb_plan_work_order_defaults", "amb_plan_work_order_defaults.py"),
        ]
        found = []
        for path in sources:
            for node in ast.walk(ast.parse(open(path).read())):
                if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "_" and node.args:
                    if isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                        found.append(node.args[0].value)
        self.assertGreaterEqual(len(found), 15)
        missing = [m for m in found if not keys.get(m)]
        self.assertEqual(missing, [])


class TestCompanyDefaults(unittest.TestCase):
    """The plan's defaults are ERPNext's `get_default_warehouse(company)` (the plan calls the same function)."""

    def test_read_from_erpnext_for_the_orders_company(self):
        import types

        fake = types.ModuleType("erpnext.manufacturing.doctype.work_order.work_order")
        fake.get_default_warehouse = mock.MagicMock(return_value={"wip_warehouse": "W", "fg_warehouse": "F"})
        with mock.patch.dict(sys.modules, {"erpnext.manufacturing.doctype.work_order.work_order": fake}):
            self.assertEqual(pd._company_defaults("CO"), {"wip_warehouse": "W", "fg_warehouse": "F"})
            fake.get_default_warehouse.assert_called_once_with("CO")
            self.assertEqual(pd._company_defaults(None), {})
