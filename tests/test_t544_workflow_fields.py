"""TASKS-544 item 5: Customize Form's Reset to defaults must not delete the workflow's fields.

Frappe 16.17.5 customize_form.py reset_customization deletes every Custom Field of the DocType with
is_system_generated 0. The workflow's two fields (workflow_state, the confirmer) are made with 1; `enable` sets 1 on
rows that have 0 and prints how many; `status` names a missing or unflagged field while on; a state move on a site
where either field is missing from the meta is refused loud. `enable` on the record site of test_t528_install, the
refusal on the plan harness of test_t528_pp_workflow.

Run with `python -m pytest tests/test_t544_workflow_fields.py` from the repository root.
"""

import csv
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import frappe.model.workflow as fw  # noqa: E402
import test_t534_ghost_rights as G  # noqa: E402
from test_t528_install import WO_WORKFLOW, RecordSite  # noqa: E402
from test_t528_pp_workflow import Site, W  # noqa: E402
from test_t541_ruling84 import edit  # noqa: E402

STATE = "Production Plan-workflow_state"
CONFIRMER = f"Production Plan-{W.CONFIRMER_FIELD}"


def tr(text, *a, **k):
    return f"[es]{text}" if k.get("lang") == "es" else text


def quiet(fn):
    said = []
    with mock.patch.object(W, "say", side_effect=said.append):
        out = fn()
    return said, out


def field(name, fieldname, flag):
    return {
        "doctype": "Custom Field",
        "name": name,
        "dt": W.DOCTYPE,
        "fieldname": fieldname,
        "is_system_generated": flag,
        "fieldtype": "Link",
        "options": "User" if fieldname == W.CONFIRMER_FIELD else "Workflow State",
    }


class TestEnableFlagsTheFields(unittest.TestCase):
    def test_made_with_the_flag(self):
        with RecordSite([WO_WORKFLOW]) as site, mock.patch.object(W.perm_rows, "grant"):
            said, _ = quiet(W.enable)
            for name in (STATE, CONFIRMER):
                self.assertEqual(site.records[("Custom Field", name)]["is_system_generated"], 1, name)
            self.assertIn("Custom Field: is_system_generated set on 0 of the workflow's fields []", said)

    def test_the_state_field_is_frappes_own_shape(self):
        with RecordSite([WO_WORKFLOW]) as site, mock.patch.object(W.perm_rows, "grant"):
            quiet(W.enable)
            row = site.records[("Custom Field", STATE)]
            self.assertEqual(
                {k: row[k] for k in ("fieldtype", "options", "hidden", "allow_on_submit", "no_copy", "label")},
                dict(
                    fieldtype="Link",
                    options="Workflow State",
                    hidden=1,
                    allow_on_submit=1,
                    no_copy=1,
                    label="Workflow State",
                ),
            )

    def test_existing_rows_get_the_flag_counted_modified_kept_and_a_second_enable_writes_nothing(self):
        rows = [field(STATE, "workflow_state", 0), field(CONFIRMER, W.CONFIRMER_FIELD, 0)]
        with (
            RecordSite([WO_WORKFLOW, *rows], pp_fields={"workflow_state", W.CONFIRMER_FIELD}) as site,
            mock.patch.object(W.perm_rows, "grant"),
        ):
            said, out = quiet(W.enable)
            self.assertIn(
                f"Custom Field: is_system_generated set on 2 of the workflow's fields {[STATE, CONFIRMER]}", said
            )
            self.assertEqual(out["fields_flagged"], [STATE, CONFIRMER])
            self.assertEqual(
                [w for w in site.writes if w[0] == "set_value"],
                [
                    ("set_value", "Custom Field", STATE, "is_system_generated", 1, False),
                    ("set_value", "Custom Field", CONFIRMER, "is_system_generated", 1, False),
                ],
            )
            site.writes = []
            said, out = quiet(W.enable)
            self.assertEqual((site.writes, out["fields_flagged"]), ([], []))


