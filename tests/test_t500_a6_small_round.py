"""TASKS-500 item A6, DB-free: the two points held in REPLY-TASKS-482d that need no ruling.

Point 1: with validation skipped, the QC hold gate's cancel check (its `on_cancel` line) refused every lot-tracked
row, because ERPNext's own `on_cancel` had already emptied the row's lot fields. It now reads the row as stored
before the cancel. Point 3: the shipping refusal said the certificates app "is not installed" when the app was
installed and only its certificate rule was missing; it now says which.

The premise of point 1 is read from the installed ERPNext and Frappe sources (the controller empties the fields; the
controller method runs before the doc events) and shown with Frappe's real hook composer.
Run with `python -m pytest tests/test_t500_a6_small_round.py` from the repository root.
"""

import ast
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import test_qc_hold_gate as gate_t  # noqa: E402
import test_shipping_check_406 as ship_t  # noqa: E402

from rnd_warehouse_management.rnd_warehouse_management import qc_hold_gate as g  # noqa: E402
from rnd_warehouse_management.rnd_warehouse_management import shipping_check as s  # noqa: E402

BENCH_APPS = "/home/frappe/frappe-bench/apps"
ERPNEXT_STOCK_CONTROLLER = os.path.join(BENCH_APPS, "erpnext/erpnext/controllers/stock_controller.py")
ERPNEXT_STOCK_ENTRY = os.path.join(BENCH_APPS, "erpnext/erpnext/stock/doctype/stock_entry/stock_entry.py")


class Row(dict):
    """A Stock Entry row as Frappe hands it to a hook: a mapping with the stored copy as an attribute."""


def cleared(stored):
    """The row after ERPNext's on_cancel: same row, lot fields emptied; `_doc_before_save` = the stored row."""
    r = Row(stored, batch_no=None, serial_and_batch_bundle=None)
    r._doc_before_save = Row(stored)
    return r


def _method_source(path, cls, name):
    tree = ast.parse(open(path).read())
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == cls:
            for item in node.body:
                if isinstance(item, ast.FunctionDef) and item.name == name:
                    return ast.unparse(item)
    raise AssertionError(f"{cls}.{name} not found in {path}")


@unittest.skipUnless(os.path.exists(ERPNEXT_STOCK_CONTROLLER), "the bench's ERPNext source is not here")
class TestThePremiseOfPoint1(unittest.TestCase):
    def test_erpnext_on_cancel_empties_the_lot_fields_of_every_row(self):
        on_cancel = _method_source(ERPNEXT_STOCK_ENTRY, "StockEntry", "on_cancel")
        self.assertIn("self.delete_auto_created_batches()", on_cancel)
        body = _method_source(ERPNEXT_STOCK_CONTROLLER, "StockController", "delete_auto_created_batches")
        self.assertIn("update_values['batch_no'] = None", body)
        self.assertIn("update_values['serial_and_batch_bundle'] = None", body)
        self.assertIn("row.db_set(update_values)", body)

    def test_frappe_runs_the_controller_method_before_the_doc_events(self):
        """The real composer of frappe.model.document.Document.hook, with two doc-event handlers."""
        import frappe
        from frappe.model.document import Document

        order = []

        def controller(self):
            order.append("controller")
            self["items"][0]["batch_no"] = None  # what delete_auto_created_batches does to the row

        def handler(doc, method):
            order.append(("doc event", method, doc["items"][0]["batch_no"]))

        doc = Row(items=[{"batch_no": "9999000001"}])
        doc.doctype = "Stock Entry"
        controller.__name__ = "on_cancel"
        with (
            mock.patch.object(frappe, "get_doc_hooks", return_value={"Stock Entry": {"on_cancel": ["x.handler"]}}),
            mock.patch.object(frappe, "get_attr", return_value=handler),
            mock.patch.object(frappe, "db", mock.MagicMock(_disable_transaction_control=0)),
        ):
            Document.hook(controller)(doc)
        self.assertEqual(order, ["controller", ("doc event", "on_cancel", None)])


