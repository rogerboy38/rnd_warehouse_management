"""The Planner role (Planeacion) may READ Sales Order and the plan-defaults settings (AMB Plan Work Order Defaults):
the owner's ruling, so that a planner can read what the plan audit reads. Read only: no other right.

Added the framework's own way (`perm_rows.grant`: `setup_custom_perms`, then `add_permission`): on a DocType that has
no Custom DocPerm row today, its standard rows are first copied unchanged, so nobody loses a right; a Planeacion row
that already exists at level 0 is left exactly as it is. Idempotent: a second run adds nothing. Nothing is deleted.

Runs at the next migrate ([post_model_sync]); without a migrate, the same with:
    bench --site <site> execute rnd_warehouse_management.patches.v2_4.planner_read_rights.execute
The way back (removes exactly the rows recorded in the site default `rnd_planner_read_docperms`, and the copy of the
standard rows only while it is untouched; also forgets the patch, so a later migrate of this code adds them again):
    bench --site <site> execute rnd_warehouse_management.patches.v2_4.planner_read_rights.rollback
"""

import frappe

from rnd_warehouse_management.rnd_warehouse_management import perm_rows

KEY = "rnd_planner_read_docperms"
ROLE = "Planeacion"
DOCTYPES = ("Sales Order", "AMB Plan Work Order Defaults")
PATCH_NAME = "rnd_warehouse_management.patches.v2_4.planner_read_rights"


def say(text):
    print(f"planner_read_rights: {text}")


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
