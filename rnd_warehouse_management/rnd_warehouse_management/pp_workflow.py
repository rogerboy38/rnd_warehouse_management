"""The confirmation workflow of the Production Plan: the Planner asks, Production confirms, and only then the Planner
submits. One confirmation (ruling 81, TASKS-538: Quality reviews at the release of the BOM Formula, not at the plan).

    Draft --Request Confirmation (Planeacion)--> Awaiting Production
    Awaiting Production --Confirm Production (Manufacturing Manager, never the plan's creator)--> Confirmed
    Confirmed --Submit (Planeacion)--> Submitted
    Awaiting Production / Confirmed --Send Back (Manufacturing Manager)--> Draft
    Cancelled: set when a submitted plan is cancelled the standard way (no transition, so the Cancel button and its
    rights stay as they are without the workflow).

THE SWITCH is the `is_active` box of the Workflow record "Production Plan Confirmation", the very fact Frappe reads to
decide whether a workflow is in force (`frappe.model.workflow.get_workflow_name`); every hook of this module reads the
same fact and does nothing while it is off. Default: off (no record at all until `enable` or `assert_workflow` runs;
`assert_workflow` makes it inactive and never changes the box of a record that exists). On and off:

    bench --site <site> execute rnd_warehouse_management.rnd_warehouse_management.pp_workflow.enable
    bench --site <site> execute rnd_warehouse_management.rnd_warehouse_management.pp_workflow.disable
    bench --site <site> execute rnd_warehouse_management.rnd_warehouse_management.pp_workflow.status   (read only)

No migrate is needed: the Workflow, its masters and the two Custom Fields are records made at run time (a Custom Field
insert alters the table at once, and that DDL commits in MariaDB). Each command prints a read-back.

WHAT FRAPPE'S WORKFLOW DOES NOT STOP on Frappe 16.17.5 (`model/document.py`, `model/workflow.py`): a plain submit
leaves the state unchanged, so `validate_workflow` sees no transition, and `set_workflow_state_on_action` then sets
the first state of docstatus 1 (Submitted). So the form's Submit, the list's bulk Submit
(`submit_cancel_or_update_docs`), REST (`docstatus: 1` on update or insert, `run_method=submit`),
`frappe.client.submit` and a server-side `doc.submit()` all pass from any state; the desk only HIDES the buttons.
`before_validate` here refuses every submit whose stored state is not Confirmed or whose new state is not
Submitted (= the workflow's own Submit action, whose role Frappe checks). `before_validate` and not `before_submit`:
Frappe skips `before_submit` under `flags.ignore_validate`, never `before_validate`.

THE CONFIRMER: entering Confirmed writes the confirming user into the hidden field `amb_production_confirmed_by`
(Workflow Document State `update_field`, an expression); a send-back to Draft empties it. It is the record of who
gave the Production confirmation (the plan audit's C1 / C2 read it). `before_validate` lets the field change only
with those two transitions, and refuses every confirmation by the creator (also for Administrator, whom
`has_approval_access` lets through).

AN EDIT COSTS THE CONFIRMATION (ruling 73): while the plan is Awaiting Production or Confirmed, a
save that is not itself a workflow transition and changes a WATCHED table or switch (WATCHED_TABLES, WATCHED_FIELDS:
exactly what the plan audit's C2 watches) sends the plan back to Draft and empties the confirmer, by whatever route
(form, REST, `frappe.client.set_value` / `save`, Data Import, the list's bulk edit, a server save, `ignore_validate`).
It runs in `on_update`: after Frappe's `validate_workflow` (which would ask the editor for a Send Back transition)
and before `save_version`, so the save's one Version row shows the edit, workflow_state X -> Draft and the
confirmer emptied, by the editor. The user is told in the same response, in Spanish and English.

OVER AN EARLIER VERSION (the two-step workflow, with Quality Manager up to 63837e7 or Quality Engineer up to
TASKS-537 item 4): `enable` puts the record back as it must be (no Awaiting Quality, no Quality transition), takes back
the Quality rows an earlier `enable` recorded, moves each draft in Awaiting Quality to Confirmed (Production had
confirmed it; a plain UPDATE: no save, `modified` and the confirmer kept, the move recorded by a Version row
marked ENABLE_REFERENCE), and tidies the Open Workflow Action rows.
The Workflow State master "Awaiting Quality" stays (a master, used by no transition).

WORKFLOW ACTION ROWS (SF2 owner ruling, TASKS-537): Frappe makes a plan's Open row for a state only on its FIRST visit
of that state. After every move (transition, send-back, reset) `on_update` keeps the rows as Frappe keeps them on a
first visit (`keep_actions_current`), and `enable` gives every waiting draft without an Open row its row. Insert only,
no mail.
"""

import json
from contextlib import contextmanager

import frappe
from frappe import _
from frappe.model.workflow import WorkflowPermissionError
from frappe.utils import cint, cstr

from rnd_warehouse_management.rnd_warehouse_management import perm_rows

DOCTYPE = "Production Plan"
WORKFLOW = "Production Plan Confirmation"
STATE_FIELD = "workflow_state"
CONFIRMER_FIELD = "amb_production_confirmed_by"
CONFIRMER_LABEL = "Production confirmed by"

DRAFT = "Draft"
AWAIT_PRODUCTION = "Awaiting Production"
AWAIT_QUALITY = "Awaiting Quality"  # removed by ruling 81: `enable` moves a plan left in it to Confirmed
CONFIRMED = "Confirmed"
SUBMITTED = "Submitted"
CANCELLED = "Cancelled"
DRAFT_STATES = (DRAFT, AWAIT_PRODUCTION, CONFIRMED)

REQUEST = "Request Confirmation"
CONFIRM_PRODUCTION = "Confirm Production"
SEND_BACK = "Send Back"
SUBMIT = "Submit"
ACTIONS = (REQUEST, CONFIRM_PRODUCTION, SEND_BACK, SUBMIT)

PLANNER = "Planeacion"  # ships with this app
PRODUCTION = "Manufacturing Manager"  # ERPNext
# the Quality roles of the two-step versions (Quality Engineer, ruling 75; Quality Manager up to 63837e7): ruling 81
# takes the Quality step away, `enable` takes back the rows an earlier `enable` recorded for them
FORMER_QUALITY = ("Quality Engineer", "Quality Manager")
EDITORS = (PLANNER, "Manufacturing User")  # who edits the plan today (the standard rights) and the planner

# state -> (docstatus, the Workflow State master's style when this module has to create it)
STATES = {
    DRAFT: ("0", None),
    AWAIT_PRODUCTION: ("0", "Warning"),
    CONFIRMED: ("0", "Info"),
    SUBMITTED: ("1", "Success"),
    CANCELLED: ("2", "Danger"),
}
# entering the state writes the confirmer field: Confirmed the acting user, Draft (a send-back) empties it
STATE_UPDATES = {CONFIRMED: ("frappe.session.user", 1), DRAFT: (None, 0)}
TRANSITIONS = (
    (DRAFT, REQUEST, AWAIT_PRODUCTION, PLANNER, 1, None),
    (AWAIT_PRODUCTION, CONFIRM_PRODUCTION, CONFIRMED, PRODUCTION, 0, None),
    (CONFIRMED, SUBMIT, SUBMITTED, PLANNER, 1, None),
) + tuple((state, SEND_BACK, DRAFT, PRODUCTION, 1, None) for state in DRAFT_STATES[1:])

# the least a confirmer needs on Production Plan on Frappe 16.17.5: `get_transitions` asks read, `apply_workflow`
# saves the plan under the user's own write right. No create, submit, cancel or delete.
RIGHTS_KEY = "rnd_pp_confirmation_docperms"
CONFIRMER_RIGHTS = ((PRODUCTION, ("read", "write")),)


# Track Changes on Production Plan (ERPNext leaves it off): the plan audit's C2 reads the Version rows to show a row
# changed after a confirmation. Turned on by `enable` with a Property Setter, only when it is off and the site has no
# setter of its own for it; the setter made is recorded here and `disable` removes exactly it.
TRACK_KEY = "rnd_pp_track_changes_setter"

# Ruling 73: what a save may not change after a confirmation without sending the plan back to Draft. EXACTLY the set
# the plan audit's C2 watches (raven_ai_agent branch0_audit.py C2_TABLES / C2_SWITCHES at 0b4e591), fieldname ->
# the label C2 prints. Public: the agent imports these when this app is installed and keeps a copy with a drift test.
WATCHED_TABLES = {
    "po_items": "Assembly Items",
    "sub_assembly_items": "Sub Assembly Items",
    "mr_items": "Raw Materials",
    "sales_orders": "Sales Orders",
    "material_requests": "Material Requests",
}
WATCHED_FIELDS = {
    "ignore_existing_ordered_qty": "Consider Projected Qty in Calculation (RM)",
    "skip_available_sub_assembly_item": "Consider Projected Qty in Calculation",
    "consider_minimum_order_qty": "Consider Minimum Order Qty",
    "include_safety_stock": "Include Safety Stock",
    "reserve_stock": "Reserve Stock",
    "for_warehouse": "For Warehouse",
    "include_non_stock_items": "Include Non Stock Items",
    "include_subcontracted_items": "Include Subcontracted Items",
    "combine_items": "Consolidate Sales Order Items",
    "combine_sub_items": "Consolidate Sub Assembly Items",
    "sub_assembly_warehouse": "Sub Assembly Warehouse",
    # ruling 79 (TASKS-537): copied onto every Work Order (project) / sets its company and default warehouses
    "project": "Project",
    "company": "Company",
    # SF1 owner ruling (TASKS-537): Make Work Order groups and sizes the Work Orders by it (ERPNext
    # get_production_items: "Material Request" keys by the MR row and ASSIGNS planned_qty, so Sales Order rows collapse)
    "get_items_from": "Get Items From",
}
# Awaiting Quality is no state of the workflow (ruling 81), but a plan stays in it from the moment the new files are
# deployed over a site an earlier version enabled until `enable` runs again and moves it: while it is there, an edit
# resets it and a transition with a watched edit is refused, as in the other waiting states (TASKS-541 item 2). On a
# one-step site no plan reaches it, so nothing changes there.
WAITING = (AWAIT_PRODUCTION, AWAIT_QUALITY, CONFIRMED)
TRACK_FILTERS = {"doc_type": DOCTYPE, "doctype_or_field": "DocType", "property": "track_changes"}


