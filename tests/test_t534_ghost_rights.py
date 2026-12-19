"""TASKS-534 item 3, ghost rights: a fault in the middle of `enable` / `disable` / a Planner patch (execute and
rollback) must leave no record that the database does not hold, in the defaults cache either.

The site here is transactional: the records (Workflow, its masters, the two Custom Fields, the Property Setter), the
Custom DocPerm table (Frappe 16.17.5's REAL `setup_custom_perms`, `add_permission`, `update_custom_docperm`, from
test_t528_planner_rights), the plans (SQLite) and tabDefaultValue are all rolled back by `frappe.db.rollback()`. The
defaults cache is modelled as Frappe 16.17.5 has it (`frappe/defaults.py`, `frappe/cache_manager.py`): one cached
copy of all global defaults (`defaults::__default`), dropped by `set_default` / `clear_default` /
`clear_defaults_cache`, refilled from the database by the next reader (`frappe.db.get_default`), and NOT touched by a
rollback (`Database.rollback` clears only `value_cache`). The next reader is modelled as reading right after every
write: any code between two writes may read a default, Frappe's included.

Faults are injected after each write of a clean run, one run per write: every step of the command is cut once.

Run with `python -m pytest tests/test_t534_ghost_rights.py` from the repository root.
"""

import copy
import datetime
import importlib
import json
import os
import re
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import frappe  # noqa: E402
from frappe.query_builder.utils import get_query_builder, patch_query_execute  # noqa: E402
from test_t528_install import WO_WORKFLOW, FakeWorkflow, RecordSite, SqlitePlans, Workflow  # noqa: E402
from test_t528_planner_rights import FLAGS, IG_JSON, MR_JSON, PP_JSON, PPA_JSON, PermSite  # noqa: E402

from rnd_warehouse_management.rnd_warehouse_management import perm_rows  # noqa: E402
from rnd_warehouse_management.rnd_warehouse_management import pp_workflow as W  # noqa: E402

PATCH1 = importlib.import_module("rnd_warehouse_management.patches.v2_4.planner_read_rights")
PATCH2 = importlib.import_module("rnd_warehouse_management.patches.v2_4.planner_read_rights_2")
PATCH3 = importlib.import_module("rnd_warehouse_management.patches.v2_4.planner_read_rights_3")
PERM_DOCTYPES = {"Custom DocPerm", "DocPerm"}
PERM_SAVE = PermSite.Doc.save
OLD_RIGHTS = (("Manufacturing Manager", ("read", "write")), ("Quality Manager", ("read", "write")))  # 63837e7


patch_query_execute()  # what frappe.init does: a query's run() goes to frappe.local.db.sql

WA_DDL = """
create table if not exists `tabWorkflow Action` (name text, reference_doctype text, reference_name text, workflow_state text,
    status text, completed_by text, completed_by_role text, modified text, modified_by text, user text);
create table `tabWorkflow Action Permitted Role` (name text, parent text, parenttype text, parentfield text,
    role text);
"""


class Fault(Exception):
    pass


class GhostAction(frappe._dict):
    """A Workflow Action as Frappe's create_workflow_actions_for_roles builds it; its insert is SQL on the SQLite tables
    (each statement a counted write, so a fault can cut between them)."""

    def __init__(self, site, data):
        super().__init__(data, permitted_roles=[])
        self.__dict__["site"] = site

    def append(self, field, row):
        self[field].append(row)

    def insert(self, ignore_permissions=False):
        site = self.__dict__["site"]
        n = site.sqlite.con.execute("select count(*) from `tabWorkflow Action`").fetchone()[0] + 1
        name = f"WA-NEW-{n:02d}"
        site.sql(
            "insert into `tabWorkflow Action` (name, reference_doctype, reference_name, workflow_state, status)"
            " values (%s, %s, %s, %s, %s)",
            (name, self.reference_doctype, self.reference_name, self.workflow_state, self.status),
        )
        for i, row in enumerate(self.permitted_roles):
            site.sql(
                "insert into `tabWorkflow Action Permitted Role` values (%s, %s, 'Workflow Action', 'permitted_roles', %s)",
                (f"{name}-r{i}", name, row["role"]),
            )
        self.name = name
        return self


