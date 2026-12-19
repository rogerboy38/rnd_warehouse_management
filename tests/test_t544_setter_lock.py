"""TASKS-544 items 3 and 4: the Track Changes setting of Production Plan is locked while the workflow is on
(ruling 91), and `disable` leaves an administrator's own setter alone (ruling 88).

The lock is two Property Setter doc events (hooks.py): before_validate (every insert and save, ignore_validate
included) and on_trash (every delete_doc / doc.delete). The routes and the event each one reaches, read in Frappe
16.17.5 (custom/doctype/customize_form/customize_form.py, custom/doctype/property_setter/property_setter.py,
model/delete_doc.py, modules/import_file.py), are in ROUTES below; the events are tested here, the record of
`enable` / `disable` on the record site of test_t528_install.

Run with `python -m pytest tests/test_t544_setter_lock.py` from the repository root.
"""

import csv
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import frappe  # noqa: E402
from frappe.utils import cint  # noqa: E402
import test_t534_ghost_rights as G  # noqa: E402
from test_t528_install import TRACK, WO_WORKFLOW, RecordSite  # noqa: E402

from rnd_warehouse_management import hooks  # noqa: E402
from rnd_warehouse_management.rnd_warehouse_management import pp_workflow as W  # noqa: E402

SETTER = "Production Plan-main-track_changes"
MODULE = "rnd_warehouse_management.rnd_warehouse_management.pp_workflow."

# route -> the doc event it reaches (Frappe 16.17.5)
ROUTES = {
    "Customize Form untick (save_customization -> make_property_setter -> delete_property_setter -> doc.delete)": (
        "on_trash"
    ),
    "Customize Form Reset to defaults (reset_customization: frappe.delete_doc of setters with is_system_generated 0)": (
        "on_trash"
    ),
    "desk delete, list bulk delete, frappe.client.delete (frappe.delete_doc)": "on_trash",
    "desk save, frappe.client.save / set_value, REST PUT (doc.save)": "before_validate",
    "Data Import insert / update (doc.insert / doc.save)": "before_validate",
    "a new setter made the framework's way (make_property_setter -> insert; its validate deletes the old one)": (
        "before_validate"
    ),
    "fixture sync / migrate (import_doc: delete_doc for_reload, no on_trash; then insert)": "before_validate",
}


class Setter(frappe._dict):
    """A Property Setter as the doc events see it; `before` the stored row, None for an insert."""

    def __init__(self, data, before=None):
        super().__init__(data)
        self._before = before

    def get_doc_before_save(self):
        return self._before


def track(**more):
    data = dict(
        TRACK,
        name=SETTER,
        value="1",
        property_type="Check",
        is_system_generated=1,
        field_name=None,
        row_name=None,
        module=None,
    )
    data.update(more)
    return Setter(data)


def saved(change, before=None):
    old = before or track()
    new = Setter(dict(old, **change), before=old)
    return new


def tr(text, *a, **k):
    return f"[es]{text}" if k.get("lang") == "es" else text


def throw(msg, exc=frappe.ValidationError, *a, **k):
    """frappe.throw without a request (its msgprint needs frappe.local): raises what it would raise."""
    raise exc(msg)


class TestTheHooks(unittest.TestCase):
    def test_hooks_py_wires_both_events(self):
        events = hooks.doc_events["Property Setter"]
        self.assertEqual(events["before_validate"], MODULE + "property_setter_before_validate")
        self.assertEqual(events["on_trash"], MODULE + "property_setter_on_trash")

    def test_every_route_reaches_a_wired_event(self):
        for route, event in ROUTES.items():
            self.assertIn(event, hooks.doc_events["Property Setter"], route)


