"""TASKS-482 H.3: the fixed checks of a Movement Type Master and their one evaluator.

DB-free: the evaluator's only reads (Warehouse tree, Batch quality status, Serial and Batch Entry) go to a fake
frappe.db / frappe.get_all. Every refusal is checked for its one English and one Spanish sentence; the pass case
is checked with every check switched on and satisfied. Run with
`python -m pytest tests/test_t482_fixed_checks.py` from the repository root.
"""

import ast
import json
import os
import re
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(ROOT, "rnd_warehouse_management")
DOCTYPES = os.path.join(PKG, "rnd_warehouse_management", "doctype")
sys.path.insert(0, ROOT)

import frappe  # noqa: E402

from rnd_warehouse_management.rnd_warehouse_management.doctype.movement_type_master import (  # noqa: E402
    movement_type_checks as checks,
)

# a warehouse tree: Stores (group) > Stores A, Stores B; Quarantine is a leaf outside it
TREE = {
    "Stores - X": (1, 1, 6),
    "Stores A - X": (0, 2, 3),
    "Stores B - X": (0, 4, 5),
    "Quarantine - X": (0, 7, 8),
    "Line 1 - X": (0, 9, 10),
}
BATCH_STATUS = {
    "LOT-OK": "Passed",
    "LOT-HOLD": "On Hold",
    "LOT-NONE": None,
    "LOT-B1": "Passed",
    "LOT-B2": "On Hold",
}
BUNDLES = {"SABB-1": ["LOT-B1"], "SABB-2": ["LOT-B1", "LOT-B2"]}


def get_value(doctype, name, fields):
    if doctype == "Warehouse":
        row = TREE.get(name)
        if row is None:
            return None
        return row if fields == ["is_group", "lft", "rgt"] else row[1:]
    if doctype == "Batch":
        return BATCH_STATUS.get(name)
    raise AssertionError((doctype, name, fields))


def get_all(doctype, filters, pluck):
    assert (doctype, pluck) == ("Serial and Batch Entry", "batch_no")
    return list(BUNDLES.get(filters["parent"], []))


def movement_type(**kw):
    mt = frappe._dict(
        movement_code="311", name="311", validation_rules="frappe.t482_probe()"
    )
    for table in ("allowed_source_warehouses", "allowed_target_warehouses"):
        mt[table] = [frappe._dict(warehouse=w) for w in kw.pop(table, [])]
    mt.update(kw)
    return mt


def entry(**kw):
    se = {
        "from_warehouse": "Stores A - X",
        "to_warehouse": "Line 1 - X",
        "items": [
            {
                "item_code": "RM-1",
                "qty": 10,
                "transfer_qty": 10,
                "amount": 500,
                "batch_no": "LOT-OK",
            }
        ],
    }
    se.update(kw)
    return se


ALL_ON = dict(
    allowed_source_warehouses=["Stores - X"],
    allowed_target_warehouses=["Line 1 - X"],
    required_lot_quality_status="Passed",
    requires_warehouse_supervisor_signature=1,
    requires_kitting_supervisor_signature=1,
    requires_supervisor_signature=1,
    requires_operator_signature=1,
    approval_threshold_basis="Quantity",
    approval_threshold=10,
)
SIGNED = {
    "custom_warehouse_supervisor_signature": "data:image/png;base64,AA",
    "custom_kitting_supervisor_signature": "data:image/png;base64,AA",
    "custom_supervisor_signature": "data:image/png;base64,AA",
    "custom_operator_signature": "data:image/png;base64,AA",
}


