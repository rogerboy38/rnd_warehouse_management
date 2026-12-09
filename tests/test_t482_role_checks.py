"""TASKS-482 H.2: every whitelisted function of the app starts with its role check.

The table below declares, for every @frappe.whitelist function of the package, the role class it serves (classes
live in rnd_warehouse_management/access.py). The AST walk fails when a whitelisted function is missing from the
table, when the table names a function that is no longer whitelisted, or when the first statement after the
docstring is not `require_roles(<its class>)`. The behaviour tests import every module and call every whitelisted
function as a user without the role: each must raise frappe.PermissionError (403) before it touches the database.
DB-free. Run with `python -m pytest tests/test_t482_role_checks.py` from the repository root.
"""

import ast
import importlib
import inspect
import json
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(ROOT, "rnd_warehouse_management")
sys.path.insert(0, ROOT)

import frappe  # noqa: E402

from rnd_warehouse_management import access  # noqa: E402

R = "rnd_warehouse_management.rnd_warehouse_management."
DECLARED = {
    "rnd_warehouse_management.api.api": {
        "get_material_status": "WORK_ORDER_READERS",
        "get_work_order_summary": "WORK_ORDER_READERS",
    },
    R + "batch_traceability": {
        "get_batch_genealogy": "TRACEABILITY_READERS",
        "generate_coa": "TRACEABILITY_READERS",
        "hold_batch": "QUALITY_WRITERS",
        "release_batch": "QUALITY_WRITERS",
        "get_full_traceability": "TRACEABILITY_READERS",
    },
    R + "doctype.movement_type_master.movement_type_master": {
        "get_movement_type_details": "MOVEMENT_TYPE_READERS",
        "get_active_movement_types": "MOVEMENT_TYPE_READERS",
        "validate_movement_type_for_stock_entry": "MOVEMENT_TYPE_READERS",
    },
    R + "doctype.stock_entry_approval_rule.stock_entry_approval_rule": {
        "get_approval_rules_for_movement_type": "APPROVAL_RULE_READERS",
        "get_next_approvers": "APPROVAL_RULE_READERS",
    },
    R + "doctype.stock_entry_audit_log.stock_entry_audit_log": {
        "create_audit_log": "AUDIT_LOG_WRITERS",
        "get_audit_trail": "AUDIT_LOG_READERS",
        "get_approval_history": "AUDIT_LOG_READERS",
        "get_field_change_history": "AUDIT_LOG_READERS",
    },
    R + "iot_pipeline": {
        "validate_sensor_reading": "IOT_READERS",
        "check_sensor_health": "IOT_READERS",
        "detect_sensor_drift": "IOT_READERS",
        "get_aggregated_readings": "IOT_READERS",
        "report_buffer_status": "IOT_WRITERS",
        "get_pipeline_dashboard": "IOT_READERS",
    },
    R + "manufacturing_quality_bridge": {
        "get_active_work_orders_for_zone": "WORK_ORDER_READERS",
        "get_zone_sensors_for_work_order": "WORK_ORDER_READERS",
        "evaluate_quality_reading": "IOT_READERS",
        "evaluate_production_quality": "IOT_READERS",
        "calculate_batch_quality_score": "IOT_READERS",
        "log_process_deviation": "WORK_ORDER_WRITERS",
        "get_production_status": "WORK_ORDER_READERS",
        "get_quality_rules": "IOT_READERS",
    },
    R + "page.approval_dashboard.approval_dashboard": {
        "get_dashboard_data": "APPROVAL_DASHBOARD_ROLES",
        "bulk_approve": "APPROVAL_DASHBOARD_ROLES",
        "get_movement_types_for_filter": "APPROVAL_DASHBOARD_ROLES",
    },
    R + "plc_integration": {
        "get_plc_register_map": "IOT_READERS",
        "get_plc_config": "IOT_READERS",
        "get_plc_alarms": "IOT_READERS",
        "convert_raw_to_engineering": "IOT_READERS",
        "check_plc_alarm": "IOT_READERS",
        "forward_plc_alarm": "IOT_WRITERS",
        "get_plc_sensor_types": "IOT_READERS",
        "get_combined_dashboard": "IOT_READERS",
        "validate_plc_connection_config": "IOT_READERS",
    },
    R + "sensor_discovery": {
        "get_sensor_registry": "IOT_READERS",
        "register_new_sensor": "IOT_WRITERS",
        "validate_reading": "IOT_READERS",
        "get_sensor_health": "IOT_READERS",
        "get_sensor_config_for_rpi": "IOT_READERS",
    },
    R + "stock_entry": {
        "get_movement_type_details_for_ui": "MOVEMENT_TYPE_OR_RULE_READERS"
    },
    R + "utils": {
        "get_material_assessment_status": "STOCK_READERS",
        "get_inventory_turnover": "STOCK_READERS",
        "get_stock_aging_report": "STOCK_READERS",
        "get_reorder_suggestions": "STOCK_READERS",
        "get_warehouse_summary_dashboard": "STOCK_READERS",
        "batch_update_material_assessments": "STOCK_READERS",
    },
    R + "warehouse": {
        "create_warehouse_hierarchy": "WAREHOUSE_WRITERS",
        "get_warehouse_dashboard_data": "WAREHOUSE_READERS",
        "get_item_stock_locations": "STOCK_READERS",
        "get_kardex": "STOCK_READERS",
        "get_oos_risk_list": "STOCK_READERS",
        "get_warehouses_by_type": "WAREHOUSE_READERS",
        "get_zone_temperature_status": "WAREHOUSE_READERS",
        "assign_warehouse_zone": "WAREHOUSE_WRITERS",
        "update_warehouse_temperature": "WAREHOUSE_WRITERS",
    },
    R + "warehouse_monitoring": {
        "get_zone_status_summary": "WAREHOUSE_READERS",
        "configure_zone": "WAREHOUSE_WRITERS",
    },
    R + "work_order": {
        "update_work_order_zone_status": "WORK_ORDER_WRITERS",
        "get_work_order_material_status": "WORK_ORDER_READERS",
    },
    "rnd_warehouse_management.scripts.migrate_temperature": {
        "run_migration": "SYSTEM_MANAGERS"
    },
    "rnd_warehouse_management.utils.temperature": {
        "validate_temperature_spec": "WAREHOUSE_READERS",
        "auto_calculate_range": "WAREHOUSE_READERS",
        "check_temperature_alerts": "WAREHOUSE_READERS",
    },
    "rnd_warehouse_management.warehouse_monitoring": {
        "parse_and_update_temperature": "WAREHOUSE_WRITERS",
        "check_environmental_status": "WAREHOUSE_READERS",
    },
}
# TASKS-482b ruling 5: the whitelisted functions that write or act accept POST only; every other one is unchanged
# (frappe.whitelist() without methods: GET, POST, PUT, DELETE)
POST_ONLY = {
    R + "batch_traceability": ("hold_batch", "release_batch"),
    R + "doctype.stock_entry_audit_log.stock_entry_audit_log": ("create_audit_log",),
    R + "iot_pipeline": ("report_buffer_status",),
    R + "plc_integration": ("forward_plc_alarm",),
    R + "sensor_discovery": ("register_new_sensor",),
    R + "manufacturing_quality_bridge": ("log_process_deviation",),
    R + "page.approval_dashboard.approval_dashboard": ("bulk_approve",),
    R + "warehouse": (
        "create_warehouse_hierarchy",
        "assign_warehouse_zone",
        "update_warehouse_temperature",
    ),
    R + "warehouse_monitoring": ("configure_zone",),
    R + "work_order": ("update_work_order_zone_status",),
    R + "utils": ("batch_update_material_assessments",),
    "rnd_warehouse_management.scripts.migrate_temperature": ("run_migration",),
    "rnd_warehouse_management.warehouse_monitoring": ("parse_and_update_temperature",),
}
ALL_METHODS = ["GET", "POST", "PUT", "DELETE"]
# the three entry points of the stored-code finding
ENTRY_POINTS = (
    (
        R + "doctype.movement_type_master.movement_type_master",
        "validate_movement_type_for_stock_entry",
    ),
    (
        R + "doctype.stock_entry_approval_rule.stock_entry_approval_rule",
        "get_approval_rules_for_movement_type",
    ),
    (
        R + "doctype.stock_entry_approval_rule.stock_entry_approval_rule",
        "get_next_approvers",
    ),
)