class GhostSite:
    """One transactional site: RecordSite's records, PermSite's Custom DocPerm table, SQLite plans, tabDefaultValue;
    the defaults cache survives a rollback."""

    def __init__(self, records=(WO_WORKFLOW,), custom=None, plans=()):
        self.rec = RecordSite(records)
        self.perm = PermSite(custom)
        self.sqlite = SqlitePlans(plans)
        self.sqlite.con.executescript(WA_DDL)  # TASKS-537: Workflow Action and its permitted roles, in the same SQLite
        self.sqlite.con.commit()
        self.stored = {}  # tabDefaultValue, parent __default
        self.cache = None  # defaults::__default: None = not cached
        self.writes = []
        self.fault_at = None
        self.rollbacks = 0
        self.cache_drops = 0
        self.begin()

    # --- the transaction
    def snapshot(self):
        return copy.deepcopy((self.rec.records, self.perm.custom, self.perm.n, self.stored))

    def begin(self):
        self.base = self.snapshot()

    def commit(self):
        self.sqlite.con.commit()
        self.begin()

    def rollback(self):
        self.rollbacks += 1
        self.rec.records, self.perm.custom, self.perm.n, self.stored = copy.deepcopy(self.base)
        self.sqlite.con.rollback()
        # the defaults cache is NOT touched: Database.rollback clears only value_cache

    def state(self):
        return (self.snapshot(), self.sqlite.all(), self.actions())

    def actions(self):
        """Every Workflow Action row and its permitted roles, as stored."""
        con = self.sqlite.con
        return (
            con.execute("select * from `tabWorkflow Action` order by name").fetchall(),
            con.execute("select * from `tabWorkflow Action Permitted Role` order by parent, role, name").fetchall(),
        )

    # --- the defaults, the way frappe/defaults.py does them
    def get_default(self, key, parent="__default"):  # frappe.db.get_default: get_defaults_for, from the cache
        if self.cache is None:
            self.cache = dict(self.stored)
        return self.cache.get(key)

    def set_default(self, key, value, parent="__default", parenttype=None):
        if self.stored.get(key) == value:
            return
        self.stored[key] = value
        self.cache = None  # clear_defaults_cache(parent)
        self.wrote("set_default", key)

    def clear_default(self, key=None, parent=None, **k):
        self.cache = None  # clear_defaults_cache before the delete
        if self.stored.pop(key, None) is not None:
            self.wrote("clear_default", key)

    def drop_cache(self, user=None):  # frappe.cache_manager.clear_defaults_cache
        self.cache_drops += 1
        self.cache = None

    # --- every write: counted, the next reader refills the cache, the fault when its turn comes
    def wrote(self, *what):
        self.writes.append(what)
        self.get_default(W.RIGHTS_KEY)  # some reader in between (Frappe's own included) refills the cache
        if self.fault_at is not None and len(self.writes) == self.fault_at:
            raise Fault(f"fault after write {len(self.writes)}: {what}")

    # --- routing of Frappe's calls
    def exists(self, dt, name=None):
        if dt in PERM_DOCTYPES or dt in ("DocType", "Role"):
            return self.perm.exists(dt, name)
        return self.rec.exists(dt, name)

    def get_value(self, dt, filters, fields=None, as_dict=False, **k):
        if dt == "DefaultValue":
            assert filters == {"parent": "__default", "defkey": filters["defkey"]} and fields == "defvalue"
            return self.stored.get(filters["defkey"])
        if dt in PERM_DOCTYPES:
            return self.perm.get_value(dt, filters, fields, as_dict)
        return self.rec.get_value(dt, filters, fields, as_dict)

    def set_value(self, dt, name, field, value=None, **k):  # frappe.db.set_value: one field of one record
        if dt in PERM_DOCTYPES:
            self.perm.custom[name][field] = value
        else:
            self.rec.find(dt, name)[field] = value
        self.wrote("set_value", dt, name, field)

    def get_all(self, dt, *a, **k):
        if dt == "Workflow Action":  # TASKS-537 SF2: the SQLite table, equality filters
            filters = k.get("filters") or (a[0] if a else {})
            cols = list(filters)
            query = "select name from `tabWorkflow Action`" + (
                " where " + " and ".join(f"`{c}` = ?" for c in cols) if cols else ""
            )
            names = [r[0] for r in self.sqlite.con.execute(query + " order by name", [filters[c] for c in cols])]
            return (
                names[: k.get("limit") or None] if k.get("pluck") == "name" else [frappe._dict(name=n) for n in names]
            )
        if dt == "Workflow Transition":  # Frappe's get_allowed_roles / get_next_possible_transitions: the active record
            wanted = {f: v for f, _op, v in k["filters"]}
            wf = self.rec.records.get(("Workflow", wanted.pop("parent"))) or {"transitions": []}
            rows = [frappe._dict(t) for t in wf["transitions"] if all(t.get(f) == v for f, v in wanted.items())]
            return [r[k["pluck"]] for r in rows] if k.get("pluck") else rows
        return (self.perm if dt in PERM_DOCTYPES else self.rec).get_all(dt, *a, **k)

    def get_doc(self, *args, **kwargs):
        dt = args[0]["doctype"] if isinstance(args[0], dict) else args[0]
        if dt == "Workflow Action" and isinstance(args[0], dict):
            return GhostAction(self, args[0])  # Frappe's create_workflow_actions_for_roles
        return (self.perm if dt in PERM_DOCTYPES else self.rec).get_doc(*args, **kwargs)

    def workflow_name(self, doctype):  # frappe.model.workflow.get_workflow_name: the active record of the DocType
        r = self.rec.find("Workflow", {"document_type": doctype, "is_active": 1})
        return r["name"] if r else None

    def cached_value(self, doctype, name, field, *a, **k):
        if doctype == "Workflow":
            return (self.rec.find("Workflow", name) or {}).get(field)
        if doctype == "Workflow Document State":  # get_state_optional_field_value
            return 0
        raise AssertionError(f"unexpected get_cached_value {doctype}")

    def new_doc(self, dt):
        return self.perm.new_doc(dt)

    def delete_doc(self, dt, name, **k):
        (self.perm if dt in PERM_DOCTYPES else self.rec).delete_doc(dt, name, **k)
        self.wrote("delete", dt, name)

    def sql(self, query, values=(), as_dict=False, **k):
        """frappe.db.sql (and frappe.qb's `run`, which calls it) on the SQLite tables; a write is counted."""
        args = []
        if isinstance(values, dict):  # pymysql's named style (frappe.qb's parameters); a tuple value is `(v1, ...)`

            def put(m):
                v = values[m.group(1)]
                if isinstance(v, (tuple, list)):
                    args.extend(v)
                    return "(" + ", ".join("?" * len(v)) + ")"
                args.append(v)
                return "?"

            query = re.sub(r"%\((\w+)\)s", put, query)
        else:
            args = [values] if isinstance(values, str) else list(values or ())
            query = query.replace("%s", "?")
        args = [str(a) if isinstance(a, datetime.datetime) else a for a in args]
        cur = self.sqlite.con.execute(query, args)
        rows = cur.fetchall() if cur.description else []
        if as_dict and cur.description:
            cols = [d[0] for d in cur.description]
            rows = [frappe._dict(zip(cols, r, strict=True)) for r in rows]
        verb = query.lstrip().split(None, 1)[0].lower()
        if verb in ("update", "insert", "delete"):
            self.wrote("sql " + verb)
        return rows

    def wrap(self):
        """Once per site: every record write and every Custom DocPerm insert / save goes through `wrote`."""
        site = self
        rec_put, perm_add = self.rec.put, self.perm._add

        def put(doc, how):
            rec_put(doc, how)
            if doc["doctype"] == "Workflow" and doc.get("document_type") == W.DOCTYPE:
                Workflow.update_default_workflow_status(FakeWorkflow())  # Frappe's own, on every save of it
            site.wrote(how, doc["doctype"])

        def add(row):
            name = perm_add(row)
            site.wrote("insert", "Custom DocPerm", name)
            return name

        self.rec.put, self.perm._add = put, add

    def save_row(self, doc, ignore_permissions=False):  # PermSite.Doc.save: a new row is an insert (counted there)
        new = doc.get("__islocal") or not doc.get("name")
        out = PERM_SAVE(doc, ignore_permissions)
        if not new:
            self.wrote("save", "Custom DocPerm", doc["name"])
        return out

    def __enter__(self):
        if not hasattr(self, "_wrapped"):
            self._wrapped = True
            self.wrap()
        site = self
        db = mock.MagicMock()
        db.exists.side_effect = self.exists
        db.get_value.side_effect = self.get_value
        db.get_default.side_effect = self.get_default
        db.set_default.side_effect = self.set_default
        db.sql.side_effect = self.sql
        db.set_value.side_effect = self.set_value
        db.has_column.return_value = True
        db.rollback.side_effect = self.rollback
        db.format_datetime.side_effect = lambda v: str(v)  # frappe.qb writes a datetime value through it
        db.delete.side_effect = lambda dt, filters=None: self.wrote("delete", dt)
        self.saved_local = (getattr(frappe.local, "role_permissions", None), getattr(frappe.local, "flags", None))
        frappe.local.flags = frappe._dict()
        self.patchers = [
            mock.patch.object(frappe, "db", db),
            mock.patch.object(frappe.local, "db", db, create=True),  # frappe.qb's run reads frappe.local.db
            mock.patch.object(frappe.local, "qb", get_query_builder("mariadb"), create=True),
            mock.patch.object(
                frappe.local, "session", frappe._dict(user="Administrator"), create=True
            ),  # bench execute
            mock.patch("frappe.utils.data.get_system_timezone", return_value="UTC"),  # now_datetime reads it
            mock.patch.object(frappe, "get_all", side_effect=self.get_all),
            mock.patch(
                "frappe.workflow.doctype.workflow_action.workflow_action.get_workflow_name",
                side_effect=self.workflow_name,
            ),
            mock.patch.object(frappe, "get_cached_value", side_effect=self.cached_value),
            mock.patch.object(frappe, "new_doc", side_effect=self.new_doc),
            mock.patch.object(frappe, "get_doc", side_effect=self.get_doc),
            mock.patch.object(frappe, "delete_doc", side_effect=self.delete_doc),
            mock.patch.object(frappe, "get_meta", side_effect=self.rec.meta),
            mock.patch.object(frappe, "clear_cache", lambda **k: None),
            mock.patch.object(frappe, "msgprint", lambda *a, **k: None),
            mock.patch("frappe.defaults.clear_default", side_effect=self.clear_default),
            mock.patch("frappe.cache_manager.clear_defaults_cache", side_effect=self.drop_cache),
            mock.patch("frappe.core.doctype.doctype.doctype.validate_permissions_for_doctype", lambda *a, **k: None),
            mock.patch.object(PermSite.Doc, "save", lambda doc, ignore_permissions=False: site.save_row(doc)),
            mock.patch.object(W, "say", lambda text: None),
            mock.patch.object(PATCH1, "say", lambda text: None),
            mock.patch.object(PATCH2, "say", lambda text: None),
            mock.patch.object(PATCH3, "say", lambda text: None),
        ]
        for p in self.patchers:
            p.start()
        return self

    def __exit__(self, *exc):
        for p in reversed(self.patchers):
            p.stop()
        frappe.local.role_permissions, frappe.local.flags = self.saved_local
        return False

    # --- what is true on the site
    def record(self, key):
        raw = self.stored.get(key)
        return json.loads(raw) if raw else {}

    def roles_of(self, names):
        return sorted(self.perm.custom[n]["role"] for n in names)


