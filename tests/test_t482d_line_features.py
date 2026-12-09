"""TASKS-482d ruling 6: the line's own features behave as at d330fd56 with the 482 work on top.

The 482 work adds a role check as the first statement of every whitelisted function, POST only for the writers, and
an evaluator of the fixed checks that nothing calls. None of that may sit on the paths of this line's features: the
QC hold gate (Stock Entry before_validate / on_submit / before_cancel / on_cancel, Warehouse before_validate), the
shipping check (Delivery Note and Sales Invoice) and the Work Order certificate action. Every event here is reached
through the real hooks.py, with the fakes of the line's own tests (tests/test_qc_hold_gate.py,
tests/test_shipping_check_406.py); the role check is made observable by replacing `access.frappe` (any call of
`require_roles`, however it was imported, reads its roles there), and the evaluator by counting every call into
movement_type_checks.py and movement_type_rules.py. DB-free.
Run with `python -m pytest tests/test_t482d_line_features.py` from the repository root.
"""

import ast
import importlib
import os
import sys
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
PKG = os.path.join(ROOT, "rnd_warehouse_management")
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import test_qc_hold_gate as gate_t  # noqa: E402
import test_shipping_check_406 as ship_t  # noqa: E402

from rnd_warehouse_management import access  # noqa: E402
from rnd_warehouse_management.rnd_warehouse_management import qc_hold_gate as g  # noqa: E402
from rnd_warehouse_management.rnd_warehouse_management import qi_automation as qa  # noqa: E402
from rnd_warehouse_management.rnd_warehouse_management import shipping_check as s  # noqa: E402
from rnd_warehouse_management.rnd_warehouse_management.doctype.movement_type_master import (  # noqa: E402
    movement_type_checks as checks,
)
from rnd_warehouse_management.rnd_warehouse_management.doctype.movement_type_master import (  # noqa: E402
    movement_type_rules as rules,
)

hooks = importlib.import_module("rnd_warehouse_management.hooks")
EVALUATOR_FILES = {
    os.path.realpath(checks.__file__),
    os.path.realpath(rules.__file__),
}
SAVE = ("before_insert", "before_validate", "before_save")
SUBMIT = ("before_validate", "before_submit", "on_submit")


def hooked(doctype, event):
    paths = hooks.doc_events[doctype][event]
    paths = paths if isinstance(paths, list) else [paths]
    out = []
    for path in paths:
        mod, _, fn = path.rpartition(".")
        out.append(getattr(importlib.import_module(mod), fn))
    return out


class Watch:
    """Counts calls into the evaluator's two files and calls of the 482 role check while the block runs."""

    def __enter__(self):
        self.evaluator_calls = 0
        self.roles = mock.MagicMock()
        self.roles.get_roles.side_effect = AssertionError(
            "the 482 role check was reached"
        )
        self._p = mock.patch.object(access, "frappe", self.roles)
        self._p.start()

        def prof(frame, event, arg):
            if (
                event == "call"
                and os.path.realpath(frame.f_code.co_filename) in EVALUATOR_FILES
            ):
                self.evaluator_calls += 1

        self._old = sys.getprofile()
        sys.setprofile(prof)
        return self

    def __exit__(self, *exc):
        sys.setprofile(self._old)
        self._p.stop()
        return False

    @property
    def role_checks(self):
        return self.roles.get_roles.call_count


class TestTheWatchSeesWhatItCounts(unittest.TestCase):
    """Positive controls: without them a 0 below could be a blind instrument."""

    def test_a_direct_call_of_the_evaluator_is_counted(self):
        with Watch() as w:
            with mock.patch.object(checks, "frappe", mock.MagicMock()):
                try:
                    checks.evaluate_fixed_checks("311", {"items": []})
                except Exception:  # noqa: BLE001 - only the count matters here
                    pass
        self.assertGreaterEqual(w.evaluator_calls, 1)

    def test_a_call_of_the_role_check_is_counted(self):
        with Watch() as w:
            with self.assertRaises(AssertionError):
                access.require_roles(access.STOCK_READERS)
        self.assertEqual(w.role_checks, 1)


