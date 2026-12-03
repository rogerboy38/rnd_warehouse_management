"""TASKS-428 F.3: the powder receipt's settings, read by the stock gates (F.4) and by the lot app (F.5, F.7).

The warehouses of the powder receipt (decisions 473, 480, 531) are read from the Single "Warehouse Quality
Settings", never from a warehouse name; the Dry and Laboratory Work Orders are recognised by its table "Powder
Laboratory Pairs" (powder item 030x -> laboratory item A030x), never from an item name. While a field is empty, the
gates that need it do nothing.

Fixed interface (TASKS-428 INTERFACES.md; the lot app late-binds these by their dotted path):
  settings() -> frappe._dict, is_powder_item(item_code), laboratory_pair(work_order), is_dry_work_order(work_order).
Every reader is permission-free: it reads the database directly, so a stock user whose entry is judged needs no
right on the settings.
"""

import frappe
from frappe import _
from frappe.utils import cint, flt

SETTINGS_DOCTYPE = "Warehouse Quality Settings"
PAIR_DOCTYPE = "Powder Laboratory Pair"
PAIRS_FIELD = "powder_laboratory_pairs"
WAREHOUSE_FIELDS = (
	"powder_receiving_warehouse",
	"powder_rejected_warehouse",
	"qc_hold_warehouse",
	"sfg_powder_warehouse",
)
# the three that must hold stock: Receiving and Rejected (decisions 480, 531) and QC-006
HOLD_WAREHOUSE_FIELDS = ("powder_receiving_warehouse", "powder_rejected_warehouse", "qc_hold_warehouse")
HOLD_FIELD = "custom_qc_hold"  # qc_hold_gate.HOLD_FIELD, the Warehouse flag shipped by this app's fixture
# who may write the settings (the same roles as the hold flag, decision 94); set in the DocType's permissions
WRITE_ROLES = ("Quality Manager", "System Manager")


def settings():
	"""The settings as a frappe._dict: the four warehouses, `kg_per_cunete` (None when empty or 0) and
	`powder_laboratory_pairs`, a list of {"powder_item", "laboratory_item"} in row order. A key whose field is
	empty is None. Before the DocType is migrated every key is None and the list is empty."""
	values = frappe.db.get_singles_dict(SETTINGS_DOCTYPE) or {}
	out = frappe._dict({f: (values.get(f) or None) for f in WAREHOUSE_FIELDS})
	kg = flt(values.get("kg_per_cunete"))
	out.kg_per_cunete = kg if kg > 0 else None
	pairs = []
	if frappe.db.exists("DocType", PAIR_DOCTYPE):
		for r in frappe.get_all(
			PAIR_DOCTYPE,
			filters={"parent": SETTINGS_DOCTYPE, "parenttype": SETTINGS_DOCTYPE, "parentfield": PAIRS_FIELD},
			fields=["powder_item", "laboratory_item"],
			order_by="idx asc",
		):
			if r.get("powder_item") and r.get("laboratory_item"):
				pairs.append(
					frappe._dict(powder_item=r.get("powder_item"), laboratory_item=r.get("laboratory_item"))
				)
	out[PAIRS_FIELD] = pairs
	return out


def _pairs(cfg=None):
	return (cfg if cfg is not None else settings()).get(PAIRS_FIELD) or []


def is_powder_item(item_code, cfg=None):
	"""True when `item_code` is the powder item of a pair (030x, made by a Dry Work Order)."""
	return bool(item_code) and any(p.powder_item == item_code for p in _pairs(cfg))


def _work_order_row(work_order):
	if not work_order:
		return None
	return frappe.db.get_value("Work Order", work_order, ["production_item", "bom_no"], as_dict=True)


def laboratory_pair(work_order, cfg=None):
	"""{"powder_item", "laboratory_item"} when `work_order` is a Laboratory Work Order, else None: its
	`production_item` is a pair's laboratory item AND its BOM (`bom_no`) has a BOM Item that is that pair's powder
	item. Names are never guessed: a Work Order without a BOM is not one."""
	wo = _work_order_row(work_order)
	if not wo:
		return None
	return laboratory_pair_of(wo.get("production_item"), wo.get("bom_no"), cfg)


def laboratory_pair_of(production_item, bom_no, cfg=None):
	"""`laboratory_pair`'s rule on values instead of a stored Work Order (a Work Order being saved is judged on its
	own `production_item` and `bom_no`, which may not be in the database yet)."""
	if not production_item or not bom_no:
		return None
	for p in _pairs(cfg):
		if p.laboratory_item != production_item:
			continue
		if frappe.db.exists("BOM Item", {"parent": bom_no, "parenttype": "BOM", "item_code": p.powder_item}):
			return frappe._dict(powder_item=p.powder_item, laboratory_item=p.laboratory_item)
	return None


def is_dry_work_order(work_order, cfg=None):
	"""True when the Work Order's `production_item` is a pair's powder item (030x)."""
	wo = _work_order_row(work_order)
	return bool(wo) and is_powder_item(wo.get("production_item"), cfg)


def validate_settings(doc):
	"""Refuse a group warehouse, one warehouse in two fields, a negative kg per cuñete and a pair whose two
	items are the same; warn (not refuse) when Powder Receiving, Powder Rejected or the QC hold warehouse lacks
	the hold flag. Returns the warnings, for tests."""
	names = {}
	for f in WAREHOUSE_FIELDS:
		wh = doc.get(f)
		if not wh:
			continue
		if wh in names:
			frappe.throw(
				_("{0} is set as both {1} and {2}: each field needs its own warehouse.").format(
					wh, _label(names[wh]), _label(f)
				),
				title=_("Warehouse Quality Settings"),
			)
		names[wh] = f
		if cint(frappe.db.get_value("Warehouse", wh, "is_group")):
			frappe.throw(
				_("{0} ({1}) is a group warehouse: choose a leaf warehouse.").format(wh, _label(f)),
				title=_("Warehouse Quality Settings"),
			)
	if flt(doc.get("kg_per_cunete")) < 0:
		frappe.throw(_("Kg per Cuñete cannot be negative."), title=_("Warehouse Quality Settings"))
	for row in doc.get(PAIRS_FIELD) or []:
		if row.get("powder_item") and row.get("powder_item") == row.get("laboratory_item"):
			frappe.throw(
				_(
					"Row {0} of Powder Laboratory Pairs names {1} as both the powder item and the laboratory item."
				).format(row.get("idx"), row.get("powder_item")),
				title=_("Warehouse Quality Settings"),
			)
	warnings = []
	has_flag = frappe.get_meta("Warehouse").has_field(HOLD_FIELD)
	for f in HOLD_WAREHOUSE_FIELDS:
		wh = doc.get(f)
		if wh and (not has_flag or not cint(frappe.db.get_value("Warehouse", wh, HOLD_FIELD))):
			warnings.append(
				_(
					'{0} ({1}) is not flagged "QC Hold Warehouse": stock in it is not held by the QC hold gate. A Quality Manager or System Manager should flag it.'
				).format(wh, _label(f))
			)
	if warnings:
		frappe.msgprint("<br>".join(warnings), title=_("Warehouse Quality Settings"), indicator="orange")
	return warnings


_LABELS = {
	"powder_receiving_warehouse": "Powder Receiving Warehouse",
	"powder_rejected_warehouse": "Powder Rejected Warehouse",
	"qc_hold_warehouse": "QC Hold Warehouse",
	"sfg_powder_warehouse": "SFG Powder Warehouse",
}


def _label(field):
	return _(_LABELS.get(field, field))