def pp_plans():
    return [
        ("PP-9999-001", 0, "Awaiting Quality", "2026-12-01 08:00:00", "u-prod"),
        ("PP-9999-002", 0, None, "2026-12-02 08:00:00", None),
        ("PP-9999-003", 1, None, "2026-12-03 08:00:00", None),
    ]


def run_with_fault(make_site, prepare, command, k):
    """A fresh site, `prepare` committed, then `command` cut after its k-th write."""
    site = make_site()
    with site:
        prepare(site)
        site.commit()
        site.writes = []
        site.fault_at = k
        before = site.state()
        try:
            command()
        except Fault:
            raised = True
        else:
            raised = False
        site.fault_at = None
    return site, before, raised


def count_writes(make_site, prepare, command):
    site = make_site()
    with site:
        prepare(site)
        site.commit()
        site.writes = []
        command()
    return len(site.writes)


class GhostCase(unittest.TestCase):
    def check_every_cut(self, make_site, prepare, command, after):
        """Cut `command` after each of its writes; then: the database as before, the cache agreeing with it, and
        `after(site)` (status true at once, the second run exact)."""
        total = count_writes(make_site, prepare, command)
        self.assertGreater(total, 0)
        for k in range(1, total + 1):
            with self.subTest(cut_after_write=k, of=total):
                site, before, raised = run_with_fault(make_site, prepare, command, k)
                self.assertTrue(raised)
                with site:
                    self.assertEqual(site.state(), before)  # the rollback undid every write
                    self.assertEqual(site.rollbacks, 1)
                    for key in (W.RIGHTS_KEY, W.TRACK_KEY, PATCH1.KEY, PATCH2.KEY, PATCH3.KEY):  # no ghost in the cache
                        self.assertEqual(frappe.db.get_default(key), site.stored.get(key), key)
                    after(site)