def say(text):
    print(f"pp_workflow: {text}")


# ---------------------------------------------------------------------------------------------------------------
# the switch
# ---------------------------------------------------------------------------------------------------------------


def is_on():
    """True when this module's workflow is the active workflow of Production Plan (Frappe's own, cached, reading)."""
    from frappe.model.workflow import get_workflow_name

    return get_workflow_name(DOCTYPE) == WORKFLOW


# ---------------------------------------------------------------------------------------------------------------
# the record, as it must be
# ---------------------------------------------------------------------------------------------------------------


def spec_states():
    rows = []
    for state, (doc_status, _style) in STATES.items():
        update_value, as_expression = STATE_UPDATES.get(state, (None, 0))
        for role in EDITORS:
            rows.append(
                {
                    "state": state,
                    "doc_status": doc_status,
                    "allow_edit": role,
                    "update_field": CONFIRMER_FIELD if state in STATE_UPDATES else None,
                    "update_value": update_value,
                    "evaluate_as_expression": as_expression,
                    "send_email": 0,
                }
            )
    return rows


def spec_transitions():
    return [
        {
            "state": state,
            "action": action,
            "next_state": next_state,
            "allowed": role,
            "allow_self_approval": self_ok,
            "condition": condition,
            "send_email_to_creator": 0,
        }
        for state, action, next_state, role, self_ok, condition in TRANSITIONS
    ]


SPEC_FIELDS = {
    "workflow_name": WORKFLOW,
    "document_type": DOCTYPE,
    "workflow_state_field": STATE_FIELD,
    "override_status": 1,  # the list keeps the plan's own status (Draft, Submitted, In Process, Closed ...)
    "send_email_alert": 0,
}


STATE_KEYS = (
    "state",
    "doc_status",
    "allow_edit",
    "update_field",
    "update_value",
    "evaluate_as_expression",
    "send_email",
)
TRANSITION_KEYS = (
    "state",
    "action",
    "next_state",
    "allowed",
    "allow_self_approval",
    "condition",
    "send_email_to_creator",
)
INT_KEYS = ("evaluate_as_expression", "send_email", "allow_self_approval", "send_email_to_creator")


def _rows(rows, keys):
    """Rows as comparable tuples: checks as 0/1, empty texts as None, in their order."""
    return [tuple(int(r.get(k) or 0) if k in INT_KEYS else (r.get(k) or None) for k in keys) for r in rows]


def differs(doc):
    """What of the Workflow record differs from the spec (a list of words; empty when it is as it must be)."""
    out = [k for k, v in SPEC_FIELDS.items() if doc.get(k) != v]
    if _rows(doc.get("states") or [], STATE_KEYS) != _rows(spec_states(), STATE_KEYS):
        out.append("states")
    if _rows(doc.get("transitions") or [], TRANSITION_KEYS) != _rows(spec_transitions(), TRANSITION_KEYS):
        out.append("transitions")
    return out


def _ensure_masters():
    made = []
    for state, (_doc_status, style) in STATES.items():
        if not frappe.db.exists("Workflow State", state):
            frappe.get_doc({"doctype": "Workflow State", "workflow_state_name": state, "style": style}).insert(
                ignore_permissions=True
            )
            made.append(f"Workflow State {state}")
    for action in ACTIONS:
        if not frappe.db.exists("Workflow Action Master", action):
            frappe.get_doc({"doctype": "Workflow Action Master", "workflow_action_name": action}).insert(
                ignore_permissions=True
            )
            made.append(f"Workflow Action Master {action}")
    return made


def _ensure_confirmer_field():
    """The hidden field the workflow writes. None when it is there as it must be (or made now), else what is wrong."""
    name = frappe.db.get_value(
        "Custom Field", {"dt": DOCTYPE, "fieldname": CONFIRMER_FIELD}, ["name", "fieldtype", "options"], as_dict=True
    )
    if name:
        if (name.fieldtype, name.options) != ("Link", "User"):
            return f"the Custom Field {name.name} is a {name.fieldtype} of {name.options}, not a Link to User"
        return None
    if frappe.get_meta(DOCTYPE).get_field(CONFIRMER_FIELD):
        return f"{DOCTYPE} already has a field {CONFIRMER_FIELD} that is not this module's"
    frappe.get_doc(
        {
            "doctype": "Custom Field",
            "dt": DOCTYPE,
            "fieldname": CONFIRMER_FIELD,
            "label": CONFIRMER_LABEL,
            "fieldtype": "Link",
            "options": "User",
            "hidden": 1,
            "read_only": 1,
            "no_copy": 1,
            "print_hide": 1,
            "report_hide": 1,
            "insert_after": "status",
            "is_system_generated": 1,  # TASKS-544 item 5: Customize Form's Reset to defaults keeps it
        }
    ).insert(ignore_permissions=True)
    say(f"Custom Field {DOCTYPE}.{CONFIRMER_FIELD} made (hidden, read only, not copied)")
    return None


def _ensure_state_field():
    """The workflow's state field, made here before the Workflow record so that Frappe's
    Workflow.create_custom_field_for_workflow_state (workflow.py:43-66) finds it and makes none: the same field as
    Frappe's (Link to Workflow State, hidden, allow on submit, not copied, owner Administrator), with
    is_system_generated 1 (TASKS-544 item 5)."""
    if frappe.get_meta(DOCTYPE).get_field(STATE_FIELD):
        return
    frappe.get_doc(
        {
            "doctype": "Custom Field",
            "dt": DOCTYPE,
            "__islocal": 1,
            "fieldname": STATE_FIELD,
            "label": STATE_FIELD.replace("_", " ").title(),
            "hidden": 1,
            "allow_on_submit": 1,
            "no_copy": 1,
            "fieldtype": "Link",
            "options": "Workflow State",
            "owner": "Administrator",
            "is_system_generated": 1,
        }
    ).insert(ignore_permissions=True)
    say(f"Custom Field {DOCTYPE}.{STATE_FIELD} made (hidden, system generated)")


# TASKS-544 item 5 (VM3 must-not 7): Customize Form's Reset to defaults (customize_form.py reset_customization)
# deletes every Custom Field of the DocType with is_system_generated 0, the workflow's two fields included.
WORKFLOW_FIELDS = (STATE_FIELD, CONFIRMER_FIELD)


def flag_workflow_fields():
    """The workflow's Custom Fields set is_system_generated 1 where they are 0 (a plain flag write: no save, no DDL,
    `modified` kept). Returns the fields changed."""
    changed = []
    for fieldname in WORKFLOW_FIELDS:
        row = frappe.db.get_value(
            "Custom Field", {"dt": DOCTYPE, "fieldname": fieldname}, ["name", "is_system_generated"], as_dict=True
        )
        if row and not cint(row.is_system_generated):
            frappe.db.set_value("Custom Field", row.name, "is_system_generated", 1, update_modified=False)
            changed.append(row.name)
    say(f"Custom Field: is_system_generated set on {len(changed)} of the workflow's fields {changed}")
    return changed


def workflow_fields_disagree():
    """The workflow's fields that are missing, or present without is_system_generated 1."""
    out = []
    for fieldname in WORKFLOW_FIELDS:
        flag = frappe.db.get_value("Custom Field", {"dt": DOCTYPE, "fieldname": fieldname}, "is_system_generated")
        if flag is None:
            out.append(f"{fieldname}: missing")
        elif not cint(flag):
            out.append(f"{fieldname}: not system generated (Reset to defaults would delete it)")
    return out


