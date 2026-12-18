"""TASKS-537 item 7 (TASKS-538, ruling 81): one confirmation. `enable` of this head over a site an earlier two-step
version enabled (e12b11a with Quality Engineer, as TEST has; 63837e7 with Quality Manager): the record put right, the
Quality rows it recorded taken back, each draft in Awaiting Quality moved to Confirmed without a save, the Open
Workflow Action rows of the removed state or naming a Quality role closed or cut down to the roles that act.

On test_t534_ghost_rights' transactional site (records, Custom DocPerm, SQLite plans and Workflow Action tables,
tabDefaultValue; a fault rolls them back) with Frappe's REAL `get_permission_query_conditions` and
`update_completed_workflow_actions_using_role`, and on test_t528_pp_workflow's harness (Frappe's real workflow,
document and Version code) for what such a plan shows afterwards.

Run with `python -m pytest tests/test_t538_one_confirmation.py` from the repository root.
"""

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import frappe  # noqa: E402
import frappe.model.workflow as fw  # noqa: E402
from test_t528_pp_workflow import Site  # noqa: E402
from test_t528_planner_rights import PP_JSON  # noqa: E402
from test_t534_ghost_rights import GhostSite, run_with_fault  # noqa: E402
from test_t537_workflow_actions import add_action, open_rows, plan_state, visible_to  # noqa: E402
from two_step_record import E12B11A_RIGHTS, V63837E7_RIGHTS, two_step_record  # noqa: E402

from rnd_warehouse_management.rnd_warehouse_management import perm_rows  # noqa: E402
from rnd_warehouse_management.rnd_warehouse_management import pp_workflow as W  # noqa: E402

QM, QE, MM, PL = "Quality Manager", "Quality Engineer", "Manufacturing Manager", "Planeacion"
RIGHTS = {QE: E12B11A_RIGHTS, QM: V63837E7_RIGHTS}
QUALITY_ROLES = (QE, QM)


def plans_two_step():
    return [
        ("PP-9999-001", 0, W.AWAIT_PRODUCTION, "2026-12-01 08:00:00", None),
        ("PP-9999-002", 0, W.AWAIT_QUALITY, "2026-12-02 08:00:00", "u-prod"),
        ("PP-9999-003", 0, W.CONFIRMED, "2026-12-03 08:00:00", "u-prod"),
        ("PP-9999-004", 0, W.DRAFT, "2026-12-04 08:00:00", None),
        ("PP-9999-005", 1, W.SUBMITTED, "2026-12-05 08:00:00", "u-prod"),
        ("PP-9999-006", 1, W.AWAIT_QUALITY, "2026-12-06 08:00:00", "u-prod"),  # submitted while the switch was off
    ]


def two_step_install(quality):
    """What the earlier version's enable left: its Quality rows recorded, its record (with the Awaiting Quality and
    Confirm Quality masters), its setter, the box on, the plans and the rows Frappe made for them."""

    def prepare(site):
        perm_rows.grant(W.RIGHTS_KEY, W.DOCTYPE, RIGHTS[quality], say=lambda t: None)
        W.assert_workflow()  # the masters of the states and actions both versions share
        site.rec.records[("Workflow", W.WORKFLOW)] = two_step_record(quality, 1, W.WORKFLOW, W.SPEC_FIELDS)
        site.rec.records[("Workflow State", W.AWAIT_QUALITY)] = {
            "doctype": "Workflow State",
            "name": W.AWAIT_QUALITY,
            "workflow_state_name": W.AWAIT_QUALITY,
            "style": "Warning",
        }
        site.rec.records[("Workflow Action Master", "Confirm Quality")] = {
            "doctype": "Workflow Action Master",
            "name": "Confirm Quality",
            "workflow_action_name": "Confirm Quality",
        }
        W.turn_on_track_changes()
        # the roles Frappe gave each row: the transitions out of its state in the two-step record
        add_action(site, "WA-01", "PP-9999-001", W.DRAFT, "Completed", [PL])
        add_action(site, "WA-02", "PP-9999-001", W.AWAIT_PRODUCTION, "Open", [MM, quality])
        add_action(site, "WA-03", "PP-9999-002", W.AWAIT_QUALITY, "Open", [MM, quality])
        add_action(site, "WA-04", "PP-9999-003", W.CONFIRMED, "Open", [MM, PL, quality])
        add_action(site, "WA-05", "PP-9999-004", W.AWAIT_QUALITY, "Open", [MM, quality])  # a send-back's leftover
        add_action(site, "WA-06", "PP-9999-004", W.DRAFT, "Completed", [PL])
        add_action(site, "WA-07", "PP-9999-005", W.CONFIRMED, "Completed", [MM, PL, quality])
        add_action(site, "WA-08", "QI-9999-001", "Pending", "Open", [quality], doctype="Quality Inspection")
        site.sqlite.con.commit()

    return prepare