class TestTheLock(unittest.TestCase):
    def setUp(self):
        for p in (mock.patch.object(W, "is_on", return_value=True), mock.patch.object(frappe, "throw", throw)):
            p.start()
            self.addCleanup(p.stop)

    def refused(self, call, doc):
        with mock.patch.object(W, "_", side_effect=tr), self.assertRaises(frappe.PermissionError) as e:
            call(doc)
        self.assertEqual(
            str(e.exception),
            f"[es]{W.SETTER_LOCK_TEXT}".format(SETTER, "[es]System Manager")
            + " / "
            + W.SETTER_LOCK_TEXT.format(SETTER, "System Manager"),
        )

    def test_delete_is_refused(self):
        self.refused(W.property_setter_on_trash, track())

    def test_an_insert_is_refused_whatever_its_value(self):
        for value in ("0", "1"):
            with self.subTest(value=value):
                self.refused(W.property_setter_before_validate, track(value=value))

    def test_a_change_of_any_locked_field_is_refused(self):
        for change in (
            {"value": "0"},
            {"is_system_generated": 0},
            {"property": "allow_rename"},
            {"doc_type": "Work Order"},
            {"doctype_or_field": "DocField", "field_name": "status"},
            {"module": "RND"},
        ):
            with self.subTest(change=change):
                self.refused(W.property_setter_before_validate, saved(change))

    def test_turning_another_setter_into_it_is_refused(self):
        other = Setter(dict(track(), property="allow_rename", name="Production Plan-main-allow_rename"))
        with mock.patch.object(W, "_", side_effect=tr), self.assertRaises(frappe.PermissionError):
            W.property_setter_before_validate(saved({"property": "track_changes"}, before=other))

    def test_a_save_that_changes_nothing_passes(self):
        W.property_setter_before_validate(saved({"is_system_generated": True, "value": 1}))  # same, other types

    def test_other_setters_pass(self):
        other = Setter(dict(track(), property="allow_rename", name="Production Plan-main-allow_rename"))
        W.property_setter_on_trash(other)
        W.property_setter_before_validate(saved({"value": "0"}, before=other))
        W.property_setter_before_validate(Setter(dict(track(), doc_type="Work Order")))  # insert, another DocType

    def test_off_nothing_is_locked(self):
        """Off and no install recorded (after `disable`); SF2: the record alone keeps it, test_t544_should_fix."""
        with mock.patch.object(W, "is_on", return_value=False), mock.patch.object(W, "installed", return_value=False):
            W.property_setter_on_trash(track())
            W.property_setter_before_validate(track(value="0"))
            W.property_setter_before_validate(saved({"value": "0"}))

    def test_this_modules_own_writes_pass_and_the_mark_ends_with_them(self):
        with W.setter_writes():
            W.property_setter_on_trash(track())
            W.property_setter_before_validate(track())
        self.refused(W.property_setter_on_trash, track())
        with self.assertRaises(ValueError), W.setter_writes():
            raise ValueError("a fault inside the write")
        self.refused(W.property_setter_on_trash, track())  # the mark does not survive a fault

    def test_the_spanish_row(self):
        path = os.path.join(os.path.dirname(HERE), "rnd_warehouse_management", "translations", "es.csv")
        keys = {r[0]: r[1] for r in csv.reader(open(path, encoding="utf-8"))}
        self.assertEqual(keys[W.SETTER_LOCK_TEXT].count("{"), 2)


class LockedRecordSite(RecordSite):
    """The record site with the two doc events of Property Setter run on its inserts and deletes, as Frappe runs
    them, and the workflow on as soon as its record is active."""

    def put(self, rec, how):
        if rec.get("doctype") == "Property Setter" and how == "insert":
            W.property_setter_before_validate(Setter(rec))
        return super().put(rec, how)


def quiet(fn):
    said = []
    with mock.patch.object(W, "say", side_effect=said.append), mock.patch.object(W, "_", side_effect=tr):
        fn()
    return said