def assert_workflow():
    """Make the Workflow record (and its masters and the confirmer field) as it must be; re-runnable. A new record is
    made INACTIVE; the active box of a record that exists is never changed here. Returns True when the record is as
    it must be, False when it refused (nothing of the workflow changed)."""
    if not frappe.db.exists("DocType", DOCTYPE):
        say(f"{DOCTYPE} is not installed on this site: nothing done")
        return False
    owner_type = frappe.db.get_value("Workflow", WORKFLOW, "document_type")
    if owner_type and owner_type != DOCTYPE:
        say(f"a Workflow named {WORKFLOW} exists for {owner_type}: it is not this module's; nothing done")
        return False
    wrong = _ensure_confirmer_field()
    if wrong:
        say(f"{wrong}: nothing more done")
        return False
    _ensure_state_field()
    for line in _ensure_masters():
        say(f"{line} made")
    if not owner_type:
        doc = frappe.get_doc({"doctype": "Workflow", **SPEC_FIELDS, "is_active": 0})
        doc.set("states", spec_states())
        doc.set("transitions", spec_transitions())
        with setter_writes():
            doc.insert(ignore_permissions=True)
        say(f"Workflow {WORKFLOW} made, INACTIVE")
        return True
    doc = frappe.get_doc("Workflow", WORKFLOW)
    what = differs(doc)
    if not what:
        say(f"Workflow {WORKFLOW} is as it must be: unchanged")
        return True
    doc.update(SPEC_FIELDS)
    doc.set("states", spec_states())
    doc.set("transitions", spec_transitions())
    with setter_writes():
        doc.save(ignore_permissions=True)  # is_active as it was
    say(f"Workflow {WORKFLOW} put back as it must be ({', '.join(what)}); active box left at {int(doc.is_active)}")
    return True


# ---------------------------------------------------------------------------------------------------------------
# existing plans
# ---------------------------------------------------------------------------------------------------------------

MAPPING = ((0, DRAFT, DRAFT_STATES), (1, SUBMITTED, (SUBMITTED,)), (2, CANCELLED, (CANCELLED,)))
WHERE = "where `docstatus` = %(docstatus)s and ifnull(`workflow_state`, '') not in %(keep)s"
PICK = "select name, ifnull(`workflow_state`, ''), ifnull(`amb_production_confirmed_by`, '') from `tabProduction Plan` "
PICK_NO_CONFIRMER = "select name, ifnull(`workflow_state`, ''), '' from `tabProduction Plan` "
COUNT_SQL = PICK_NO_CONFIRMER + WHERE  # TASKS-541 item 4: the plans themselves, for their Version rows
# enable after the switch was off: every draft goes back to Draft with its confirmer emptied, so that no confirmation
# survives a disable/enable cycle (a plan may have been changed, by anybody, while the switch was off)
RESET_WHERE = (
    "where `docstatus` = 0 and (ifnull(`workflow_state`, '') != %(state)s"
    " or ifnull(`amb_production_confirmed_by`, '') != '')"
)
RESET_COUNT_SQL = PICK + RESET_WHERE
RESET_SQL = (
    "update `tabProduction Plan` set `workflow_state` = %(state)s, `amb_production_confirmed_by` = NULL " + RESET_WHERE
)
MAP_SQL = "update `tabProduction Plan` set `workflow_state` = %(state)s " + WHERE
STATUS_SQL = (
    "select docstatus, ifnull(`workflow_state`, ''), count(*) from `tabProduction Plan` group by 1, 2 order by 1, 2"
)
STATUS_NO_STATE_SQL = "select docstatus, '', count(*) from `tabProduction Plan` group by 1 order by 1"


def plan_states():
    """(docstatus, state, plans) of every plan; state '' where empty, and for all before the column exists."""
    sql = STATUS_SQL if frappe.db.has_column(DOCTYPE, STATE_FIELD) else STATUS_NO_STATE_SQL
    return [tuple(r) for r in frappe.db.sql(sql)]


def map_existing_plans(reset_drafts=False):
    """The state of each plan whose stored state does not fit its docstatus (empty included): a draft gets Draft, a
    submitted plan Submitted, a cancelled one Cancelled. A plain UPDATE: no save, no validation, no hook, no Version,
    `modified` untouched; each plan moved gets its Version row (`record_move`, TASKS-541 item 4). Returns {state: plans
    changed}.
    reset_drafts (enable, when the switch was off): EVERY draft not in Draft, or holding a confirmer, goes back to
    Draft with the confirmer emptied. Without it (the switch was on already) a draft in a waiting state keeps it."""
    if not frappe.db.has_column(DOCTYPE, STATE_FIELD):
        return {}
    out = {}
    for docstatus, state, keep in MAPPING:
        values = {"docstatus": docstatus, "keep": keep, "state": state}
        reset = docstatus == 0 and reset_drafts and frappe.db.has_column(DOCTYPE, CONFIRMER_FIELD)
        rows = frappe.db.sql(RESET_COUNT_SQL if reset else COUNT_SQL, values)
        out[state] = len(rows)
        if rows:
            frappe.db.sql(RESET_SQL if reset else MAP_SQL, values)
        for name, old, by in rows:
            record_move(name, old, state, by, None if reset else by)
    return out


# the mark of a Version row written by `enable` for a move it made by UPDATE: Frappe's own `updater_reference` (the
# form timeline appends "via <label>", linked to the record); the agent reads a Version with this mark as a move
ENABLE_REFERENCE = {"doctype": "Workflow", "docname": WORKFLOW, "label": "enable"}


def record_move(name, old_state, new_state, old_by=None, new_by=None):
    """One Version row for a plan this module moved by UPDATE (TASKS-541 item 4), the shape `save_version` writes
    (`get_diff`: Link values as text, "" for empty), marked by ENABLE_REFERENCE. Inserted on its own: the plan is not
    saved, its `modified` and hooks untouched. A field is listed only when it changed, as `get_diff` lists it."""
    changed = [[STATE_FIELD, old_state or "", new_state or ""]] if (old_state or "") != (new_state or "") else []
    if (old_by or "") != (new_by or ""):
        changed.append([CONFIRMER_FIELD, old_by or "", new_by or ""])
    data = {
        "changed": changed,
        "added": [],
        "removed": [],
        "row_changed": [],
        "data_import": None,
        "updater_reference": dict(ENABLE_REFERENCE),
    }
    frappe.get_doc(
        {
            "doctype": "Version",
            "ref_doctype": DOCTYPE,
            "docname": name,
            "data": frappe.as_json(data, indent=None, separators=(",", ":")),
        }
    ).insert(ignore_permissions=True)


# ---------------------------------------------------------------------------------------------------------------
# Track Changes
# ---------------------------------------------------------------------------------------------------------------


def track_changes_on():
    """The effective value: the DocType's own, or a Property Setter's (Frappe's meta applies both)."""
    return bool(cint(frappe.get_meta(DOCTYPE).get("track_changes")))


# SF-b (TASKS-541 second read): ruling 84 reads the plan's Version rows; with Track Changes off no row is written, so
# every confirmation would be refused as "record missing" and the way out (send back, request again) would write
# nothing either. `enable` refuses while a Property Setter keeps it off (the site's own, or this module's unticked
# later in Customize Form) instead of overriding it: the setter is a deliberate setting of the site, and `disable`
# could not give it back (it removes only the setter this module made). Who turns it on is named by role.
SYSTEMS = "System Manager"  # Frappe: the role of Customize Form
TRACK_OFF_ENABLE_TEXT = (
    "Track Changes is off on Production Plan (Property Setter {0}). The confirmation reads who requested and who "
    "changed a plan from its Version rows, which are written only while Track Changes is on. Nothing done: a user "
    "with the role {1} must turn Track Changes on for Production Plan (Customize Form), then run enable again."
)


RECORDED_DELETED = "{0}, recorded, now deleted"


def track_changes_blocked():
    """The Property Setter that keeps Track Changes off on the plan, else None (on, or a first enable: off with no
    setter and none recorded, then `turn_on_track_changes` makes one). Customize Form's untick does not leave a setter
    saying 0: it DELETES this module's setter (the DocType's own value is 0 already), so a recorded setter that no
    longer exists is the same deliberate setting and blocks too: returned as (name, RECORDED_DELETED)."""
    if track_changes_on():
        return None
    existing = frappe.db.get_value("Property Setter", TRACK_FILTERS, "name")
    if existing:
        return existing
    recorded = perm_rows.stored_default(TRACK_KEY)
    return (recorded, RECORDED_DELETED) if recorded else None


def recorded_row(name):
    """The Property Setter a record names, with what identifies it, else None."""
    return frappe.db.get_value("Property Setter", name, [*TRACK_FILTERS, "is_system_generated"], as_dict=True)


def is_track_row(row):
    """The row is the Production Plan track_changes setter (TRACK_FILTERS)."""
    return all(row.get(k) == v for k, v in TRACK_FILTERS.items())


def track_changes_setter_case():
    """Which setter case `status` sees (the owner's ruling in the TASKS-544 session, "Leave it, lock it": an
    administrator's own setter is kept by `enable`, not recorded, locked while on, never deleted by `disable`)."""
    setter = frappe.db.get_value(
        "Property Setter", TRACK_FILTERS, ["name", "value", "is_system_generated"], as_dict=True
    )
    mine, missing, theirs = track_changes_setter_status()
    recorded = perm_rows.stored_default(TRACK_KEY)
    if recorded and not (mine or missing or theirs):
        return f"recorded name {recorded} is not this module's setter: disable leaves it and clears the record"
    if mine:
        return "this module's own (recorded, system generated): disable deletes it"
    if missing:
        return "recorded but missing: none now; enable makes one again if Track Changes is on, else refuses"
    if not setter:
        return "none: the confirmation is refused while the workflow is on; enable makes this module's own"
    who = "recorded earlier, then re-made in Customize Form" if theirs else "not recorded"
    return (
        f"the site's own, not this module's ({who}, value {setter.value},"
        f" is_system_generated {cint(setter.is_system_generated)}):"
        " kept by enable, locked while the workflow is on, never deleted by disable"
    )


