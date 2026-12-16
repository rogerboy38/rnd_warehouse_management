"""TASKS-500 item A3: the plant defaults of a Work Order made by a Production Plan.

WHY a hook at before_insert (ERPNext 16.17.0 `production_plan.py` `ProductionPlan.create_work_order`; Frappe 16.17.5
`model/document.py` `Document.insert` / `run_before_save_methods`): the plan builds each Work Order with `wo.update`,
fills its required items, sets `wo.flags.ignore_mandatory` and `wo.flags.ignore_validate` and calls `wo.insert()`.
Under that flag Frappe still runs `before_insert`, `before_validate`, `after_insert`, `on_update` and `on_change`, and
skips `validate` and `before_save`: so ERPNext's `WorkOrder.validate` and this app's Work Order `before_save` never
run on a plan-made order. This module sets its fields at `before_insert` (after the link fetch, before the row is
written) and writes its history comment at `after_insert`, when the order has its row (the comment's link then
points at a stored record). Any error later in the same insert rolls the comment back with the order.

A plan-made order = a new Work Order with `production_plan` set, inserted with `flags.ignore_validate`. A person's
manual Work Order and every later save are not touched by the hook.

The switch: the table of the Single "AMB Plan Work Order Defaults". With no row, nothing changes and nothing is
written (no comment either). The rules, each applied only to a field that still holds the plan's default:

  * project: an order with no project gets its plan's project, or else its Sales Order's (ERPNext's own rule for a
    finished-goods order, `get_production_items`; the plan gives a sub-assembly order none);
  * the row: the rows whose plant code equals the item's Plant Code (Item `custom_plant_code1`); among them the row
    naming the item, else the row naming the item's group or, failing that, the nearest of its ancestors (Item Group
    is a tree; ancestors are read nearest first, `lft desc`), else the row naming neither. Two rows at that level: no
    row (reported). An item with no Plant Code: no row, reported on the order, never guessed;
  * "Production Plant AMB" (Work Order `production_plant_amb`, a site field that no app ships): the row's plant
    record, or that of the plant's row naming neither item nor group, when the order's field is empty;
  * source, WIP, FG warehouse: the row's, when the order's value is empty or equals the Company default the plan put
    there (`get_default_warehouse`: FG for source and FG, the plan copying FG into source when the BOM has no
    default source; WIP for WIP), and the row's warehouse belongs to the order's company. The required items that
    carried the old source warehouse get the new one (their count is in the comment);
  * "Skip Material Transfer": set when the row says so and the order does not; then WIP is left as it is (ERPNext's
    `set_default_warehouse` gives no WIP to such an order) and, as `WorkOrder.before_save` would, each operation's
    flag follows when the order tracks semi-finished goods (their count is in the comment). It is only ever turned
    on: a row with the flag off leaves an order's flag as it is.

Every value set, and every reason a rule could not apply, goes into ONE Info comment on the order, with the reason
and the user. `apply_plant_defaults` is also the contract for the certificates app (TASKS-500 A4).
"""

import frappe
from frappe import _
from frappe.utils import cint

SETTINGS = "AMB Plan Work Order Defaults"
ROW = "AMB Plan Work Order Plant"
TABLE = "plants"
ITEM_PLANT_FIELD = "custom_plant_code1"  # Item "Plant Code" (Select), shipped by amb_w_tds
WO_PLANT_FIELD = "production_plant_amb"  # Work Order "Production Plant AMB" (Link), a site field
ROW_FIELDS = (
    "plant_code",
    "production_plant",
    "item_group",
    "item_code",
    "source_warehouse",
    "wip_warehouse",
    "fg_warehouse",
    "skip_material_transfer",
)
PENDING = "amb_plan_defaults_comment"


def plant_rows():
    """The rows of the settings table, in order; [] when the DocType is not installed yet."""
    if not frappe.db.exists("DocType", ROW):
        return []
    return frappe.get_all(
        ROW,
        filters={"parent": SETTINGS, "parenttype": SETTINGS, "parentfield": TABLE},
        fields=list(ROW_FIELDS),
        order_by="idx asc",
    )


def _same(a, b):
    return (a or "").strip().lower() == (b or "").strip().lower()


