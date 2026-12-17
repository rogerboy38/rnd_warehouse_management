"""TASKS-537 item 2: Workflow Action rows after the Quality Manager -> Quality Engineer swap, after a send-back, and
across disable / enable.

Two sites. The send-back runs on test_t528_pp_workflow's harness (Frappe 16.17.5's real `apply_workflow` and save;
its Workflow Action rows in memory, closed by Frappe's own UPDATE replayed). `enable` / `disable` run on
test_t534_ghost_rights' transactional site, whose Workflow Action tables are SQLite: `tidy_workflow_actions` runs
its frappe.qb queries there, and so do Frappe's REAL `get_permission_query_conditions` (what a user's Workflow Action
list shows), `update_completed_workflow_actions` (what an actor's transition completes) and
`update_completed_workflow_actions_using_role`.

Run with `python -m pytest tests/test_t537_workflow_actions.py` from the repository root.
"""

import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import frappe  # noqa: E402
from frappe.workflow.doctype.workflow_action import workflow_action as wa  # noqa: E402
from test_t528_pp_workflow import Site  # noqa: E402
from test_t528_planner_rights import PP_JSON  # noqa: E402
from test_t532_install import OLD_RIGHTS, old_workflow  # noqa: E402
from test_t532_reset_on_edit import Said, at, by_rest  # noqa: E402
from test_t534_ghost_rights import GhostSite, run_with_fault  # noqa: E402

from rnd_warehouse_management.rnd_warehouse_management import perm_rows  # noqa: E402
from rnd_warehouse_management.rnd_warehouse_management import pp_workflow as W  # noqa: E402

QM, QE, MM, PL = "Quality Manager", "Quality Engineer", "Manufacturing Manager", "Planeacion"
# the roles Frappe gave a row at 63837e7 (the transitions out of the state, Quality Manager where QE is now)
OLD_ROLES = {W.DRAFT: [PL], W.AWAIT_PRODUCTION: [MM, QM], W.AWAIT_QUALITY: [MM, QM], W.CONFIRMED: [MM, PL, QM]}


def plans_63837e7():
    return [
        ("PP-9999-001", 0, W.AWAIT_PRODUCTION, "2026-12-01 08:00:00", None),
        ("PP-9999-002", 0, W.AWAIT_QUALITY, "2026-12-02 08:00:00", "u-prod"),
        ("PP-9999-003", 0, W.CONFIRMED, "2026-12-03 08:00:00", "u-prod"),
        ("PP-9999-004", 0, W.DRAFT, "2026-12-04 08:00:00", None),  # sent back: its Awaiting Quality row left Open
        ("PP-9999-005", 1, W.SUBMITTED, "2026-12-05 08:00:00", "u-prod"),
    ]


def seed_actions(site):
    """The Workflow Action rows a 63837e7 site holds for those plans (Frappe's process_workflow_actions), plus rows
    this module must not touch: Completed rows, and another DocType's Open row naming Quality Manager."""
    rows = [
        ("WA-01", W.DOCTYPE, "PP-9999-001", W.DRAFT, "Completed"),
        ("WA-02", W.DOCTYPE, "PP-9999-001", W.AWAIT_PRODUCTION, "Open"),
        ("WA-03", W.DOCTYPE, "PP-9999-002", W.AWAIT_QUALITY, "Open"),
        ("WA-04", W.DOCTYPE, "PP-9999-003", W.CONFIRMED, "Open"),
        ("WA-05", W.DOCTYPE, "PP-9999-004", W.AWAIT_QUALITY, "Open"),  # the send-back leftover
        ("WA-06", W.DOCTYPE, "PP-9999-004", W.DRAFT, "Completed"),
        ("WA-07", W.DOCTYPE, "PP-9999-005", W.CONFIRMED, "Completed"),
        ("WA-08", "Quality Inspection", "QI-9999-001", "Pending", "Open"),
    ]
    con = site.sqlite.con
    for name, dt, ref, state, status in rows:
        con.execute(
            "insert into `tabWorkflow Action` (name, reference_doctype, reference_name, workflow_state, status,"
            " modified) values (?, ?, ?, ?, ?, '2026-12-01 08:00:00')",
            (name, dt, ref, state, status),
        )
        roles = OLD_ROLES.get(state, [QM]) if dt == W.DOCTYPE else [QM]
        for i, role in enumerate(roles):
            con.execute(
                "insert into `tabWorkflow Action Permitted Role` values (?, ?, 'Workflow Action', 'permitted_roles', ?)",
                (f"{name}-r{i}", name, role),
            )
    con.commit()