def track_changes_setter_status():
    """(this module's setter, recorded but missing, recorded but now an administrator's own): read from the stored
    records, never naming a setter that is gone, nor one Customize Form re-made (is_system_generated 0) as this
    module's."""
    recorded = perm_rows.stored_default(TRACK_KEY)
    if not recorded:
        return None, None, None
    row = recorded_row(recorded)
    if row is None:
        return None, recorded, None
    if not is_track_row(row):  # an overwritten record: neither this module's setter nor missing
        return None, None, None
    if cint(row.is_system_generated):
        return recorded, None, None
    return None, None, recorded


# ---------------------------------------------------------------------------------------------------------------
# the lock on the Track Changes setting (ruling 91, TASKS-544 item 3)
# ---------------------------------------------------------------------------------------------------------------

# While the workflow is on (or its install is recorded, SF2), the Production Plan track_changes Property Setter cannot
# be inserted, changed or deleted, except by this module's own writes (`enable`, `disable`), marked in a module
# variable for the length of the write only. Nothing else can set it: a Server Script cannot import this module (safe_exec), no request field reaches it,
# and `enable` / `disable` are not whitelisted (bench execute, a process of their own). Doc events of
# Property Setter (hooks.py): before_validate (every insert and save, also under ignore_validate: Frappe skips
# `validate`, never `before_validate`) and on_trash (every delete_doc / doc.delete). Routes with no doc event are
# ruling 91's trusted powers and are left: frappe.db.set_value (also from a Server Script), frappe.db.delete, raw
# SQL, bulk_delete_property_setters(bypass_hooks=True).
SETTER_LOCK_TEXT = (
    "The Track Changes setting of Production Plan (Property Setter {0}) cannot be added, changed or deleted while the "
    "Production Plan confirmation workflow is on: the confirmation reads who requested and who changed a plan from "
    "the records it keeps. A user with the role {1} must run disable first."
)
LOCKED_FIELDS = (
    "doc_type",
    "doctype_or_field",
    "field_name",
    "row_name",
    "property",
    "value",
    "property_type",
    "is_system_generated",
    "module",
)
_WRITING = []  # non-empty only inside `setter_writes`


@contextmanager
def setter_writes():
    """This module's own writes of the setter and of the Workflow record, let through the locks."""
    _WRITING.append(True)
    try:
        yield
    finally:
        _WRITING.pop()


def is_track_setter(doc):
    """The Property Setter that holds Track Changes of Production Plan (the record TRACK_FILTERS finds)."""
    return (
        doc is not None
        and doc.get("doc_type") == DOCTYPE
        and doc.get("property") == "track_changes"
        and (doc.get("doctype_or_field") or "") == "DocType"
    )


def _lock_refuse(doc):
    frappe.throw(
        _(SETTER_LOCK_TEXT, lang="es").format(doc.get("name") or "", _(SYSTEMS, lang="es"))
        + " / "
        + SETTER_LOCK_TEXT.format(doc.get("name") or "", SYSTEMS),
        frappe.PermissionError,
        title=_(WORKFLOW),
    )


def installed():
    """This module's install is recorded (TASKS-544 SF2): `enable` always writes the record of the confirmers' rows
    (perm_rows.grant), `disable` clears it (perm_rows.revoke). An unreadable record counts as installed (fails
    closed)."""
    return perm_rows._load(RIGHTS_KEY) != {}


def _locked():
    """The lock holds while the workflow is on OR its install is recorded: unticking the Workflow's active box,
    activating another workflow or deleting the record does not lift it; only `disable` does."""
    return not _WRITING and (is_on() or installed())


def property_setter_before_validate(doc, method=None):
    """Property Setter before_validate: an insert of the setter, or a save that changes any of LOCKED_FIELDS of it
    (or turns another setter into it), is refused while the lock is on. A save that changes nothing passes."""
    if not _locked():
        return
    before = doc.get_doc_before_save()
    if before is None:
        if is_track_setter(doc):
            _lock_refuse(doc)
        return
    if not (is_track_setter(doc) or is_track_setter(before)):
        return
    if any(_norm(f, doc.get(f)) != _norm(f, before.get(f)) for f in LOCKED_FIELDS):
        _lock_refuse(doc)


def _norm(field, value):
    return cint(value) if field == "is_system_generated" else cstr(value)


def property_setter_on_trash(doc, method=None):
    """Property Setter on_trash: deleting the setter is refused while the lock is on."""
    if _locked() and is_track_setter(doc):
        _lock_refuse(doc)


# ---------------------------------------------------------------------------------------------------------------
# the lock on the Workflow record (owner ruling in the TASKS-544 session, "Lock the workflow too")
# ---------------------------------------------------------------------------------------------------------------

# With the active box off every rule of this module is off (before_validate returns at once). So, while the lock
# holds (`_locked`: on, or the install recorded; never inside this module's own writes), Workflow doc events
# (hooks.py: before_validate, on_trash, before_rename) refuse: (a) unticking Is Active on this module's record;
# (b) any other Workflow of Production Plan inserted or saved active (Frappe's set_active would switch this one off
# by raw SQL in `validate`, which runs after before_validate); (c) deleting this module's record; (d) changing its
# document_type or workflow_state_field; (e) renaming it, or another record into its name (is_on() reads the name).
# Other edits of the record (states, transitions, roles) are not locked: `enable` puts them back, and ruling 84 does
# not read transitions. Trusted (no doc event): frappe.db.set_value, frappe.db.sql (also Frappe's own set_active
# UPDATE, reached only through a save refused under (b)).
WORKFLOW_LOCK_TEXT = (
    "The workflow {0} on Production Plan cannot be switched off, replaced, renamed or deleted, nor its document type "
    "or state field changed, while the Production Plan confirmation is installed: with it off every confirmation "
    "rule is off. A user with the role {1} must run disable first."
)
WORKFLOW_LOCKED_FIELDS = ("document_type", "workflow_state_field")


def _workflow_refuse(name):
    frappe.throw(
        _(WORKFLOW_LOCK_TEXT, lang="es").format(name or "", _(SYSTEMS, lang="es"))
        + " / "
        + WORKFLOW_LOCK_TEXT.format(name or "", SYSTEMS),
        frappe.PermissionError,
        title=_(WORKFLOW),
    )


def workflow_before_validate(doc, method=None):
    """Workflow before_validate: (a), (b), (d) above."""
    if not _locked():
        return
    before = doc.get_doc_before_save()
    if doc.get("name") == WORKFLOW and before is not None:
        if cint(before.get("is_active")) and not cint(doc.get("is_active")):
            _workflow_refuse(doc.name)
        if any(cstr(doc.get(f)) != cstr(before.get(f)) for f in WORKFLOW_LOCKED_FIELDS):
            _workflow_refuse(doc.name)
        return
    if doc.get("name") != WORKFLOW and doc.get("document_type") == DOCTYPE and cint(doc.get("is_active")):
        _workflow_refuse(doc.get("name"))


def workflow_on_trash(doc, method=None):
    """Workflow on_trash: (c)."""
    if _locked() and doc.get("name") == WORKFLOW:
        _workflow_refuse(doc.name)


def workflow_before_rename(doc, method=None, old=None, new=None, merge=False):
    """Workflow before_rename: (e). Workflow allows rename (workflow.json allow_rename 1); Frappe calls a doc event
    as f(doc, method, old, new, merge) (model/document.py:1563, rename_doc.py:166)."""
    if _locked() and WORKFLOW in (old, new):
        _workflow_refuse(old)


def turn_on_track_changes():
    """A Property Setter saying Track Changes 1 always exists after `enable` (TASKS-544 item 2: the confirmation is
    refused without one, whatever the DocType's own value, since the setter's change time is what the setter-time
    check reads). This module's own (Frappe's make_property_setter: is_system_generated 1), made when there is none,
    also when the DocType's own value is 1 or the recorded one was deleted. A site's own setter is left as it is and
    not recorded (one saying 0 never gets here: `enable` refuses first)."""
    import frappe.defaults

    recorded = perm_rows.stored_default(TRACK_KEY)
    own = frappe.db.get_value("Property Setter", TRACK_FILTERS, ["name", "value", "is_system_generated"], as_dict=True)
    if own and own.name == recorded and cint(own.is_system_generated):
        say("Track Changes: this module's setter is recorded already")
        return None
    if own:
        # a setter made in Customize Form takes the same name with is_system_generated 0: not this module's any more
        if recorded:
            frappe.defaults.clear_default(key=TRACK_KEY, parent="__default")
            say(f"Track Changes: the record of this module's setter {recorded} cleared (the setter there now is not)")
        say(f"Track Changes: the site's own Property Setter {own.name} (value {own.value}) is left as it is")
        return None
    with setter_writes():
        frappe.make_property_setter(
            {
                "doctype": DOCTYPE,
                "doctype_or_field": "DocType",
                "property": "track_changes",
                "value": "1",
                "property_type": "Check",
            },
            validate_fields_for_doctype=False,
        )
    name = frappe.db.get_value("Property Setter", TRACK_FILTERS, "name")
    frappe.db.set_default(TRACK_KEY, name)
    frappe.clear_cache(doctype=DOCTYPE)
    say(f"Track Changes turned on for {DOCTYPE} (Property Setter {name})")
    return name