class Base(unittest.TestCase):
    def setUp(self):
        self.db = mock.Mock()
        self.db.get_value.side_effect = get_value
        self.db.has_column.return_value = True
        self.probe = mock.Mock()
        for target, name, new in (
            (frappe, "db", self.db),
            (frappe, "get_all", mock.Mock(side_effect=get_all)),
            (frappe, "t482_probe", self.probe),
        ):
            p = mock.patch.object(target, name, new, create=True)
            p.start()
            self.addCleanup(p.stop)

    def run_checks(self, mt_kw=None, se_kw=None):
        return checks.evaluate_fixed_checks(
            movement_type(**(mt_kw or {})), entry(**(se_kw or {}))
        )

    def assert_refused(self, out, check, en, es):
        self.assertFalse(out["passed"], out)
        self.assertEqual(out["check"], check)
        self.assertEqual((out["en"], out["es"]), (en, es))
        self.assertEqual(out["reason"], en + " / " + es)
        for s in (
            out["en"],
            out["es"],
        ):  # one sentence each: one final period, no other sentence end
            self.assertTrue(s.endswith("."), s)
            self.assertIsNone(re.search(r"[.!?]\s", s[:-1]), s)
        self.probe.assert_not_called()


class TestPass(Base):
    def test_nothing_set_passes(self):
        self.assertEqual(self.run_checks(), {"passed": True})

    def test_everything_set_and_satisfied_passes(self):
        out = self.run_checks(ALL_ON, dict(SIGNED))
        self.assertEqual(out, {"passed": True})
        self.probe.assert_not_called()

    def test_a_name_is_loaded_from_the_master_and_a_json_string_is_accepted(self):
        with mock.patch.object(
            frappe, "get_doc", return_value=movement_type(**ALL_ON)
        ) as get_doc:
            out = checks.evaluate_fixed_checks("311", json.dumps(entry(**SIGNED)))
        get_doc.assert_called_once_with("Movement Type Master", "311")
        self.assertEqual(out, {"passed": True})


class TestWarehouses(Base):
    def test_a_source_outside_the_list_is_refused(self):
        out = self.run_checks(
            {"allowed_source_warehouses": ["Stores - X"]},
            {"from_warehouse": "Quarantine - X"},
        )
        self.assert_refused(
            out,
            "source_warehouse",
            "Warehouse Quarantine - X is not an allowed source warehouse for movement type 311.",
            "El almacén Quarantine - X no es un almacén de origen permitido para el tipo de movimiento 311.",
        )

    def test_a_group_allows_its_children_and_a_leaf_only_itself(self):
        self.assertTrue(
            self.run_checks({"allowed_source_warehouses": ["Stores - X"]})["passed"]
        )
        out = self.run_checks({"allowed_source_warehouses": ["Stores B - X"]})
        self.assertEqual(out["check"], "source_warehouse")

    def test_the_row_warehouse_overrides_the_header(self):
        items = [{"item_code": "RM-1", "qty": 1, "s_warehouse": "Quarantine - X"}]
        out = self.run_checks(
            {"allowed_source_warehouses": ["Stores - X"]}, {"items": items}
        )
        self.assertIn("Quarantine - X", out["en"])

    def test_a_missing_source_is_refused_when_a_list_is_set(self):
        out = self.run_checks(
            {"allowed_source_warehouses": ["Stores - X"]}, {"from_warehouse": None}
        )
        self.assert_refused(
            out,
            "source_warehouse",
            "Warehouse (none) is not an allowed source warehouse for movement type 311.",
            "El almacén (ninguno) no es un almacén de origen permitido para el tipo de movimiento 311.",
        )

    def test_a_target_outside_the_list_is_refused(self):
        out = self.run_checks({"allowed_target_warehouses": ["Stores - X"]})
        self.assert_refused(
            out,
            "target_warehouse",
            "Warehouse Line 1 - X is not an allowed target warehouse for movement type 311.",
            "El almacén Line 1 - X no es un almacén de destino permitido para el tipo de movimiento 311.",
        )

    def test_an_unknown_warehouse_is_refused(self):
        out = self.run_checks(
            {"allowed_source_warehouses": ["Stores - X"]}, {"from_warehouse": "Nowhere"}
        )
        self.assertEqual(out["check"], "source_warehouse")