def is_whitelist(decorator):
    return "whitelist" in ast.unparse(decorator)


def found():
    """{module: {function: FunctionDef}} for every whitelisted function of the package (any nesting)."""
    out = {}
    for d, dirs, files in os.walk(PKG):
        dirs[:] = [x for x in dirs if x != "__pycache__"]
        for f in files:
            if not f.endswith(".py"):
                continue
            path = os.path.join(d, f)
            module = os.path.relpath(path, ROOT)[:-3].replace(os.sep, ".")
            tree = ast.parse(open(path, encoding="utf8").read(), path)
            for n in ast.walk(tree):
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(
                    is_whitelist(x) for x in n.decorator_list
                ):
                    out.setdefault(module, {})[n.name] = n
            for n in ast.walk(
                tree
            ):  # frappe.whitelist()(fn) registration without a decorator
                if (
                    isinstance(n, ast.Call)
                    and isinstance(n.func, ast.Call)
                    and "whitelist" in ast.unparse(n.func.func)
                ):
                    out.setdefault(module, {})[
                        ast.unparse(n.args[0]) if n.args else "?"
                    ] = None
    return out


def first_statement(fn):
    body = fn.body
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        body = body[1:]
    return body[0] if body else None


def is_check(stmt, cls):
    return (
        isinstance(stmt, ast.Expr)
        and isinstance(stmt.value, ast.Call)
        and isinstance(stmt.value.func, ast.Name)
        and stmt.value.func.id == "require_roles"
        and len(stmt.value.args) == 1
        and not stmt.value.keywords
        and isinstance(stmt.value.args[0], ast.Name)
        and stmt.value.args[0].id == cls
    )