@unittest.skipUnless(os.path.exists(G.PP_JSON), "the bench's ERPNext source is not here")
class TestAFaultAfterTheFlag(G.GhostCase):
    def test_enable_over_unflagged_fields_cut_at_every_write(self):
        def prepare(site):
            G.old_install(site)
            for name in (STATE, CONFIRMER):
                site.rec.records[("Custom Field", name)]["is_system_generated"] = 0

        def after(site):
            G.assert_true_status_and_exact_second_enable(self, site)
            for name in (STATE, CONFIRMER):
                self.assertEqual(site.rec.records[("Custom Field", name)]["is_system_generated"], 1)

        self.check_every_cut(lambda: G.GhostSite(plans=G.pp_plans()), prepare, W.enable, after)


class TestStatusNamesTheFields(unittest.TestCase):
    def status(self, rows, active=1):
        with RecordSite([WO_WORKFLOW, *rows]) as site, mock.patch.object(W.perm_rows, "grant"):
            W.assert_workflow()
            site.records[("Workflow", W.WORKFLOW)]["is_active"] = active
            for r in rows:
                site.records[("Custom Field", r["name"])].update(r)
            return W.status()["fields_disagree"]

    def test_flagged_agree(self):
        self.assertEqual(self.status([field(STATE, "workflow_state", 1), field(CONFIRMER, W.CONFIRMER_FIELD, 1)]), [])

    def test_unflagged_or_missing_while_on(self):
        with RecordSite([WO_WORKFLOW]) as site, mock.patch.object(W.perm_rows, "grant"):
            W.assert_workflow()
            site.records[("Workflow", W.WORKFLOW)]["is_active"] = 1
            site.records[("Custom Field", STATE)]["is_system_generated"] = 0
            del site.records[("Custom Field", CONFIRMER)]
            self.assertEqual(
                W.status()["fields_disagree"],
                [
                    "workflow_state: not system generated (Reset to defaults would delete it)",
                    f"{W.CONFIRMER_FIELD}: missing",
                ],
            )
            site.records[("Workflow", W.WORKFLOW)]["is_active"] = 0
            self.assertEqual(W.status()["fields_disagree"], [])  # off: nothing to guard


class TestAMissingFieldFailsLoud(unittest.TestCase):
    def test_a_state_move_is_refused_with_either_field_missing(self):
        for missing in ("workflow_state", W.CONFIRMER_FIELD):
            with self.subTest(missing=missing), Site() as s:
                name = s.add(owner="u-planner2")
                s.meta.fields = [df for df in s.meta.fields if df.fieldname != missing]
                with mock.patch.object(W, "_", side_effect=tr), self.assertRaises(fw.WorkflowPermissionError) as e:
                    s.act("u-planner", name, W.REQUEST)
                self.assertEqual(
                    str(e.exception),
                    f"[es]{W.FIELDS_MISSING_TEXT}".format(name, missing, "[es]System Manager")
                    + " / "
                    + W.FIELDS_MISSING_TEXT.format(name, missing, "System Manager"),
                )

    def test_a_save_that_moves_no_state_passes(self):
        with Site() as s:
            name = s.add(owner="u-planner2")
            s.meta.fields = [df for df in s.meta.fields if df.fieldname != W.CONFIRMER_FIELD]
            edit(s, "u-planner2", name)  # a Draft plan edited: no state moves
            self.assertEqual((s.row(name)["reserve_stock"], s.row(name)["workflow_state"]), (1, W.DRAFT))

    def test_with_both_fields_the_move_passes(self):
        with Site() as s:
            name = s.add(owner="u-planner2")
            s.act("u-planner", name, W.REQUEST)
            self.assertEqual(s.row(name)["workflow_state"], W.AWAIT_PRODUCTION)

    def test_the_spanish_row(self):
        path = os.path.join(os.path.dirname(HERE), "rnd_warehouse_management", "translations", "es.csv")
        keys = {r[0]: r[1] for r in csv.reader(open(path, encoding="utf-8"))}
        self.assertEqual(keys[W.FIELDS_MISSING_TEXT].count("{"), 3)


if __name__ == "__main__":
    unittest.main()