class TestEnableAndDisableWriteThroughTheLock(unittest.TestCase):
    def test_enable_makes_its_setter_again_while_on_and_disable_deletes_it(self):
        with (
            LockedRecordSite([WO_WORKFLOW], core_track_changes=1) as site,
            mock.patch.object(W.perm_rows, "grant"),
            mock.patch.object(W.perm_rows, "revoke"),
            mock.patch.object(W, "is_on", return_value=True),
            mock.patch.object(frappe, "throw", throw),
        ):
            quiet(W.enable)
            del site.records[("Property Setter", SETTER)]  # a trusted power
            quiet(W.enable)  # its insert passes the lock
            self.assertIsNotNone(site.find("Property Setter", TRACK))
            with mock.patch.object(frappe, "delete_doc", side_effect=self.delete_with_hook(site)):
                quiet(W.disable)
            self.assertIsNone(site.find("Property Setter", TRACK))

    @staticmethod
    def delete_with_hook(site):
        def delete(dt, name, **k):
            W.property_setter_on_trash(Setter(site.records[(dt, name)]))
            del site.records[(dt, name)]
            site.writes.append(("delete", dt, name))

        return delete

    def test_outside_the_mark_the_same_insert_is_refused(self):
        with (
            LockedRecordSite([WO_WORKFLOW]) as _site,
            mock.patch.object(W, "is_on", return_value=True),
            mock.patch.object(W, "_", side_effect=tr),
            mock.patch.object(frappe, "throw", throw),
            self.assertRaises(frappe.PermissionError),
        ):
            frappe.make_property_setter(
                {
                    "doctype": W.DOCTYPE,
                    "doctype_or_field": "DocType",
                    "property": "track_changes",
                    "value": "0",
                    "property_type": "Check",
                },
                validate_fields_for_doctype=False,
            )


class TestDisableLeavesAnAdministratorsSetter(unittest.TestCase):
    """Ruling 88: delete only a setter with is_system_generated 1; the record cleared either way; the case printed."""

    def run_disable(self, flag):
        site = RecordSite([WO_WORKFLOW])
        with site, mock.patch.object(W.perm_rows, "grant"), mock.patch.object(W.perm_rows, "revoke"):
            quiet(W.enable)
            ps = site.find("Property Setter", TRACK)
            if flag is None:
                del site.records[("Property Setter", ps["name"])]
            else:
                ps["is_system_generated"] = flag
            said = quiet(W.disable)
            st = {}
            quiet(lambda: st.update(W.status()))
        return site, said, st

    def test_this_modules_setter_is_deleted(self):
        site, said, st = self.run_disable(1)
        self.assertIsNone(site.find("Property Setter", TRACK))
        self.assertIn(
            f"Track Changes: Property Setter {SETTER} removed; Production Plan is back on its own setting", said
        )
        self.assertNotIn(W.TRACK_KEY, site.defaults)
        self.assertIsNone(st["track_changes_setter"])

    def test_an_administrators_own_setter_is_left_and_the_record_cleared(self):
        site, said, st = self.run_disable(0)
        self.assertIsNotNone(site.find("Property Setter", TRACK))
        self.assertIn(
            f"Track Changes: Property Setter {SETTER} is an administrator's own (not system generated): left as it is",
            said,
        )
        self.assertNotIn(W.TRACK_KEY, site.defaults)
        self.assertEqual(
            (st["track_changes"], st["track_changes_setter"]["name"], st["track_changes_setter_of_this_module"]),
            (True, SETTER, None),
        )

    def test_a_setter_already_gone_is_said_and_the_record_cleared(self):
        site, said, _st = self.run_disable(None)
        self.assertIn(f"Track Changes: the recorded Property Setter {SETTER} is gone; nothing to remove", said)
        self.assertNotIn(W.TRACK_KEY, site.defaults)

    def test_enables_setter_is_system_generated(self):
        with RecordSite([WO_WORKFLOW]) as site, mock.patch.object(W.perm_rows, "grant"):
            quiet(W.enable)
            self.assertEqual(int(site.find("Property Setter", TRACK)["is_system_generated"]), 1)

    def test_status_while_on(self):
        with RecordSite([WO_WORKFLOW]) as site, mock.patch.object(W.perm_rows, "grant"):
            quiet(W.enable)
            st = {}
            quiet(lambda: st.update(W.status()))
            self.assertEqual(st["track_changes_setter_of_this_module"], SETTER)
            site.find("Property Setter", TRACK)["is_system_generated"] = 0  # re-made in Customize Form
            quiet(lambda: st.update(W.status()))
            self.assertEqual(
                (st["track_changes_setter_of_this_module"], st["track_changes_setter_recorded_but_an_administrators"]),
                (None, SETTER),
            )


def admin_setter():
    """A setter made by an administrator in Customize Form: value 1, is_system_generated 0."""
    return dict(TRACK, doctype="Property Setter", name=SETTER, value="1", property_type="Check", is_system_generated=0)


def case(site):
    st = {}
    quiet(lambda: st.update(W.status()))
    return st["track_changes_setter_case"]