def group_chain(item_group):
    """The item's group, then its ancestors nearest first. Item Group is a nested set: an ancestor has a smaller `lft`
    and a larger `rgt`, and the ancestors of one group are strictly nested, so `lft desc` orders them nearest first
    without a tie (Frappe's own `nestedset.get_ancestors_of` reads them the same way)."""
    if not item_group:
        return []
    bounds = frappe.db.get_value("Item Group", item_group, ["lft", "rgt"], as_dict=True)
    if not bounds or bounds.get("lft") is None or bounds.get("rgt") is None:
        return [item_group]
    return [item_group] + list(
        frappe.get_all(
            "Item Group",
            filters={"lft": ["<", bounds.get("lft")], "rgt": [">", bounds.get("rgt")]},
            pluck="name",
            order_by="lft desc",
        )
    )


def match_row(rows, plant_code, item_code, item_group, lang=None):
    """(row, why): the row for this item, or None and the reason.

    `why` is translated at its source (this app's translations/es.csv), in `lang` when given (e.g. "es" for a reader
    that answers in Spanish whatever the session's language), else in the session's language as before.

    This relies on the Single's `validate` (AMBPlanWorkOrderDefaults): no row names both an item and an item group,
    and no two rows share (plant code, item, item group). Two rows at one level can therefore only come from data
    written around that validate; they are reported and neither is applied."""
    kw = {"lang": lang} if lang else {}  # no `lang`: exactly the call made before (the session's language)
    of_plant = [r for r in rows if _same(r.get("plant_code"), plant_code)]
    if not of_plant:
        return None, _("no row of {0} is for plant {1}", **kw).format(_(SETTINGS, **kw), plant_code)
    group_rows = [r for r in of_plant if not r.get("item_code") and r.get("item_group")]
    chain = group_chain(item_group) if group_rows else []
    levels = (
        [[r for r in of_plant if r.get("item_code") == item_code]]
        + [[r for r in group_rows if r.get("item_group") == g] for g in chain]
        + [[r for r in of_plant if not r.get("item_code") and not r.get("item_group")]]
    )
    for found in levels:
        if len(found) == 1:
            return found[0], ""
        if len(found) > 1:
            return None, _("{0} rows of {1} match plant {2} and item {3}: none is applied", **kw).format(
                len(found), _(SETTINGS, **kw), plant_code, item_code
            )
    return None, _("no row of {0} for plant {1} matches item {2} or its group", **kw).format(
        _(SETTINGS, **kw), plant_code, item_code
    )


def _plant_record(rows, row):
    if row.get("production_plant"):
        return row.get("production_plant")
    general = [
        r
        for r in rows
        if _same(r.get("plant_code"), row.get("plant_code")) and not r.get("item_code") and not r.get("item_group")
    ]
    return general[0].get("production_plant") if len(general) == 1 else None


def _company_defaults(company):
    from erpnext.manufacturing.doctype.work_order.work_order import get_default_warehouse

    return get_default_warehouse(company) if company else {}


def _is_default(value, default):
    return not value or value == default


def _warehouse_state(warehouse):
    """company, is_group, disabled of a Warehouse; {} when it does not exist."""
    return frappe.db.get_value("Warehouse", warehouse, ["company", "is_group", "disabled"], as_dict=True) or {}


