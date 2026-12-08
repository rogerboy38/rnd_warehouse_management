"""TASKS-482 H.4: a Select of named rules implemented in code, empty by default, with one example rule.

DB-free. The record stores only a name; the evaluator looks the name up in movement_type_rules.RULES and runs that
function of the app, never the record's text. Run with `python -m pytest tests/test_t482_named_rules.py` from the
repository root.
"""

import ast
import json
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(ROOT, "rnd_warehouse_management")
MTM = os.path.join(PKG, "rnd_warehouse_management", "doctype", "movement_type_master")
sys.path.insert(0, ROOT)

import frappe  # noqa: E402

from rnd_warehouse_management.rnd_warehouse_management.doctype.movement_type_master import (  # noqa: E402
    movement_type_checks as checks,
    movement_type_rules as rules,
)

EXAMPLE = "Source and target warehouse differ"


def field(name):
    with open(os.path.join(MTM, "movement_type_master.json"), encoding="utf8") as f:
        meta = json.load(f)
    (df,) = [x for x in meta["fields"] if x["fieldname"] == name]
    return df, meta


def evaluate(named_rule, **se):
    mt = frappe._dict(movement_code="311", name="311", named_rule=named_rule)
    data = {
        "from_warehouse": "Stores A - X",
        "to_warehouse": "Line 1 - X",
        "items": [{"item_code": "RM-1", "qty": 1}],
    }
    data.update(se)
    return checks.evaluate_fixed_checks(mt, data)


class TestTheSelect(unittest.TestCase):
    def test_it_is_a_select_whose_options_are_exactly_the_rules_in_code(self):
        df, meta = field("named_rule")
        self.assertEqual(df["fieldtype"], "Select")
        self.assertEqual(df["options"], rules.select_options())
        self.assertEqual(df["options"].split("\n"), [""] + list(rules.RULES))
        self.assertIn("named_rule", meta["field_order"])
        self.assertGreater(meta["modified"], "2026-12-08 23:45:00")

    def test_it_is_empty_by_default(self):
        df, _ = field("named_rule")
        self.assertNotIn("default", df)
        self.assertEqual(df["options"].split("\n")[0], "")
        self.assertEqual(evaluate(None), {"passed": True})
        self.assertEqual(evaluate(""), {"passed": True})

    def test_every_rule_is_a_plain_function_of_the_rules_module(self):
        self.assertIn(EXAMPLE, rules.RULES)
        for name, fn in rules.RULES.items():
            self.assertTrue(callable(fn), name)
            self.assertEqual(fn.__module__, rules.__name__, name)

    def test_the_rules_module_has_no_execution_primitive_or_dynamic_lookup(self):
        tree = ast.parse(open(rules.__file__, encoding="utf8").read())
        for n in ast.walk(tree):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name):
                self.assertNotIn(
                    n.func.id,
                    {"exec", "eval", "compile", "getattr", "__import__", "globals"},
                )
            self.assertFalse(
                isinstance(n, (ast.Import, ast.ImportFrom)),
                "the rules module imports nothing",
            )


class TestTheExampleRule(unittest.TestCase):
    def test_different_source_and_target_pass(self):
        self.assertEqual(evaluate(EXAMPLE), {"passed": True})

    def test_the_same_warehouse_on_both_sides_is_refused_with_two_sentences(self):
        items = [
            {"idx": 1, "item_code": "RM-1", "qty": 1},
            {"idx": 2, "item_code": "RM-2", "qty": 1, "t_warehouse": "Stores A - X"},
        ]
        out = evaluate(EXAMPLE, items=items)
        self.assertEqual(
            out,
            {
                "passed": False,
                "check": "named_rule",
                "en": "Row 2 moves stock from warehouse Stores A - X to the same warehouse, "
                "which movement type 311 does not allow.",
                "es": "La fila 2 mueve existencias del almacén Stores A - X al mismo almacén, "
                "lo que el tipo de movimiento 311 no permite.",
                "reason": "Row 2 moves stock from warehouse Stores A - X to the same warehouse, "
                "which movement type 311 does not allow. / La fila 2 mueve existencias del almacén Stores A - X "
                "al mismo almacén, lo que el tipo de movimiento 311 no permite.",
            },
        )

    def test_a_row_without_idx_is_numbered_by_position(self):
        out = evaluate(EXAMPLE, to_warehouse="Stores A - X")
        self.assertTrue(out["en"].startswith("Row 1 moves stock"), out)

    def test_a_receipt_without_source_passes(self):
        self.assertTrue(evaluate(EXAMPLE, from_warehouse=None)["passed"])


class TestTheRecordStoresOnlyAName(unittest.TestCase):
    def test_an_unknown_name_is_refused_and_nothing_is_run(self):
        probe = mock.Mock()
        with mock.patch.object(frappe, "t482_probe", probe, create=True):
            out = evaluate("frappe.t482_probe()")
        probe.assert_not_called()
        self.assertEqual(out["check"], "named_rule")
        self.assertEqual(
            out["en"],
            "The named rule frappe.t482_probe() of movement type 311 is not implemented in this app.",
        )
        self.assertEqual(
            out["es"],
            "La regla nombrada frappe.t482_probe() del tipo de movimiento 311 no está implementada en esta aplicación.",
        )

    def test_the_name_of_a_function_that_is_not_a_rule_is_refused(self):
        for name in (
            "select_options",
            "apply_named_rule",
            "source_and_target_differ",
            "__builtins__",
        ):
            self.assertEqual(evaluate(name)["check"], "named_rule", name)

    def test_the_field_is_a_select_not_code(self):
        df, _ = field("named_rule")
        self.assertNotIn(
            df["fieldtype"], ("Code", "Small Text", "Text", "Long Text", "Data")
        )


if __name__ == "__main__":
    unittest.main()
