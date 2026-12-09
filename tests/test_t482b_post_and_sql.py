"""TASKS-482b ruling 5: writers accept POST only; the f-string SQL around an item code is parameterised.

POST only: the request goes through Frappe's own `frappe.handler.execute_cmd` (the path of /api/method/<cmd>), which
checks `is_whitelisted` and then `is_valid_http_method` before it calls the function. A GET to a POST-only function
must be refused with PermissionError (HTTP 403) before the function's first statement (its role check) runs, so
nothing is read or changed; POST still reaches the function; every other whitelisted function still accepts GET.
SQL: `utils.get_inventory_turnover` passes the item code as a query parameter, never as SQL text; a static check
fails on any f-string SQL in the package whose interpolated fragment is built from a formatted value.
DB-free: frappe is the real package, the request, session and database are fakes.
Run with `python -m pytest tests/test_t482b_post_and_sql.py` from the repository root.
"""

import ast
import importlib
import inspect
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
PKG = os.path.join(ROOT, "rnd_warehouse_management")
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import frappe  # noqa: E402

with mock.patch.object(
    frappe, "logger"
):  # importing the handler opens log files under ../logs otherwise
    import frappe.handler  # noqa: E402

import test_t482_role_checks as rc  # noqa: E402
from rnd_warehouse_management.rnd_warehouse_management import utils  # noqa: E402


def required_args(fn):
    # a value of the annotated type where there is one: Frappe validates annotated arguments before the call
    return {
        p.name: {str: "x", int: 1, float: 1.0}.get(p.annotation)
        for p in inspect.signature(fn).parameters.values()
        if p.default is p.empty
        and p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
    }


class Request(unittest.TestCase):
    """One fake HTTP request per call: frappe.local holds the request method and the form; the session user holds
    only `All`, so a function that is entered refuses at its role check (its first statement) and reads nothing."""

    def setUp(self):
        self.db, self.get_doc, self.get_all = mock.Mock(), mock.Mock(), mock.Mock()
        for name, value in (
            ("db", self.db),
            ("get_doc", self.get_doc),
            ("get_all", self.get_all),
            ("get_list", self.get_all),
            ("logger", mock.Mock()),
            ("session", frappe._dict(user="clerk@example.invalid")),
            (
                "get_installed_apps",
                mock.Mock(
                    return_value=["frappe", "erpnext", "rnd_warehouse_management"]
                ),
            ),
            ("override_whitelisted_method", mock.Mock(side_effect=lambda cmd: cmd)),
        ):
            p = mock.patch.object(frappe, name, value, create=True)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(frappe.handler, "get_server_script_map", return_value={})
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self.release_local)

    def release_local(self):
        for name in ("request", "form_dict", "flags", "message_log", "lang"):
            try:
                delattr(frappe.local, name)
            except AttributeError:
                pass

    def send(self, http_method, module, name):
        """Return (exception, how many times the function's role check read the session roles)."""
        fn = getattr(importlib.import_module(module), name)
        frappe.local.request = frappe._dict(method=http_method)
        frappe.local.form_dict = frappe._dict(required_args(fn))
        frappe.local.flags = frappe._dict()
        frappe.local.message_log = []
        frappe.local.lang = "en"
        get_roles = mock.Mock(return_value=["All"])
        with mock.patch.object(frappe, "get_roles", get_roles):
            try:
                frappe.handler.execute_cmd(f"{module}.{name}")
            except Exception as e:  # noqa: BLE001
                return e, get_roles.call_count
        return None, get_roles.call_count

    def untouched(self):
        self.assertEqual(
            (self.db.mock_calls, self.get_doc.mock_calls, self.get_all.mock_calls),
            ([], [], []),
        )


class TestWritersAcceptPostOnly(Request):
    def post_only(self):
        return [(m, f) for m, fs in rc.POST_ONLY.items() for f in fs]

    def test_a_get_is_refused_before_the_function_runs(self):
        for module, name in self.post_only():
            for http_method in ("GET", "PUT", "DELETE"):
                with self.subTest(name=name, method=http_method):
                    exc, entered = self.send(http_method, module, name)
                    self.assertIsInstance(exc, frappe.PermissionError)
                    self.assertEqual(str(exc), "Not permitted")
                    self.assertEqual(
                        entered, 0
                    )  # the role check, the first statement, never ran
        self.assertEqual(frappe.PermissionError.http_status_code, 403)
        self.untouched()

    def test_a_post_reaches_the_function(self):
        for module, name in self.post_only():
            with self.subTest(name=name):
                exc, entered = self.send("POST", module, name)
                self.assertIsInstance(exc, frappe.PermissionError)
                self.assertIn(
                    "You do not have a role that may use this function", str(exc)
                )
                self.assertEqual(entered, 1)
        self.untouched()

    def test_every_other_whitelisted_function_still_accepts_get(self):
        readers = [
            (m, f)
            for m, fs in rc.DECLARED.items()
            for f in fs
            if f not in rc.POST_ONLY.get(m, ())
        ]
        self.assertEqual(len(readers), 73 - 16)
        for module, name in readers:
            with self.subTest(name=name):
                exc, entered = self.send("GET", module, name)
                self.assertIn(
                    "You do not have a role that may use this function", str(exc)
                )
                self.assertEqual(entered, 1)
        self.untouched()