OUTSIDER_POOL = (
    "Guest",
    "All",
    "Desk User",
    "Accounts User",
    "Sales User",
    "Purchase User",
    "Auditor",
    "Blogger",
    "Stock User",
    "Stock Manager",
    "Warehouse Manager",
    "Warehouse Supervisor",
    "Item Manager",
    "Quality Manager",
    "Manufacturing User",
    "IoT Reader",
    "IoT Device",
)

# every class pinned to its exact tuple (a role added or dropped anywhere fails here)
CLASS_ROLES = {
    "SYSTEM_MANAGERS": ("System Manager",),
    "MOVEMENT_TYPE_READERS": ("System Manager", "Stock Manager", "Stock User"),
    "APPROVAL_RULE_READERS": ("System Manager", "Warehouse Manager", "Stock User"),
    "MOVEMENT_TYPE_OR_RULE_READERS": (
        "System Manager",
        "Stock Manager",
        "Stock User",
        "Warehouse Manager",
    ),
    "AUDIT_LOG_READERS": (
        "System Manager",
        "Warehouse Manager",
        "Stock User",
        "Auditor",
    ),
    "AUDIT_LOG_WRITERS": ("System Manager",),
    "APPROVAL_DASHBOARD_ROLES": (
        "System Manager",
        "Stock User",
        "Warehouse Manager",
        "Warehouse Supervisor",
    ),
    "WORK_ORDER_READERS": ("System Manager", "Manufacturing User", "Stock User"),
    "WORK_ORDER_WRITERS": ("System Manager", "Manufacturing User"),
    "WAREHOUSE_READERS": (
        "System Manager",
        "Item Manager",
        "Stock User",
        "Sales User",
        "Purchase User",
        "Accounts User",
        "Manufacturing User",
    ),
    "WAREHOUSE_WRITERS": ("System Manager", "Item Manager"),
    "STOCK_READERS": ("System Manager", "Stock Manager", "Stock User"),
    "TRACEABILITY_READERS": (
        "System Manager",
        "Item Manager",
        "Quality Manager",
        "Stock User",
    ),
    "QUALITY_WRITERS": ("System Manager", "Quality Manager"),
    "IOT_READERS": ("System Manager", "IoT Reader", "IoT Device"),
    "IOT_WRITERS": ("System Manager", "IoT Device"),
}