class TestLotQualityStatus(Base):
    MT = {"required_lot_quality_status": "Passed"}

    def test_a_lot_on_hold_is_refused(self):
        items = [{"item_code": "RM-1", "qty": 1, "batch_no": "LOT-HOLD"}]
        self.assert_refused(
            self.run_checks(self.MT, {"items": items}),
            "lot_quality_status",
            "Lot LOT-HOLD has quality status On Hold, and movement type 311 requires Passed.",
            "El lote LOT-HOLD tiene estado de calidad En espera y el tipo de movimiento 311 requiere Aprobado.",
        )

    def test_a_lot_without_status_is_refused(self):
        items = [{"item_code": "RM-1", "qty": 1, "batch_no": "LOT-NONE"}]
        self.assert_refused(
            self.run_checks(self.MT, {"items": items}),
            "lot_quality_status",
            "Lot LOT-NONE has quality status (none), and movement type 311 requires Passed.",
            "El lote LOT-NONE tiene estado de calidad (ninguno) y el tipo de movimiento 311 requiere Aprobado.",
        )

    def test_lots_in_a_serial_and_batch_bundle_are_read(self):
        ok = [{"item_code": "RM-1", "qty": 1, "serial_and_batch_bundle": "SABB-1"}]
        self.assertTrue(self.run_checks(self.MT, {"items": ok})["passed"])
        bad = [{"item_code": "RM-1", "qty": 1, "serial_and_batch_bundle": "SABB-2"}]
        self.assertIn("LOT-B2", self.run_checks(self.MT, {"items": bad})["en"])

    def test_a_row_without_a_lot_is_not_checked(self):
        items = [{"item_code": "NON-BATCH", "qty": 1}]
        self.assertTrue(self.run_checks(self.MT, {"items": items})["passed"])


class TestSignatures(Base):
    CASES = (
        (
            "requires_warehouse_supervisor_signature",
            "Warehouse Supervisor",
            "supervisor de almacén",
        ),
        (
            "requires_kitting_supervisor_signature",
            "Kitting Supervisor",
            "supervisor de kitting",
        ),
        ("requires_supervisor_signature", "Supervisor", "supervisor"),
        ("requires_operator_signature", "Operator", "operador"),
    )

    def test_each_required_signature_that_is_missing_is_refused(self):
        for flag, en_name, es_name in self.CASES:
            self.assert_refused(
                self.run_checks({flag: 1}),
                "signature",
                f"Movement type 311 requires the {en_name} signature, and the stock entry does not have it.",
                f"El tipo de movimiento 311 requiere la firma del {es_name} y la entrada de almacén no la tiene.",
            )

    def test_each_signature_present_passes(self):
        for flag, field, *_ in checks.SIGNATURES:
            self.assertTrue(
                self.run_checks({flag: 1}, {field: "data:image/png;base64,AA"})[
                    "passed"
                ],
                flag,
            )

    def test_the_signature_fields_are_stock_entry_signature_fields_this_app_ships(self):
        with open(
            os.path.join(PKG, "fixtures", "custom_field.json"), encoding="utf8"
        ) as f:
            shipped = {(c["dt"], c["fieldname"]): c["fieldtype"] for c in json.load(f)}
        for _flag, field, *_ in checks.SIGNATURES:
            self.assertEqual(shipped.get(("Stock Entry", field)), "Signature", field)


class TestApprovalThreshold(Base):
    def test_a_quantity_above_the_threshold_without_approval_is_refused(self):
        self.assert_refused(
            self.run_checks(
                {"approval_threshold_basis": "Quantity", "approval_threshold": 5}
            ),
            "approval_threshold",
            "The total quantity 10 of the stock entry is above the approval threshold 5 of movement type 311, "
            "and the entry is not approved.",
            "El total de cantidad 10 de la entrada de almacén supera el umbral de aprobación 5 del tipo de "
            "movimiento 311 y la entrada no está aprobada.",
        )

    def test_a_value_above_the_threshold_without_approval_is_refused(self):
        out = self.run_checks(
            {"approval_threshold_basis": "Value", "approval_threshold": 499}
        )
        self.assertEqual(out["check"], "approval_threshold")
        self.assertIn("The total value 500 ", out["en"])
        self.assertIn("El total de valor 500 ", out["es"])

    def test_equal_to_the_threshold_passes_and_approved_passes(self):
        mt = {"approval_threshold_basis": "Quantity", "approval_threshold": 10}
        self.assertTrue(self.run_checks(mt)["passed"])
        mt["approval_threshold"] = 1
        self.assertTrue(
            self.run_checks(mt, {"custom_approval_status": "Approved"})["passed"]
        )
        self.assertFalse(
            self.run_checks(mt, {"custom_approval_status": "Pending Level 1"})["passed"]
        )

    def test_no_basis_means_no_threshold(self):
        self.assertTrue(self.run_checks({"approval_threshold": 0})["passed"])


