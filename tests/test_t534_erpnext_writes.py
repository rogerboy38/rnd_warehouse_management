"""TASKS-534 item 1: ERPNext 16.17.0's own writes to a Production Plan (at Submit, and by Make Work Order, Make
Material Request, Close, Re-open and the documents they make) neither reset a plan nor are refused by the rule
"no watched edit in the save that moves the state" (SF1).

The plan here runs ERPNext's REAL controller (`ProductionPlan.validate`, `on_submit` with
`add_reference_to_raw_materials`, `set_status`, `make_material_request`) inside the harness of test_t528_pp_workflow
(Frappe's real `apply_workflow`, `Document.save / submit / _save / run_before_save_methods`, the hooks of this app),
on the plan's REAL fields and tables (read from ERPNext's DocType JSONs, so `get_diff` walks what the site walks).
Stubbed: what reads other documents (`validate_uom_is_integer` reads UOM, `sales_order_query` reads Sales Orders) and
the Material Request's own save (it is another document); the plan's rows have no warehouse, so `update_bin_qty` reads
no Bin.

Run with `python -m pytest tests/test_t534_erpnext_writes.py` from the repository root.
"""

import ast
import copy
import json
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import frappe  # noqa: E402
from frappe.model.document import Document  # noqa: E402
from frappe.utils.number_format import NumberFormat  # noqa: E402
from test_t528_pp_workflow import ERP, PP_JSON, PP_PY, Plan, Site, W  # noqa: E402

HAVE_ERP = os.path.exists(PP_JSON) and os.path.exists(PP_PY)
if HAVE_ERP:
    with mock.patch.object(frappe, "logger"):  # importing it opens log files under ../logs otherwise
        import erpnext.manufacturing.doctype.production_plan.production_plan as pp_mod  # noqa: E402
    ProductionPlan = pp_mod.ProductionPlan
else:  # pragma: no cover
    pp_mod, ProductionPlan = None, Document

LAYOUT = ("Section Break", "Column Break", "Tab Break", "HTML", "Button", "Heading", "Fold")
TABLES = ("Table", "Table MultiSelect")


def doctype_json(dt):
    folder = dt.lower().replace(" ", "_")
    for module in ("manufacturing", "stock", "selling"):
        path = f"{ERP}/{module}/doctype/{folder}/{folder}.json"
        if os.path.exists(path):
            with open(path) as f:
                return json.load(f)
    raise AssertionError(dt)


def meta_of(dt):
    fields = [frappe._dict(f) for f in doctype_json(dt)["fields"] if f["fieldtype"] not in LAYOUT]
    meta = frappe._dict(name=dt, istable=1, fields=fields)
    meta.get_field = lambda f: next((df for df in fields if df.fieldname == f), None)
    return meta


def empty(df):
    if df.fieldtype in ("Float", "Currency", "Percent", "Int", "Check"):
        return 0
    return None


if HAVE_ERP:
    PP_FIELDS = [frappe._dict(f) for f in doctype_json("Production Plan")["fields"] if f["fieldtype"] not in LAYOUT]
    TABLE_FIELDS = {df.fieldname: df.options for df in PP_FIELDS if df.fieldtype in TABLES}
    CHILD_META = {dt: meta_of(dt) for dt in TABLE_FIELDS.values()}
else:  # pragma: no cover
    PP_FIELDS, TABLE_FIELDS, CHILD_META = [], {}, {}
BASE = ("name", "owner", "docstatus", "workflow_state", W.CONFIRMER_FIELD, "modified", "amended_from")


class Child(Document):
    """A row of one of the plan's tables, its fields from ERPNext's JSON; `db_set` writes the stored row."""

    def __init__(self, site, parent, parentfield, data):
        meta = CHILD_META[TABLE_FIELDS[parentfield]]
        self.__dict__.update(
            doctype=meta.name,
            flags=frappe._dict(),
            meta=meta,
            _table_fieldnames={},
            _non_computed_table_fieldnames={},
            _site=site,
            parent=parent,
            parentfield=parentfield,
        )
        self.__dict__.update({df.fieldname: empty(df) for df in meta.fields})
        self.__dict__.update(data)

    def as_dict(self, *a, **k):
        return frappe._dict(
            {"name": self.name, **{df.fieldname: self.__dict__.get(df.fieldname) for df in self.meta.fields}}
        )

    def db_set(self, fieldname, value=None, update_modified=True, *a, **k):
        self.__dict__[fieldname] = value
        site = self._site
        (row,) = [r for r in site.store[self.parent][self.parentfield] if r["name"] == self.name]
        row[fieldname] = value
        site.events.append(("row db_set", self.parent, self.parentfield, self.name, fieldname, value))