# this app's own DocTypes: (folder, permission kinds, class) -- the class must equal the JSON's roles with that right
DOCTYPE_CLASSES = (
    ("movement_type_master", ("read",), "MOVEMENT_TYPE_READERS"),
    ("stock_entry_approval_rule", ("read",), "APPROVAL_RULE_READERS"),
    ("stock_entry_audit_log", ("read",), "AUDIT_LOG_READERS"),
    ("stock_entry_audit_log", ("write", "create"), "AUDIT_LOG_WRITERS"),
)


class TestTheClasses(unittest.TestCase):
    def test_every_class_is_pinned_to_its_exact_tuple(self):
        self.assertEqual(set(access.CLASSES), set(CLASS_ROLES))
        for cls, roles in CLASS_ROLES.items():
            self.assertEqual(getattr(access, cls), roles, cls)

    def test_the_classes_of_the_apps_doctypes_match_their_json_permissions(self):
        for folder, rights, cls in DOCTYPE_CLASSES:
            path = os.path.join(
                PKG, "rnd_warehouse_management", "doctype", folder, folder + ".json"
            )
            with open(path, encoding="utf8") as f:
                perms = json.load(f)["permissions"]
            roles = {
                p["role"]
                for p in perms
                if any(p.get(r) for r in rights) and not p.get("permlevel")
            }
            self.assertEqual(set(getattr(access, cls)), roles, (folder, rights, cls))

    def test_the_union_class_is_the_union(self):
        self.assertEqual(
            set(access.MOVEMENT_TYPE_OR_RULE_READERS),
            set(access.MOVEMENT_TYPE_READERS) | set(access.APPROVAL_RULE_READERS),
        )


class TestEveryWhitelistedFunctionIsDeclared(unittest.TestCase):
    def test_the_walk_finds_the_73_functions(self):
        self.assertEqual(sum(len(v) for v in found().values()), 73)

    def test_no_undeclared_and_no_stale_declaration(self):
        have = {(m, f) for m, fs in found().items() for f in fs}
        want = {(m, f) for m, fs in DECLARED.items() for f in fs}
        self.assertEqual(sorted(have - want), [], "whitelisted but not declared")
        self.assertEqual(sorted(want - have), [], "declared but not whitelisted")

    def test_no_function_is_open_to_guests(self):
        for m, fs in found().items():
            for name, fn in fs.items():
                self.assertIsNotNone(
                    fn, f"{m}.{name} is whitelisted without a decorator"
                )
                for d in fn.decorator_list:
                    self.assertNotIn("allow_guest", ast.unparse(d), f"{m}.{name}")

    def test_the_first_statement_is_the_check_of_its_class(self):
        bad = []
        for m, fs in found().items():
            for name, fn in fs.items():
                cls = DECLARED.get(m, {}).get(name)
                stmt = first_statement(fn) if fn else None
                if cls is None or not is_check(stmt, cls):
                    bad.append((m, name, cls, ast.unparse(stmt) if stmt else None))
        self.assertEqual(bad, [])

    def test_every_declared_class_exists_and_is_a_tuple_of_roles_without_guest_or_all(
        self,
    ):
        for cls in {c for fs in DECLARED.values() for c in fs.values()}:
            self.assertIn(cls, access.CLASSES)
            roles = getattr(access, cls)
            self.assertIsInstance(roles, tuple, cls)
            self.assertTrue(roles, cls)
            self.assertTrue(all(isinstance(r, str) and r for r in roles), cls)
            self.assertFalse({"Guest", "All"} & set(roles), cls)
        for cls in access.CLASSES:
            self.assertIsInstance(getattr(access, cls), tuple, cls)


