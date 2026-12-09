"""TASKS-482b ruling 1: the IoT roles "IoT Device" and "IoT Reader".

IOT_WRITERS = System Manager, IoT Device; IOT_READERS = System Manager, IoT Reader, IoT Device; Desk User is in
neither class. The app creates both roles when missing, at install (after_install) and after every migrate
(hooks.after_migrate), and never changes a role the site already has. A desk user without either role is refused
(403, the bilingual sentence) on an IoT read and an IoT write; a user holding only IoT Device passes the three device
writes and is refused by every whitelisted function outside the IoT classes. DB-free: frappe is the real package,
every DB call is a mock. Run with `python -m pytest tests/test_t482b_iot_roles.py` from the repository root.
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

import test_t482_role_checks as rc  # noqa: E402
from rnd_warehouse_management import access, install  # noqa: E402

R = "rnd_warehouse_management.rnd_warehouse_management."
IOT_CLASSES = ("IOT_READERS", "IOT_WRITERS")
# a user holding only IoT Device: a Website User (the role has no desk access), so Frappe adds no Desk User
DEVICE_ONLY = ["IoT Device", "All", "Guest"]
READER_ONLY = ["IoT Reader", "Desk User", "All", "Guest"]
DESK_USER = ["Accounts User", "Desk User", "All", "Guest"]
DEVICE_WRITES = (
    (
        R + "sensor_discovery",
        "register_new_sensor",
        ("T482B Sensor",),
        {"rpi_id": "rpi-t482b", "zone": "Zone T"},
    ),
    (R + "iot_pipeline", "report_buffer_status", ("rpi-t482b",), {"buffered_count": 3}),
    (
        R + "plc_integration",
        "forward_plc_alarm",
        ("PLC_Temperature", 105.0, "critical"),
        {},
    ),
)


def required_args(fn):
    return [
        None
        for p in inspect.signature(fn).parameters.values()
        if p.default is p.empty
        and p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
    ]


class Fakes(unittest.TestCase):
    def setUp(self):
        self.db = mock.Mock()
        self.get_doc = mock.Mock()
        self.get_all = mock.Mock()
        self.msgprint = mock.Mock()
        meta = mock.Mock()
        meta.get_field.return_value = frappe._dict(
            options="Ford Temperature\nPLC_Temperature"
        )
        self.get_meta = mock.Mock(return_value=meta)
        for name, value in (
            ("db", self.db),
            ("get_doc", self.get_doc),
            ("get_all", self.get_all),
            ("get_list", self.get_all),
            ("msgprint", self.msgprint),
            ("get_meta", self.get_meta),
            ("logger", mock.Mock()),
            ("get_system_settings", mock.Mock(return_value="UTC")),
        ):
            p = mock.patch.object(frappe, name, value, create=True)
            p.start()
            self.addCleanup(p.stop)

    def as_user(self, roles):
        p = mock.patch.object(frappe, "get_roles", return_value=list(roles))
        p.start()
        self.addCleanup(p.stop)

    def untouched(self):
        self.assertEqual(
            (self.db.mock_calls, self.get_doc.mock_calls, self.get_all.mock_calls),
            ([], [], []),
        )


class TestTheClasses(unittest.TestCase):
    def test_the_two_iot_classes(self):
        self.assertEqual(access.IOT_WRITERS, ("System Manager", "IoT Device"))
        self.assertEqual(
            access.IOT_READERS, ("System Manager", "IoT Reader", "IoT Device")
        )

    def test_desk_user_leaves_both_classes(self):
        for cls in IOT_CLASSES:
            self.assertNotIn("Desk User", getattr(access, cls), cls)

    def test_no_other_class_names_an_iot_role(self):
        for cls in access.CLASSES:
            if cls not in IOT_CLASSES:
                self.assertFalse(
                    {"IoT Device", "IoT Reader"} & set(getattr(access, cls)), cls
                )


class TestTheRolesAreCreated(unittest.TestCase):
    def run_ensure(self, existing):
        db = mock.Mock()
        db.exists.side_effect = lambda doctype, name: name in existing
        docs = []

        def get_doc(d):
            doc = mock.Mock()
            docs.append((d, doc))
            return doc

        with (
            mock.patch.object(frappe, "db", db, create=True),
            mock.patch.object(frappe, "get_doc", side_effect=get_doc),
        ):
            install.ensure_app_roles()
        return db, docs

    def test_the_app_roles_are_the_roles_of_the_iot_classes(self):
        self.assertEqual(
            {r for r, _ in install.APP_ROLES},
            (set(access.IOT_READERS) | set(access.IOT_WRITERS)) - {"System Manager"},
        )

    def test_missing_roles_are_created_with_their_desk_access(self):
        db, docs = self.run_ensure(existing=())
        self.assertEqual(
            [d for d, _ in docs],
            [
                {"doctype": "Role", "role_name": "IoT Device", "desk_access": 0},
                {"doctype": "Role", "role_name": "IoT Reader", "desk_access": 1},
            ],
        )
        for _, doc in docs:
            doc.insert.assert_called_once_with(ignore_permissions=True)
        self.assertEqual(
            db.exists.call_args_list,
            [mock.call("Role", "IoT Device"), mock.call("Role", "IoT Reader")],
        )

    def test_a_second_run_creates_nothing_and_changes_nothing(self):
        db, docs = self.run_ensure(existing=("IoT Device", "IoT Reader"))
        self.assertEqual(docs, [])
        self.assertEqual([c[0] for c in db.method_calls], ["exists", "exists"])

    def test_only_the_missing_one_is_created(self):
        _, docs = self.run_ensure(existing=("IoT Reader",))
        self.assertEqual([d["role_name"] for d, _ in docs], ["IoT Device"])

    def hook(self, name):
        tree = ast.parse(open(os.path.join(PKG, "hooks.py"), encoding="utf8").read())
        for node in tree.body:
            if (
                isinstance(node, ast.Assign)
                and getattr(node.targets[0], "id", None) == name
            ):
                return ast.literal_eval(node.value)

    def test_every_migrate_calls_it(self):
        paths = self.hook("after_migrate")
        self.assertIn("rnd_warehouse_management.install.ensure_app_roles", paths)
        module, _, fn = "rnd_warehouse_management.install.ensure_app_roles".rpartition(
            "."
        )
        self.assertIs(
            getattr(importlib.import_module(module), fn), install.ensure_app_roles
        )

    def test_the_install_calls_it(self):
        self.assertEqual(
            self.hook("after_install"), "rnd_warehouse_management.install.after_install"
        )
        with (
            mock.patch.object(frappe, "db", mock.Mock(), create=True),
            mock.patch.object(install, "ensure_app_roles") as ensure,
            mock.patch.object(install, "create_default_movement_types"),
            mock.patch.object(install, "create_default_workflows"),
            mock.patch.object(install, "apply_patches"),
            mock.patch.object(frappe, "get_doc"),
        ):
            install.after_install()
        ensure.assert_called_once_with()


class TestADeskUserWithoutEitherRole(Fakes):
    def assert_refused(self, module, name, *args):
        fn = getattr(importlib.import_module(module), name)
        with self.assertRaises(frappe.PermissionError) as cm:
            fn(*args)
        msg = str(cm.exception)
        self.assertIn("You do not have a role that may use this function", msg)
        self.assertIn("No tiene un rol que pueda usar esta función", msg)
        self.assertEqual(self.msgprint.call_args.args[0], msg)
        self.assertEqual(frappe.PermissionError.http_status_code, 403)
        self.untouched()

    def test_is_refused_on_an_iot_read(self):
        self.as_user(DESK_USER)
        self.assert_refused(R + "iot_pipeline", "get_pipeline_dashboard")

    def test_is_refused_on_an_iot_write(self):
        self.as_user(DESK_USER)
        self.assert_refused(
            R + "sensor_discovery", "register_new_sensor", "T482B Sensor"
        )


class TestAUserWithOnlyIoTDevice(Fakes):
    def test_passes_the_three_device_writes(self):
        self.as_user(DEVICE_ONLY)
        out = {}
        for module, name, args, kwargs in DEVICE_WRITES:
            out[name] = getattr(importlib.import_module(module), name)(*args, **kwargs)
        self.assertTrue(out["register_new_sensor"]["registered"])
        self.assertTrue(out["register_new_sensor"]["new_type_added"])
        self.assertIn("UPDATE `tabCustom Field`", self.db.sql.call_args.args[0])
        self.db.commit.assert_called_once_with()
        self.assertEqual(
            (
                out["report_buffer_status"]["received"],
                out["report_buffer_status"]["buffered_count"],
            ),
            (True, 3),
        )
        self.assertTrue(out["forward_plc_alarm"]["forwarded"])
        self.msgprint.assert_not_called()

    def test_passes_the_check_of_both_iot_classes(self):
        self.as_user(DEVICE_ONLY)
        for cls in IOT_CLASSES:
            self.assertIsNone(access.require_roles(getattr(access, cls)), cls)

    def test_is_refused_by_every_whitelisted_function_outside_the_iot_classes(self):
        self.as_user(DEVICE_ONLY)
        walked, admitted = 0, []
        for module, fs in rc.DECLARED.items():
            mod = importlib.import_module(module)
            for name, cls in fs.items():
                if cls in IOT_CLASSES:
                    continue
                walked += 1
                try:
                    getattr(mod, name)(*required_args(getattr(mod, name)))
                except frappe.PermissionError:
                    continue
                except Exception as e:  # noqa: BLE001
                    admitted.append((module, name, type(e).__name__))
                    continue
                admitted.append((module, name, "returned"))
        self.assertEqual(admitted, [])
        self.assertEqual(walked, 73 - 24)  # 24 functions are in the two IoT classes
        self.assertEqual(self.msgprint.call_count, walked)
        self.untouched()


class TestAUserWithOnlyIoTReader(Fakes):
    def test_passes_the_readers_and_is_refused_on_the_three_device_writes(self):
        self.as_user(READER_ONLY)
        self.assertIsNone(access.require_roles(access.IOT_READERS))
        for module, name, args, kwargs in DEVICE_WRITES:
            with self.assertRaises(frappe.PermissionError, msg=name):
                getattr(importlib.import_module(module), name)(*args, **kwargs)
        self.untouched()


if __name__ == "__main__":
    unittest.main()