def old_install(site):
    """63837e7 enabled: its record (Quality Manager), its rows, its setter, the box on, the plans and their rows."""
    perm_rows.grant(W.RIGHTS_KEY, W.DOCTYPE, OLD_RIGHTS, say=lambda t: None)
    site.rec.records[("Workflow", W.WORKFLOW)] = old_workflow(active=1)
    W.turn_on_track_changes()
    seed_actions(site)


def open_rows(site, doctype=W.DOCTYPE):
    con = site.sqlite.con
    out = {}
    for name, ref, state in con.execute(
        "select name, reference_name, workflow_state from `tabWorkflow Action` where status = 'Open'"
        " and reference_doctype = ? order by name",
        (doctype,),
    ):
        roles = [
            r
            for (r,) in con.execute(
                "select role from `tabWorkflow Action Permitted Role` where parent = ? order by role", (name,)
            )
        ]
        out[name] = (ref, state, roles)
    return out


def visible_to(site, roles):
    """Frappe's own list query for a user with `roles` (get_permission_query_conditions), run on the site."""
    with mock.patch.object(frappe, "get_roles", return_value=list(roles)):
        cond = wa.get_permission_query_conditions("u-someone")
    return [r for (r,) in site.sqlite.con.execute(f"select name from `tabWorkflow Action` where {cond} order by name")]


def plan_state(site, name):
    return site.sqlite.con.execute(
        "select workflow_state from `tabProduction Plan` where name = ?", (name,)
    ).fetchone()[0]


def enable_over_63837e7():
    site = GhostSite(plans=plans_63837e7())
    with site:
        old_install(site)
        site.commit()
        site.writes = []
        before = site.actions()
        W.enable()
    return site, before