class TestTheHttpMethods(unittest.TestCase):
    """Ruling 5: the decorator of every whitelisted function, pinned: POST only for POST_ONLY, no methods otherwise."""

    def test_post_only_has_16_declared_functions(self):
        pairs = [(m, f) for m, fs in POST_ONLY.items() for f in fs]
        self.assertEqual(len(pairs), 16)
        self.assertEqual([p for p in pairs if p[1] not in DECLARED.get(p[0], {})], [])

    def test_every_function_of_a_writers_class_is_post_only(self):
        for m, fs in DECLARED.items():
            for name, cls in fs.items():
                if cls.endswith("_WRITERS"):
                    self.assertIn(name, POST_ONLY.get(m, ()), (m, name, cls))

    def test_the_decorator_of_every_whitelisted_function(self):
        post = ast.unparse(ast.parse('frappe.whitelist(methods=["POST"])'))
        bad = []
        for m, fs in found().items():
            for name, fn in fs.items():
                want = post if name in POST_ONLY.get(m, ()) else "frappe.whitelist()"
                have = [ast.unparse(d) for d in fn.decorator_list if is_whitelist(d)]
                if have != [want]:
                    bad.append((m, name, have, want))
        self.assertEqual(bad, [])

    def test_the_methods_frappe_registered_for_every_whitelisted_function(self):
        for m, fs in DECLARED.items():
            mod = importlib.import_module(m)
            for name in fs:
                want = ["POST"] if name in POST_ONLY.get(m, ()) else ALL_METHODS
                self.assertEqual(
                    frappe.allowed_http_methods_for_whitelisted_func[
                        getattr(mod, name)
                    ],
                    want,
                    (m, name),
                )


class TestRequireRoles(unittest.TestCase):
    def call(self, user_roles, roles, msgprint=None):
        self.msgprint = msgprint or mock.Mock()
        with (
            mock.patch.object(frappe, "get_roles", return_value=user_roles),
            mock.patch.object(frappe, "msgprint", self.msgprint),
        ):
            return access.require_roles(roles)

    def test_a_refusal_queues_exactly_one_message_with_the_sentence(self):
        with self.assertRaises(frappe.PermissionError) as cm:
            self.call(["All", "Accounts User"], access.MOVEMENT_TYPE_READERS)
        self.msgprint.assert_called_once_with(
            str(cm.exception), title="Not permitted / No permitido", indicator="red"
        )
        self.assertIn("No tiene un rol", self.msgprint.call_args.args[0])

    def test_a_pass_queues_no_message(self):
        self.call(["All", "Stock User"], access.MOVEMENT_TYPE_READERS)
        self.msgprint.assert_not_called()

    def test_the_refusal_still_raises_when_the_message_cannot_be_shown(self):
        for exc in (
            RuntimeError("no request"),
            frappe.ValidationError("x"),
            AttributeError("message_log"),
        ):
            with self.assertRaises(frappe.PermissionError):
                self.call(
                    ["Guest"], access.IOT_READERS, msgprint=mock.Mock(side_effect=exc)
                )

    def test_the_real_msgprint_reads_nothing_from_the_database(self):
        db = mock.Mock()
        log = []
        with (
            mock.patch.object(frappe, "get_roles", return_value=["Guest"]),
            mock.patch.object(frappe, "db", db, create=True),
            mock.patch.object(frappe, "message_log", log, create=True),
            mock.patch.object(frappe, "flags", frappe._dict(), create=True),
        ):
            with self.assertRaises(frappe.PermissionError):
                access.require_roles(access.SYSTEM_MANAGERS)
        self.assertEqual(db.mock_calls, [])
        self.assertEqual(len(log), 1)
        self.assertEqual(
            (log[0].title, log[0].indicator), ("Not permitted / No permitido", "red")
        )

    def test_a_user_with_one_of_the_roles_passes(self):
        self.assertIsNone(
            self.call(["All", "Stock User"], access.MOVEMENT_TYPE_READERS)
        )

    def test_a_user_without_any_of_the_roles_gets_403_with_an_english_and_spanish_sentence(
        self,
    ):
        with self.assertRaises(frappe.PermissionError) as cm:
            self.call(
                ["All", "Desk User", "Accounts User"], access.MOVEMENT_TYPE_READERS
            )
        self.assertEqual(frappe.PermissionError.http_status_code, 403)
        msg = str(cm.exception)
        self.assertIn("You do not have a role that may use this function", msg)
        self.assertIn("No tiene un rol que pueda usar esta función", msg)
        self.assertIn("Stock Manager", msg)

    def test_a_guest_is_refused_everywhere(self):
        for cls in access.CLASSES:
            with self.assertRaises(frappe.PermissionError, msg=cls):
                self.call(["Guest"], getattr(access, cls))