class TestSecondReadMultiRowAndApproval(Base):
    """Second-read findings 1, 2 and 8: every row counts, the shipped workflow's state approves."""

    TWO_ROWS_QTY = [
        {"item_code": "RM-1", "qty": 6, "amount": 300},
        {"item_code": "RM-2", "qty": 6, "amount": 300},
    ]

    def test_the_warehouse_of_every_row_is_checked(self):
        for table, row_field in (
            ("allowed_source_warehouses", "s_warehouse"),
            ("allowed_target_warehouses", "t_warehouse"),
        ):
            allowed = "Stores - X" if row_field == "s_warehouse" else "Line 1 - X"
            items = [
                {
                    "item_code": "RM-1",
                    "qty": 1,
                    row_field: "Stores A - X"
                    if row_field == "s_warehouse"
                    else "Line 1 - X",
                },
                {"item_code": "RM-2", "qty": 1, row_field: "Quarantine - X"},
            ]
            out = self.run_checks({table: [allowed]}, {"items": items})
            self.assertFalse(out["passed"], table)
            self.assertIn("Quarantine - X", out["en"], table)

    def test_the_lot_of_every_row_is_checked(self):
        items = [
            {"item_code": "RM-1", "qty": 1, "batch_no": "LOT-OK"},
            {"item_code": "RM-2", "qty": 1, "batch_no": "LOT-HOLD"},
        ]
        out = self.run_checks(
            {"required_lot_quality_status": "Passed"}, {"items": items}
        )
        self.assertEqual(out["check"], "lot_quality_status")
        self.assertIn("LOT-HOLD", out["en"])

    def test_the_threshold_sums_every_row_quantity_and_value(self):
        for basis, threshold in (("Quantity", 10), ("Value", 500)):
            out = self.run_checks(
                {"approval_threshold_basis": basis, "approval_threshold": threshold},
                {"items": self.TWO_ROWS_QTY},
            )
            self.assertEqual(out["check"], "approval_threshold", basis)
            self.assertIn(" 12 " if basis == "Quantity" else " 600 ", out["en"], basis)

    def test_approved_means_workflow_state_or_approval_status_approved(self):
        mt = {"approval_threshold_basis": "Quantity", "approval_threshold": 10}
        for se_kw in (
            {"workflow_state": "Approved"},
            {"custom_approval_status": "Approved"},
        ):
            out = self.run_checks(mt, dict(se_kw, items=self.TWO_ROWS_QTY))
            self.assertTrue(out["passed"], se_kw)

    def test_anything_else_is_not_approved(self):
        mt = {"approval_threshold_basis": "Quantity", "approval_threshold": 10}
        for se_kw in (
            {"custom_approval_status": "Pending Level 2"},
            {"custom_approval_status": "Pending Level 1"},
            {"custom_approval_status": "Rejected"},
            {"custom_approval_status": ""},
            {"workflow_state": "Draft"},
            {"workflow_state": "Pending Level 2"},
            {"workflow_state": None, "custom_approval_status": None},
            {},
        ):
            out = self.run_checks(mt, dict(se_kw, items=self.TWO_ROWS_QTY))
            self.assertEqual(out.get("check"), "approval_threshold", se_kw)

    def test_a_site_without_the_batch_quality_field_is_refused_with_two_sentences(self):
        self.db.has_column.return_value = False
        for items in ([{"item_code": "RM-1", "qty": 1, "batch_no": "LOT-OK"}], []):
            self.assert_refused(
                self.run_checks(
                    {"required_lot_quality_status": "Passed"}, {"items": items}
                ),
                "lot_quality_status",
                "Movement type 311 requires lot quality status Passed, and this site has no lot quality status "
                "field on Batch.",
                "El tipo de movimiento 311 requiere el estado de calidad de lote Aprobado y este sitio no tiene "
                "el campo de estado de calidad en Lote.",
            )
        self.db.has_column.assert_called_with("Batch", "custom_quality_status")
        self.assertNotIn("Batch", [c.args[0] for c in self.db.get_value.call_args_list])

    def test_no_required_status_means_no_column_lookup(self):
        self.db.has_column.return_value = False
        self.assertTrue(self.run_checks()["passed"])

    def test_the_spanish_names_of_the_status_values_the_app_writes(self):
        self.assertEqual(
            checks.STATUS_ES,
            {"Pending": "Pendiente", "On Hold": "En espera", "Passed": "Aprobado"},
        )