class ErpPlan(Plan, ProductionPlan):
    """The harness's plan with ERPNext's controller behind it (Plan's overrides first: they stand in for the DB)."""

    def __init__(self, site, data):
        Plan.__init__(self, site, data)
        for field in TABLE_FIELDS:
            rows = data.get(field) or []
            self.__dict__[field] = [r if isinstance(r, Child) else Child(site, self.name, field, r) for r in rows]

    def load_from_db(self):
        data = copy.deepcopy(self._site.store[self.name])
        self.__dict__.update(data)
        for field in TABLE_FIELDS:
            self.__dict__[field] = [Child(self._site, self.name, field, r) for r in data.get(field) or []]
        self.__dict__["_original_modified"] = data.get("modified")
        return self

    def as_dict(self, *a, **k):
        out = frappe._dict({k: self.__dict__.get(k) for k in BASE})
        for df in self.meta.fields:
            value = self.__dict__.get(df.fieldname)
            out[df.fieldname] = [r.as_dict() for r in value] if df.fieldtype in TABLES else value
        return out

    def run_post_save_methods(self):  # Frappe 16.17.5's order: on_update, then on_submit for a submit
        self._site.events.append(("saved", self.name, self._action))
        if self._action in ("save", "submit"):
            self.run_method("on_update")
        if self._action == "submit":
            self.run_method("on_submit")
        self.save_version()


class ErpSite(Site):
    def __init__(self, **k):
        super().__init__(**k)
        custom = [
            frappe._dict(fieldname="workflow_state", fieldtype="Link", options="Workflow State", hidden=1),
            frappe._dict(fieldname=W.CONFIRMER_FIELD, fieldtype="Link", options="User", hidden=1),
        ]
        fields = PP_FIELDS + custom
        self.meta.fields = fields
        self.meta.get_field = lambda f: next((df for df in fields if df.fieldname == f), None)

    def add(self, owner="u-planner", state=W.DRAFT, docstatus=0, by=None, **more):
        name = f"PP-9999-{len(self.store) + 1:03d}"
        row = {df.fieldname: ([] if df.fieldtype in TABLES else empty(df)) for df in PP_FIELDS}
        row.update(
            name=name,
            owner=owner,
            docstatus=docstatus,
            workflow_state=state,
            modified=self.tick(),
            status={0: "Draft", 1: "Submitted", 2: "Cancelled"}[docstatus],
            company="Compania Prueba 9999",
            **{W.CONFIRMER_FIELD: by},
        )
        row.update(copy.deepcopy(plan_tables()))
        row.update(more)
        self.store[name] = row
        return name

    def write(self, doc):
        row = doc.as_dict()
        row["docstatus"] = int(doc.docstatus)
        row["modified"] = self.tick()
        self.store[doc.name] = json.loads(json.dumps(row, default=str))
        doc.__dict__["modified"] = row["modified"]

    def get_doc(self, *args, **kwargs):
        first = args[0] if args else kwargs
        if isinstance(first, dict) and first.get("doctype") != "Workflow Action":
            return ErpPlan(self, dict(first))
        if first == W.DOCTYPE:
            name = args[1]
            if name not in self.store:
                raise frappe.DoesNotExistError(name)
            return ErpPlan(self, copy.deepcopy(self.store[name]))
        return super().get_doc(*args, **kwargs)

    def new_doc(self, doctype, **data):
        if doctype == "Material Request":
            mr = MadeDocument(doctype)
            self.made.append(mr)
            return mr
        if doctype == "Version":
            return super().new_doc(doctype, **data)
        plan = ErpPlan(self, data)
        plan.__dict__["__islocal"] = 1
        plan.__dict__["owner"] = frappe.session.user
        return plan

    def get_meta(self, doctype, cached=True):
        if doctype in CHILD_META:
            return CHILD_META[doctype]
        return super().get_meta(doctype, cached)

    def __enter__(self):
        self.made = []
        super().__enter__()
        extra = [
            mock.patch.object(pp_mod, "validate_uom_is_integer", lambda *a, **k: None),  # reads UOM
            mock.patch.object(pp_mod, "sales_order_query", lambda *a, **k: []),  # reads Sales Orders; none here
            mock.patch.object(pp_mod, "_", side_effect=lambda t, *a, **k: t),
            mock.patch.object(frappe, "get_cached_doc", side_effect=self.cached_doc),
            mock.patch.object(pp_mod, "msgprint", lambda *a, **k: None),
            mock.patch.object(pp_mod, "get_link_to_form", lambda dt, name: name),
            # get_diff compares formatted values; a Float is formatted with the site's number format (System Settings)
            mock.patch("frappe.utils.data.get_number_format", lambda *a: NumberFormat.from_string("#,###.##")),
        ]
        for p in extra:
            p.start()
        self.patchers += extra
        return self

    def cached_doc(self, dt, name=None, **k):
        if dt == "Item":
            return frappe._dict(name=name, default_material_request_type="Purchase", lead_time_days=0)
        return self.workflow


