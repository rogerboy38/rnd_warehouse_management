"""TASKS-482 H.1: empty the two retired code fields and print how many values were emptied.

`Movement Type Master.validation_rules` (was run with exec) and `Stock Entry Approval Rule.conditional_logic` (was run
with eval) are hidden and read-only now and nothing reads them. Any value still stored is set to NULL so no text that
was meant as code stays on a record. It is listed under [pre_model_sync] in patches.txt, so Frappe runs it BEFORE the schema sync
(TASKS-482d ruling 2): the columns are still those of the previous version, which is all this patch needs.
Expected count on every known site: 0. Idempotent: a second run empties 0.
"""

import frappe

FIELDS = (
    ("Movement Type Master", "validation_rules"),
    ("Stock Entry Approval Rule", "conditional_logic"),
)


def execute():
    total = 0
    for doctype, fieldname in FIELDS:
        if not frappe.db.table_exists(doctype) or not frappe.db.has_column(
            doctype, fieldname
        ):
            print(
                f"TASKS-482: {doctype}.{fieldname} has no column on this site; emptied 0"
            )
            continue
        names = frappe.get_all(
            doctype, filters={fieldname: ["is", "set"]}, pluck="name"
        )
        for name in names:
            frappe.db.set_value(doctype, name, fieldname, None, update_modified=False)
        print(
            f"TASKS-482: emptied {len(names)} stored value(s) of {doctype}.{fieldname}"
        )
        total += len(names)
    print(f"TASKS-482: emptied {total} stored value(s) in total")
    return total
