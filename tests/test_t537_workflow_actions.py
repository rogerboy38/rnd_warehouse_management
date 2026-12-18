"""TASKS-537 item 2, reconciled with item 7 (ruling 81, TASKS-538): Workflow Action rows after a send-back, across
disable / enable, and `tidy_workflow_actions` itself. (Up to item 2 alone `enable` re-pointed Quality Manager rows to
Quality Engineer; ruling 81 leaves no Quality role to act, so a role that cannot act is removed instead: the
enable-over-an-earlier-version cases are in test_t538_one_confirmation.)

Two sites. The send-back runs on test_t528_pp_workflow's harness (Frappe 16.17.5's real `apply_workflow` and save;
its Workflow Action rows in memory, closed by Frappe's own UPDATE replayed). `enable` / `disable` run on
test_t534_ghost_rights' transactional site, whose Workflow Action tables are SQLite: `tidy_workflow_actions` runs
its frappe.qb queries there, and so do Frappe's REAL `get_permission_query_conditions` (what a user's Workflow Action
list shows) and `update_completed_workflow_actions_using_role`.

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
from test_t532_reset_on_edit import Said, at, by_rest  # noqa: E402
from test_t534_ghost_rights import GhostSite, run_with_fault  # noqa: E402

from rnd_warehouse_management.rnd_warehouse_management import perm_rows  # noqa: E402
from rnd_warehouse_management.rnd_warehouse_management import pp_workflow as W  # noqa: E402

QM, QE, MM, PL = "Quality Manager", "Quality Engineer", "Manufacturing Manager", "Planeacion"


def plans_now():
    return [
        ("PP-9999-001", 0, W.AWAIT_PRODUCTION, "2026-12-01 08:00:00", None),
        ("PP-9999-003", 0, W.CONFIRMED, "2026-12-03 08:00:00", "u-prod"),
        ("PP-9999-004", 0, W.DRAFT, "2026-12-04 08:00:00", None),  # sent back: its Confirmed row left Open
        ("PP-9999-005", 1, W.SUBMITTED, "2026-12-05 08:00:00", "u-prod"),
    ]


def add_action(site, name, ref, state, status, roles, doctype=W.DOCTYPE):
    con = site.sqlite.con
    con.execute(
        "insert into `tabWorkflow Action` (name, reference_doctype, reference_name, workflow_state, status,"
        " modified) values (?, ?, ?, ?, ?, '2026-12-01 08:00:00')",
        (name, doctype, ref, state, status),
    )
    for i, role in enumerate(roles):
        con.execute(
            "insert into `tabWorkflow Action Permitted Role` values (?, ?, 'Workflow Action', 'permitted_roles', ?)",
            (f"{name}-r{i}", name, role),
        )


def seed_actions(site):
    """The rows Frappe's process_workflow_actions made for those plans under this head's workflow, plus rows this
    module must not touch: Completed rows, and another DocType's Open row."""
    add_action(site, "WA-01", "PP-9999-001", W.DRAFT, "Completed", [PL])
    add_action(site, "WA-02", "PP-9999-001", W.AWAIT_PRODUCTION, "Open", [MM])
    add_action(site, "WA-04", "PP-9999-003", W.CONFIRMED, "Open", [MM, PL])
    add_action(site, "WA-05", "PP-9999-004", W.CONFIRMED, "Open", [MM, PL])  # the send-back leftover
    add_action(site, "WA-06", "PP-9999-004", W.DRAFT, "Completed", [PL])
    add_action(site, "WA-07", "PP-9999-005", W.CONFIRMED, "Completed", [MM, PL])
    add_action(site, "WA-08", "QI-9999-001", "Pending", "Open", [QE], doctype="Quality Inspection")
    site.sqlite.con.commit()


def installed(site):
    """This head enabled, then its plans moved by its users (their states as in plans_now) and their rows."""
    W.enable()  # from off: every draft to Draft
    # TASKS-541 item 3: that enable opened a Draft row per plan; the users' moves below replace that history with the
    # rows seed_actions writes (Frappe completes a Draft row on Request), so they go
    con = site.sqlite.con
    con.execute("delete from `tabWorkflow Action Permitted Role`")
    con.execute("delete from `tabWorkflow Action`")
    for name, _ds, state, _m, by in plans_now():
        site.sqlite.con.execute(
            "update `tabProduction Plan` set workflow_state = ?, amb_production_confirmed_by = ? where name = ?",
            (state, by, name),
        )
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


def enabled_site():
    site = GhostSite(plans=plans_now())
    with site:
        installed(site)
        site.commit()
        site.writes = []
    return site


DRAFTS = [("PP-9999-001", W.DRAFT, [PL]), ("PP-9999-003", W.DRAFT, [PL]), ("PP-9999-004", W.DRAFT, [PL])]


def draft_rows_only(rows):
    """The Open rows by plan; each plan named once (no duplicate) and the rows' names left out."""
    out = sorted(rows.values())
    assert len({r[0] for r in out}) == len(out), rows
    return out


