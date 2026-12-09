"""TASKS-482 H.1: no stored code is ever run.

`Movement Type Master.validation_rules` was run with `exec` (real frappe, full builtins) inside the whitelisted
`validate_movement_type_for_stock_entry`; `Stock Entry Approval Rule.conditional_logic` was run with `eval` (real
frappe) inside the whitelisted `get_approval_rules_for_movement_type` and `get_next_approvers`. DB-free: frappe is the
real package, every DB call the functions make is replaced with a mock; the stored "code" calls a probe on frappe, so
a run is observable. Run with `python -m pytest tests/test_t482_no_stored_code.py` from the repository root.
"""

import ast
import io
import json
import os
import sys
import unittest
from contextlib import redirect_stdout
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(ROOT, "rnd_warehouse_management")
sys.path.insert(0, ROOT)

import frappe  # noqa: E402

from rnd_warehouse_management.patches.v2_4 import empty_stored_code_fields as patch  # noqa: E402
from rnd_warehouse_management.rnd_warehouse_management.doctype.movement_type_master import (  # noqa: E402
    movement_type_master as mtm,
)
from rnd_warehouse_management.rnd_warehouse_management.doctype.stock_entry_approval_rule import (  # noqa: E402
    stock_entry_approval_rule as sear,
)

DOCTYPES = os.path.join(PKG, "rnd_warehouse_management", "doctype")
# stored text that, if run, calls the probe and says "invalid" / "not applicable"
EXEC_TEXT = "frappe.t482_probe()\nvalid = False\nmessage = 'the stored code ran'"
EVAL_TEXT = "frappe.t482_probe() and False"
ALL_ROLES = [
    "System Manager",
    "Stock Manager",
    "Stock User",
    "Warehouse Manager",
    "Desk User",
    "All",
]


def app_files(*exts):
    for d, dirs, files in os.walk(PKG):
        dirs[:] = [x for x in dirs if x != "__pycache__"]
        for f in files:
            if f.endswith(exts):
                yield os.path.join(d, f)


class Probe(unittest.TestCase):
    def setUp(self):
        self.probe = mock.Mock(return_value=True)
        p = mock.patch.object(frappe, "t482_probe", self.probe, create=True)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(frappe, "get_roles", return_value=ALL_ROLES, create=True)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(frappe, "log_error", mock.Mock(), create=True)
        self.log_error = p.start()
        self.addCleanup(p.stop)


class TestMovementTypeTextIsNeverRun(Probe):
    def mt(self, rules):
        return frappe._dict(
            movement_code="311",
            description="Transfer",
            category="Transfer Posting",
            stock_movement_type="Transfer",
            requires_approval=0,
            authorization_level="Standard",
            erpnext_stock_entry_purpose="Material Transfer",
            requires_source_warehouse=0,
            requires_target_warehouse=0,
            auto_create_gi_gt_slip=0,
            is_active=1,
            validation_rules=rules,
        )

    def test_a_record_with_text_in_validation_rules_runs_nothing_and_validates_on_its_fields(
        self,
    ):
        doc = self.mt(EXEC_TEXT)
        with mock.patch.object(frappe, "get_doc", return_value=doc):
            out = mtm.validate_movement_type_for_stock_entry(
                "311", {"from_warehouse": "A", "to_warehouse": "B"}
            )
        self.probe.assert_not_called()
        self.assertTrue(out["valid"], out)
        self.assertEqual(out["message"], "Validation successful")

    def test_text_that_would_raise_does_not_change_the_answer(self):
        doc = self.mt("raise SystemExit('stored code ran')")
        with mock.patch.object(frappe, "get_doc", return_value=doc):
            out = mtm.validate_movement_type_for_stock_entry("311", json.dumps({}))
        self.assertTrue(out["valid"], out)
        self.log_error.assert_not_called()

    def test_the_details_do_not_hand_out_the_stored_text(self):
        with mock.patch.object(frappe, "get_doc", return_value=self.mt(EXEC_TEXT)):
            details = mtm.get_movement_type_details("311")
        self.assertNotIn("validation_rules", details)
        self.assertNotIn(EXEC_TEXT, json.dumps(details))