# ---------------------------------------------------------------------------------------------------------------
# enable: first enable, re-enable over 63837e7
# ---------------------------------------------------------------------------------------------------------------


def nothing(site):
    pass


def old_install(site):
    """What 63837e7's enable left: Quality Manager rows recorded, its setter recorded, the box on."""
    perm_rows.grant(W.RIGHTS_KEY, W.DOCTYPE, OLD_RIGHTS, say=lambda t: None)
    W.assert_workflow()
    W.turn_on_track_changes()
    site.rec.records[("Workflow", W.WORKFLOW)]["is_active"] = 1


def assert_true_status_and_exact_second_enable(test, site, keep_roles=("Manufacturing Manager",)):
    out = W.status()
    rights = site.record(W.RIGHTS_KEY)
    test.assertEqual(out["track_changes_setter_of_this_module"], site.stored.get(W.TRACK_KEY))
    test.assertEqual(out["active"], bool((site.rec.wf() or {}).get("is_active")))
    if out["active"] == bool(rights):  # the stored truth agrees, so status must too
        test.assertIsNone(out["box_and_rights_disagree"])
    else:
        test.assertIsNotNone(out["box_and_rights_disagree"])
    W.enable()  # the second run
    rights = site.record(W.RIGHTS_KEY)[W.DOCTYPE]
    test.assertTrue(all(n in site.perm.custom for n in rights["added"]), rights)  # no row that does not exist
    test.assertEqual(site.roles_of(rights["added"]), sorted(keep_roles))
    test.assertEqual(
        sorted(r["role"] for r in site.perm.custom.values() if r["parent"] == W.DOCTYPE and r["role"] in keep_roles),
        sorted(keep_roles),
    )  # one row each, no double
    setter = site.stored.get(W.TRACK_KEY)
    test.assertTrue(setter and site.rec.find("Property Setter", setter), setter)
    test.assertEqual(site.rec.wf()["is_active"], 1)
    out = W.status()
    test.assertIsNone(out["box_and_rights_disagree"])
    test.assertEqual(out["track_changes_setter_of_this_module"], setter)


