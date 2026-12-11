# TASKS-500 A3: the per-plant defaults of Work Orders made by a Production Plan (see plan_defaults.py).

import frappe
from frappe import _
from frappe.model.document import Document


class AMBPlanWorkOrderDefaults(Document):
    def validate(self):
        seen = set()
        for row in self.get("plants") or []:
            if row.get("item_code") and row.get("item_group"):
                frappe.throw(
                    _("Row {0}: name an item or an item group, not both.").format(row.idx),
                    title=_("Plan defaults"),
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
                    title=_("Plan defaults"),
                )
            seen.add(key)