class TestApprovalRuleTextIsNeverEvaluated(Probe):
    def rule(self, name, level, logic):
        return frappe._dict(
            name=name,
            approval_level=level,
            approver_role="Stock Manager",
            approver_user="u@example.invalid",
            approval_sequence="Sequential",
            escalation_days=1,
            send_notification=0,
            conditional_logic=logic,
        )

    def test_get_approval_rules_returns_every_enabled_rule_without_evaluating_and_without_the_text(
        self,
    ):
        rows = [self.rule("R1", 1, EVAL_TEXT), self.rule("R2", 2, "")]
        with mock.patch.object(frappe, "get_all", return_value=rows) as get_all:
            out = sear.get_approval_rules_for_movement_type(
                "MT-311", {"total_value": 5}
            )
        self.probe.assert_not_called()
        self.assertEqual([r.name for r in out], ["R1", "R2"])
        self.assertNotIn("conditional_logic", get_all.call_args.kwargs["fields"])

    def test_get_next_approvers_does_not_evaluate_or_reload_the_rule(self):
        rows = [self.rule("R1", 1, EVAL_TEXT)]
        with (
            mock.patch.object(frappe, "get_all", return_value=rows),
            mock.patch.object(
                frappe, "get_doc", side_effect=lambda *a, **k: rows[0]
            ) as get_doc,
        ):
            out = sear.get_next_approvers("MT-311", 0, {"total_value": 5})
        self.probe.assert_not_called()
        get_doc.assert_not_called()
        self.assertEqual([a["user"] for a in out], ["u@example.invalid"])

    def test_the_evaluator_and_the_syntax_check_are_gone(self):
        self.assertFalse(hasattr(sear, "evaluate_conditional_logic"))
        self.assertFalse(
            hasattr(sear.StockEntryApprovalRule, "validate_conditional_logic")
        )


class TestASaveNeverStoresTheRetiredText(unittest.TestCase):
    """REST and data import bypass the hidden/read-only flags; validate() empties the field on every save."""

    def fake(self, **fields):
        doc = mock.Mock(**fields)
        doc.approval_level = 1
        return doc

    def test_movement_type_master_validate_empties_validation_rules(self):
        doc = self.fake(validation_rules=EXEC_TEXT)
        mtm.MovementTypeMaster.validate(doc)
        self.assertIsNone(doc.validation_rules)
        doc.validate_movement_code.assert_called_once_with()

    def test_approval_rule_validate_empties_conditional_logic(self):
        doc = self.fake(conditional_logic=EVAL_TEXT)
        sear.StockEntryApprovalRule.validate(doc)
        self.assertIsNone(doc.conditional_logic)
        doc.validate_unique_rule.assert_called_once_with()