def turn_off_track_changes():
    """Ruling 88 (TASKS-544 item 4): the recorded setter is deleted only when it is this module's
    (is_system_generated 1, what Frappe's make_property_setter writes by default); an administrator's own setter of
    the same name (Customize Form writes 0) is left. The record is cleared either way, and the case met printed."""
    import frappe.defaults

    name = perm_rows.stored_default(TRACK_KEY)
    if not name:
        return None
    row = recorded_row(name)
    flag = row.is_system_generated if row else None
    if row is None:
        say(f"Track Changes: the recorded Property Setter {name} is gone; nothing to remove")
    elif not is_track_row(row):
        # an overwritten record (e.g. a System Settings field of the same name) must never delete another setter
        say(f"Track Changes: recorded name {name} is not this module's setter; left")
    elif cint(flag):
        with setter_writes():
            frappe.delete_doc("Property Setter", name, ignore_permissions=True, force=True)
        say(f"Track Changes: Property Setter {name} removed; {DOCTYPE} is back on its own setting")
    else:
        say(f"Track Changes: Property Setter {name} is an administrator's own (not system generated): left as it is")
    frappe.defaults.clear_default(key=TRACK_KEY, parent="__default")
    frappe.clear_cache(doctype=DOCTYPE)
    return name


# ---------------------------------------------------------------------------------------------------------------
# Workflow Action rows (TASKS-537 item 2)
# ---------------------------------------------------------------------------------------------------------------


def acting_roles(state):
    """The roles that can act on a plan in `state`: the `allowed` of every transition out of it (this module's spec)."""
    return sorted({t[3] for t in TRANSITIONS if t[0] == state})


def tidy_workflow_actions(close_all=False, quiet=False):
    """Every Open Workflow Action of a Production Plan made to name only roles that can act on it.

    * a row whose state is not the plan's state any more (a send-back left by an earlier version, Awaiting Quality
      after ruling 81, a plan reset or mapped by `enable`, a plan gone), or every Open row when `close_all`
      (`disable`: nobody can act while the workflow is off), is closed the way Frappe closes one
      (`update_completed_workflow_actions_using_role`: status Completed, completed_by the user running the command,
      completed_by_role its first permitted role);
    * a row of the plan's current state keeps its name, state and status; a permitted role that cannot act on that
      state any more (Quality Engineer, Quality Manager) is removed from it, the others stay. A row left with no role
      is closed as above. (Up to TASKS-537 item 2 a role was re-pointed, Quality Manager -> Quality Engineer; ruling
      81 leaves no role to re-point to: every role that acts now acted before, so nothing is ever missing.)
    Nothing else in Workflow Action is written. Returns {"closed": [...], "removed": [...]}."""
    from frappe.query_builder import DocType
    from frappe.workflow.doctype.workflow_action import workflow_action as wa

    action, role_row, plan = DocType("Workflow Action"), DocType("Workflow Action Permitted Role"), DocType(DOCTYPE)
    rows = (
        frappe.qb.from_(action)
        .select(action.name, action.reference_name, action.workflow_state)
        .where((action.reference_doctype == DOCTYPE) & (action.status == "Open"))
        .orderby(action.name)
        .run(as_dict=True)
    )
    out = {"closed": [], "removed": []}
    for row in rows:
        found = frappe.qb.from_(plan).select(plan[STATE_FIELD]).where(plan.name == row.reference_name).run()
        plan_state = found[0][0] if found else None
        have = (
            frappe.qb.from_(role_row)
            .select(role_row.name, role_row.role)
            .where((role_row.parent == row.name) & (role_row.parenttype == "Workflow Action"))
            .orderby(role_row.role)
            .orderby(role_row.name)
            .run(as_dict=True)
        )
        want = acting_roles(row.workflow_state)
        stale = [r for r in have if r.role not in want]
        if close_all or not found or plan_state != row.workflow_state or len(stale) == len(have):
            first = have[0].role if have else None
            wa.update_completed_workflow_actions_using_role(None, [frappe._dict(name=row.name, role=first)])
            out["closed"].append(row.name)
            continue
        for child in stale:
            frappe.qb.from_(role_row).delete().where(role_row.name == child.name).run()
            out["removed"].append((row.name, child.role))
    if not quiet:
        say(tidy_line(out))
    return out


def tidy_line(out):
    """The printed line of the Workflow Action rows: closed, roles removed, and (enable) opened."""
    line = f"Workflow Action: {len(out['closed'])} Open row(s) closed, {len(out['removed'])} role(s) no longer acting removed"
    if "opened" in out:
        line += f", {len(out['opened'])} Open row(s) opened"
    return line


PROMOTE_WHERE = "where `docstatus` = 0 and `workflow_state` = %(state)s"


def promote_awaiting_quality():
    """Ruling 81: a draft left in Awaiting Quality (the two-step versions) had Production's confirmation; it becomes
    Confirmed. A plain UPDATE: no save, no hook, `modified` and the confirmer untouched; its move is recorded by a
    Version row of its own (`record_move`). Its Open row of
    Awaiting Quality is closed by `tidy_workflow_actions`; `enable` then gives it the Open row of Confirmed Frappe
    would have made (`open_missing_actions_of_draft_plans`). Returns the plans moved."""
    if not frappe.db.has_column(DOCTYPE, STATE_FIELD):
        return []
    names = [
        r[0] for r in frappe.db.sql("select name from `tabProduction Plan` " + PROMOTE_WHERE, {"state": AWAIT_QUALITY})
    ]
    if names:
        frappe.db.sql(
            "update `tabProduction Plan` set `workflow_state` = %(to)s " + PROMOTE_WHERE,
            {"state": AWAIT_QUALITY, "to": CONFIRMED},
        )
    for name in names:
        record_move(name, AWAIT_QUALITY, CONFIRMED)  # TASKS-541 item 4; the confirmer is kept
    return names


# ---------------------------------------------------------------------------------------------------------------
# the commands
# ---------------------------------------------------------------------------------------------------------------


def _other_active():
    return [
        n
        for n in frappe.get_all("Workflow", filters={"document_type": DOCTYPE, "is_active": 1}, pluck="name")
        if n != WORKFLOW
    ]


@perm_rows.undo_on_fault
def enable():
    """Turn the workflow on: the record as it must be, the confirmers' rows, Track Changes, the box on, the plans
    mapped."""
    other = _other_active()
    if other:
        say(
            f"another workflow is active on {DOCTYPE} ({', '.join(other)}): nothing done; this module never replaces it"
        )
        return status()
    missing = [role for role in (PLANNER, PRODUCTION) if not frappe.db.exists("Role", role)]
    if missing:
        say(f"the role(s) {', '.join(missing)} do not exist on this site: nothing done (the workflow needs them)")
        return status()
    blocked = track_changes_blocked()
    if blocked:
        label_es, label = blocked, blocked
        if isinstance(blocked, tuple):  # the recorded setter, deleted by Customize Form's untick
            label_es, label = _(RECORDED_DELETED, lang="es").format(blocked[0]), RECORDED_DELETED.format(blocked[0])
        say(
            _(TRACK_OFF_ENABLE_TEXT, lang="es").format(label_es, _(SYSTEMS, lang="es"))
            + " / "
            + TRACK_OFF_ENABLE_TEXT.format(label, SYSTEMS)
        )
        return status()
    # counted before the Workflow record is made or switched on: Frappe's Workflow.on_update maps the EMPTY states by
    # docstatus with its own UPDATE (update_default_workflow_status), before this module's own pass runs
    before = plan_states()
    if not assert_workflow():
        return status()
    # over an earlier install: the rows it recorded for a role that no longer confirms (Quality Engineer, Quality
    # Manager: ruling 81) go back
    perm_rows.take_back_roles(RIGHTS_KEY, DOCTYPE, keep={role for role, _r in CONFIRMER_RIGHTS}, say=say)
    perm_rows.grant(RIGHTS_KEY, DOCTYPE, CONFIRMER_RIGHTS, say=say)
    turn_on_track_changes()
    flagged = flag_workflow_fields()
    doc = frappe.get_doc("Workflow", WORKFLOW)
    was_on = bool(doc.is_active)
    if not was_on:
        doc.is_active = 1
        with setter_writes():
            doc.save(ignore_permissions=True)
    promoted = promote_awaiting_quality()  # before the mapping, which would send them to Draft (no such state now)
    mapped = map_existing_plans(reset_drafts=not was_on)
    actions = tidy_workflow_actions(quiet=True)
    actions["opened"] = open_missing_actions_of_draft_plans()  # SF2: after the tidy, the promoted plans included
    say(tidy_line(actions))  # TASKS-541 item 5: the rows it opened counted too
    after = plan_states()
    say(f"plans before enable (docstatus, state, plans): {before}")
    say(f"plans after enable (docstatus, state, plans): {after}")
    say(
        f"rows changed by this module's own pass: {mapped}"
        + ("" if was_on else " (every draft back to Draft, no confirmation kept)")
        + "; empty states were filled first by Frappe's Workflow.on_update, counted only in before/after"
    )
    frappe.clear_cache(doctype=DOCTYPE)
    out = status()
    out.update(
        plans_before_enable=before,
        plans_after_enable=after,
        rows_changed_by_this_module=mapped,
        workflow_actions=actions,
        moved_from_awaiting_quality=promoted,
        fields_flagged=flagged,
    )
    return out


