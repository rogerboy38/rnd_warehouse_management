"""The confirmation workflow of the Production Plan: the Planner asks, Production confirms, then Quality confirms,
and only then the Planner submits.

    Draft --Request Confirmation (Planeacion)--> Awaiting Production
    Awaiting Production --Confirm Production (Manufacturing Manager, never the plan's creator)--> Awaiting Quality
    Awaiting Quality --Confirm Quality (Quality Engineer, never the creator, never the Production confirmer)--> Confirmed
    Confirmed --Submit (Planeacion)--> Submitted
    Awaiting Production / Awaiting Quality / Confirmed --Send Back (Manufacturing Manager or Quality Engineer)--> Draft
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

ONE USER, TWO CONFIRMATIONS: Frappe's `allow_self_approval` only compares the user with the plan's OWNER. The second
confirmation is kept from the first confirmer by Frappe's own means: the state Awaiting Quality writes the confirming
user into the hidden field `amb_production_confirmed_by` (Workflow Document State `update_field`, an expression),
Draft empties it, and the Quality transition has the condition `doc.amb_production_confirmed_by !=
frappe.session.user`. A condition can be bypassed by writing the field, so `before_validate` also lets the field
change only with those two transitions, and refuses the Quality confirmation of the Production confirmer and every
confirmation by the creator (also for Administrator, whom `has_approval_access` lets through).

AN EDIT COSTS THE CONFIRMATIONS (ruling 73): while the plan is Awaiting Production, Awaiting Quality or Confirmed, a
save that is not itself a workflow transition and changes a WATCHED table or switch (WATCHED_TABLES, WATCHED_FIELDS:
exactly what the plan audit's C2 watches) sends the plan back to Draft and empties the confirmer, by whatever route
(form, REST, `frappe.client.set_value` / `save`, Data Import, the list's bulk edit, a server save, `ignore_validate`).
It runs in `on_update`: after Frappe's `validate_workflow` (which would ask the editor for a Send Back transition)
and before `save_version`, so the save's one Version row shows the edit, workflow_state X -> Draft and the
confirmer emptied, by the editor. The user is told in the same response, in Spanish and English.

QUALITY ENGINEER (ruling 75) gives the Quality confirmation and its send-back. The role is not shipped by any app:
Frappe makes it when a DocType naming it in its permissions is synced (amb_w_spc's SPC Process Capability does).
`enable` refuses, changing nothing, on a site where it does not exist; over an earlier install (Quality Manager), it
takes back the Quality Manager rows the earlier `enable` recorded and grants Quality Engineer.
"""

import frappe
from frappe import _
from frappe.model.workflow import WorkflowPermissionError
from frappe.utils import cint

from rnd_warehouse_management.rnd_warehouse_management import perm_rows

DOCTYPE = "Production Plan"
WORKFLOW = "Production Plan Confirmation"
STATE_FIELD = "workflow_state"
CONFIRMER_FIELD = "amb_production_confirmed_by"
CONFIRMER_LABEL = "Production confirmed by"

DRAFT = "Draft"
AWAIT_PRODUCTION = "Awaiting Production"
AWAIT_QUALITY = "Awaiting Quality"
CONFIRMED = "Confirmed"
SUBMITTED = "Submitted"
CANCELLED = "Cancelled"
DRAFT_STATES = (DRAFT, AWAIT_PRODUCTION, AWAIT_QUALITY, CONFIRMED)

REQUEST = "Request Confirmation"
CONFIRM_PRODUCTION = "Confirm Production"
CONFIRM_QUALITY = "Confirm Quality"
SEND_BACK = "Send Back"
SUBMIT = "Submit"
ACTIONS = (REQUEST, CONFIRM_PRODUCTION, CONFIRM_QUALITY, SEND_BACK, SUBMIT)

PLANNER = "Planeacion"  # ships with this app
PRODUCTION = "Manufacturing Manager"  # ERPNext
QUALITY = "Quality Engineer"  # ruling 75; a site role (no app ships the record)
OLD_QUALITY = "Quality Manager"  # the Quality role up to 63837e7, whose recorded rows `enable` takes back
EDITORS = (PLANNER, "Manufacturing User")  # who edits the plan today (the standard rights) and the planner