class StockEntry(gate_t.GateCase):
    def run_events(self, events, doc, **kw):
        """Each event's hooks in Frappe's order; -> (event that refused or None, Watch)."""
        f = gate_t.fake_frappe(**kw)
        qi = mock.MagicMock()
        qi.conf = {
            "rnd_auto_quality_inspection": 0
        }  # the automatic inspection: not this round's feature
        with (
            Watch() as w,
            mock.patch.object(g, "frappe", f),
            mock.patch.object(g, "_", lambda x: x),
            mock.patch.object(qa, "frappe", qi),
        ):
            for event in events:
                for fn in hooked("Stock Entry", event):
                    try:
                        fn(doc, event)
                    except RuntimeError:
                        return event, w
        return None, w

    def entry(self, action, purpose="Material Transfer", rows=None, **kw):
        d = gate_t.Doc(rows or [gate_t.row("QC", "FG", "B1")], action=action, **kw)
        d.update(
            {"purpose": purpose, "stock_entry_type": purpose, "amended_from": None}
        )
        d.purpose = d.stock_entry_type = purpose
        return d


class TestStockEntrySaveAndSubmit(StockEntry):
    def test_a_save_is_not_judged_and_runs_no_evaluator_and_no_role_check(self):
        for status in ("Passed", "Failed"):
            stop, w = self.run_events(
                SAVE, self.entry("save"), **self.LOT, status_of={"A1": status}
            )
            self.assertIsNone(stop, status)
            self.assertEqual((w.evaluator_calls, w.role_checks), (0, 0), status)

    def test_a_submit_of_a_passed_lot_goes_through_every_event(self):
        stop, w = self.run_events(
            SUBMIT, self.entry("submit"), **self.LOT, status_of={"A1": "Passed"}
        )
        self.assertIsNone(stop)
        self.assertEqual((w.evaluator_calls, w.role_checks), (0, 0))

    def test_the_same_submit_of_a_failed_lot_is_refused_at_before_validate(self):
        stop, w = self.run_events(
            SUBMIT, self.entry("submit"), **self.LOT, status_of={"A1": "Failed"}
        )
        self.assertEqual(stop, "before_validate")
        self.assertEqual((w.evaluator_calls, w.role_checks), (0, 0))

    def test_ignore_validate_does_not_skip_the_first_line(self):
        stop, _w = self.run_events(
            SUBMIT,
            self.entry("submit", ignore_validate=True),
            **self.LOT,
            status_of={"A1": "Failed"},
        )
        self.assertEqual(stop, "before_validate")

    def test_the_gate_does_not_depend_on_a_482_role_class(self):
        # roles outside every 482 class that covers stock (Accounts User reads no stock function): same verdicts
        for roles in (("Stock User",), ("Accounts User",), ()):
            for status, expect in (("Passed", None), ("Failed", "before_validate")):
                stop, w = self.run_events(
                    SUBMIT,
                    self.entry("submit"),
                    **self.LOT,
                    status_of={"A1": status},
                    roles=roles,
                )
                self.assertEqual(stop, expect, (roles, status))
                self.assertEqual(w.role_checks, 0)

    def test_the_override_role_still_passes_and_records_at_on_submit(self):
        d = self.entry("submit")
        stop, _w = self.run_events(
            SUBMIT,
            d,
            **self.LOT,
            status_of={"A1": "Failed"},
            roles=("Stock User", g.OVERRIDE_ROLE),
        )
        self.assertIsNone(stop)
        d.add_comment.assert_called_once()

    def test_a_manufacture_submit_runs_no_evaluator_either(self):
        rows = [gate_t.row("QC", None, "B1"), gate_t.row(None, "FG", "B9")]
        stop, w = self.run_events(
            SUBMIT,
            self.entry("submit", purpose="Manufacture", rows=rows),
            **self.LOT,
            status_of={"A1": "Passed"},
        )
        self.assertIsNone(stop)
        self.assertEqual((w.evaluator_calls, w.role_checks), (0, 0))