@perm_rows.undo_on_fault
def disable():
    """Turn the workflow off: the box off, the confirmers' rows and the Track Changes setter this module added taken
    back. The record, its masters and the two hidden fields stay, inert; the plans keep their stored state."""
    was_on = bool(frappe.db.exists("Workflow", WORKFLOW) and frappe.db.get_value("Workflow", WORKFLOW, "is_active"))
    if was_on:
        doc = frappe.get_doc("Workflow", WORKFLOW)
        doc.is_active = 0
        with setter_writes():
            doc.save(ignore_permissions=True)
    perm_rows.revoke(RIGHTS_KEY, say=say)
    turn_off_track_changes()
    if was_on:  # nobody can act while it is off: its Open rows closed (only when it was this module's, active)
        tidy_workflow_actions(close_all=True)
    frappe.clear_cache(doctype=DOCTYPE)
    return status()


def _disagreement(active, granted):
    """The box can be ticked in the desk; the rights follow only `enable` / `disable`. Only the commands are supported."""
    if active and not granted:
        return (
            "active box and rights disagree: the box is ticked but `enable` did not grant the confirmers' rows, so "
            "Production cannot confirm (fails closed); use enable / disable, not the box"
        )
    if granted and not active:
        return (
            "active box and rights disagree: the box is unticked but the confirmers' rows are still in force "
            "(read and write on Production Plan); use enable / disable, not the box"
        )
    return None


def status():
    """Read only: what is in force, printed and returned."""
    out = {
        "workflow": bool(frappe.db.exists("Workflow", WORKFLOW)),
        "active": bool(frappe.db.get_value("Workflow", WORKFLOW, "is_active")),
        "active_on_production_plan": frappe.get_all(
            "Workflow", filters={"document_type": DOCTYPE, "is_active": 1}, pluck="name"
        ),
        "active_on_work_order": frappe.get_all(
            "Workflow", filters={"document_type": "Work Order", "is_active": 1}, pluck="name"
        ),
        "fields": [
            f
            for f in (STATE_FIELD, CONFIRMER_FIELD)
            if frappe.db.exists("Custom Field", {"dt": DOCTYPE, "fieldname": f})
        ],
        "track_changes": track_changes_on(),
        "track_changes_setter": frappe.db.get_value(
            "Property Setter", TRACK_FILTERS, ["name", "value", "is_system_generated"], as_dict=True
        ),
        "track_changes_setter_of_this_module": track_changes_setter_status()[0],
        "track_changes_setter_recorded_but_missing": track_changes_setter_status()[1],
        "track_changes_setter_recorded_but_an_administrators": track_changes_setter_status()[2],
        "track_changes_setter_case": track_changes_setter_case(),
        "plans": [],
        "rights_from": "Custom DocPerm"
        if frappe.db.exists("Custom DocPerm", {"parent": DOCTYPE})
        else "DocPerm (standard)",
        "rights": frappe.get_all(
            "Custom DocPerm",
            filters={
                "parent": DOCTYPE,
                "role": ["in", [PLANNER, PRODUCTION, *FORMER_QUALITY, *EDITORS]],
                "permlevel": 0,
            },
            fields=["role", "read", "write", "create", "submit", "cancel"],
        ),
    }
    if frappe.db.has_column(DOCTYPE, STATE_FIELD):
        out["plans"] = frappe.db.sql(STATUS_SQL)
    out["box_and_rights_disagree"] = _disagreement(out["active"], bool(perm_rows._load(RIGHTS_KEY)))
    out["fields_disagree"] = workflow_fields_disagree() if out["active"] else []
    out["plans_enable_would_give_an_open_row"] = would_open(out["active"])
    for key, value in out.items():
        say(f"{key}: {value}")
    return out


# ---------------------------------------------------------------------------------------------------------------
# the hooks (each one does nothing while the switch is off)
# ---------------------------------------------------------------------------------------------------------------


def _refuse(text):
    frappe.throw(text, WorkflowPermissionError, title=_(WORKFLOW))


def before_insert(doc, method=None):
    """An amended plan carries the cancelled original's state (no_copy is ignored on amend), which
    `validate_workflow` would refuse on insert: it starts again from Draft, with no confirmation."""
    if not is_on() or not doc.get("amended_from"):
        return
    doc.set(STATE_FIELD, None)
    doc.set(CONFIRMER_FIELD, None)


FIELDS_MISSING_TEXT = (
    "Production Plan {0} cannot change its state: the field {1} of the confirmation workflow is missing on "
    "Production Plan, so the change would not be saved. A user with the role {2} must run enable again, which "
    "restores it."
)


def refuse_if_fields_missing(doc):
    """TASKS-544 item 5 / SF3: a state change on a site where a field of the workflow is missing from the meta."""
    meta = frappe.get_meta(DOCTYPE)
    for fieldname in WORKFLOW_FIELDS:
        if not meta.get_field(fieldname):
            _refuse(
                _(FIELDS_MISSING_TEXT, lang="es").format(doc.name, fieldname, _(SYSTEMS, lang="es"))
                + " / "
                + FIELDS_MISSING_TEXT.format(doc.name, fieldname, SYSTEMS)
            )


def before_validate(doc, method=None):
    if not is_on():
        return
    before = doc.get_doc_before_save()
    # TASKS-544 item 5: a field of the workflow missing from the meta (deleted by Reset to defaults before it was
    # flagged) would let the move "pass" and save nothing; refused loud instead
    if (before.get(STATE_FIELD) if before else None) != doc.get(STATE_FIELD):
        refuse_if_fields_missing(doc)
    # Frappe does not protect `owner` on update (BaseDocument.update copies it, db_update writes it): a creator who
    # rewrote it could pass the creator check, Frappe's has_approval_access included. While the switch is on, no save
    # may change it; the creator check reads the STORED owner.
    owner = before.get("owner") if before else doc.get("owner")
    if before and doc.get("owner") != owner:
        _refuse(_("The creator (owner) of Production Plan {0} cannot be changed.").format(doc.name))
    stored = before.get(STATE_FIELD) if before else None
    new = doc.get(STATE_FIELD)
    user = frappe.session.user
    # SF1 (owner's ruling "Refuse it"): from a waiting state, a save that both changes the state and changes watched
    # fields is refused, send-back included: a transition and a watched edit are two separate saves (else the edit
    # would pass the confirmations unconfirmed, and C2 cannot see it, both being in one Version row).
    if before and stored in WAITING and new != stored:
        changed = watched_changes(before, doc)
        if changed:
            english = ", ".join(WATCHED_TABLES.get(f) or WATCHED_FIELDS[f] for f in changed)
            spanish = ", ".join(_(WATCHED_TABLES.get(f) or WATCHED_FIELDS[f], lang="es") for f in changed)
            _refuse(
                _(EDIT_WITH_ACTION_TEXT, lang="es").format(doc.name, spanish, _(stored, lang="es"))
                + " / "
                + EDIT_WITH_ACTION_TEXT.format(doc.name, english, stored)
            )
    if getattr(doc, "_action", None) == "submit":
        if stored != CONFIRMED or new != SUBMITTED:
            _refuse(
                _(
                    "Production Plan {0} cannot be submitted from the state {1}. It is submitted only by the "
                    "workflow action {2} from the state {3}, after the Production confirmation."
                ).format(doc.name, _(stored or DRAFT), _(SUBMIT), _(CONFIRMED))
            )
        return
    stored_by = (before.get(CONFIRMER_FIELD) if before else None) or None
    new_by = doc.get(CONFIRMER_FIELD) or None
    moved = bool(before) and new != stored
    by_production = moved and stored == AWAIT_PRODUCTION and new == CONFIRMED
    by_send_back = moved and new == DRAFT
    if (by_production and new_by != user) or (by_send_back and new_by is not None):
        _refuse(_("{0} is set only by the confirmation workflow of the Production Plan.").format(_(CONFIRMER_LABEL)))
    if new_by != stored_by and not (by_production or by_send_back):
        _refuse(_("{0} is set only by the confirmation workflow of the Production Plan.").format(_(CONFIRMER_LABEL)))
    if not moved:
        return
    if new == CONFIRMED and user == owner:
        _refuse(_("You created Production Plan {0}: its confirmation must come from another user.").format(doc.name))
    if new == CONFIRMED:
        refuse_own_confirmation(doc, stored, user)


# Ruling 84 (TASKS-541 item 1): the confirmation comes from a user other than the one who requested it and the one
# who made the latest change to what it covers. Both are read from the plan's Version rows (Track Changes is on while
# the switch is: `enable`), at the time of the confirmation, by every route (the confirming save's own row is written
# after this check). The message names who acts instead by role, never by name.
REQUESTER_TEXT = (
    "Production Plan {0}: you requested its confirmation, so another user with the role {1} must confirm it."
)
EDITOR_TEXT = (
    "Production Plan {0}: you made the latest change to {1}, so another user with the role {2} must confirm it."
)
TRACK_OFF_TEXT = (
    "Production Plan {0} cannot be confirmed: Track Changes is off on Production Plan, so no record of who requested "
    "its confirmation is kept. A user with the role {1} must turn Track Changes on; then a user with the role {2} "
    "sends it back and a user with the role {3} requests the confirmation again."
)
NO_RECORD_TEXT = (
    "Production Plan {0} cannot be confirmed: the record of who requested its confirmation is missing. A user with "
    "the role {1} must send it back, and a user with the role {2} must request the confirmation again."
)


