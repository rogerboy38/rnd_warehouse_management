"""The Planner role (Planeacion) may READ Production Plant AMB: the owner's ruling in TASKS-534 ("Add the read"), so
that the agent's W4 (ruling 77), which reads that record with the asker's own right, can read it for a planner. Read
only: every other flag of the row 0. The DocType belongs to amb_w_tds (its standard rows: System Manager, RND
Manager, System RND, Manufacturing Manager); the row comes from this patch, not from an edit of that JSON.

Same way as `planner_read_rights_2` (`perm_rows.grant`: the standard rows copied first when the DocType has no Custom
DocPerm row, `add_permission`, then every flag set exactly); add-only (an existing Planeacion row only gets read if it
lacks it); idempotent; a site without amb_w_tds is left as it is. Its own record, so that its way back removes only
what this patch added.

Runs at the next migrate ([post_model_sync]); without a migrate, the same with:
    bench --site <site> execute rnd_warehouse_management.patches.v2_4.planner_read_rights_3.execute
The way back (exactly the rows / flags recorded in the site default `rnd_planner_read_docperms_3`; also forgets the
patch):
    bench --site <site> execute rnd_warehouse_management.patches.v2_4.planner_read_rights_3.rollback
"""

import frappe

from rnd_warehouse_management.rnd_warehouse_management import perm_rows

KEY = "rnd_planner_read_docperms_3"
ROLE = "Planeacion"
DOCTYPES = ("Production Plant AMB",)
PATCH_NAME = "rnd_warehouse_management.patches.v2_4.planner_read_rights_3"


def say(text):
    print(f"planner_read_rights_3: {text}")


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