def enabled_over(quality):
    site = GhostSite(plans=plans_two_step())
    with site:
        two_step_install(quality)(site)
        site.commit()
        site.writes = []
        before = site.state()
        out = W.enable()
    return site, before, out


@unittest.skipUnless(os.path.exists(PP_JSON), "the bench's ERPNext source is not here")
class TestEnableOverTheTwoStepVersion(unittest.TestCase):
    def each(self):
        for quality in QUALITY_ROLES:
            with self.subTest(over={QE: "e12b11a", QM: "63837e7"}[quality]):
                yield (quality, *enabled_over(quality))

    def test_the_plans_awaiting_quality_becomes_confirmed_nothing_else_moves(self):
        for _quality, site, _before, out in self.each():
            with site:
                got = site.sqlite.con.execute(
                    "select name, docstatus, workflow_state, modified, amb_production_confirmed_by"
                    " from `tabProduction Plan` order by name"
                ).fetchall()
                want = [tuple(r) for r in plans_two_step()]
                want[1] = ("PP-9999-002", 0, W.CONFIRMED, "2026-12-02 08:00:00", "u-prod")  # modified, confirmer kept
                want[5] = ("PP-9999-006", 1, W.SUBMITTED, "2026-12-06 08:00:00", "u-prod")  # the mapping, as before
                self.assertEqual(got, want)
                self.assertEqual(out["moved_from_awaiting_quality"], ["PP-9999-002"])
                # no plan stranded in a state the workflow no longer has
                states = {r["state"]: r["doc_status"] for r in W.spec_states()}
                for name, ds, state, _m, _b in got:
                    self.assertEqual(states.get(state), str(ds), name)

    def test_the_quality_rows_it_recorded_are_taken_back_production_keeps_its_own(self):
        for quality, site, before, _out in self.each():
            with site:
                pp = [r for r in site.perm.custom.values() if r["parent"] == W.DOCTYPE]
                self.assertEqual([r for r in pp if r["role"] in QUALITY_ROLES], [])
                (mm,) = [r for r in pp if r["role"] == MM]
                self.assertEqual((mm["read"], mm["write"]), (1, 1))
                mm_before = [r for r in before[0][1].values() if r["parent"] == W.DOCTYPE and r["role"] == MM]
                self.assertEqual([mm], mm_before)  # the very same row
                record = site.record(W.RIGHTS_KEY)[W.DOCTYPE]
                self.assertEqual(site.roles_of(record["added"]), [MM])
                self.assertNotIn(quality, {r["role"] for r in pp})

    def test_the_record_one_confirmation_and_the_old_masters_stay(self):
        for _quality, site, _before, out in self.each():
            with site:
                wf = site.rec.wf()
                self.assertEqual(W.differs(frappe._dict(wf)), [])
                self.assertNotIn(W.AWAIT_QUALITY, {r["state"] for r in wf["states"]})
                self.assertFalse({t["allowed"] for t in wf["transitions"]} & set(QUALITY_ROLES))
                self.assertEqual(wf["is_active"], 1)
                # the masters are kept (no transition uses them); nothing deleted
                self.assertIsNotNone(site.rec.find("Workflow State", W.AWAIT_QUALITY))
                self.assertIsNotNone(site.rec.find("Workflow Action Master", "Confirm Quality"))
                self.assertFalse([w for w in site.rec.writes if w[0] == "delete" and w[1] != "Custom DocPerm"])
                self.assertTrue(out["active"])
                self.assertIsNone(out["box_and_rights_disagree"])

    def test_the_workflow_action_rows(self):
        for quality, site, before, out in self.each():
            with site:
                self.assertEqual(
                    open_rows(site),
                    {
                        "WA-02": ("PP-9999-001", W.AWAIT_PRODUCTION, [MM]),
                        "WA-04": ("PP-9999-003", W.CONFIRMED, [MM, PL]),
                        # SF2: the promoted plan's row, as Frappe's create_workflow_actions_for_roles builds it
                        "WA-NEW-09": ("PP-9999-002", W.CONFIRMED, [MM, PL]),
                        # TASKS-541 item 3: the draft whose Draft row was Completed before its send-back
                        "WA-NEW-10": ("PP-9999-004", W.DRAFT, [PL]),
                    },
                )
                # no Open row names a role that cannot act, or a state its plan is not in
                for name, (ref, state, roles) in open_rows(site).items():
                    self.assertEqual(plan_state(site, ref), state, name)
                    self.assertTrue(roles and set(roles) <= set(W.acting_roles(state)), name)
                rows_before, roles_before = before[2]
                rows_after, roles_after = site.actions()
                self.assertEqual(
                    [r[0] for r in rows_after[len(rows_before) :]], ["WA-NEW-09", "WA-NEW-10"]
                )  # added, last
                changed = {
                    b[0]: (b, a) for b, a in zip(rows_before, rows_after[: len(rows_before)], strict=True) if a != b
                }
                self.assertEqual(sorted(changed), ["WA-03", "WA-05"])  # the rows of the removed state, closed
                for name in ("WA-03", "WA-05"):
                    b, a = changed[name]
                    self.assertEqual((a[4], a[5], a[6]), ("Completed", "Administrator", MM))  # Frappe's way
                    self.assertEqual(a[:4], b[:4])
                # the permitted roles: only the Quality role's child rows of the two Open rows went
                gone = sorted(set(roles_before) - set(roles_after))
                self.assertEqual(sorted((r[1], r[4]) for r in gone), [("WA-02", quality), ("WA-04", quality)])
                self.assertEqual(
                    sorted((r[1], r[4]) for r in set(roles_after) - set(roles_before)),
                    [("WA-NEW-09", MM), ("WA-NEW-09", PL), ("WA-NEW-10", PL)],
                )
                self.assertEqual(out["workflow_actions"]["opened"], ["PP-9999-002", "PP-9999-004"])
                self.assertEqual(sorted(out["workflow_actions"]["closed"]), ["WA-03", "WA-05"])
                self.assertEqual(sorted(out["workflow_actions"]["removed"]), [("WA-02", quality), ("WA-04", quality)])
                # the other DocType's row is not this module's
                self.assertEqual(
                    open_rows(site, "Quality Inspection"), {"WA-08": ("QI-9999-001", "Pending", [quality])}
                )

    def test_who_sees_what(self):
        for _quality, site, _before, _out in self.each():
            with site:
                for role in QUALITY_ROLES:
                    self.assertEqual(set(visible_to(site, [role])) - {"WA-08"}, set())  # no plan's row
                self.assertEqual(set(visible_to(site, [MM])), {"WA-02", "WA-04", "WA-NEW-09"})
                # the promoted plan, to submit; the draft, to request (TASKS-541 item 3)
                self.assertEqual(set(visible_to(site, [PL])), {"WA-04", "WA-NEW-09", "WA-NEW-10"})

    def test_one_version_row_per_move_and_no_save(self):
        """TASKS-541 item 4: each plan the UPDATEs moved gets one Version row, the shape save_version writes, marked by
        ENABLE_REFERENCE; nothing saves a plan, no Comment."""
        for _quality, site, _before, _out in self.each():
            with site:
                self.assertFalse([w for w in site.rec.writes if w[1] in ("Comment", "Production Plan")])
                got = sorted(
                    (r["docname"], r["ref_doctype"], json.loads(r["data"])["changed"], r["data"])
                    for (dt, _n), r in site.rec.records.items()
                    if dt == "Version"
                )
                self.assertEqual(
                    [g[:3] for g in got],
                    [
                        ("PP-9999-002", W.DOCTYPE, [["workflow_state", "Awaiting Quality", "Confirmed"]]),
                        ("PP-9999-006", W.DOCTYPE, [["workflow_state", "Awaiting Quality", "Submitted"]]),
                    ],
                )
                for *_x, raw in got:
                    self.assertEqual(
                        json.loads(raw),
                        {
                            "changed": json.loads(raw)["changed"],
                            "added": [],
                            "removed": [],
                            "row_changed": [],
                            "data_import": None,
                            "updater_reference": {"doctype": "Workflow", "docname": W.WORKFLOW, "label": "enable"},
                        },
                    )

    def test_a_second_enable_changes_nothing(self):
        for _quality, site, _before, _out in self.each():
            with site:
                once = site.state()
                site.writes = []
                out = W.enable()
                self.assertEqual(site.state(), once)
                self.assertEqual(out["moved_from_awaiting_quality"], [])
                self.assertEqual(out["workflow_actions"], {"closed": [], "removed": [], "opened": []})
                self.assertEqual([w for w in site.writes if w[0].startswith("sql")], [])

    def test_a_fault_at_any_write_leaves_the_site_as_it_was(self):
        for quality in QUALITY_ROLES:
            probe, _before, _out = enabled_over(quality)
            self.assertGreaterEqual(len([w for w in probe.writes if w[0].startswith("sql")]), 5)
            for k in range(1, len(probe.writes) + 1):
                with self.subTest(over=quality, cut_after_write=k):
                    site, before, raised = run_with_fault(
                        lambda: GhostSite(plans=plans_two_step()), two_step_install(quality), W.enable, k
                    )
                    self.assertTrue(raised)
                    with site:
                        self.assertEqual(site.state(), before)
                        self.assertEqual(plan_state(site, "PP-9999-002"), W.AWAIT_QUALITY)

    def test_from_off_every_draft_goes_to_draft_and_nothing_is_left_open(self):
        """A site that had disabled the earlier version: the promotion runs, then the mapping sends every draft to
        Draft as any enable from off does."""
        for quality in QUALITY_ROLES:
            site = GhostSite(plans=plans_two_step())
            with self.subTest(over=quality), site:
                two_step_install(quality)(site)
                site.rec.records[("Workflow", W.WORKFLOW)]["is_active"] = 0
                out = W.enable()
                for name in ("PP-9999-001", "PP-9999-002", "PP-9999-003", "PP-9999-004"):
                    self.assertEqual(plan_state(site, name), W.DRAFT)
                self.assertEqual(out["moved_from_awaiting_quality"], ["PP-9999-002"])
                # nothing of the old states left Open; each draft its one Draft row (TASKS-541 item 3)
                self.assertEqual(
                    sorted(open_rows(site).values()),
                    [(f"PP-9999-00{i}", W.DRAFT, [PL]) for i in (1, 2, 3, 4)],
                )