class TestAnOverwrittenRecordNeverDeletesAnotherSetter(unittest.TestCase):
    """Item 4 defect fix: TRACK_KEY overwritten (a System Settings Custom Field of the same name, through
    SystemSettings.set_defaults) with another DocType's system-generated setter: disable leaves it."""

    OTHER = {
        "doctype": "Property Setter",
        "name": "Item-main-allow_rename",
        "doc_type": "Item",
        "doctype_or_field": "DocType",
        "property": "allow_rename",
        "value": "1",
        "is_system_generated": 1,
    }

    def test_disable_leaves_it_clears_the_record_and_says_so(self):
        for other in (self.OTHER, dict(self.OTHER, name="Production Plan-main-allow_rename", doc_type=W.DOCTYPE)):
            with (
                self.subTest(other=other["name"]),
                RecordSite([WO_WORKFLOW, other]) as site,
                mock.patch.object(W.perm_rows, "grant"),
                mock.patch.object(W.perm_rows, "revoke"),
            ):
                quiet(W.enable)
                site.defaults[W.TRACK_KEY] = other["name"]
                self.assertTrue(case(site).startswith(f"recorded name {other['name']} is not this module's setter"))
                said = quiet(W.disable)
                self.assertEqual(site.records[("Property Setter", other["name"])], other)
                self.assertNotIn(("delete", "Property Setter", other["name"]), site.writes)
                self.assertNotIn(W.TRACK_KEY, site.defaults)
                self.assertIn(f"Track Changes: recorded name {other['name']} is not this module's setter; left", said)


class TestTheOwnersRulingLeaveItLockIt(unittest.TestCase):
    """The owner's ruling in the TASKS-544 session, "Leave it, lock it" (option a): enable keeps an administrator's
    own setter and does not record it; the lock protects it while on; disable never deletes it; while on, Customize
    Form's Reset to defaults on Production Plan is refused as a whole with the "run disable first" message."""

    def test_enable_keeps_it_and_does_not_record_it(self):
        own = admin_setter()
        with RecordSite([WO_WORKFLOW, own]) as site, mock.patch.object(W.perm_rows, "grant"):
            quiet(W.enable)
            self.assertEqual(site.find("Property Setter", TRACK), own)
            self.assertNotIn(W.TRACK_KEY, site.defaults)
            self.assertEqual([w for w in site.writes if w[1] == "Property Setter"], [])
            self.assertTrue(case(site).startswith("the site's own, not this module's (not recorded, value 1,"))

    def test_the_lock_protects_it_while_on(self):
        with mock.patch.object(W, "is_on", return_value=True), mock.patch.object(frappe, "throw", throw):
            for call, doc in (
                (W.property_setter_on_trash, Setter(admin_setter())),
                (W.property_setter_before_validate, saved({"value": "0"}, before=Setter(admin_setter()))),
                (W.property_setter_before_validate, saved({"is_system_generated": 1}, before=Setter(admin_setter()))),
            ):
                with self.subTest(call=call.__name__), mock.patch.object(W, "_", side_effect=tr):
                    with self.assertRaises(frappe.PermissionError) as e:
                        call(doc)
                    self.assertIn("A user with the role System Manager must run disable first.", str(e.exception))

    def test_disable_never_deletes_it(self):
        for recorded in (False, True):
            own = admin_setter()
            with (
                self.subTest(recorded=recorded),
                RecordSite([WO_WORKFLOW, own]) as site,
                mock.patch.object(W.perm_rows, "grant"),
                mock.patch.object(W.perm_rows, "revoke"),
            ):
                quiet(W.enable)
                if recorded:  # an earlier enable's record of the name Customize Form re-made since
                    site.defaults[W.TRACK_KEY] = SETTER
                quiet(W.disable)
                self.assertEqual(site.find("Property Setter", TRACK), own)
                self.assertNotIn(W.TRACK_KEY, site.defaults)
                self.assertNotIn(("delete", "Property Setter", SETTER), site.writes)

    def reset(self, flag):
        """Frappe 16.17.5's own reset_customization (customize_form.py:687) on records holding the setter and the two
        workflow Custom Fields, its delete_doc running the doc event on_trash as Frappe's does (delete_doc.py:160-165)."""
        from frappe.custom.doctype.customize_form import customize_form as cf

        records = {
            ("Property Setter", SETTER): dict(admin_setter(), is_system_generated=flag),
            ("Custom Field", "Production Plan-workflow_state"): {"dt": W.DOCTYPE, "is_system_generated": 0},
        }
        deleted = []

        def get_all(dt, filters=None, pluck=None, **k):
            want = {key: v for key, v in filters.items() if not isinstance(v, list)}
            return [
                n
                for (d, n), r in records.items()
                if d == dt
                and all((cint(r.get(a)) if a == "is_system_generated" else r.get(a)) == b for a, b in want.items())
            ]

        def delete_doc(dt, name, **k):
            if dt == "Property Setter":
                W.property_setter_on_trash(Setter(records[(dt, name)]))
            deleted.append((dt, name))

        with (
            mock.patch.object(W, "is_on", return_value=True),
            mock.patch.object(frappe, "throw", throw),
            mock.patch.object(W, "_", side_effect=tr),
            mock.patch.object(cf.frappe, "get_all", side_effect=get_all),
            mock.patch.object(cf.frappe, "delete_doc", side_effect=delete_doc),
            mock.patch.object(cf.frappe, "clear_cache", lambda **k: None),
        ):
            try:
                cf.reset_customization(W.DOCTYPE)
            except frappe.PermissionError as e:
                return deleted, str(e)
        return deleted, None

    def test_reset_to_defaults_is_refused_as_a_whole_over_an_administrators_setter(self):
        deleted, said = self.reset(0)
        self.assertIn("A user with the role System Manager must run disable first.", said)
        self.assertEqual(deleted, [])  # the Custom Fields after it never reached; the request rolls back

    def test_over_this_modules_setter_reset_leaves_it(self):
        deleted, said = self.reset(1)
        self.assertIsNone(said)
        self.assertEqual(deleted, [("Custom Field", "Production Plan-workflow_state")])  # item 5 flags those

    def test_status_names_each_setter_case(self):
        with RecordSite([WO_WORKFLOW]) as site, mock.patch.object(W.perm_rows, "grant"):
            self.assertTrue(case(site).startswith("none:"))
            quiet(W.enable)
            self.assertTrue(case(site).startswith("this module's own (recorded, system generated)"))
            site.find("Property Setter", TRACK)["is_system_generated"] = 0
            self.assertTrue(case(site).startswith("the site's own, not this module's (recorded earlier, then re-made"))
            del site.records[("Property Setter", SETTER)]
            self.assertTrue(case(site).startswith("recorded but missing"))