class TestEveryFunctionRefusesBeforeAnyRead(unittest.TestCase):
    """Call every whitelisted function as a desk user who holds no role of its class; nothing may be read."""

    def outsider_roles(self, cls):
        roles = set(getattr(access, cls))
        return [r for r in OUTSIDER_POOL if r not in roles]

    def test_each_outsider_role_alone_is_refused_by_every_class_without_it(self):
        db, get_doc, get_all, msgprint = (
            mock.Mock(),
            mock.Mock(),
            mock.Mock(),
            mock.Mock(),
        )
        refusals = 0
        admitted = []
        for module, fs in DECLARED.items():
            mod = importlib.import_module(module)
            for name, cls in fs.items():
                fn = getattr(mod, name)
                args = [
                    None
                    for p in inspect.signature(fn).parameters.values()
                    if p.default is p.empty
                    and p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
                ]
                for role in self.outsider_roles(cls):
                    with (
                        mock.patch.object(
                            frappe, "get_roles", return_value=["All", role]
                        ),
                        mock.patch.object(frappe, "db", db, create=True),
                        mock.patch.object(frappe, "get_doc", get_doc),
                        mock.patch.object(frappe, "get_all", get_all),
                        mock.patch.object(frappe, "get_list", get_all),
                        mock.patch.object(frappe, "msgprint", msgprint),
                    ):
                        try:
                            fn(*args)
                        except frappe.PermissionError:
                            refusals += 1
                            continue
                        except Exception:  # noqa: BLE001
                            pass
                        admitted.append((module, name, role))
        self.assertEqual(admitted, [])
        self.assertEqual(
            (db.mock_calls, get_doc.mock_calls, get_all.mock_calls), ([], [], [])
        )
        self.assertEqual(
            msgprint.call_count, refusals
        )  # one queued sentence per refusal
        self.assertTrue(refusals)

    def test_each_one_raises_permission_error_and_touches_no_data(self):
        db, get_doc, get_all, msgprint = (
            mock.Mock(),
            mock.Mock(),
            mock.Mock(),
            mock.Mock(),
        )
        refusals = 0
        missing = []
        for module, fs in DECLARED.items():
            mod = importlib.import_module(module)
            for name, cls in fs.items():
                fn = getattr(mod, name)
                args = [
                    None
                    for p in inspect.signature(fn).parameters.values()
                    if p.default is p.empty
                    and p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
                ]
                with (
                    mock.patch.object(
                        frappe, "get_roles", return_value=self.outsider_roles(cls)
                    ),
                    mock.patch.object(frappe, "db", db, create=True),
                    mock.patch.object(frappe, "get_doc", get_doc),
                    mock.patch.object(frappe, "get_all", get_all),
                    mock.patch.object(frappe, "get_list", get_all),
                    mock.patch.object(frappe, "msgprint", msgprint),
                ):
                    try:
                        fn(*args)
                    except frappe.PermissionError:
                        refusals += 1
                        continue
                    except Exception as e:  # noqa: BLE001
                        missing.append((module, name, type(e).__name__))
                        continue
                    missing.append((module, name, "returned"))
        self.assertEqual(missing, [])
        self.assertEqual(
            (db.mock_calls, get_doc.mock_calls, get_all.mock_calls), ([], [], [])
        )
        self.assertEqual(
            msgprint.call_count, refusals
        )  # one queued sentence per refusal
        self.assertTrue(refusals)

    def test_the_three_entry_points_let_their_readers_in(self):
        for module, name in ENTRY_POINTS:
            fn = getattr(importlib.import_module(module), name)
            for role in getattr(access, DECLARED[module][name]):
                with (
                    mock.patch.object(frappe, "get_roles", return_value=["All", role]),
                    mock.patch.object(frappe, "get_all", return_value=[]),
                    mock.patch.object(
                        frappe, "get_doc", side_effect=frappe.DoesNotExistError
                    ),
                ):
                    fn(
                        "MT-311", stock_entry_data={}
                    )  # passes the check; the fake data says "nothing there"


if __name__ == "__main__":
    unittest.main()