class TestPoint1TheCancelCheckReadsTheStoredRow(gate_t.GateCase):
    LOT = {"amb_of": {"B1": "A1"}}

    def doc(self, stored, how="row"):
        d = gate_t.Doc(
            [cleared(stored) if how == "row" else Row(stored, batch_no=None, serial_and_batch_bundle=None)],
            action="cancel",
            ignore_validate=True,
        )
        if how == "doc":
            d.get_doc_before_save = lambda: {"items": [Row(stored)]}
        return d

    def test_a_passed_lot_is_let_through_at_on_cancel_when_validation_was_skipped(self):
        stored = dict(gate_t.row(None, "QC", "B1"), name="row-1")
        v = self.leaves(self.doc(stored), "on_cancel", **self.LOT, status_of={"A1": "Passed"})
        self.assertEqual(v["action"], "cancel")

    def test_the_same_cancel_with_a_failed_lot_is_still_refused(self):
        stored = dict(gate_t.row(None, "QC", "B1"), name="row-1")
        self.refused(self.doc(stored), "on_cancel", **self.LOT, status_of={"A1": "Failed"})

    def test_the_stored_copy_is_also_found_on_the_document(self):
        stored = dict(gate_t.row(None, "QC", "B1"), name="row-1")
        self.leaves(self.doc(stored, how="doc"), "on_cancel", **self.LOT, status_of={"A1": "Passed"})
        self.refused(self.doc(stored, how="doc"), "on_cancel", **self.LOT, status_of={"A1": "Failed"})

    def test_a_stored_bundle_is_read_too(self):
        stored = dict(gate_t.row(None, "QC", None, bundle="SABB-1"), name="row-1")
        kw = dict(self.LOT, bundles={"SABB-1": [("B1", 5)]})
        self.leaves(self.doc(stored), "on_cancel", **kw, status_of={"A1": "Passed"})
        self.refused(self.doc(stored), "on_cancel", **kw, status_of={"A1": "Failed"})

    def test_a_row_with_no_stored_copy_and_no_lot_is_still_refused(self):
        d = gate_t.Doc([gate_t.row(None, "QC", None)], action="cancel", ignore_validate=True)
        self.refused(d, "on_cancel", **self.LOT, status_of={"A1": "Passed"})

    def test_a_submit_does_not_read_a_stored_copy(self):
        """A draft row the person emptied is judged as it is now: no lot named, refused."""
        stored = dict(gate_t.row("QC", "FG", "B1"), name="row-1")
        d = gate_t.Doc([cleared(stored)], action="submit")
        d.get_doc_before_save = lambda: {"items": [Row(stored)]}
        self.refused(d, "before_validate", **self.LOT, status_of={"A1": "Passed"})
        self.refused(d, "on_submit", **self.LOT, status_of={"A1": "Passed"})

    def test_the_stored_row_is_the_one_with_the_same_name(self):
        """Two rows, each emptied; the stored copy of each is found by its own name."""
        stored = [
            dict(gate_t.row(None, "QC", "B1"), name="row-1"),
            dict(gate_t.row(None, "QC", "B2"), name="row-2"),
        ]
        rows = [Row(r, batch_no=None, serial_and_batch_bundle=None) for r in stored]
        d = gate_t.Doc(rows, action="cancel", ignore_validate=True)
        d.get_doc_before_save = lambda: {"items": [Row(r) for r in reversed(stored)]}
        kw = {"amb_of": {"B1": "A1", "B2": "A2"}}
        v, refused, _f = self.gate(d, "on_cancel", **kw, status_of={"A1": "Passed", "A2": "Failed"})
        self.assertTrue(refused)
        d2 = gate_t.Doc([rows[0]], action="cancel", ignore_validate=True)
        d2.get_doc_before_save = d.get_doc_before_save
        self.leaves(d2, "on_cancel", **kw, status_of={"A1": "Passed", "A2": "Failed"})

    def test_off_nothing_changes_when_no_warehouse_is_flagged(self):
        stored = dict(gate_t.row(None, "QC", "B1"), name="row-1")
        v = self.leaves(self.doc(stored), "on_cancel", **self.LOT, status_of={"A1": "Failed"}, hold=())
        self.assertEqual(v["refused"], [])


class TestPoint3TheRefusalSaysWhichIsMissing(unittest.TestCase):
    def ship(self, site):
        doc = ship_t.Doc(rows=[ship_t.row("B-L")])
        with self.assertRaises(ship_t.Refused) as e:
            site.run(doc)
        return str(e.exception)

    def test_installed_without_its_rule(self):
        site = ship_t.released_lot(ship_t.Site())
        f = site.frappe()
        f.get_attr.side_effect = AttributeError("no such function")
        doc = ship_t.Doc(rows=[ship_t.row("B-L")])
        with (
            mock.patch.object(s, "frappe", f),
            mock.patch.object(g, "frappe", f),
            mock.patch.object(s, "_", lambda x: x),
            mock.patch.object(g, "_", lambda x: x),
        ):
            with self.assertRaises(ship_t.Refused) as e:
                s.check_shipping(doc, "before_validate")
        msg = str(e.exception)
        self.assertIn("check 2", msg)
        self.assertIn("is installed but does not provide its certificate rule", msg)
        self.assertIn(s.STANDING_RULE, msg)
        self.assertNotIn("is not installed", msg)

    def test_not_installed_keeps_its_sentence(self):
        msg = self.ship(ship_t.released_lot(ship_t.Site(coa_installed=False)))
        self.assertIn("check 2", msg)
        self.assertIn("the certificates app (amb_w_tds) is not installed", msg)

    def test_off_the_switch_off_judges_nothing(self):
        site = ship_t.released_lot(ship_t.Site(switch=None))
        v = site.run(ship_t.Doc(rows=[ship_t.row("B-L")]))
        self.assertEqual(v["judged"], False)


class TestSpanish(unittest.TestCase):
    def test_the_new_sentence_has_a_spanish_row(self):
        import csv

        path = os.path.join(ROOT, "rnd_warehouse_management", "translations", "es.csv")
        keys = {r[0]: r[1] for r in csv.reader(open(path, encoding="utf-8"))}
        sentence = (
            "the certificates app (amb_w_tds) is installed but does not provide its certificate rule ({0}): "
            "no certificate can be judged"
        )
        self.assertIn(sentence, open(s.__file__).read())
        self.assertTrue(keys.get(sentence))


if __name__ == "__main__":
    unittest.main()