class TestStockEntryCancel(StockEntry):
    def test_before_cancel_refuses_the_cancel_of_a_receipt_into_hold_of_a_failed_lot(
        self,
    ):
        for status, expect in (("Failed", "before_cancel"), ("Passed", None)):
            d = gate_t.Doc([gate_t.row(None, "QC", "B1")], action="cancel")
            stop, w = self.run_events(
                ("before_cancel", "on_cancel"),
                d,
                **self.LOT,
                status_of={"A1": status},
            )
            self.assertEqual(stop, expect, status)
            self.assertEqual((w.evaluator_calls, w.role_checks), (0, 0))

    def test_on_cancel_is_the_second_line_when_validation_was_skipped(self):
        d = gate_t.Doc(
            [gate_t.row(None, "QC", "B1")], action="cancel", ignore_validate=True
        )
        stop, w = self.run_events(
            ("on_cancel",), d, **self.LOT, status_of={"A1": "Failed"}
        )
        self.assertEqual(stop, "on_cancel")
        self.assertEqual(w.role_checks, 0)
        d = gate_t.Doc(
            [gate_t.row(None, "QC", "B1")], action="cancel", ignore_validate=False
        )
        stop, _w = self.run_events(
            ("on_cancel",), d, **self.LOT, status_of={"A1": "Failed"}
        )
        self.assertIsNone(stop)


class TestWarehouseBeforeValidate(unittest.TestCase):
    def run_hook(self, now, was, roles, is_group=0):
        d = types.SimpleNamespace(name="WH-1", custom_qc_hold=now, is_group=is_group)
        d.get = lambda k, default=None: getattr(d, k, default)
        d.is_new = lambda: False
        f = mock.MagicMock()
        f.get_roles.return_value = list(roles)
        f.PermissionError = PermissionError
        f.get_meta.return_value.has_field.return_value = True
        f.db.get_value.side_effect = lambda *a, **k: was
        f.throw.side_effect = lambda msg, exc=None, **k: (_ for _ in ()).throw(
            (exc or RuntimeError)(msg)
        )
        with (
            Watch() as w,
            mock.patch.object(g, "frappe", f),
            mock.patch.object(g, "_", lambda x: x),
        ):
            try:
                for fn in hooked("Warehouse", "before_validate"):
                    fn(d, "before_validate")
                out = "allowed"
            except PermissionError:
                out = "refused"
            except RuntimeError:
                out = "group refused"
        self.assertEqual((w.evaluator_calls, w.role_checks), (0, 0))
        return out

    def test_who_may_set_the_flag_is_as_at_d330fd56(self):
        self.assertEqual(self.run_hook(1, 0, ["Quality Manager"]), "allowed")
        self.assertEqual(self.run_hook(0, 1, ["System Manager"]), "allowed")
        self.assertEqual(self.run_hook(1, 0, ["Stock User", "Item Manager"]), "refused")
        self.assertEqual(self.run_hook(0, 1, [g.OVERRIDE_ROLE]), "refused")
        # the 482 Warehouse writers (Item Manager) do not open the flag: the line's own rule decides
        self.assertIn("Item Manager", access.WAREHOUSE_WRITERS)
        self.assertEqual(self.run_hook(1, 0, ["Item Manager"]), "refused")

    def test_a_flagged_group_is_still_refused(self):
        self.assertEqual(
            self.run_hook(1, 1, ["Quality Manager"], is_group=1), "group refused"
        )