@unittest.skipUnless(os.path.exists(PP_JSON), "the bench's ERPNext source is not here")
class TestAFaultInEnable(GhostCase):
    def test_first_enable_cut_at_every_write(self):
        self.check_every_cut(
            lambda: GhostSite(plans=pp_plans()),
            nothing,
            W.enable,
            lambda site: assert_true_status_and_exact_second_enable(self, site),
        )

    def test_re_enable_over_an_earlier_install_cut_at_every_write(self):
        def after(site):
            assert_true_status_and_exact_second_enable(self, site)
            self.assertEqual(
                [r for r in site.perm.custom.values() if r["role"] == "Quality Manager"], []
            )  # taken back by the second run

        self.check_every_cut(lambda: GhostSite(plans=pp_plans()), old_install, W.enable, after)

    def test_without_the_cache_drop_the_ghost_is_there(self):
        """The model's own proof: the same cut with the drop removed leaves the cache holding a record the database
        does not have (what VM3 saw)."""
        probe = GhostSite(plans=pp_plans())
        with probe:
            W.enable()
        k = probe.writes.index(("set_default", W.RIGHTS_KEY)) + 1  # cut right after the record is written
        with mock.patch.object(perm_rows, "forget_cached_defaults", lambda: None):
            site, before, raised = run_with_fault(lambda: GhostSite(plans=pp_plans()), nothing, W.enable, k)
        self.assertTrue(raised)
        with site:
            self.assertEqual(site.state(), before)
            self.assertIsNotNone(frappe.db.get_default(W.RIGHTS_KEY))  # the ghost
            self.assertNotIn(W.RIGHTS_KEY, site.stored)

    def test_the_cut_drops_the_cache_once_after_the_rollback(self):
        order = []
        site = GhostSite(plans=pp_plans())
        with site:
            site.fault_at = 3
            frappe.db.rollback.side_effect = lambda: (order.append("rollback"), site.rollback())
            with mock.patch.object(
                perm_rows, "forget_cached_defaults", side_effect=lambda: (order.append("drop"), site.drop_cache())
            ):
                with self.assertRaises(Fault):  # re-raised, the very exception
                    W.enable()
        self.assertEqual(order, ["rollback", "drop"])