@unittest.skipUnless(os.path.exists(PP_JSON), "the bench's ERPNext source is not here")
class TestEnableAfterTheSwap(unittest.TestCase):
    def test_the_roles_that_can_act(self):
        self.assertEqual(W.acting_roles(W.DRAFT), [PL])
        self.assertEqual(W.acting_roles(W.AWAIT_PRODUCTION), [MM, QE])
        self.assertEqual(W.acting_roles(W.AWAIT_QUALITY), [MM, QE])
        self.assertEqual(W.acting_roles(W.CONFIRMED), [MM, PL, QE])
        self.assertEqual(W.acting_roles(W.SUBMITTED), [])

    def test_open_rows_re_pointed_the_leftover_closed_nothing_else_changed(self):
        site, before = enable_over_63837e7()
        with site:
            self.assertEqual(
                open_rows(site),
                {
                    "WA-02": ("PP-9999-001", W.AWAIT_PRODUCTION, [MM, QE]),
                    "WA-03": ("PP-9999-002", W.AWAIT_QUALITY, [MM, QE]),
                    "WA-04": ("PP-9999-003", W.CONFIRMED, [MM, PL, QE]),
                },
            )
            # each Open row names exactly the roles that can act on its plan, in its plan's state
            for name, (ref, state, roles) in open_rows(site).items():
                self.assertEqual(plan_state(site, ref), state, name)
                self.assertEqual(roles, W.acting_roles(state), name)
            rows_before, roles_before = before
            rows_after, roles_after = site.actions()
            # the rows: only WA-05 changed (closed the Frappe way); every other column of every row as it was
            changed = {b[0]: (b, a) for b, a in zip(rows_before, rows_after, strict=True) if a != b}
            self.assertEqual(sorted(changed), ["WA-05"])
            b, a = changed["WA-05"]
            self.assertEqual((a[4], a[5], a[6]), ("Completed", "Administrator", MM))  # its first permitted role
            self.assertEqual((a[0], a[1], a[2], a[3]), (b[0], b[1], b[2], b[3]))
            # the permitted roles: the same child rows, only `role` re-pointed from Quality Manager
            names_before = {r[0]: r for r in roles_before}
            names_after = {r[0]: r for r in roles_after}
            self.assertEqual(sorted(names_before), sorted(names_after))
            moved = {
                n: (names_before[n][4], names_after[n][4]) for n in names_after if names_after[n] != names_before[n]
            }
            self.assertEqual(moved, {"WA-02-r1": (QM, QE), "WA-03-r1": (QM, QE), "WA-04-r2": (QM, QE)})
            self.assertEqual(open_rows(site, "Quality Inspection"), {"WA-08": ("QI-9999-001", "Pending", [QM])})

    def test_who_sees_what(self):
        site, _before = enable_over_63837e7()
        with site:
            open_pp = {"WA-02", "WA-03", "WA-04"}
            self.assertEqual(set(visible_to(site, [QE])) & open_pp, open_pp)  # the plans that waited across the swap
            self.assertEqual(set(visible_to(site, [QM])), {"WA-08"})  # only the other DocType's row
            self.assertEqual(set(visible_to(site, [MM])), open_pp)
            self.assertEqual(set(visible_to(site, [PL])), {"WA-04"})

    def test_the_quality_engineers_confirmation_completes_the_re_pointed_row_the_frappe_way(self):
        site, _before = enable_over_63837e7()
        transitions = [frappe._dict(allowed=t[3], next_state=t[2]) for t in W.TRANSITIONS]

        def get_all(dt, fields=None, filters=None, pluck=None, **k):
            assert dt == "Workflow Transition"
            next_state = [f[2] for f in filters if f[0] == "next_state"][0]
            return [t.allowed for t in transitions if t.next_state == next_state]

        with (
            site,
            mock.patch.object(frappe, "get_all", side_effect=get_all),
            mock.patch.object(frappe, "get_roles", return_value=[QE, "All"]),
        ):
            frappe.local.session.user = "u-qual"
            doc = frappe._dict(doctype=W.DOCTYPE, name="PP-9999-002")
            wa.update_completed_workflow_actions(doc, workflow=W.WORKFLOW, workflow_state=W.CONFIRMED)
            row = site.sqlite.con.execute(
                "select status, completed_by, completed_by_role from `tabWorkflow Action` where name = 'WA-03'"
            ).fetchone()
            self.assertEqual(row, ("Completed", "u-qual", QE))

    def test_without_the_re_point_the_quality_engineer_sees_none_and_quality_manager_keeps_them(self):
        site = GhostSite(plans=plans_63837e7())
        with site:
            old_install(site)
            self.assertFalse(set(visible_to(site, [QE])) & {"WA-02", "WA-03", "WA-04"})  # the site VM3 measured
            self.assertTrue({"WA-02", "WA-03", "WA-04"} <= set(visible_to(site, [QM])))

    def test_a_second_enable_changes_nothing(self):
        site, _before = enable_over_63837e7()
        with site:
            once = site.actions()
            site.writes = []
            out = W.enable()
            self.assertEqual(site.actions(), once)
            self.assertEqual(out["workflow_actions"], {"closed": [], "repointed": [], "removed": [], "added": []})
            self.assertEqual([w for w in site.writes if w[0].startswith("sql")], [])

    def test_a_row_missing_a_role_gets_it_and_a_role_left_over_is_removed(self):
        site = GhostSite(plans=plans_63837e7())
        with site:
            con = site.sqlite.con
            con.execute(
                "insert into `tabWorkflow Action` (name, reference_doctype, reference_name, workflow_state, status)"
                " values ('WA-X', ?, 'PP-9999-003', ?, 'Open')",
                (W.DOCTYPE, W.CONFIRMED),
            )
            for i, role in enumerate([PL, "Sales User", "Stock User"]):
                con.execute(
                    "insert into `tabWorkflow Action Permitted Role` values (?, 'WA-X', 'Workflow Action',"
                    " 'permitted_roles', ?)",
                    (f"x{i}", role),
                )
            out = W.tidy_workflow_actions()
            self.assertEqual(open_rows(site)["WA-X"], ("PP-9999-003", W.CONFIRMED, [MM, PL, QE]))
            self.assertEqual(sorted(out["repointed"]), [("WA-X", "Sales User", MM), ("WA-X", "Stock User", QE)])
            con.execute("update `tabWorkflow Action Permitted Role` set role = 'Sales User' where name = 'x0'")
            con.execute(
                "insert into `tabWorkflow Action Permitted Role` values ('x9', 'WA-X', 'Workflow Action',"
                " 'permitted_roles', 'Stock User')"
            )
            out = W.tidy_workflow_actions()
            self.assertEqual(open_rows(site)["WA-X"], ("PP-9999-003", W.CONFIRMED, [MM, PL, QE]))
            self.assertEqual(out["repointed"], [("WA-X", "Sales User", PL)])
            self.assertEqual(out["removed"], [("WA-X", "Stock User")])
            con.execute("delete from `tabWorkflow Action Permitted Role` where name = 'x1'")  # MM gone
            out = W.tidy_workflow_actions()
            self.assertEqual(out["added"], [("WA-X", MM)])
            self.assertEqual(open_rows(site)["WA-X"], ("PP-9999-003", W.CONFIRMED, [MM, PL, QE]))