# TASKS-544 item 2 (VM3 must-not 2b): no setter, no confirmation. With the DocType's own value 1 and no setter there is
# no change time for the setter-time check to read, so a Track Changes off-and-on in between could not be seen. A
# setter saying 0 (Customize Form's untick when the DocType's own value is 1; its re-tick deletes it) counts the same,
# read from the setter row itself, not from the cached meta.
NO_SETTER_TEXT = (
    "Production Plan {0} cannot be confirmed: Track Changes on Production Plan is not held on by its own setting "
    "(a Property Setter with value 1), so a change of it would not be seen. A user with the role {1} must run enable "
    "again, which restores it; then a user with the role {2} sends it back and a user with the role {3} requests the "
    "confirmation again."
)
SETTER_NEWER_TEXT = (
    "Production Plan {0} cannot be confirmed: Track Changes on Production Plan was changed after its confirmation "
    "was requested, so the record since that request may be incomplete. A user with the role {1} must send it back, "
    "and a user with the role {2} must request the confirmation again."
)


def setter_changed_since(requested_at):
    """True when the Track Changes Property Setter of the plan was created or modified at or after `requested_at`
    (the later of its `creation` and `modified`; one deleted and made again has a new `creation`). With no setter
    there is no change time to compare: False (the confirmation is refused before, TASKS-544 item 2)."""
    setter = frappe.db.get_value("Property Setter", TRACK_FILTERS, ["creation", "modified"], as_dict=True)
    if not setter or requested_at is None:
        return False
    changed_at = max(t for t in (setter.get("creation"), setter.get("modified")) if t is not None)
    return changed_at >= requested_at


# TASKS-544 item 1: a Version row whose data cannot be read (not JSON, JSON that is not an object, NULL) no longer makes
# the whole record "missing" (which nothing could clear): it counts as a watched edit by its `owner`, and reading
# goes on. Its owner then cannot confirm (the latest-editor rule). An owner that is empty or names no User row cannot be
# matched to anybody: the row fails closed for that plan only while it is newer than the round's request; a newer
# request (send back, request again) restores the way out. Never for every confirmer forever.
UNREADABLE = "a record that cannot be read"
UNREADABLE_TEXT = (
    "Production Plan {0} cannot be confirmed: a record of a change made after its confirmation was requested cannot "
    "be read and names no existing user. A user with the role {1} must send it back, and a user with the role {2} "
    "must request the confirmation again."
)


def plan_record(name):
    """The plan's Version rows, newest first, each (owner, data, creation); data None for a row that cannot be read
    (TASKS-544 item 1)."""
    out = []
    for row in frappe.get_all(
        "Version",
        filters={"ref_doctype": DOCTYPE, "docname": name},
        fields=["name", "owner", "creation", "data"],
        order_by="creation desc, name desc",
    ):
        try:
            data = json.loads(row.get("data") or "")
        except (TypeError, ValueError):
            data = None
        if not readable(data):
            data = None
        out.append((row.get("owner"), data, row.get("creation")))
    return out


DIFF_KEYS = ("changed", "added", "removed", "row_changed")


def readable(data):
    """A Version's data in the shape `save_version` writes (TASKS-544 SF1): a dict whose diff lists, where present, are
    lists of non-empty lists starting with a fieldname. Anything else is a row that cannot be read (UNREADABLE). This
    is all the readers of a row's data need (`state_move`, `touches_watched`, the only two: they read c[0] of each
    entry of those four keys, and c[1], c[2] only when len(c) > 2), so neither can raise on a row that passes."""
    if not isinstance(data, dict):
        return False
    for key in DIFF_KEYS:
        rows = data.get(key)
        if rows is None:
            continue
        if not isinstance(rows, list):
            return False
        if not all(isinstance(c, (list, tuple)) and c and isinstance(c[0], str) for c in rows):
            return False
    return True


def real_user(name):
    """A row's owner that names an existing User."""
    return bool(name) and bool(frappe.db.exists("User", name))


def state_move(data):
    """(old, new) of workflow_state in a Version's data, else None (also for a row that cannot be read)."""
    if data is None:
        return None
    for c in data.get("changed") or []:
        if c and c[0] == STATE_FIELD and len(c) > 2:
            return (c[1] or "", c[2] or "")
    return None


def touches_watched(data):
    """The watched fieldnames a Version's data changes (the same reading as `watched_changes`); a row that cannot be
    read counts as a watched change (UNREADABLE)."""
    if data is None:
        return [UNREADABLE]
    hit = {c[0] for c in data.get("changed") or [] if c and c[0] in WATCHED_FIELDS}
    for key in ("added", "removed", "row_changed"):
        hit |= {c[0] for c in data.get(key) or [] if c and c[0] in WATCHED_TABLES}
    return [f for f in (*WATCHED_FIELDS, *WATCHED_TABLES) if f in hit]


def latest_requester(record, stored):
    """The owner of the round's request row (`latest_request`), else None."""
    return latest_request(record, stored)[0]


def latest_request(record, stored):
    """(owner, creation) of the Version that moved the plan into Awaiting Production in this round, else None (missing).
    The newest row moving workflow_state must move it INTO the stored state (else the plan was moved without a
    record); rows into Awaiting Quality (the two-step record's Production step) are passed over; the next one must
    be the move into Awaiting Production. A send-back or a reset (into Draft) ends the round: a new request counts.
    (None, None) when missing."""
    moves = [(owner, move, at) for owner, data, at in record if (move := state_move(data))]
    if not moves or moves[0][1][1] != (stored or ""):
        return None, None
    for owner, (_old, new), at in moves:
        if new == AWAIT_QUALITY:
            continue
        return (owner, at) if new == AWAIT_PRODUCTION else (None, None)
    return None, None


def latest_editor(record):
    """(owner, watched fieldnames, creation) of the newest Version changing a watched field or table (a row that cannot
    be read included), else (None, [], None)."""
    for owner, data, at in record:
        changed = touches_watched(data)
        if changed:
            return owner, changed, at
    return None, [], None


def refuse_own_confirmation(doc, stored, user):
    """Ruling 84. A missing record (requested before Track Changes, moved by UPDATE, a deleted Version) fails closed:
    the plan is sent back and requested again, which writes the row. With Track Changes off every confirmation is
    refused, the message naming that cause and who turns it on (SF-b, D-SF1): no row read then can be trusted.
    Setter-time check (owner ruling): Track Changes changed after the round's request (its Property Setter created or
    modified later) means rows since that request may be missing, so it is refused until a new request.
    No editor row: no watched change was recorded after the plan's insert (a plain insert writes no Version; an
    amendment's insert writes one against the amended plan, whose author, the amender, is the creator, refused above
    either way).
    THE REMAINING LIMIT: an edit made while Track Changes was off, and requested again only after it was back on,
    stays invisible: its author is not refused as the latest editor."""
    production = _(PRODUCTION, lang="es"), PRODUCTION
    # D-SF1: refused whenever Track Changes is off, not only when no request is found: turned off AFTER a request was
    # recorded, later moves and edits write no row, so an old requester or editor would be read instead of the real one
    if not track_changes_on():
        systems, planner = (_(SYSTEMS, lang="es"), SYSTEMS), (_(PLANNER, lang="es"), PLANNER)
        _refuse(
            _(TRACK_OFF_TEXT, lang="es").format(doc.name, systems[0], production[0], planner[0])
            + " / "
            + TRACK_OFF_TEXT.format(doc.name, systems[1], production[1], planner[1])
        )
    if cint(frappe.db.get_value("Property Setter", TRACK_FILTERS, "value")) != 1:
        systems, planner = (_(SYSTEMS, lang="es"), SYSTEMS), (_(PLANNER, lang="es"), PLANNER)
        _refuse(
            _(NO_SETTER_TEXT, lang="es").format(doc.name, systems[0], production[0], planner[0])
            + " / "
            + NO_SETTER_TEXT.format(doc.name, systems[1], production[1], planner[1])
        )
    record = plan_record(doc.name)
    requester, requested_at = latest_request(record, stored)
    if requester and setter_changed_since(requested_at):
        planner = _(PLANNER, lang="es"), PLANNER
        _refuse(
            _(SETTER_NEWER_TEXT, lang="es").format(doc.name, production[0], planner[0])
            + " / "
            + SETTER_NEWER_TEXT.format(doc.name, production[1], planner[1])
        )
    if not requester:
        planner = _(PLANNER, lang="es"), PLANNER
        _refuse(
            _(NO_RECORD_TEXT, lang="es").format(doc.name, production[0], planner[0])
            + " / "
            + NO_RECORD_TEXT.format(doc.name, production[1], planner[1])
        )
    if requester == user:
        _refuse(
            _(REQUESTER_TEXT, lang="es").format(doc.name, production[0])
            + " / "
            + REQUESTER_TEXT.format(doc.name, production[1])
        )
    editor, changed, edited_at = latest_editor(record)
    if changed == [UNREADABLE] and not real_user(editor) and edited_at is not None and edited_at >= requested_at:
        planner = _(PLANNER, lang="es"), PLANNER
        _refuse(
            _(UNREADABLE_TEXT, lang="es").format(doc.name, production[0], planner[0])
            + " / "
            + UNREADABLE_TEXT.format(doc.name, production[1], planner[1])
        )
    if editor == user:
        english = ", ".join(WATCHED_TABLES.get(f) or WATCHED_FIELDS.get(f) or f for f in changed)
        spanish = ", ".join(_(WATCHED_TABLES.get(f) or WATCHED_FIELDS.get(f) or f, lang="es") for f in changed)
        _refuse(
            _(EDITOR_TEXT, lang="es").format(doc.name, spanish, production[0])
            + " / "
            + EDITOR_TEXT.format(doc.name, english, production[1])
        )