class TestTheRealCacheCall(unittest.TestCase):
    def test_forget_drops_the_global_defaults_the_way_set_default_does(self):
        with mock.patch("frappe.cache_manager.clear_defaults_cache") as drop:
            perm_rows.forget_cached_defaults()
        drop.assert_called_once_with("__default")

    def test_frappes_clear_defaults_cache_deletes_the_key_get_defaults_for_reads(self):
        import frappe.cache_manager as cm

        cache = mock.MagicMock()
        with mock.patch.object(frappe, "client_cache", cache, create=True):
            cm.clear_defaults_cache("__default")
        deleted = {c.args[0] for c in cache.delete_value.call_args_list}
        self.assertIn("defaults::__default", deleted)  # frappe/defaults.py get_defaults_for: f"defaults::{parent}"

    def test_a_clean_run_neither_rolls_back_nor_drops(self):
        site = GhostSite(plans=pp_plans())
        with site:
            W.enable()
        self.assertEqual((site.rollbacks, site.cache_drops), (0, 0))


# ---------------------------------------------------------------------------------------------------------------
# disable
# ---------------------------------------------------------------------------------------------------------------


def enabled(site):
    W.enable()


@unittest.skipUnless(os.path.exists(PP_JSON), "the bench's ERPNext source is not here")
class TestAFaultInDisable(GhostCase):
    def test_disable_cut_at_every_write(self):
        def after(site):
            out = W.status()
            self.assertEqual(out["track_changes_setter_of_this_module"], site.stored.get(W.TRACK_KEY))
            self.assertIsNone(out["box_and_rights_disagree"])  # the stored truth: box on, rows recorded
            W.disable()  # the second run takes back exactly what is there
            self.assertEqual([r for r in site.perm.custom.values() if r["parent"] == W.DOCTYPE], [])
            self.assertNotIn(W.RIGHTS_KEY, site.stored)
            self.assertNotIn(W.TRACK_KEY, site.stored)
            self.assertIsNone(site.rec.find("Property Setter", W.TRACK_FILTERS))
            out = W.status()
            self.assertIsNone(out["box_and_rights_disagree"])

        self.check_every_cut(lambda: GhostSite(plans=pp_plans()), enabled, W.disable, after)