@unittest.skipUnless(os.path.exists(PP_JSON), "the bench's ERPNext source is not here")
class TestDisableAndReEnable(unittest.TestCase):
    def test_disable_closes_every_open_row_of_the_plans_only_and_re_enable_leaves_no_orphan(self):
        site, _before = enable_over_63837e7()
        with site:
            other_before = [r for r in site.actions()[0] if r[1] != W.DOCTYPE]
            roles_before = site.actions()[1]
            W.disable()
            self.assertEqual(open_rows(site), {})
            self.assertEqual([r for r in site.actions()[0] if r[1] != W.DOCTYPE], other_before)
            self.assertEqual(site.actions()[1], roles_before)  # no permitted role touched by closing
            W.enable()  # the switch was off: the waiting drafts go back to Draft (map_existing_plans)
            self.assertEqual(open_rows(site), {})  # no orphan: nothing Open names a plan's old state
            for name in ("PP-9999-001", "PP-9999-002", "PP-9999-003"):
                self.assertEqual(plan_state(site, name), W.DRAFT)

    def test_disable_with_this_workflow_off_closes_nothing(self):
        site = GhostSite(plans=plans_63837e7())
        with site:
            old_install(site)
            site.rec.records[("Workflow", W.WORKFLOW)]["is_active"] = 0
            before = site.actions()
            W.disable()
            self.assertEqual(site.actions(), before)

    def test_enable_after_a_reset_by_the_new_enable_closes_the_rows_of_the_old_state(self):
        site = GhostSite(plans=plans_63837e7())
        with site:
            old_install(site)
            site.rec.records[("Workflow", W.WORKFLOW)]["is_active"] = 0  # 63837e7 installed, switched off
            W.enable()  # drafts back to Draft: their Open rows of the old states are orphans, closed
            self.assertEqual(open_rows(site), {})