@unittest.skipUnless(os.path.exists(PP_JSON), "the bench's ERPNext source is not here")
class TestTidy(unittest.TestCase):
    def test_the_roles_that_can_act(self):
        self.assertEqual(W.acting_roles(W.DRAFT), [PL])
        self.assertEqual(W.acting_roles(W.AWAIT_PRODUCTION), [MM])
        self.assertEqual(W.acting_roles(W.AWAIT_QUALITY), [])  # ruling 81: no transition out of it
        self.assertEqual(W.acting_roles(W.CONFIRMED), [MM, PL])
        self.assertEqual(W.acting_roles(W.SUBMITTED), [])

    def test_a_leftover_row_is_closed_the_frappe_way_and_nothing_else_changes(self):
        site = enabled_site()
        with site:
            before = site.actions()
            out = W.tidy_workflow_actions()
            self.assertEqual(out, {"closed": ["WA-05"], "removed": []})
            self.assertEqual(
                open_rows(site),
                {"WA-02": ("PP-9999-001", W.AWAIT_PRODUCTION, [MM]), "WA-04": ("PP-9999-003", W.CONFIRMED, [MM, PL])},
            )
            rows_before, roles_before = before
            rows_after, roles_after = site.actions()
            changed = {b[0]: (b, a) for b, a in zip(rows_before, rows_after, strict=True) if a != b}
            self.assertEqual(sorted(changed), ["WA-05"])
            b, a = changed["WA-05"]
            self.assertEqual((a[4], a[5], a[6]), ("Completed", "Administrator", MM))  # its first permitted role
            self.assertEqual((a[0], a[1], a[2], a[3]), (b[0], b[1], b[2], b[3]))
            self.assertEqual(roles_after, roles_before)  # no permitted role touched by closing
            self.assertEqual(open_rows(site, "Quality Inspection"), {"WA-08": ("QI-9999-001", "Pending", [QE])})

    def test_a_role_that_cannot_act_is_removed_and_a_row_left_with_none_is_closed(self):
        site = enabled_site()
        with site:
            add_action(site, "WA-X", "PP-9999-003", W.CONFIRMED, "Open", [PL, QE, "Stock User"])
            add_action(site, "WA-Y", "PP-9999-001", W.AWAIT_PRODUCTION, "Open", [QM, QE])
            out = W.tidy_workflow_actions()
            self.assertEqual(sorted(out["removed"]), [("WA-X", QE), ("WA-X", "Stock User")])
            self.assertEqual(sorted(out["closed"]), ["WA-05", "WA-Y"])
            self.assertEqual(open_rows(site)["WA-X"], ("PP-9999-003", W.CONFIRMED, [PL]))
            self.assertNotIn("WA-Y", open_rows(site))
            row = site.sqlite.con.execute(
                "select status, completed_by_role from `tabWorkflow Action` where name = 'WA-Y'"
            ).fetchone()
            self.assertEqual(row, ("Completed", QE))  # Frappe's way: the first permitted role it held
            out = W.tidy_workflow_actions()
            self.assertEqual(out, {"closed": [], "removed": []})  # a second run: nothing

    def test_no_role_is_ever_added_or_re_pointed(self):
        """Ruling 81: every role that acts now acted before, so nothing is ever missing; a row lacking one (made by
        hand) keeps what it has."""
        site = enabled_site()
        with site:
            add_action(site, "WA-Z", "PP-9999-003", W.CONFIRMED, "Open", [PL])
            before = site.actions()[1]
            W.tidy_workflow_actions()
            self.assertEqual([r for r in site.actions()[1] if r[1] == "WA-Z"], [r for r in before if r[1] == "WA-Z"])


@unittest.skipUnless(os.path.exists(PP_JSON), "the bench's ERPNext source is not here")
class TestDisableAndReEnable(unittest.TestCase):
    def test_disable_closes_every_open_row_of_the_plans_only_and_re_enable_leaves_no_orphan(self):
        site = enabled_site()
        with site:
            other_before = [r for r in site.actions()[0] if r[1] != W.DOCTYPE]
            roles_before = site.actions()[1]
            W.disable()
            self.assertEqual(open_rows(site), {})
            self.assertEqual([r for r in site.actions()[0] if r[1] != W.DOCTYPE], other_before)
            self.assertEqual(site.actions()[1], roles_before)  # no permitted role touched by closing
            W.enable()  # the switch was off: the waiting drafts go back to Draft (map_existing_plans)
            # no orphan: nothing Open names a plan's old state; each draft has its one Open Draft row (TASKS-541 item 3)
            self.assertEqual(draft_rows_only(open_rows(site)), DRAFTS)
            for name in ("PP-9999-001", "PP-9999-003"):
                self.assertEqual(plan_state(site, name), W.DRAFT)
            W.enable()  # a second enable: no duplicate
            self.assertEqual(draft_rows_only(open_rows(site)), DRAFTS)

    def test_disable_with_this_workflow_off_closes_nothing(self):
        site = enabled_site()
        with site:
            site.rec.records[("Workflow", W.WORKFLOW)]["is_active"] = 0
            before = site.actions()
            W.disable()
            self.assertEqual(site.actions(), before)

    def test_enable_after_being_off_closes_the_rows_of_the_old_states(self):
        site = enabled_site()
        with site:
            site.rec.records[("Workflow", W.WORKFLOW)]["is_active"] = 0  # switched off by the box
            perm_rows.revoke(W.RIGHTS_KEY, say=lambda t: None)
            W.enable()  # drafts back to Draft: their Open rows of the old states are orphans, closed
            self.assertEqual(draft_rows_only(open_rows(site)), DRAFTS)  # and each draft gets its Draft row