class MadeDocument(frappe._dict):
    """A Material Request that Make Material Request builds: another document, its save only recorded."""

    def __init__(self, doctype):
        super().__init__(doctype=doctype, items=[], saved=0, submitted=0, flags=frappe._dict(), name="MR-9999-001")

    def append(self, table, row):
        self[table].append(frappe._dict(row))

    def run_method(self, method, *a, **k):
        pass

    def save(self, *a, **k):
        self.saved += 1

    def submit(self, *a, **k):
        self.submitted += 1


def plan_tables():
    """One assembly item with a sub assembly and one raw material whose main item is that sub assembly: the case in
    which ERPNext's on_submit writes mr_items.sub_assembly_item_reference."""
    return {
        "po_items": [
            {
                "name": "po-1",
                "item_code": "ITEM-9999-FG",
                "bom_no": "BOM-9999-FG",
                "planned_qty": 40.0,
                "pending_qty": 40.0,
            }
        ],
        "sub_assembly_items": [
            {
                "name": "sa-1",
                "production_item": "ITEM-9999-SA",
                "bom_no": "BOM-9999-SA",
                "qty": 40.0,
                "production_plan_item": "po-1",
                "type_of_manufacturing": "In House",
            }
        ],
        "mr_items": [
            {
                "name": "mr-1",
                "item_code": "ITEM-9999-RM",
                "quantity": 12.0,
                "material_request_type": "Purchase",
                "main_item_code": "ITEM-9999-SA",
                "from_bom": "BOM-9999-SA",
                "uom": "Kg",
            }
        ],
    }


def saves(s, name):
    return [e for e in s.events if e[0] == "saved" and e[1] == name]