class TestNoExecutionPrimitiveInTheApp(unittest.TestCase):
    BANNED_NAMES = {"exec", "eval", "compile", "safe_exec", "safe_eval", "__import__"}
    BANNED_ATTRS = {"exec", "eval", "compile", "safe_exec", "safe_eval"}
    # frappe.<these>(first, ...) only with a literal first argument (no name read from a record or a request)
    LITERAL_FIRST_ARG = {"render_template", "call", "get_attr"}

    @staticmethod
    def string_constants(tree):
        """Names (module or class level) assigned a plain string literal in this file."""
        out = set()
        for n in ast.walk(tree):
            if isinstance(n, ast.Assign) and isinstance(n.value, ast.Constant):
                if isinstance(n.value.value, str):
                    out |= {t.id for t in n.targets if isinstance(t, ast.Name)}
        return out

    @staticmethod
    def is_literal(node, constants):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return True
        if isinstance(
            node, ast.JoinedStr
        ):  # f"{self._API}.name": only string constants of this file inside
            for v in node.values:
                if isinstance(v, ast.Constant):
                    continue
                x = v.value
                if isinstance(x, ast.Name) and x.id in constants:
                    continue
                if (
                    isinstance(x, ast.Attribute)
                    and isinstance(x.value, ast.Name)
                    and x.value.id in ("self", "cls")
                    and x.attr in constants
                ):
                    continue
                return False
            return True
        return False

    def scan(self):
        hits = []
        for path in app_files(".py"):
            rel = os.path.relpath(path, ROOT)
            tree = ast.parse(open(path, encoding="utf8").read(), path)
            constants = self.string_constants(tree)
            for n in ast.walk(tree):
                if isinstance(n, ast.Name) and n.id in self.BANNED_NAMES:
                    hits.append((rel, n.lineno, n.id))
                elif isinstance(n, ast.Attribute) and n.attr in self.BANNED_ATTRS:
                    hits.append((rel, n.lineno, ast.unparse(n)))
                elif isinstance(n, ast.ImportFrom) and (
                    (n.module or "").startswith("frappe.utils.safe_exec")
                    or any(a.name in ("safe_exec", "safe_eval") for a in n.names)
                ):
                    hits.append((rel, n.lineno, ast.unparse(n)))
                elif isinstance(n, ast.Import) and any(
                    a.name.startswith("frappe.utils.safe_exec") for a in n.names
                ):
                    hits.append((rel, n.lineno, ast.unparse(n)))
                elif isinstance(n, ast.Call):
                    f = n.func
                    if (
                        isinstance(f, ast.Name)
                        and f.id == "getattr"
                        and len(n.args) > 1
                        and not (
                            isinstance(n.args[1], ast.Constant)
                            and n.args[1].value not in self.BANNED_ATTRS
                        )
                        and not (
                            rel.endswith("utils.py")
                            and ast.unparse(n) == "getattr(doc, field_name)"
                        )
                    ):
                        hits.append((rel, n.lineno, ast.unparse(n)))
                    if (
                        isinstance(f, ast.Attribute)
                        and f.attr in self.LITERAL_FIRST_ARG
                        and isinstance(f.value, ast.Name)
                        and f.value.id == "frappe"
                        and not (n.args and self.is_literal(n.args[0], constants))
                    ):
                        hits.append((rel, n.lineno, ast.unparse(n)[:80]))
        return hits

    def test_no_execution_primitive_or_dynamic_call_target_in_any_python_file_of_the_app(
        self,
    ):
        self.assertEqual(self.scan(), [])

    def test_the_test_buttons_and_their_server_names_are_gone_from_every_file(self):
        needles = (
            "evaluate_conditional_logic",
            "test_conditional_logic",
            "test_validation_rules",
            "Test Conditional Logic",
            "Test Validation Rules",
        )
        hits = []
        for path in app_files(".py", ".js", ".html", ".json"):
            if os.path.basename(path).startswith("test_"):
                continue  # the DB tests keep their own names (test_conditional_logic is a test)
            text = open(path, encoding="utf8").read()
            hits += [(os.path.relpath(path, ROOT), n) for n in needles if n in text]
        self.assertEqual(hits, [])


class TestTheTwoFieldsAreNoLongerInputs(unittest.TestCase):
    CASES = (
        ("movement_type_master", "validation_rules", "2025-10-20 06:00:00"),
        (
            "stock_entry_approval_rule",
            "conditional_logic",
            "2026-01-29 20:07:52.999604",
        ),
    )

    def test_hidden_and_read_only_and_modified_bumped(self):
        for folder, field, old_modified in self.CASES:
            with open(
                os.path.join(DOCTYPES, folder, folder + ".json"), encoding="utf8"
            ) as f:
                meta = json.load(f)
            (df,) = [x for x in meta["fields"] if x["fieldname"] == field]
            self.assertEqual((df.get("hidden"), df.get("read_only")), (1, 1), field)
            self.assertGreater(meta["modified"], old_modified, folder)