def apply_plant_defaults(work_order, reason, plant_code=None):
    """Set the plan defaults of TASKS-500 A3 on `work_order` (a Work Order document, saved or not) and return the
    list of the field names it set. It changes only fields that still hold the plan's defaults and never saves: the
    caller saves (a plan-made order is being inserted when the hook calls it). Its history comment is written now for
    a saved order, and at `after_insert` for a new one. With no row in the settings table it does nothing at all.

    `plant_code` (keyword, optional): the plant the caller has decided for this order (the certificates app's A4
    sets Mix on a formula's draft order). When given, the row is picked by that plant instead of the item's Plant
    Code, and its plant record goes to an empty Production Plant AMB; the item's own Plant Code is not read."""
    rows = plant_rows()
    if not rows:
        return []
    wo = work_order
    changes, notes, rows_set = [], [], []

    def put(fieldname, value):
        changes.append((fieldname, wo.get(fieldname), value))
        wo.set(fieldname, value)

    if not wo.get("project"):
        project = None
        if wo.get("production_plan"):
            project = frappe.db.get_value("Production Plan", wo.production_plan, "project")
        if not project and wo.get("sales_order"):
            project = frappe.db.get_value("Sales Order", wo.sales_order, "project")
        if project:
            put("project", project)

    item = wo.get("production_item")
    given = (plant_code or "").strip()
    fields = ["item_group"]
    if not given and frappe.get_meta("Item").has_field(ITEM_PLANT_FIELD):
        fields.append(ITEM_PLANT_FIELD)
    item_values = (frappe.db.get_value("Item", item, fields, as_dict=True) if item else None) or {}
    plant_code = given or (item_values.get(ITEM_PLANT_FIELD) or "").strip()
    row = None
    if not plant_code:
        notes.append(_("item {0} has no Plant Code: the plant and the warehouses were not set").format(item))
    else:
        row, why = match_row(rows, plant_code, item, item_values.get("item_group"))
        if not row:
            notes.append(why)

    if row:
        plant = _plant_record(rows, row)
        if not frappe.get_meta("Work Order").has_field(WO_PLANT_FIELD):
            notes.append(_("the Work Order has no field Production Plant AMB on this site"))
        elif not wo.get(WO_PLANT_FIELD):
            if plant:
                put(WO_PLANT_FIELD, plant)
            else:
                notes.append(_("the row for plant {0} names no Production Plant AMB").format(plant_code))

        defaults = _company_defaults(wo.get("company"))
        company = wo.get("company")

        def warehouse(fieldname, wanted, default):
            if not wanted or wo.get(fieldname) == wanted or not _is_default(wo.get(fieldname), default):
                return False
            state = _warehouse_state(wanted)
            if state.get("company") != company:
                notes.append(
                    _("warehouse {0} does not belong to company {1}: {2} not set").format(wanted, company, fieldname)
                )
                return False
            # the form refuses these, but a warehouse can become a group or be disabled after the row was saved, and
            # ERPNext's validate does not run on a plan's insert to stop it there
            if cint(state.get("is_group")) or cint(state.get("disabled")):
                notes.append(_("warehouse {0} is a group or disabled: {1} not set").format(wanted, fieldname))
                return False
            put(fieldname, wanted)
            return True

        old_source = wo.get("source_warehouse")
        if warehouse("source_warehouse", row.get("source_warehouse"), defaults.get("fg_warehouse")):
            moved = 0
            for item_row in wo.get("required_items") or []:
                if not item_row.get("source_warehouse") or item_row.get("source_warehouse") == old_source:
                    item_row.source_warehouse = wo.source_warehouse
                    moved += 1
            if moved:
                rows_set.append(f"required_items.source_warehouse: {moved} -> {wo.source_warehouse}")
        warehouse("fg_warehouse", row.get("fg_warehouse"), defaults.get("fg_warehouse"))
        if cint(row.get("skip_material_transfer")) and not cint(wo.get("skip_transfer")):
            put("skip_transfer", 1)
            if cint(wo.get("track_semi_finished_goods")):
                flagged = 0
                for op in wo.get("operations") or []:
                    if not cint(op.get("skip_material_transfer")):
                        op.skip_material_transfer = 1
                        flagged += 1
                if flagged:
                    rows_set.append(f"operations.skip_material_transfer: {flagged} -> 1")
        if not cint(wo.get("skip_transfer")):
            warehouse("wip_warehouse", row.get("wip_warehouse"), defaults.get("wip_warehouse"))

    if changes or notes:
        _history(wo, reason, changes, notes, rows_set)
    # the order's own fields; the child rows changed with them are counted in the comment
    return [c[0] for c in changes]


def _history(wo, reason, changes, notes, rows_set=()):
    """One comment: each field set (old -> new; "-" for empty), then each child-row change (rows changed -> value),
    then each rule that could not apply."""
    parts = [f"{f}: {old or '-'} -> {new}" for f, old, new in changes] + list(rows_set)
    if parts:
        text = _("Work Order plant defaults ({0}) set for {1}: {2}").format(
            reason, frappe.session.user, "; ".join(parts)
        )
    else:
        text = _("Work Order plant defaults ({0}) set nothing for {1}").format(reason, frappe.session.user)
    if notes:
        text += ". " + _("Work Order plant defaults not set: {0}").format("; ".join(notes))
    if wo.is_new():
        wo.flags[PENDING] = text
    else:
        wo.add_comment("Info", text)


def is_plan_insert(doc):
    """A new Work Order the Production Plan is inserting (see the module docstring)."""
    return bool(doc.get("production_plan")) and bool(doc.flags.get("ignore_validate"))


def before_insert(doc, method=None):
    """Work Order before_insert hook: the plan defaults on a plan-made order. Returns the fields set."""
    if not is_plan_insert(doc):
        return None
    return apply_plant_defaults(doc, _("made by Production Plan {0}").format(doc.production_plan))


def after_insert(doc, method=None):
    """Work Order after_insert hook: the history comment of a new order, once."""
    text = doc.flags.pop(PENDING, None) if doc.flags.get(PENDING) else None
    if text:
        doc.add_comment("Info", text)