@unittest.skipUnless(HAVE_ERP, "the bench's ERPNext source is not here")
class TestTheSubmitWithERPNextsOwnCode(unittest.TestCase):
    def test_the_submit_from_confirmed_goes_through_and_erpnext_writes_the_reference_after_it(self):
        with ErpSite() as s:
            name = s.to_confirmed()
            self.assertEqual(s.row(name)["mr_items"][0]["sub_assembly_item_reference"], None)
            s.act("u-planner", name, W.SUBMIT)
            row = s.row(name)
            self.assertEqual((row["workflow_state"], row["docstatus"]), (W.SUBMITTED, 1))
            self.assertEqual(row[W.CONFIRMER_FIELD], "u-prod")  # no reset
            # ERPNext's on_submit wrote mr_items by the row's db_set, after the save (and after on_update)
            self.assertEqual(row["mr_items"][0]["sub_assembly_item_reference"], "sa-1")
            events = [e[0] for e in s.events if e[1] == name]
            self.assertEqual(events[-2:], ["saved", "row db_set"])
            self.assertEqual(saves(s, name)[-1], ("saved", name, "submit"))
            self.assertFalse([m for m in frappe.local.message_log if "went back to Draft" in str(m)])

    def test_the_submit_by_every_route_that_reaches_it_is_not_refused(self):
        """The form's Submit (savedocs with the stored row) and a server-side submit(): the plan as stored, its
        state Submitted; ERPNext's validate then changes the rows it normalises, after before_validate."""
        from test_t528_pp_workflow import form_save

        for route in ("form", "server"):
            with self.subTest(route=route), ErpSite() as s:
                name = s.to_confirmed()
                s.as_user("u-planner")
                if route == "form":
                    data = dict(s.row(name), workflow_state=W.SUBMITTED)
                    form_save.savedocs(json.dumps(data), "Submit")
                else:
                    doc = frappe.get_doc(W.DOCTYPE, name)
                    doc.workflow_state = W.SUBMITTED
                    doc.submit()
                row = s.row(name)
                self.assertEqual((row["workflow_state"], row["docstatus"]), (W.SUBMITTED, 1))
                self.assertEqual(row["mr_items"][0]["sub_assembly_item_reference"], "sa-1")

    def test_erpnexts_validate_changes_watched_tables_in_the_submit_itself_and_the_rule_does_not_see_it(self):
        """Measured: stored rows that ERPNext's validate normalises (a Purchase row holding a From Warehouse, a sub
        assembly pointing at a temporary name). The Submit's own save changes mr_items and sub_assembly_items, but
        in `validate`, which runs AFTER `before_validate` (Frappe 16.17.5 run_before_save_methods), so SF1 compares
        only what the actor sent; and the reset (on_update) is for saves that keep the state. Not refused."""
        with ErpSite() as s:
            name = s.to_confirmed()
            stored = s.row(name)
            stored["mr_items"][0]["from_warehouse"] = "Almacen Prueba 9999"
            stored["po_items"][0]["temporary_name"] = "tmp-9999"
            stored["sub_assembly_items"][0]["production_plan_item"] = "tmp-9999"
            stored["total_planned_qty"] = 0
            s.act("u-planner", name, W.SUBMIT)
            row = s.row(name)
            self.assertEqual((row["workflow_state"], row["docstatus"]), (W.SUBMITTED, 1))
            self.assertIsNone(row["mr_items"][0]["from_warehouse"] or None)  # ERPNext's validate, same save
            self.assertEqual(row["sub_assembly_items"][0]["production_plan_item"], "po-1")
            self.assertEqual(row["total_planned_qty"], 40.0)
            self.assertEqual(row[W.CONFIRMER_FIELD], "u-prod")

    def test_the_rule_still_refuses_the_actors_own_edit_in_the_submit(self):
        """The same Submit carrying a raw-material edit of the actor's is refused (SF1 as ruled)."""
        from test_t528_pp_workflow import form_save

        with ErpSite() as s:
            name = s.to_confirmed()
            s.as_user("u-planner")
            data = dict(s.row(name), workflow_state=W.SUBMITTED)
            data["mr_items"] = [dict(data["mr_items"][0], quantity=99.0)]
            with self.assertRaises(frappe.ValidationError):
                form_save.savedocs(json.dumps(data), "Submit")
            self.assertEqual(s.row(name)["workflow_state"], W.CONFIRMED)


@unittest.skipUnless(HAVE_ERP, "the bench's ERPNext source is not here")
class TestASaveInAWaitingStateWithERPNextsValidate(unittest.TestCase):
    def test_a_save_with_nothing_changed_does_not_reset(self):
        """ERPNext's validate runs on every draft save (pending qty, total, status, temporary names): on rows it has
        already normalised it changes nothing, so no reset."""
        # the one-step record's waiting states (Awaiting Quality is no state of it: Frappe refuses any save there;
        # the two-step record of the deploy-before-enable window: test_t541_window)
        for state in (W.AWAIT_PRODUCTION, W.CONFIRMED):
            with self.subTest(state=state), ErpSite() as s:
                name = s.to_confirmed()
                s.row(name)["workflow_state"] = state
                s.as_user("u-planner")
                doc = frappe.get_doc(W.DOCTYPE, name)
                doc.save()
                self.assertEqual(s.row(name)["workflow_state"], state)
                self.assertEqual(s.row(name)[W.CONFIRMER_FIELD], "u-prod")

    def test_a_save_on_rows_erpnext_has_not_normalised_resets_and_says_which_table(self):
        """Measured, not changed: rows written around validate (a Purchase row holding a From Warehouse) are
        normalised by ERPNext's validate in the next save, a real change of Raw Materials after the confirmation,
        so the plan goes back to Draft. A plan saved through the form at least once never holds such a row."""
        with ErpSite() as s:
            name = s.to_confirmed()
            s.row(name)["mr_items"][0]["from_warehouse"] = "Almacen Prueba 9999"
            s.as_user("u-planner")
            frappe.get_doc(W.DOCTYPE, name).save()
            self.assertEqual(s.row(name)["workflow_state"], W.DRAFT)
            self.assertTrue([m for m in frappe.local.message_log if "Raw Materials" in str(m)])