# state -> (docstatus, the Workflow State master's style when this module has to create it)
STATES = {
    DRAFT: ("0", None),
    AWAIT_PRODUCTION: ("0", "Warning"),
    AWAIT_QUALITY: ("0", "Warning"),
    CONFIRMED: ("0", "Info"),
    SUBMITTED: ("1", "Success"),
    CANCELLED: ("2", "Danger"),
}
# entering the state writes the confirmer field: Awaiting Quality the acting user, Draft (a send-back) empties it
STATE_UPDATES = {AWAIT_QUALITY: ("frappe.session.user", 1), DRAFT: (None, 0)}
TWICE_CONDITION = f"doc.{CONFIRMER_FIELD} != frappe.session.user"
TRANSITIONS = (
    (DRAFT, REQUEST, AWAIT_PRODUCTION, PLANNER, 1, None),
    (AWAIT_PRODUCTION, CONFIRM_PRODUCTION, AWAIT_QUALITY, PRODUCTION, 0, None),
    (AWAIT_QUALITY, CONFIRM_QUALITY, CONFIRMED, QUALITY, 0, TWICE_CONDITION),
    (CONFIRMED, SUBMIT, SUBMITTED, PLANNER, 1, None),
) + tuple((state, SEND_BACK, DRAFT, role, 1, None) for state in DRAFT_STATES[1:] for role in (PRODUCTION, QUALITY))

# the least a confirmer needs on Production Plan on Frappe 16.17.5: `get_transitions` asks read, `apply_workflow`
# saves the plan under the user's own write right. No create, submit, cancel or delete.
RIGHTS_KEY = "rnd_pp_confirmation_docperms"
CONFIRMER_RIGHTS = ((PRODUCTION, ("read", "write")), (QUALITY, ("read", "write")))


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
}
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
        }
    ).insert(ignore_permissions=True)
    say(f"Custom Field {DOCTYPE}.{CONFIRMER_FIELD} made (hidden, read only, not copied)")
    return None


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
    for line in _ensure_masters():
        say(f"{line} made")
    if not owner_type:
        doc = frappe.get_doc({"doctype": "Workflow", **SPEC_FIELDS, "is_active": 0})
        doc.set("states", spec_states())
        doc.set("transitions", spec_transitions())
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
    doc.save(ignore_permissions=True)  # is_active as it was
    say(f"Workflow {WORKFLOW} put back as it must be ({', '.join(what)}); active box left at {int(doc.is_active)}")
    return True


# ---------------------------------------------------------------------------------------------------------------
# existing plans
# ---------------------------------------------------------------------------------------------------------------