@unittest.skipUnless(os.path.exists(G.PP_JSON), "the bench's ERPNext source is not here")
class TestAFaultInTheNewWrites(G.GhostCase):
    """Every new write of enable / disable rolls back on a fault, cut after each of its writes."""

    def test_enable_making_the_deleted_setter_again(self):
        def prepare(site):
            site.rec.core_track_changes = 1  # the DocType's own value keeps Track Changes on (else enable refuses)
            G.enabled(site)
            del site.rec.records[("Property Setter", SETTER)]  # a trusted power deleted it

        def after(site):
            self.assertEqual(W.status()["track_changes_setter_recorded_but_missing"], SETTER)  # as before the run
            W.enable()  # the second run makes it
            self.assertEqual(int(site.rec.find("Property Setter", TRACK)["is_system_generated"]), 1)
            self.assertEqual(W.status()["track_changes_setter_of_this_module"], SETTER)

        self.check_every_cut(lambda: G.GhostSite(plans=G.pp_plans()), prepare, W.enable, after)

    def test_disable_leaving_an_administrators_setter(self):
        def prepare(site):
            G.enabled(site)
            site.rec.records[("Property Setter", SETTER)]["is_system_generated"] = 0

        def after(site):
            W.disable()  # the second run
            self.assertNotIn(W.TRACK_KEY, site.stored)
            self.assertEqual(site.rec.find("Property Setter", TRACK)["is_system_generated"], 0)  # left
            self.assertIsNone(W.status()["box_and_rights_disagree"])

        self.check_every_cut(lambda: G.GhostSite(plans=G.pp_plans()), prepare, W.disable, after)


if __name__ == "__main__":
    unittest.main()