class TestTheFieldsAndTheChildTable(unittest.TestCase):
    def test_the_threshold_is_mandatory_once_a_basis_is_chosen(self):
        meta = self.meta("movement_type_master")
        (f,) = [x for x in meta["fields"] if x["fieldname"] == "approval_threshold"]
        self.assertEqual(f.get("mandatory_depends_on"), "approval_threshold_basis")
        self.assertGreater(meta["modified"], "2026-12-08 23:50:00")

    def meta(self, name):
        with open(os.path.join(DOCTYPES, name, name + ".json"), encoding="utf8") as f:
            return json.load(f)

    def test_the_movement_type_carries_the_fixed_check_fields(self):
        meta = self.meta("movement_type_master")
        fields = {f["fieldname"]: f for f in meta["fields"]}
        want = {
            "allowed_source_warehouses": ("Table", "Movement Type Warehouse"),
            "allowed_target_warehouses": ("Table", "Movement Type Warehouse"),
            "required_lot_quality_status": ("Select", "\nPassed"),
            "approval_threshold_basis": ("Select", "\nQuantity\nValue"),
            "approval_threshold": ("Float", None),
        }
        for name, (fieldtype, options) in want.items():
            self.assertEqual(
                (fields[name]["fieldtype"], fields[name].get("options")),
                (fieldtype, options),
                name,
            )
        for flag, *_ in checks.SIGNATURES:
            self.assertEqual(fields[flag]["fieldtype"], "Check", flag)
        self.assertEqual(sorted(meta["field_order"]), sorted(fields))
        self.assertGreater(meta["modified"], "2026-12-08 23:40:00")

    def test_the_child_table_is_a_warehouse_link(self):
        meta = self.meta("movement_type_warehouse")
        self.assertEqual(
            (meta["istable"], meta["name"], meta["module"]),
            (1, "Movement Type Warehouse", "RND Warehouse Management"),
        )
        (f,) = meta["fields"]
        self.assertEqual(
            (f["fieldname"], f["fieldtype"], f["options"], f["reqd"]),
            ("warehouse", "Link", "Warehouse", 1),
        )

    def test_passed_is_the_status_the_release_writes(self):
        src = open(
            os.path.join(PKG, "rnd_warehouse_management", "batch_traceability.py"),
            encoding="utf8",
        ).read()
        self.assertIn(
            'frappe.db.set_value("Batch", batch_id, "custom_quality_status", "Passed")',
            src,
        )


class TestNotWiredAndRunsNothing(unittest.TestCase):
    def test_no_module_of_the_app_calls_the_evaluator(self):
        users = []
        for d, dirs, files in os.walk(PKG):
            dirs[:] = [x for x in dirs if x != "__pycache__"]
            for f in files:
                if (
                    f.endswith((".py", ".js", ".json"))
                    and f != "movement_type_checks.py"
                ):
                    if (
                        "evaluate_fixed_checks"
                        in open(os.path.join(d, f), encoding="utf8").read()
                    ):
                        users.append(f)
        self.assertEqual(users, [])

    def test_the_evaluator_is_not_whitelisted_and_has_no_execution_primitive(self):
        path = checks.__file__
        tree = ast.parse(open(path, encoding="utf8").read())
        for n in ast.walk(tree):
            if isinstance(n, ast.FunctionDef):
                self.assertEqual(n.decorator_list, [], n.name)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name):
                self.assertNotIn(
                    n.func.id, {"exec", "eval", "compile", "getattr", "__import__"}
                )


if __name__ == "__main__":
    unittest.main()