MAPPING = ((0, DRAFT, DRAFT_STATES), (1, SUBMITTED, (SUBMITTED,)), (2, CANCELLED, (CANCELLED,)))
WHERE = "where `docstatus` = %(docstatus)s and ifnull(`workflow_state`, '') not in %(keep)s"
COUNT_SQL = "select count(*) from `tabProduction Plan` " + WHERE
# enable after the switch was off: every draft goes back to Draft with its confirmer emptied, so that no confirmation
# survives a disable/enable cycle (a plan may have been changed, by anybody, while the switch was off)
RESET_WHERE = (
    "where `docstatus` = 0 and (ifnull(`workflow_state`, '') != %(state)s"
    " or ifnull(`amb_production_confirmed_by`, '') != '')"
)
RESET_COUNT_SQL = "select count(*) from `tabProduction Plan` " + RESET_WHERE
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
    `modified` untouched. Returns {state: plans changed}.
    reset_drafts (enable, when the switch was off): EVERY draft not in Draft, or holding a confirmer, goes back to
    Draft with the confirmer emptied. Without it (the switch was on already) a draft in a waiting state keeps it."""
    if not frappe.db.has_column(DOCTYPE, STATE_FIELD):
        return {}
    out = {}
    for docstatus, state, keep in MAPPING:
        values = {"docstatus": docstatus, "keep": keep, "state": state}
        if docstatus == 0 and reset_drafts and frappe.db.has_column(DOCTYPE, CONFIRMER_FIELD):
            out[state] = frappe.db.sql(RESET_COUNT_SQL, values)[0][0]
            if out[state]:
                frappe.db.sql(RESET_SQL, values)
            continue
        out[state] = frappe.db.sql(COUNT_SQL, values)[0][0]
        if out[state]:
            frappe.db.sql(MAP_SQL, values)
    return out


# ---------------------------------------------------------------------------------------------------------------
# Track Changes
# ---------------------------------------------------------------------------------------------------------------


def track_changes_on():
    """The effective value: the DocType's own, or a Property Setter's (Frappe's meta applies both)."""
    return bool(cint(frappe.get_meta(DOCTYPE).get("track_changes")))


def turn_on_track_changes():
    """Track Changes on, the framework's way (a Property Setter), when it is off and no setter of the site's own
    exists for it. A site's own setting (on, or a setter of its own saying off) is left as it is and not recorded."""
    if perm_rows.stored_default(TRACK_KEY):
        say("Track Changes: this module's setter is recorded already")
        return None
    own = frappe.db.get_value("Property Setter", TRACK_FILTERS, ["name", "value"], as_dict=True)
    if own:
        say(f"Track Changes: the site's own Property Setter {own.name} (value {own.value}) is left as it is")
        return None
    if track_changes_on():
        say(f"Track Changes: already on for {DOCTYPE} (its own setting); left as it is")
        return None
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
    """Remove exactly the setter `turn_on_track_changes` made (the value before it was off); nothing else."""
    import frappe.defaults

    name = perm_rows.stored_default(TRACK_KEY)
    if not name:
        return None
    if frappe.db.exists("Property Setter", name):
        frappe.delete_doc("Property Setter", name, ignore_permissions=True, force=True)
        say(f"Track Changes: Property Setter {name} removed; {DOCTYPE} is back on its own setting")
    frappe.defaults.clear_default(key=TRACK_KEY, parent="__default")
    frappe.clear_cache(doctype=DOCTYPE)
    return name


# ---------------------------------------------------------------------------------------------------------------
# Workflow Action rows (TASKS-537 item 2)
# ---------------------------------------------------------------------------------------------------------------


def acting_roles(state):
    """The roles that can act on a plan in `state`: the `allowed` of every transition out of it (this module's spec)."""
    return sorted({t[3] for t in TRANSITIONS if t[0] == state})


def tidy_workflow_actions(close_all=False):
    """Every Open Workflow Action of a Production Plan made to name only roles that can act on it.

    * a row whose state is not the plan's state any more (a send-back left by an earlier version, a plan reset or
      mapped by `enable`, a plan gone), or every Open row when `close_all` (`disable`: nobody can act while the
      workflow is off), is closed the way Frappe closes one (`update_completed_workflow_actions_using_role`: status
      Completed, completed_by the user running the command, completed_by_role its first permitted role);
    * a row of the plan's current state keeps its name, state and status; its permitted roles are made exactly
      `acting_roles(state)`: a role that cannot act any more is RE-POINTED to a role that now can (the same child row,
      only `role` written; the Quality Manager -> Quality Engineer swap), a role left over is removed, a role missing
      is added. Re-pointing, not close-and-recreate: Frappe makes a row for a state only once per plan
      (`is_workflow_action_already_created` counts Completed rows too), and completes an Open row when the actor
      holds one of its permitted roles; so a re-pointed row is listed to the Quality Engineer and completed by her
      action, as if made after the swap.
    Nothing else in Workflow Action is written. Returns {"closed": [...], "repointed": [...], "removed": [...],
    "added": [...]}."""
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
    out = {"closed": [], "repointed": [], "removed": [], "added": []}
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
        if close_all or not found or plan_state != row.workflow_state:
            first = have[0].role if have else None
            wa.update_completed_workflow_actions_using_role(None, [frappe._dict(name=row.name, role=first)])
            out["closed"].append(row.name)
            continue
        want = acting_roles(row.workflow_state)
        held = {r.role for r in have}
        stale = [r for r in have if r.role not in want]
        missing = [role for role in want if role not in held]
        for child, role in zip(stale, missing, strict=False):
            frappe.qb.update(role_row).set(role_row.role, role).where(role_row.name == child.name).run()
            out["repointed"].append((row.name, child.role, role))
        for child in stale[len(missing) :]:
            frappe.qb.from_(role_row).delete().where(role_row.name == child.name).run()
            out["removed"].append((row.name, child.role))
        for role in missing[len(stale) :]:
            frappe.qb.into(role_row).columns(
                role_row.name, role_row.parent, role_row.parenttype, role_row.parentfield, role_row.role
            ).insert(frappe.generate_hash(length=10), row.name, "Workflow Action", "permitted_roles", role).run()
            out["added"].append((row.name, role))
    say(
        f"Workflow Action: {len(out['closed'])} Open row(s) closed, {len(out['repointed'])} role(s) re-pointed, "
        f"{len(out['removed'])} removed, {len(out['added'])} added"
    )
    return out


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
    missing = [role for role in (PLANNER, PRODUCTION, QUALITY) if not frappe.db.exists("Role", role)]
    if missing:
        say(
            f"the role(s) {', '.join(missing)} do not exist on this site: nothing done (the workflow needs them; "
            f"{QUALITY} is made by Frappe when a DocType naming it is synced, or by hand as a Role)"
        )
        return status()
    # counted before the Workflow record is made or switched on: Frappe's Workflow.on_update maps the EMPTY states by
    # docstatus with its own UPDATE (update_default_workflow_status), before this module's own pass runs
    before = plan_states()
    if not assert_workflow():
        return status()
    # over an earlier install: the rows it recorded for a role that no longer confirms (Quality Manager) go back
    perm_rows.take_back_roles(RIGHTS_KEY, DOCTYPE, keep={role for role, _r in CONFIRMER_RIGHTS}, say=say)
    perm_rows.grant(RIGHTS_KEY, DOCTYPE, CONFIRMER_RIGHTS, say=say)
    turn_on_track_changes()
    doc = frappe.get_doc("Workflow", WORKFLOW)
    was_on = bool(doc.is_active)
    if not was_on:
        doc.is_active = 1
        doc.save(ignore_permissions=True)
    mapped = map_existing_plans(reset_drafts=not was_on)
    actions = tidy_workflow_actions()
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
            "Production and Quality cannot confirm (fails closed); use enable / disable, not the box"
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
        "track_changes_setter_of_this_module": perm_rows.stored_default(TRACK_KEY),
        "plans": [],
        "rights_from": "Custom DocPerm"
        if frappe.db.exists("Custom DocPerm", {"parent": DOCTYPE})
        else "DocPerm (standard)",
        "rights": frappe.get_all(
            "Custom DocPerm",
            filters={
                "parent": DOCTYPE,
                "role": ["in", [PLANNER, PRODUCTION, QUALITY, OLD_QUALITY, *EDITORS]],
                "permlevel": 0,
            },
            fields=["role", "read", "write", "create", "submit", "cancel"],
        ),
    }
    if frappe.db.has_column(DOCTYPE, STATE_FIELD):
        out["plans"] = frappe.db.sql(STATUS_SQL)
    out["box_and_rights_disagree"] = _disagreement(out["active"], bool(perm_rows._load(RIGHTS_KEY)))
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