@unittest.skipUnless(HAVE_ERP, "the bench's ERPNext source is not here")
class TestCloseReopenAndMakeOnASubmittedPlan(unittest.TestCase):
    def submitted(self, s):
        name = s.to_confirmed()
        s.act("u-planner", name, W.SUBMIT)
        s.events.clear()
        return name

    def test_close_and_reopen_write_the_status_only_no_save(self):
        with ErpSite() as s:
            name = self.submitted(s)
            before = copy.deepcopy(s.row(name))
            doc = frappe.get_doc(W.DOCTYPE, name)
            doc.set_status(close=True, update_bin=True)  # the Close button (frappe.call set_status, doc)
            self.assertEqual(s.row(name)["status"], "Closed")
            doc = frappe.get_doc(W.DOCTYPE, name)
            doc.set_status(close=False, update_bin=True)  # Re-open
            self.assertEqual(saves(s, name), [])
            after = s.row(name)
            self.assertEqual(
                {k: v for k, v in after.items() if k not in ("status", "modified")},
                {k: v for k, v in before.items() if k not in ("status", "modified")},
            )
            self.assertEqual((after["workflow_state"], after[W.CONFIRMER_FIELD]), (W.SUBMITTED, "u-prod"))

    def test_make_material_request_saves_only_the_material_requests(self):
        with ErpSite() as s:
            name = self.submitted(s)
            before = copy.deepcopy(s.row(name))
            frappe.get_doc(W.DOCTYPE, name).make_material_request()
            self.assertEqual([m.saved for m in s.made], [1])
            self.assertEqual(s.made[0]["items"][0]["material_request_plan_item"], "mr-1")
            self.assertEqual(saves(s, name), [])
            self.assertEqual(s.row(name), before)


def calls_on(tree, receiver_names, methods=("save", "submit", "insert", "cancel")):
    """(function, receiver, method) for each `<receiver>.<method>(...)` call in `tree`."""
    out = []
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for node in ast.walk(fn):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in methods
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id in receiver_names(fn)
            ):
                out.append((fn.name, node.func.value.id, node.func.attr))
    return out


def plan_variables(fn):
    """`self` inside the Production Plan controller; elsewhere the names bound to frappe.get_doc("Production Plan")."""
    names = set()
    for node in ast.walk(fn):
        if (
            isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Call)
            and getattr(node.value.func, "attr", None) in ("get_doc", "get_cached_doc")
            and node.value.args
            and isinstance(node.value.args[0], ast.Constant)
            and node.value.args[0].value == "Production Plan"
        ):
            names |= {t.id for t in node.targets if isinstance(t, ast.Name)}
    return names


@unittest.skipUnless(HAVE_ERP, "the bench's ERPNext source is not here")
class TestNoERPNextCodeSavesAPlan(unittest.TestCase):
    """Read of ERPNext 16.17.0's source: no method of the plan saves or submits the plan itself, and the documents
    that update a plan (Work Order, Material Request, the stock reservation helpers) load it and write by db_set /
    set_value only. Make Work Order / Make Material Request / Close / Re-open are whitelisted methods that the desk
    runs by `run_doc_method`, which runs the method and does not save the plan."""

    FILES = (
        "manufacturing/doctype/production_plan/production_plan.py",
        "manufacturing/doctype/work_order/work_order.py",
        "stock/doctype/material_request/material_request.py",
    )

    def test_no_save_submit_insert_or_cancel_of_a_plan(self):
        for rel in self.FILES:
            with open(os.path.join(ERP, rel)) as f:
                tree = ast.parse(f.read())
            if rel.endswith("production_plan.py"):
                cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "ProductionPlan")
                found = calls_on(cls, lambda fn: {"self"})
                found += calls_on(tree, plan_variables)
            else:
                found = calls_on(tree, plan_variables)
            with self.subTest(file=rel):
                self.assertEqual(found, [])
                if not rel.endswith("production_plan.py"):
                    self.assertTrue(
                        any(plan_variables(fn) for fn in ast.walk(tree) if isinstance(fn, ast.FunctionDef)), rel
                    )  # the detector finds the plan loads it reads (its positives, not only its negatives)

    def test_the_detector_sees_a_save(self):
        tree = ast.parse('def f():\n    pp = frappe.get_doc("Production Plan", n)\n    pp.save()\n')
        self.assertEqual(calls_on(tree, plan_variables), [("f", "pp", "save")])

    def test_run_doc_method_does_not_save(self):
        import inspect

        import frappe.handler as handler

        with mock.patch.object(frappe, "logger"):
            source = inspect.getsource(handler.run_doc_method)
        self.assertIn("doc.run_method(method", source)
        self.assertNotIn(".save(", source)
        self.assertNotIn(".submit(", source)


if __name__ == "__main__":
    unittest.main()