class TestThePatch(unittest.TestCase):
    def run_patch(self, stored, columns=True):
        db = mock.Mock()
        db.table_exists.return_value = columns
        db.has_column.return_value = columns
        get_all = mock.Mock(
            side_effect=lambda doctype, filters, pluck: list(stored.get(doctype, []))
        )
        buf = io.StringIO()
        with (
            mock.patch.object(frappe, "db", db, create=True),
            mock.patch.object(frappe, "get_all", get_all),
            redirect_stdout(buf),
        ):
            total = patch.execute()
        return total, buf.getvalue(), db, get_all

    def test_it_empties_every_stored_value_and_prints_the_counts(self):
        total, out, db, get_all = self.run_patch(
            {
                "Movement Type Master": ["311", "261"],
                "Stock Entry Approval Rule": ["SEAR-0001"],
            }
        )
        self.assertEqual(total, 3)
        self.assertIn(
            "emptied 2 stored value(s) of Movement Type Master.validation_rules", out
        )
        self.assertIn(
            "emptied 1 stored value(s) of Stock Entry Approval Rule.conditional_logic",
            out,
        )
        self.assertIn("emptied 3 stored value(s) in total", out)
        self.assertEqual(
            db.set_value.call_args_list,
            [
                mock.call(
                    "Movement Type Master",
                    "311",
                    "validation_rules",
                    None,
                    update_modified=False,
                ),
                mock.call(
                    "Movement Type Master",
                    "261",
                    "validation_rules",
                    None,
                    update_modified=False,
                ),
                mock.call(
                    "Stock Entry Approval Rule",
                    "SEAR-0001",
                    "conditional_logic",
                    None,
                    update_modified=False,
                ),
            ],
        )
        for c in (
            get_all.call_args_list
        ):  # "is set" = not NULL and not '' (whitespace counts as set)
            self.assertEqual(list(c.kwargs["filters"].values()), [["is", "set"]])

    def test_the_expected_site_prints_zero(self):
        total, out, db, _ = self.run_patch({})
        self.assertEqual(total, 0)
        self.assertIn("emptied 0 stored value(s) in total", out)
        db.set_value.assert_not_called()

    def test_a_site_without_the_columns_is_left_alone(self):
        total, out, db, get_all = self.run_patch(
            {"Movement Type Master": ["311"]}, columns=False
        )
        self.assertEqual(total, 0)
        get_all.assert_not_called()
        self.assertIn("has no column on this site; emptied 0", out)

    def test_patches_txt_lists_it_once_in_pre_model_sync(self):
        # TASKS-482d ruling 2: on this line patches.txt has sections; the patch runs before the schema sync, so it
        # is listed once, in [pre_model_sync], and in no other section. Parsed as Frappe parses it
        # (frappe.modules.patch_handler.parse_as_configfile); a repeated section header fails here as it fails migrate.
        import configparser

        name = "rnd_warehouse_management.patches.v2_4.empty_stored_code_fields"
        path = os.path.join(PKG, "patches.txt")
        with open(path, encoding="utf8") as f:
            lines = [x.strip() for x in f.read().splitlines()]
        self.assertEqual(lines.count(name), 1)
        parser = configparser.ConfigParser(allow_no_value=True, delimiters="\n")
        parser.optionxform = str
        parser.read(path)
        self.assertEqual(
            sorted(parser.sections()), ["post_model_sync", "pre_model_sync"]
        )
        self.assertIn(name, list(parser["pre_model_sync"]))
        self.assertNotIn(name, list(parser["post_model_sync"]))
        self.assertTrue(
            os.path.isfile(
                os.path.join(PKG, "patches", "v2_4", "empty_stored_code_fields.py")
            )
        )
        self.assertTrue(
            os.path.isfile(os.path.join(PKG, "patches", "v2_4", "__init__.py"))
        )


if __name__ == "__main__":
    unittest.main()