def watched_changes(before, doc):
    """The watched fieldnames a save changes, in WATCHED order: Frappe's own `get_diff` (the one `save_version` uses
    to write the Version row C2 reads), restricted to WATCHED_FIELDS ("changed") and WATCHED_TABLES (rows added,
    removed or changed)."""
    from frappe.core.doctype.version.version import get_diff

    diff = get_diff(before, doc) or {}
    hit = {c[0] for c in diff.get("changed") or [] if c and c[0] in WATCHED_FIELDS}
    for key in ("added", "removed", "row_changed"):
        hit |= {c[0] for c in diff.get(key) or [] if c and c[0] in WATCHED_TABLES}
    return [f for f in (*WATCHED_FIELDS, *WATCHED_TABLES) if f in hit]


def keep_actions_current(doc, stored):
    """The plan moved from `stored` to its state now (a transition, a send-back, a reset): its Workflow Action rows
    kept as Frappe keeps them on a FIRST visit of a state (`process_workflow_actions`), on every visit (SF2 owner
    ruling, TASKS-537). Frappe's own step skips a state the plan visited before (`is_workflow_action_already_created`
    counts Completed rows), so after a send-back or a reset the confirmer's inbox would never show the plan again.

    This hook runs BEFORE Frappe's "*" on_update (`Document.hook` composes the DocType's handlers first, then "*"):
    1. Frappe's own `update_completed_workflow_actions` (the actor's Open row, matched by the role that let them in);
    2. the plan's Open rows of `stored` still left, closed (`close_open_actions`): a send-back or a reset;
    3. no Open row of the new state: one made by Frappe's own `create_workflow_actions_for_roles`, for the roles of
       `get_next_possible_transitions` (`open_missing_action`). Frappe's step then finds it and returns at once.
    Insert only: no mail (Frappe mails only when the record's `send_email_alert` and the state's `send_email` are
    set; this record keeps both 0, and this function never calls the mail step)."""
    from frappe.workflow.doctype.workflow_action import workflow_action as wa

    wa.update_completed_workflow_actions(doc, workflow=WORKFLOW, workflow_state=doc.get(STATE_FIELD))
    close_open_actions(doc, stored)
    open_missing_action(doc)


def open_missing_action(doc):
    """An Open Workflow Action for the plan in its current state, as Frappe makes it on a first visit, when it has
    none: the roles of the state's next transitions (Frappe's `get_next_possible_transitions`, conditions and optional
    states as Frappe reads them), inserted by Frappe's `create_workflow_actions_for_roles`. Returns the state a row
    was made for, else None."""
    from frappe.workflow.doctype.workflow_action import workflow_action as wa

    state = doc.get(STATE_FIELD)
    if not state:
        return None
    exists = frappe.get_all(
        "Workflow Action",
        filters={
            "reference_doctype": DOCTYPE,
            "reference_name": doc.get("name"),
            "workflow_state": state,
            "status": "Open",
        },
        pluck="name",
        limit=1,
    )
    if exists:
        return None
    roles = {t.allowed for t in wa.get_next_possible_transitions(WORKFLOW, state, doc)}
    if not roles:
        return None
    wa.create_workflow_actions_for_roles(roles, doc)
    return state


# TASKS-544 item 6: what `enable` would open, read before it runs. The state each draft will be in after enable's own
# pass (promote_awaiting_quality, then map_existing_plans): from off, every draft goes to Draft; from on, Awaiting
# Quality goes to Confirmed, a state of DRAFT_STATES is kept, any other to Draft. Every state of DRAFT_STATES has a
# next transition with no condition (TRANSITIONS), so each such draft without an Open row of that state gets one.
STATE_AFTER_ENABLE_ON = (
    "case when ifnull(p.`workflow_state`, '') = %(quality)s then %(confirmed)s"
    " when ifnull(p.`workflow_state`, '') in %(states)s then p.`workflow_state` else %(draft)s end"
)
WOULD_OPEN_SQL = (
    "select count(*) from `tabProduction Plan` p where p.docstatus = 0 and not exists ("
    "select 1 from `tabWorkflow Action` a where a.reference_doctype = %(doctype)s and a.reference_name = p.name"
    " and a.status = 'Open' and a.workflow_state = {state})"
)


def would_open(active):
    """The number of draft plans `enable` would give an Open Workflow Action (no age limit): those with no Open row of
    the state they will be in after enable. One query."""
    state = STATE_AFTER_ENABLE_ON if active and frappe.db.has_column(DOCTYPE, STATE_FIELD) else "%(draft)s"
    values = {
        "doctype": DOCTYPE,
        "quality": AWAIT_QUALITY,
        "confirmed": CONFIRMED,
        "states": DRAFT_STATES,
        "draft": DRAFT,
    }
    return frappe.db.sql(WOULD_OPEN_SQL.format(state=state), values)[0][0]


def open_missing_actions_of_draft_plans():
    """`enable`: every draft plan in Draft, Awaiting Production or Confirmed (the ones moved from Awaiting Quality and
    the ones reset to Draft included) with no Open row of its state gets the one Frappe would make
    (`open_missing_action`; Draft: Request Confirmation, for Planeacion; TASKS-541 item 3). No mail; a second enable
    finds the rows and opens none. Returns the plans."""
    rows = frappe.db.sql(
        "select name, workflow_state from `tabProduction Plan` where docstatus = 0 and workflow_state in %(states)s"
        " order by name",
        {"states": DRAFT_STATES},
    )
    made = []
    for name, state in rows:
        if open_missing_action(frappe._dict(doctype=DOCTYPE, name=name, **{STATE_FIELD: state})):
            made.append(name)
    return made


def close_open_actions(doc, state):
    """The plan's Open Workflow Action rows of `state` (the state it left by a send-back or a reset) closed the way
    Frappe closes one on a transition: `update_completed_workflow_actions_using_role` (status Completed, completed_by
    the user, completed_by_role the row's first permitted role). Returns the rows closed."""
    from frappe.workflow.doctype.workflow_action import workflow_action as wa

    closed = []
    for name in frappe.get_all(
        "Workflow Action",
        filters={
            "reference_doctype": doc.doctype,
            "reference_name": doc.name,
            "workflow_state": state,
            "status": "Open",
        },
        pluck="name",
    ):
        roles = frappe.get_all(
            "Workflow Action Permitted Role", filters={"parent": name}, pluck="role", order_by="role asc", limit=1
        )
        wa.update_completed_workflow_actions_using_role(
            None, [frappe._dict(name=name, role=roles[0] if roles else None)]
        )
        closed.append(name)
    return closed


EDIT_WITH_ACTION_TEXT = (
    "Production Plan {0}: {1} cannot change in the same save that changes its state from {2}. Save the change on its "
    "own first, then take the workflow action."
)
RESET_TEXT = (
    "Production Plan {0} went back to Draft: {1} changed after the confirmation. Production must confirm it again."
)


def on_update(doc, method=None):
    """Ruling 73. A save (not a workflow transition) that changes a watched table or switch while the plan is Awaiting
    Production or Confirmed sends it back to Draft and empties the confirmer. Here, after Frappe's
    `validate_workflow` and before `save_version`: written with `db_set` (no new `modified`, this save already set
    it), so the save's Version row carries the edit together with workflow_state X -> Draft and the confirmer."""
    if not is_on():
        return
    before = doc.get_doc_before_save()
    if not before:
        return
    stored = before.get(STATE_FIELD)
    if doc.get(STATE_FIELD) != stored:  # a move: a workflow transition, a send-back
        keep_actions_current(doc, stored)
        return
    if stored not in WAITING:
        return
    changed = watched_changes(before, doc)
    if not changed:
        return
    doc.db_set({STATE_FIELD: DRAFT, CONFIRMER_FIELD: None}, update_modified=False)
    keep_actions_current(doc, stored)
    english = ", ".join(WATCHED_TABLES.get(f) or WATCHED_FIELDS[f] for f in changed)
    spanish = ", ".join(_(WATCHED_TABLES.get(f) or WATCHED_FIELDS[f], lang="es") for f in changed)
    frappe.msgprint(
        _(RESET_TEXT, lang="es").format(doc.name, spanish) + "<br>" + RESET_TEXT.format(doc.name, english),
        title=_(WORKFLOW, lang="es") + " / " + WORKFLOW,
        indicator="orange",
    )


def before_cancel(doc, method=None):
    """A cancelled plan's state is Cancelled (a standard cancel does not run the workflow's state step)."""
    if is_on():
        refuse_if_fields_missing(doc)  # SF3: before_validate does not run on cancel; the state would stay Submitted
        doc.set(STATE_FIELD, CANCELLED)


def on_discard(doc, method=None):
    """A discarded draft (docstatus 2 by a direct write) gets Cancelled too, without moving `modified`."""
    if is_on():
        doc.db_set(STATE_FIELD, CANCELLED, update_modified=False)