class TestTheItemCodeIsAQueryParameter(unittest.TestCase):
    ITEM = "ITEM-1' OR '1'='1"

    def run_turnover(self, item_code):
        db = mock.Mock()
        db.exists.return_value = True
        db.sql.return_value = []
        with (
            mock.patch.object(frappe, "db", db, create=True),
            mock.patch.object(frappe, "get_roles", return_value=["Stock User", "All"]),
            mock.patch.object(frappe, "get_system_settings", return_value="UTC"),
            mock.patch.object(frappe, "log_error"),
        ):
            out = utils.get_inventory_turnover(
                "Stores - X", item_code=item_code, period_days=30
            )
        self.assertEqual(out["status"], "no_data", out)
        self.assertEqual(db.sql.call_count, 1)
        return db.sql.call_args

    def test_the_item_code_is_never_in_the_sql_text(self):
        call = self.run_turnover(self.ITEM)
        query, values = call.args
        self.assertNotIn("ITEM-1", query)
        self.assertNotIn("OR '1'='1", query)
        self.assertIn("AND sle.item_code = %s", query)
        self.assertEqual(values[0], "Stores - X")
        self.assertEqual(values[-1], self.ITEM)
        self.assertEqual(len(values), 4)
        self.assertEqual(query.count("%s"), len(values))
        self.assertEqual(call.kwargs, {"as_dict": True})

    def test_without_an_item_code_there_is_no_item_condition(self):
        query, values = self.run_turnover(None).args
        self.assertNotIn("item_code = ", query)
        self.assertEqual(len(values), 3)
        self.assertEqual(query.count("%s"), len(values))


def formatted(node):
    """True when node builds text from a value: an f-string with a formatted value, str.format, or %."""
    for n in ast.walk(node):
        if isinstance(n, ast.JoinedStr) and any(
            isinstance(v, ast.FormattedValue) for v in n.values
        ):
            return True
        if (
            isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute)
            and n.func.attr == "format"
        ):
            return True
        if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Mod):
            return True
    return False


class TestNoSqlTextIsBuiltFromAValue(unittest.TestCase):
    """Every db.sql whose query is an f-string interpolates only fragments that are not built from a value."""

    def sql_fstrings(self):
        for d, dirs, files in os.walk(PKG):
            dirs[:] = [x for x in dirs if x != "__pycache__"]
            for f in files:
                if not f.endswith(".py"):
                    continue
                path = os.path.join(d, f)
                tree = ast.parse(open(path, encoding="utf8").read(), path)
                for fn in ast.walk(tree):
                    if not isinstance(fn, ast.FunctionDef):
                        continue
                    for n in ast.walk(fn):
                        if (
                            isinstance(n, ast.Call)
                            and ast.unparse(n.func).endswith("db.sql")
                            and n.args
                            and isinstance(n.args[0], ast.JoinedStr)
                        ):
                            yield os.path.relpath(path, ROOT), fn, n.args[0]

    def test_the_interpolated_fragments(self):
        seen, bad = [], []
        for path, fn, query in self.sql_fstrings():
            for v in query.values:
                if not isinstance(v, ast.FormattedValue):
                    continue
                name = ast.unparse(v.value)
                seen.append((os.path.basename(path), fn.name, name))
                if not isinstance(v.value, ast.Name):
                    bad.append((path, fn.name, name, "not a plain name"))
                    continue
                for a in ast.walk(fn):
                    targets = (
                        a.targets
                        if isinstance(a, ast.Assign)
                        else [a.target]
                        if isinstance(a, ast.AugAssign)
                        else []
                    )
                    if any(
                        isinstance(t, ast.Name) and t.id == name for t in targets
                    ) and formatted(a.value):
                        bad.append((path, fn.name, name, ast.unparse(a)))
        self.assertEqual(bad, [])
        self.assertEqual(
            sorted(seen),
            [
                ("utils.py", "get_inventory_turnover", "item_condition"),
                ("warehouse.py", "get_kardex", "where_clause"),
                ("warehouse.py", "get_oos_risk_list", "wh_cond"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