# ---------------------------------------------------------------------------------------------------------------
# the two Planner patches, execute and rollback
# ---------------------------------------------------------------------------------------------------------------


def patch_cases():
    out = []
    for patch, doctypes in (
        (PATCH1, ("Sales Order", "AMB Plan Work Order Defaults")),
        (PATCH2, PATCH2.DOCTYPES),
        (PATCH3, PATCH3.DOCTYPES),
    ):
        out.append((patch, doctypes))
    return out


@unittest.skipUnless(os.path.exists(MR_JSON) and os.path.exists(IG_JSON), "the bench's ERPNext source is not here")
class TestAFaultInThePlannerPatches(GhostCase):
    def planner_rows(self, site, doctypes):
        return sorted(
            (r["parent"], tuple(f for f in FLAGS if r[f]))
            for r in site.perm.custom.values()
            if r["role"] == "Planeacion" and r["parent"] in doctypes
        )

    def test_execute_cut_at_every_write(self):
        ran = []
        for patch, doctypes in patch_cases():
            if not all(d in PermSite().standard for d in doctypes):
                continue

            def after(site, patch=patch, doctypes=doctypes):
                patch.execute()  # the second run: its record exactly the rows that exist
                record = site.record(patch.KEY)
                self.assertEqual(sorted(record), sorted(doctypes))
                for dt in doctypes:
                    self.assertEqual(site.roles_of(record[dt]["added"]), ["Planeacion"])
                    self.assertEqual(
                        sorted(record[dt]["copied"]),
                        sorted(
                            n for n, r in site.perm.custom.items() if r["parent"] == dt and n not in record[dt]["added"]
                        ),
                    )
                self.assertEqual(self.planner_rows(site, doctypes), [(dt, ("read",)) for dt in sorted(doctypes)])

            with self.subTest(patch=patch.__name__):
                self.check_every_cut(GhostSite, nothing, patch.execute, after)
            ran.append(patch)
        self.assertEqual(ran[-1:], [PATCH3] if os.path.exists(PPA_JSON) else ran[-1:])  # the plant patch was cut too

    def test_rollback_cut_at_every_write(self):
        ran = []
        for patch, doctypes in patch_cases():
            if not all(d in PermSite().standard for d in doctypes):
                continue

            def after(site, patch=patch, doctypes=doctypes):
                self.assertEqual(self.planner_rows(site, doctypes), [(dt, ("read",)) for dt in sorted(doctypes)])
                patch.rollback()  # the second run takes back exactly what is there
                self.assertEqual(self.planner_rows(site, doctypes), [])
                self.assertEqual([r for r in site.perm.custom.values() if r["parent"] in doctypes], [])
                self.assertNotIn(patch.KEY, site.stored)

            with self.subTest(patch=patch.__name__):
                self.check_every_cut(GhostSite, lambda site, patch=patch: patch.execute(), patch.rollback, after)
            ran.append(patch)
        self.assertEqual(ran[-1:], [PATCH3] if os.path.exists(PPA_JSON) else ran[-1:])  # the plant patch was cut too


