# TASKS-500 A3: the per-plant defaults of Work Orders made by a Production Plan (see plan_defaults.py).

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint


WAREHOUSE_FIELDS = ("source_warehouse", "wip_warehouse", "fg_warehouse")


class AMBPlanWorkOrderDefaults(Document):
    def validate(self):
        """plan_defaults.match_row relies on the first two checks (no row with both an item and a group, no duplicate
        key). The third keeps a group or disabled warehouse off the orders: a plan inserts them with ERPNext's
        validate skipped, so nothing else would stop it there."""
        seen = set()
        for row in self.get("plants") or []:
            if row.get("item_code") and row.get("item_group"):
                frappe.throw(
                    _("Row {0}: name an item or an item group, not both.").format(row.idx),
                    title=_("Plan Work Order defaults"),
                )
            key = (
                (row.get("plant_code") or "").strip().lower(),
                row.get("item_code") or "",
                row.get("item_group") or "",
            )
            if key in seen:
                frappe.throw(
                    _("Row {0}: another row already covers plant {1} for the same item or group.").format(
                        row.idx, row.get("plant_code")
                    ),
                    title=_("Plan Work Order defaults"),
                )
            seen.add(key)
            for fieldname in WAREHOUSE_FIELDS:
                warehouse = row.get(fieldname)
                if not warehouse:
                    continue
                state = frappe.db.get_value("Warehouse", warehouse, ["is_group", "disabled"], as_dict=True) or {}
                if cint(state.get("is_group")) or cint(state.get("disabled")):
                    frappe.throw(
                        _(
                            "Row {0}: warehouse {1} is a group or disabled; a Plan Work Order default needs a leaf warehouse in use."
                        ).format(row.idx, warehouse),
                        title=_("Plan Work Order defaults"),
                    )