@unittest.skipUnless(os.path.exists(PP_JSON), "the bench's ERPNext source is not here")
class TestAFaultLeavesTheRowsAsTheyWere(unittest.TestCase):
    def test_enable_over_63837e7_cut_at_every_write(self):
        probe, _before = enable_over_63837e7()
        self.assertGreaterEqual(len([w for w in probe.writes if w == ("sql update",)]), 4)  # 1 close, 3 re-points
        for k in range(1, len(probe.writes) + 1):
            with self.subTest(cut_after_write=k):
                site, before, raised = run_with_fault(
                    lambda: GhostSite(plans=plans_63837e7()), old_install, W.enable, k
                )
                self.assertTrue(raised)
                with site:
                    self.assertEqual(site.state(), before)

    def test_disable_cut_at_every_write(self):
        def prepare(site):
            old_install(site)
            W.enable()

        site = GhostSite(plans=plans_63837e7())
        with site:
            prepare(site)
            site.commit()
            site.writes = []
            W.disable()
            total = len(site.writes)
        for k in range(1, total + 1):
            with self.subTest(cut_after_write=k):
                site, before, raised = run_with_fault(lambda: GhostSite(plans=plans_63837e7()), prepare, W.disable, k)
                self.assertTrue(raised)
                with site:
                    self.assertEqual(site.state(), before)
                    self.assertEqual(len(open_rows(site)), 3)


class TestASendBackClosesTheSourceStatesRow(unittest.TestCase):
    def seed(self, s, name, state):
        s.actions = [
            dict(
                name="WA-1",
                reference_doctype=W.DOCTYPE,
                reference_name=name,
                workflow_state=W.DRAFT,
                status="Completed",
                roles={PL},
            ),
            dict(
                name="WA-2",
                reference_doctype=W.DOCTYPE,
                reference_name=name,
                workflow_state=state,
                status="Open",
                roles=set(W.acting_roles(state)),
            ),
            dict(
                name="WA-3",
                reference_doctype=W.DOCTYPE,
                reference_name="PP-9999-OTHER",
                workflow_state=state,
                status="Open",
                roles={QE},
            ),
        ]

    def test_by_either_confirming_role_from_every_waiting_state(self):
        for state in (W.AWAIT_PRODUCTION, W.AWAIT_QUALITY, W.CONFIRMED):
            for user, role in (("u-prod", MM), ("u-qual", QE)):
                with self.subTest(state=state, user=user), Site() as s:
                    name = at(s, state)
                    self.seed(s, name, state)
                    s.act(user, name, W.SEND_BACK)
                    self.assertEqual(s.row(name)["workflow_state"], W.DRAFT)
                    got = {a["name"]: (a["status"], a.get("completed_by")) for a in s.actions}
                    self.assertEqual(
                        got,
                        {"WA-1": ("Completed", None), "WA-2": ("Completed", user), "WA-3": ("Open", None)},
                    )
                    self.assertEqual(s.actions[1]["completed_by_role"], sorted(W.acting_roles(state))[0])

    def test_a_forward_move_and_a_plain_save_do_not_close_it(self):
        with Site() as s:
            name = at(s, W.AWAIT_QUALITY)
            self.seed(s, name, W.AWAIT_QUALITY)
            s.act("u-qual", name, W.CONFIRM_QUALITY)  # Frappe's own "*" hook completes it (not run here)
            self.assertEqual(s.actions[1]["status"], "Open")
        with Site() as s:
            name = at(s, W.AWAIT_QUALITY)
            self.seed(s, name, W.AWAIT_QUALITY)
            s.as_user("u-planner")
            with mock.patch.object(frappe, "msgprint", Said()):
                frappe.get_doc(W.DOCTYPE, name).save()  # a save without a watched change: no reset, no close
            self.assertEqual(s.actions[1]["status"], "Open")
            with mock.patch.object(frappe, "msgprint", Said()):
                by_rest(s, name)  # the reset closes it (TASKS-532)
            self.assertEqual(s.actions[1]["status"], "Completed")

    def test_switch_off_a_send_back_closes_nothing(self):
        with Site(active=False) as s:
            name = s.add(state=W.AWAIT_QUALITY)
            self.seed(s, name, W.AWAIT_QUALITY)
            s.as_user("u-prod")
            doc = frappe.get_doc(W.DOCTYPE, name)
            doc.workflow_state = W.DRAFT
            doc.save()
            self.assertEqual(s.actions[1]["status"], "Open")


if __name__ == "__main__":
    unittest.main()
