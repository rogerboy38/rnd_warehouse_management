"""The Planner role (Planeacion) may READ Material Request and Item Group: ruling 74 (TASKS-532), so that a planner
can read what the plan audit reads. Read only: every other flag of the row 0. Same way as `planner_read_rights`
(`perm_rows.grant`: the standard rows copied first when the DocType has no Custom DocPerm row, `add_permission`, then
every flag set exactly); add-only (an existing Planeacion row only gets read if it lacks it); idempotent.

A patch of its own (not a longer list in `planner_read_rights`), so that a migrate on a site that already ran that one
still runs this; and its own record, so that each way back removes only what its own patch added.

Runs at the next migrate ([post_model_sync]); without a migrate, the same with:
    bench --site <site> execute rnd_warehouse_management.patches.v2_4.planner_read_rights_2.execute
The way back (exactly the rows / flags recorded in the site default `rnd_planner_read_docperms_2`; also forgets the
patch):
    bench --site <site> execute rnd_warehouse_management.patches.v2_4.planner_read_rights_2.rollback
"""

import frappe

from rnd_warehouse_management.rnd_warehouse_management import perm_rows

KEY = "rnd_planner_read_docperms_2"
ROLE = "Planeacion"
DOCTYPES = ("Material Request", "Item Group")
PATCH_NAME = "rnd_warehouse_management.patches.v2_4.planner_read_rights_2"


def say(text):
    print(f"planner_read_rights_2: {text}")


@perm_rows.undo_on_fault
def execute():
    added = []
    for doctype in DOCTYPES:
        added += perm_rows.grant(KEY, doctype, ((ROLE, ("read",)),), say=say)
    say(f"{len(added)} row(s) added in total")
    return added


@perm_rows.undo_on_fault
def rollback():
    removed = perm_rows.revoke(KEY, say=say)
    frappe.db.delete("Patch Log", {"patch": PATCH_NAME})
    return removed