def before_validate(doc, method=None):
    if not is_on():
        return
    before = doc.get_doc_before_save()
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
                    "workflow action {2} from the state {3}, after the Production and the Quality confirmation."
                ).format(doc.name, _(stored or DRAFT), _(SUBMIT), _(CONFIRMED))
            )
        return
    stored_by = (before.get(CONFIRMER_FIELD) if before else None) or None
    new_by = doc.get(CONFIRMER_FIELD) or None
    moved = bool(before) and new != stored
    by_production = moved and stored == AWAIT_PRODUCTION and new == AWAIT_QUALITY
    by_send_back = moved and new == DRAFT
    if (by_production and new_by != user) or (by_send_back and new_by is not None):
        _refuse(_("{0} is set only by the confirmation workflow of the Production Plan.").format(_(CONFIRMER_LABEL)))
    if new_by != stored_by and not (by_production or by_send_back):
        _refuse(_("{0} is set only by the confirmation workflow of the Production Plan.").format(_(CONFIRMER_LABEL)))
    if not moved:
        return
    if new in (AWAIT_QUALITY, CONFIRMED) and user == owner:
        _refuse(_("You created Production Plan {0}: its confirmations must come from another user.").format(doc.name))
    if new == CONFIRMED and user == stored_by:
        _refuse(
            _(
                "You gave the Production confirmation of Production Plan {0}: the Quality confirmation must come "
                "from another user."
            ).format(doc.name)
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


def close_open_actions(doc, state):
    """The plan's Open Workflow Action rows of `state` (the waiting state it left by a reset) closed the way Frappe
    closes one on a transition: `update_completed_workflow_actions_using_role` (status Completed, completed_by the
    user, completed_by_role the row's permitted role). Frappe's own "*" on_update (`process_workflow_actions`) ran
    before this hook, with the plan still in `state`, so it left them Open. Returns the rows closed."""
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
    "Production Plan {0} went back to Draft: {1} changed after a confirmation. Production and Quality must confirm "
    "it again."
)


def on_update(doc, method=None):
    """Ruling 73. A save (not a workflow transition) that changes a watched table or switch while the plan is Awaiting
    Production, Awaiting Quality or Confirmed sends it back to Draft and empties the confirmer. Here, after Frappe's
    `validate_workflow` and before `save_version`: written with `db_set` (no new `modified`, this save already set
    it), so the save's Version row carries the edit together with workflow_state X -> Draft and the confirmer."""
    if not is_on():
        return
    before = doc.get_doc_before_save()
    if not before:
        return
    stored = before.get(STATE_FIELD)
    if stored in WAITING and doc.get(STATE_FIELD) == DRAFT:
        # a send-back: Frappe's "*" on_update completes nothing when a Draft row exists already (always so once the
        # plan was requested), so the source state's Open row would stay; closed as the reset closes it
        close_open_actions(doc, stored)
        return
    if stored not in WAITING or doc.get(STATE_FIELD) != stored:
        return  # not waiting, or the save is a workflow transition
    changed = watched_changes(before, doc)
    if not changed:
        return
    doc.db_set({STATE_FIELD: DRAFT, CONFIRMER_FIELD: None}, update_modified=False)
    close_open_actions(doc, stored)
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
        doc.set(STATE_FIELD, CANCELLED)


def on_discard(doc, method=None):
    """A discarded draft (docstatus 2 by a direct write) gets Cancelled too, without moving `modified`."""
    if is_on():
        doc.db_set(STATE_FIELD, CANCELLED, update_modified=False)