# ---------------------------------------------------------------------------------------------------------------
# a rollback this module never sees (bench console without commit): the reads must not follow the cache
# ---------------------------------------------------------------------------------------------------------------


@unittest.skipUnless(os.path.exists(PP_JSON), "the bench's ERPNext source is not here")
class TestTheReadsFollowTheDatabaseNotTheCache(unittest.TestCase):
    def ghost(self, prepare, command):
        """`command` succeeds, then the caller rolls back (no commit): the cache keeps what the database lost."""
        site = GhostSite(plans=pp_plans())
        with site:
            prepare(site)
            site.commit()
            command()
            frappe.db.get_default(W.RIGHTS_KEY)  # a reader after it: the cache holds the uncommitted record
            site.rollback()
        return site

    def test_enable_rolled_back_status_is_true_and_the_second_enable_is_exact(self):
        site = self.ghost(nothing, W.enable)
        with site:
            self.assertIsNotNone(frappe.db.get_default(W.RIGHTS_KEY))  # the ghost, as on a real site
            self.assertEqual(site.stored, {})
            out = W.status()
            self.assertIsNone(out["track_changes_setter_of_this_module"])
            self.assertFalse(out["active"])
            self.assertIsNone(out["box_and_rights_disagree"])
            assert_true_status_and_exact_second_enable(self, site)

    def test_disable_rolled_back_status_is_true_and_the_second_disable_takes_the_rows_back(self):
        site = self.ghost(enabled, W.disable)
        with site:
            site.cache = {}  # a reader after the uncommitted disable: no record, no setter
            out = W.status()
            self.assertTrue(out["active"])
            self.assertEqual(out["track_changes_setter_of_this_module"], site.stored[W.TRACK_KEY])
            self.assertIsNone(out["box_and_rights_disagree"])
            W.disable()
            self.assertEqual([r for r in site.perm.custom.values() if r["parent"] == W.DOCTYPE], [])
            self.assertIsNone(site.rec.find("Property Setter", W.TRACK_FILTERS))
            self.assertNotIn(W.TRACK_KEY, site.stored)

    def test_take_back_reads_the_stored_record(self):
        site = self.ghost(
            old_install,
            lambda: perm_rows.take_back_roles(
                W.RIGHTS_KEY, W.DOCTYPE, keep={"Manufacturing Manager"}, say=lambda t: None
            ),
        )
        with site:
            site.cache = {}  # the ghost: the cache says nothing recorded
            removed = perm_rows.take_back_roles(
                W.RIGHTS_KEY, W.DOCTYPE, keep={"Manufacturing Manager"}, say=lambda t: None
            )
            self.assertEqual(removed, 1)
            self.assertEqual([r for r in site.perm.custom.values() if r["role"] == "Quality Manager"], [])

    def test_a_patch_rolled_back_its_second_run_records_exactly(self):
        if not os.path.exists(MR_JSON):
            self.skipTest("no ERPNext source")
        site = self.ghost(nothing, PATCH2.execute)
        with site:
            self.assertIsNotNone(frappe.db.get_default(PATCH2.KEY))
            PATCH2.execute()
            record = site.record(PATCH2.KEY)
            for dt in PATCH2.DOCTYPES:
                self.assertEqual(site.roles_of(record[dt]["added"]), ["Planeacion"])

    def test_no_read_of_a_record_goes_through_the_cache(self):
        site = GhostSite(plans=pp_plans())
        with site:
            W.enable()
            W.status()
            W.disable()
            PATCH2.execute()
            PATCH2.rollback()
            frappe.db.get_default.assert_not_called()


if __name__ == "__main__":
    unittest.main()