class TestWhatAMovedPlanShowsAfterwards(unittest.TestCase):
    """The plan `enable` moved: Confirmed, its Production confirmer kept, the move recorded by enable's own Version row
    (TASKS-541 item 4; the one before it, from the earlier version, says Awaiting Production -> Awaiting Quality). With this head's real workflow, the
    Planner submits it, Production may send it back, a Quality role can do nothing; the next Version reads
    Confirmed -> Submitted."""

    def test_the_planner_submits_it_and_the_version_reads_confirmed_to_submitted(self):
        with Site(track_changes=1) as s:
            name = s.add(owner="u-planner", state=W.CONFIRMED, by="u-prod")  # as the promotion leaves it
            for user in ("u-qual", "u-qm", "u-prod"):
                with self.assertRaises((fw.WorkflowTransitionError, frappe.PermissionError, frappe.ValidationError)):
                    s.act(user, name, W.SUBMIT)
            s.act("u-planner", name, W.SUBMIT)
            ((_dt, _n, data),) = s.versions
            changed = {c[0]: (c[1], c[2]) for c in data["changed"]}
            self.assertEqual(changed["workflow_state"], ("Confirmed", "Submitted"))
            self.assertNotIn(W.CONFIRMER_FIELD, changed)  # the confirmer stays u-prod
            self.assertEqual(s.row(name)[W.CONFIRMER_FIELD], "u-prod")

    def test_production_may_send_it_back(self):
        with Site() as s:
            name = s.add(owner="u-planner", state=W.CONFIRMED, by="u-prod")
            s.act("u-prod2", name, W.SEND_BACK)
            self.assertEqual((s.row(name)["workflow_state"], s.row(name)[W.CONFIRMER_FIELD]), (W.DRAFT, None))


if __name__ == "__main__":
    unittest.main()