class TestShippingCheckThroughHooks(unittest.TestCase):
    def run_hooked(self, site, doc, doctype, event):
        f = site.frappe()
        with (
            Watch() as w,
            mock.patch.object(s, "frappe", f),
            mock.patch.object(g, "frappe", f),
            mock.patch.object(s, "_", lambda x: x),
            mock.patch.object(g, "_", lambda x: x),
        ):
            try:
                outs = [fn(doc, event) for fn in hooked(doctype, event)]
                out = outs[0]
            except ship_t.Refused:
                out = "refused"
        self.assertEqual((w.evaluator_calls, w.role_checks), (0, 0))
        return out

    def test_a_released_lot_ships_and_a_pending_one_does_not_on_both_doctypes(self):
        for doctype in ("Delivery Note", "Sales Invoice"):
            for event in ("before_validate", "on_submit"):
                more = {"update_stock": 1} if doctype == "Sales Invoice" else {}
                site = ship_t.released_lot(ship_t.Site())
                doc = ship_t.Doc(doctype=doctype, rows=[ship_t.row("B-L")], **more)
                out = self.run_hooked(site, doc, doctype, event)
                self.assertEqual(
                    (out["judged"], out["refused"]), (True, []), (doctype, event)
                )
                site.lots["L"]["quality_status"] = "Pending"
                doc = ship_t.Doc(doctype=doctype, rows=[ship_t.row("B-L")], **more)
                self.assertEqual(
                    self.run_hooked(site, doc, doctype, event),
                    "refused",
                    (doctype, event),
                )

    def test_check_2_still_asks_the_certificates_app_for_its_rule(self):
        site = ship_t.released_lot(ship_t.Site())
        f = site.frappe()
        with mock.patch.object(s, "frappe", f):
            s._standing_rule()
        f.get_attr.assert_called_once_with(s.STANDING_RULE)

    def test_the_switch_off_leaves_it_inert(self):
        site = ship_t.released_lot(ship_t.Site(switch=None))
        site.lots["L"]["quality_status"] = "Pending"
        out = self.run_hooked(
            site, ship_t.Doc(rows=[ship_t.row("B-L")]), "Delivery Note", "on_submit"
        )
        self.assertEqual(out["judged"], False)


class TestTheTwoLookupsAreLiteralsOfTheSameTarget(unittest.TestCase):
    """Ruling 4: the target is a literal at the call and still the module constant the line's tests read."""

    def test_each_get_attr_call_names_its_constant_as_a_literal(self):
        for mod, constant in (
            (qa, "DRAFT_FOR_INSPECTION"),
            (s, "STANDING_RULE"),
        ):
            tree = ast.parse(open(mod.__file__, encoding="utf8").read())
            calls = [
                c
                for c in ast.walk(tree)
                if isinstance(c, ast.Call) and ast.unparse(c.func) == "frappe.get_attr"
            ]
            self.assertEqual(len(calls), 1, mod.__name__)
            self.assertIsInstance(calls[0].args[0], ast.Constant, mod.__name__)
            self.assertEqual(calls[0].args[0].value, getattr(mod, constant))


class TestNoFeaturePathIsAWhitelistedFunction(unittest.TestCase):
    def test_no_doc_event_of_the_app_is_whitelisted_or_starts_with_a_role_check(self):
        seen = 0
        for doctype, events in hooks.doc_events.items():
            for event in events:
                for fn in hooked(doctype, event):
                    src = open(fn.__code__.co_filename, encoding="utf8").read()
                    tree = ast.parse(src)
                    (node,) = [
                        n
                        for n in tree.body
                        if isinstance(n, ast.FunctionDef)
                        and n.name == fn.__name__
                        and n.lineno == fn.__code__.co_firstlineno
                    ]
                    self.assertEqual(node.decorator_list, [], fn.__name__)
                    calls = {
                        ast.unparse(c.func)
                        for c in ast.walk(node)
                        if isinstance(c, ast.Call)
                    }
                    self.assertNotIn("require_roles", calls, fn.__name__)
                    seen += 1
        self.assertGreaterEqual(seen, 15)

    def test_the_certificate_action_calls_no_function_of_this_app(self):
        js = open(
            os.path.join(PKG, "public", "js", "work_order.js"), encoding="utf8"
        ).read()
        part = js[js.index("TASKS-384 B2") :]
        methods = [
            x.split("'")[1] for x in part.splitlines() if "method:" in x and "'" in x
        ]
        self.assertEqual(
            methods,
            [
                "frappe.client.get_list",
                "amb_w_tds.api.certificate.make_certificate_for_lot",
            ],
        )


class TestAfterMigrateKeepsBothEntries(unittest.TestCase):
    """Second read: the 482b change rewrote the after_migrate list; the line's 2.2.0 workflow entry must stay."""

    def test_after_migrate_is_exactly_the_two_entries(self):
        self.assertEqual(
            hooks.after_migrate,
            [
                "rnd_warehouse_management.rnd_warehouse_management.workflow_utils.after_migrate_work_order_workflow",
                "rnd_warehouse_management.install.ensure_app_roles",
            ],
        )


if __name__ == "__main__":
    unittest.main()