@unittest.skipUnless(os.path.exists(PP_JSON), "the bench's ERPNext source is not here")
class TestAFaultLeavesTheRowsAsTheyWere(unittest.TestCase):
    def test_disable_cut_at_every_write(self):
        site = GhostSite(plans=plans_now())
        with site:
            installed(site)
            site.commit()
            site.writes = []
            W.disable()
            total = len(site.writes)
        self.assertGreaterEqual(total, 3)
        for k in range(1, total + 1):
            with self.subTest(cut_after_write=k):
                site, before, raised = run_with_fault(lambda: GhostSite(plans=plans_now()), installed, W.disable, k)
                self.assertTrue(raised)
                with site:
                    self.assertEqual(site.state(), before)
                    self.assertEqual(len(open_rows(site)), 3)

    def test_tidy_cut_at_every_write(self):
        def prepare(site):
            installed(site)
            add_action(site, "WA-X", "PP-9999-003", W.CONFIRMED, "Open", [PL, QE])

        site = GhostSite(plans=plans_now())
        with site:
            prepare(site)
            site.commit()
            site.writes = []
            W.tidy_workflow_actions()
            total = len(site.writes)
        self.assertEqual(total, 2)  # one close, one role removed
        for k in range(1, total + 1):
            with self.subTest(cut_after_write=k):
                site, before, raised = run_with_fault(
                    lambda: GhostSite(plans=plans_now()), prepare, perm_rows.undo_on_fault(W.tidy_workflow_actions), k
                )
                self.assertTrue(raised)
                with site:
                    self.assertEqual(site.state(), before)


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
                roles={MM},
            ),
        ]

    def test_by_production_from_every_waiting_state(self):
        for state in (W.AWAIT_PRODUCTION, W.CONFIRMED):
            for user in ("u-prod", "u-prod2"):
                with self.subTest(state=state, user=user), Site() as s:
                    name = at(s, state)
                    self.seed(s, name, state)
                    s.act(user, name, W.SEND_BACK)
                    self.assertEqual(s.row(name)["workflow_state"], W.DRAFT)
                    got = {a["name"]: (a["status"], a.get("completed_by")) for a in s.actions}
                    # SF2: the Planner's Draft row made again (Draft's own was Completed at the first request)
                    self.assertEqual(
                        got,
                        {
                            "WA-1": ("Completed", None),
                            "WA-2": ("Completed", user),
                            "WA-3": ("Open", None),
                            "WA-NEW-4": ("Open", None),
                        },
                    )
                    self.assertEqual(s.actions[1]["completed_by_role"], MM)  # Frappe's: the role that sent it back
                    new = s.actions[3]
                    self.assertEqual(
                        (new["reference_name"], new["workflow_state"], new["roles"]), (name, W.DRAFT, {PL})
                    )

    def test_a_forward_move_completes_it_frappes_way_a_plain_save_does_not(self):
        with Site() as s:
            name = at(s, W.AWAIT_PRODUCTION)
            self.seed(s, name, W.AWAIT_PRODUCTION)
            s.act("u-prod", name, W.CONFIRM_PRODUCTION)  # Frappe's own update_completed_workflow_actions, run here
            self.assertEqual(
                (s.actions[1]["status"], s.actions[1]["completed_by"], s.actions[1]["completed_by_role"]),
                ("Completed", "u-prod", MM),
            )
        with Site() as s:
            name = at(s, W.CONFIRMED)
            self.seed(s, name, W.CONFIRMED)
            s.as_user("u-planner")
            with mock.patch.object(frappe, "msgprint", Said()):
                frappe.get_doc(W.DOCTYPE, name).save()  # a save without a watched change: no reset, no close
            self.assertEqual(s.actions[1]["status"], "Open")
            with mock.patch.object(frappe, "msgprint", Said()):
                by_rest(s, name)  # the reset closes it (TASKS-532)
            self.assertEqual(s.actions[1]["status"], "Completed")

    def test_switch_off_a_send_back_closes_nothing(self):
        with Site(active=False) as s:
            name = s.add(state=W.CONFIRMED, by="u-prod")
            self.seed(s, name, W.CONFIRMED)
            s.as_user("u-prod")
            doc = frappe.get_doc(W.DOCTYPE, name)
            doc.workflow_state = W.DRAFT
            doc.save()
            self.assertEqual(s.actions[1]["status"], "Open")


if __name__ == "__main__":
    unittest.main()
