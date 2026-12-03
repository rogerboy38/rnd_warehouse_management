"""TASKS-428 F.4: the stock gates of the powder receipt (decisions 473-476, 480, 531-533).

The warehouses and the Dry / Laboratory Work Orders come from "Warehouse Quality Settings" (powder_receipt.py), never
from names. A gate whose settings are empty does nothing, so shipping this code changes no behaviour until Quality
fills the settings.

  * G1, a row OUT of Powder Receiving (source Receiving, target anything else, any purpose): every Batch it moves
    must be the stock Batch of a Container (Batch.custom_batch_amb -> Batch AMB at level 3), and the row is allowed
    only to the QC hold warehouse when the Container is "receivable" (an approved Receipt certificate with every
    check OK) or to Powder Rejected when it is "rejected" (one with a check Not OK). The receipt state is read from
    the certificates app (`amb_w_tds.receipt.receipt_states`, looked up when called); without it the row is refused.
    Exempt: ONLY F.7's split (`qc_hold_gate.split_repack`: `doc.flags.powder_split` set by the lot app's server
    code, purpose Repack, exactly one source row and one finished row, both in Powder Receiving). Any other Repack,
    in Receiving or elsewhere, is judged like any other entry.
  * G2, a row OUT of Powder Rejected: refused unless the user holds Quality Manager.
  * G3, a row out of the QC hold warehouse in a Material Transfer for Manufacture, Manufacture or Material
    Consumption for Manufacture of a Laboratory Work Order (powder_receipt.laboratory_pair): every Batch's lot must
    pass the QC hold gate's own verdict (Batch AMB Passed, no hand hold above) AND that Passed must come from a
    certificate ("Own certificate" or "Inherited") whose specification is not of type Receipt
    (`amb_w_tds.receipt.specification_type`, looked up when called; without it the row is refused).
  * G3 output (F.5's output, review finding 7), the Laboratory Work Order: at its Manufacture, every finished row
    of the pair's laboratory item (A030x) must go to the SFG powder warehouse (`sfg_powder_warehouse`). The Work
    Order itself: see `fill_laboratory_target` and `check_laboratory_target`. Inert while that setting is empty.
  * G4, the Dry Work Order (it makes a pair's powder item): at the Manufacture movement, every finished row of the
    powder item must go to Powder Receiving and name the stock Batch of a Container (decision 480; point 1 of the
    design brief). The Work Order itself: see `fill_dry_target` and `check_dry_target`.

WHERE (Frappe 16.17.5): Stock Entry `before_submit`, beside the lot app's barrels check, and again at `on_submit`
when `doc.flags.ignore_validate` is set (that flag skips `before_submit`), as the QC hold gate does. At both points
the rows are judged with the warehouses ERPNext's validate_warehouse gives them (`qc_hold_gate.effective_rows`).
A cancel is judged by G2 only (`check_rejected_cancel`, Stock Entry `before_cancel`, and `on_cancel` when
`ignore_validate` skipped it): cancelling a row that put stock INTO Powder Rejected takes it out again. A row's Batches are read per row (`qc_hold_gate.row_batches`: the bundle, else batch_no); a
row of a batch-tracked item that names no Batch is refused where a gate needs its Batch.
"""

import frappe
from frappe import _
from frappe.utils import escape_html

from rnd_warehouse_management.rnd_warehouse_management import powder_receipt as pr
from rnd_warehouse_management.rnd_warehouse_management import qc_hold_gate as gate

TDS_APP = "amb_w_tds"
# the certificates app's readers (TASKS-428 INTERFACES.md), looked up when called, never imported at module load
RECEIPT_STATES = "amb_w_tds.receipt.receipt_states"
SPECIFICATION_TYPE = "amb_w_tds.receipt.specification_type"
RECEIVABLE, REJECTED, PENDING = "receivable", "rejected", "pending"
RECEIPT = "Receipt"
CONTAINER_LEVEL = "3"  # amb_w_spc lot_quality.CONTAINER_LEVEL, read as a word
LEVEL_FIELD = "custom_batch_level"
REJECTED_ROLE = "Quality Manager"  # decision 531: only Quality decides what leaves Powder Rejected
LAB_PURPOSES = ("Material Transfer for Manufacture", "Manufacture", "Material Consumption for Manufacture")
RELEASE_SOURCES = ("Own certificate", "Inherited")  # amb_w_spc lot_quality.OWN_CERTIFICATE / INHERITED
RELEASE_FIELDS = ("status_source", "released_by_doctype", "released_by")
CERTIFICATE_DOCTYPES = ("COA AMB", "COA AMB2")


def _late(path):
	"""The certificates app's function, or None when that app is not installed or does not provide it."""
	if TDS_APP not in frappe.get_installed_apps():
		return None
	try:
		return frappe.get_attr(path)
	except (ImportError, AttributeError):
		return None


def _purpose(doc):
	return doc.get("purpose") or doc.get("stock_entry_type")


def _record(batch, cache):
	"""(lot record, level) the Batch links through `custom_batch_amb`; (None, None) without a link, level None when
	the record does not exist. One read each, cached per entry."""
	key = ("record", batch)
	if key not in cache:
		amb, level = None, None
		if frappe.get_meta("Batch").has_field(gate.BATCH_AMB_FIELD):
			amb = frappe.db.get_value("Batch", batch, gate.BATCH_AMB_FIELD)
		if amb:
			got = frappe.db.get_value("Batch AMB", amb, LEVEL_FIELD)
			level = str(got).strip() if got is not None else None
		cache[key] = (amb, level)
	return cache[key]


def _container(batch, cache):
	"""The Container (level 3) whose stock Batch this is, else None."""
	amb, level = _record(batch, cache)
	return amb if level == CONTAINER_LEVEL else None


def _is_batch_item(item, cache):
	key = ("batch item", item)
	if key not in cache:
		cache[key] = bool(frappe.db.get_value("Item", item, "has_batch_no"))
	return cache[key]


def _who(batch, cache):
	"""How a sentence names what a Batch is: its Container, else the Batch and its lot record."""
	amb, level = _record(batch, cache)
	if level == CONTAINER_LEVEL:
		return _("Container {0}").format(amb)
	if amb:
		return _("Batch {0} (lot record {1})").format(batch, amb)
	return _("Batch {0}").format(batch)


def _target(t):
	return t or _("no warehouse (the stock is consumed or issued)")


def _setting(value):
	return value or _("(not set in Warehouse Quality Settings)")


# ---------------------------------------------------------------- G1


def _g1_sentence(container, rcv, t, state, certificate, cfg):
	if t and t == cfg.qc_hold_warehouse:
		if state == REJECTED:
			return _(
				"Container {0} cannot leave {1} for {2}: its Receipt certificate {3} has a check Not OK; it may only go to {4}."
			).format(container, rcv, t, certificate, _setting(cfg.powder_rejected_warehouse))
		return _(
			"Container {0} cannot leave {1} for {2}: it has no approved Receipt certificate with every check OK."
		).format(container, rcv, t)
	if t and t == cfg.powder_rejected_warehouse:
		if state == RECEIVABLE:
			return _(
				"Container {0} cannot leave {1} for {2}: its Receipt certificate {3} has every check OK; it may only go to {4}."
			).format(container, rcv, t, certificate, _setting(cfg.qc_hold_warehouse))
		return _(
			"Container {0} cannot leave {1} for {2}: it has no approved Receipt certificate with a check Not OK."
		).format(container, rcv, t)
	return _(
		"Container {0} cannot leave {1} for {2}: it may only go to {3} with an approved Receipt certificate with every check OK, or to {4} with one that has a check Not OK."
	).format(
		container, rcv, _target(t), _setting(cfg.qc_hold_warehouse), _setting(cfg.powder_rejected_warehouse)
	)


def _g1(doc, rows, cfg, cache, out):
	rcv = cfg.powder_receiving_warehouse
	if not rcv:
		return False
	if gate.split_repack(doc, rows, rcv):
		return True  # F.7's split (flagged by the lot app's server code): the stock stays in Powder Receiving
	moves = []  # (container, target), in row order
	for row in rows:
		s, t = row.get("s_warehouse"), row.get("t_warehouse")
		if s != rcv or t == rcv:
			continue
		batches = gate.row_batches(row)
		if not batches:
			if _is_batch_item(row.get("item_code"), cache):
				out.append(
					_(
						"Row {0} takes {1} out of {2} without naming a Batch: name the stock Batch of its Container."
					).format(row.get("idx"), row.get("item_code"), rcv)
				)
			continue
		for batch, _qty in batches:
			container = _container(batch, cache)
			if not container:
				out.append(
					_(
						"{0} cannot leave {1}: it is not the stock Batch of a Container, and only a Container with an approved Receipt certificate may leave it."
					).format(_who(batch, cache), rcv)
				)
				continue
			if (container, t) not in moves:
				moves.append((container, t))
	if not moves:
		return True
	reader = _late(RECEIPT_STATES)
	if reader is None:
		for container in dict.fromkeys(c for c, _t in moves):
			out.append(
				_(
					"Container {0} cannot leave {1}: the certificates app cannot be asked for its Receipt certificate, so the move is refused."
				).format(container, rcv)
			)
		return True
	states = reader(list(dict.fromkeys(c for c, _t in moves))) or {}
	for container, t in moves:
		st = states.get(container) or {}
		state = st.get("state") if st.get("state") in (RECEIVABLE, REJECTED) else PENDING
		if t and t == cfg.qc_hold_warehouse and state == RECEIVABLE:
			continue
		if t and t == cfg.powder_rejected_warehouse and state == REJECTED:
			continue
		out.append(_g1_sentence(container, rcv, t, state, st.get("certificate"), cfg))
	return True


# ---------------------------------------------------------------- G2


def _g2(doc, rows, cfg, cache, out):
	rej = cfg.powder_rejected_warehouse
	if not rej:
		return False
	if REJECTED_ROLE in frappe.get_roles():
		return True
	for row in rows:
		s, t = row.get("s_warehouse"), row.get("t_warehouse")
		if s != rej or t == rej:
			continue
		what = [_who(b, cache) for b, _q in gate.row_batches(row)] or [row.get("item_code")]
		out.append(
			_("Only a Quality Manager may take stock out of {0}: row {1} moves {2} to {3}.").format(
				rej, row.get("idx"), ", ".join(what), _target(t)
			)
		)
	return True


# ---------------------------------------------------------------- G3


def _not_released_by_analysis(amb, cache):
	"""None when the lot record's Passed comes from a certificate that is not a Receipt certificate; else the reason,
	as the end of a sentence."""
	meta = frappe.get_meta("Batch AMB")
	if not all(meta.has_field(f) for f in RELEASE_FIELDS):
		return _("this site's lot record does not say which certificate released it")
	r = frappe.db.get_value("Batch AMB", amb, list(RELEASE_FIELDS), as_dict=True) or {}
	source = r.get("status_source") or ""
	if source not in RELEASE_SOURCES:
		return _("its Passed status does not come from a certificate (source: {0})").format(
			source or _("empty")
		)
	dt, name = r.get("released_by_doctype"), r.get("released_by")
	if dt not in CERTIFICATE_DOCTYPES or not name:
		return _("its Passed status names no certificate")
	spec_type = _late(SPECIFICATION_TYPE)
	if spec_type is None:
		return _(
			"the certificates app cannot be asked for the type of {0} {1}, so its release is not accepted"
		).format(dt, name)
	key = ("certificate", dt, name)
	if key not in cache:
		cache[key] = frappe.db.get_value(dt, name, ["name", "linked_tds"], as_dict=True)
	cert = cache[key]
	if not cert:
		return _("it names {0} {1}, which does not exist").format(dt, name)
	if spec_type(cert.get("linked_tds")) == RECEIPT:
		return _("it is released by {0} {1}, a Receipt certificate, which never releases a lot").format(
			dt, name
		)
	return None


def _g3(doc, rows, cfg, cache, out):
	qc = cfg.qc_hold_warehouse
	if (
		not qc
		or not cfg.powder_laboratory_pairs
		or not doc.get("work_order")
		or _purpose(doc) not in LAB_PURPOSES
	):
		return False
	if not pr.laboratory_pair(doc.get("work_order"), cfg):
		return False
	wo, amb_cache = doc.get("work_order"), cache.setdefault(("amb cache",), {})
	for row in rows:
		if row.get("s_warehouse") != qc:
			continue
		batches = gate.row_batches(row)
		if not batches:
			if _is_batch_item(row.get("item_code"), cache):
				out.append(
					_(
						"Row {0} takes {1} from {2} into Laboratory Work Order {3} without naming a Batch."
					).format(row.get("idx"), row.get("item_code"), qc, wo)
				)
			continue
		for batch, _qty in batches:
			ok, why, _status = gate.batch_verdict(batch, amb_cache)
			if ok:
				why = _not_released_by_analysis(_record(batch, cache)[0], cache)
				if not why:
					continue
			out.append(
				_(
					"{0} cannot go from {1} into Laboratory Work Order {2}: {3}; it needs an approved Analysis certificate that sets its lot Passed."
				).format(_who(batch, cache), qc, wo, why)
			)
	return True


# ---------------------------------------------------------------- G3 output (F.5)


def _g3_output(doc, rows, cfg, cache, out):
	sfg = cfg.sfg_powder_warehouse
	if (
		not sfg
		or not cfg.powder_laboratory_pairs
		or not doc.get("work_order")
		or _purpose(doc) != "Manufacture"
	):
		return False
	wo = doc.get("work_order")
	pair = pr.laboratory_pair(wo, cfg)
	if not pair:
		return False
	item = pair.get("laboratory_item")
	for row in rows:
		if row.get("item_code") != item:
			continue
		if not (row.get("is_finished_item") or not row.get("s_warehouse")):
			continue
		t = row.get("t_warehouse")
		if t != sfg:
			out.append(
				_(
					"Row {0} puts laboratory item {1} of Laboratory Work Order {2} into {3}: a Laboratory Work Order's output must go to {4}."
				).format(row.get("idx"), item, wo, _target(t), sfg)
			)
	return True


# ---------------------------------------------------------------- G4


def _g4(doc, rows, cfg, cache, out):
	rcv = cfg.powder_receiving_warehouse
	if (
		not rcv
		or not cfg.powder_laboratory_pairs
		or not doc.get("work_order")
		or _purpose(doc) != "Manufacture"
	):
		return False
	wo = doc.get("work_order")
	item = frappe.db.get_value("Work Order", wo, "production_item")
	if not pr.is_powder_item(item, cfg):
		return False
	for row in rows:
		finished = row.get("is_finished_item") or (
			row.get("item_code") == item and not row.get("s_warehouse")
		)
		if not finished or row.get("item_code") != item:
			continue
		t = row.get("t_warehouse")
		if t != rcv:
			out.append(
				_(
					"Row {0} puts powder item {1} of Dry Work Order {2} into {3}: a Dry Work Order's powder must go to {4}."
				).format(row.get("idx"), item, wo, _target(t), rcv)
			)
			continue
		batches = gate.row_batches(row)
		if not batches:
			if _is_batch_item(item, cache):
				out.append(
					_(
						"Row {0} of Dry Work Order {1} names no Batch for powder item {2}: name the stock Batch of the Container it fills."
					).format(row.get("idx"), wo, item)
				)
			continue
		for batch, _qty in batches:
			if not _container(batch, cache):
				out.append(
					_(
						"Row {0} of Dry Work Order {1} puts {2} into {3}, but it is not the stock Batch of a Container: name the stock Batch of the Container it fills."
					).format(row.get("idx"), wo, _who(batch, cache), rcv)
				)
	return True


GATES = (("G1", _g1), ("G2", _g2), ("G3", _g3), ("G3 output", _g3_output), ("G4", _g4))


def check_powder_gates(doc, method=None):
	"""Stock Entry hook: `before_submit`, and `on_submit` only when `ignore_validate` skipped `before_submit`.
	Returns {"judged": [gates that applied], "refused": [sentences]} (None when not run), so a test can see that a
	gate really judged. One sentence per refusal; all of them in one message."""
	if method not in ("before_submit", "on_submit"):
		return None
	if method == "on_submit" and not doc.flags.ignore_validate:
		return None  # before_submit already ran
	cfg = pr.settings()
	rows = gate.effective_rows(doc)
	cache, out, judged = {}, [], []
	for name, fn in GATES:
		if fn(doc, rows, cfg, cache, out):
			judged.append(name)
	out = list(dict.fromkeys(out))
	if out:
		frappe.throw("<br>".join(escape_html(s) for s in out), title=_("Powder receipt"))
	return {"judged": judged, "refused": out}


# ---------------------------------------------------------------- G2 at a cancel


def check_rejected_cancel(doc, method=None):
	"""Stock Entry hook, G2 at a cancel (review finding 4): cancelling an entry whose row put stock INTO Powder
	Rejected (target Powder Rejected, source anything else or none) takes that stock out of Powder Rejected again, so
	it needs Quality Manager as G2 does at submit. The QC hold gate's cancel line does not see it when the row came
	from another hold warehouse (Powder Receiving): both carry the hold flag. `before_cancel`, and `on_cancel` only
	when `ignore_validate` skipped `before_cancel` (Frappe 16.17.5 `run_before_save_methods`). The submitted rows are
	judged as stored, as the QC hold gate's cancel line does. Inert while Powder Rejected is not set.
	Returns {"judged": bool, "refused": [sentences]} (None when not run)."""
	if method not in ("before_cancel", "on_cancel"):
		return None
	if method == "on_cancel" and not doc.flags.ignore_validate:
		return None  # before_cancel already ran
	rej = pr.settings().powder_rejected_warehouse
	if not rej:
		return {"judged": False, "refused": []}
	if REJECTED_ROLE in frappe.get_roles():
		return {"judged": True, "refused": []}
	cache, out = {}, []
	for row in doc.get("items") or []:
		if row.get("t_warehouse") != rej or row.get("s_warehouse") == rej:
			continue
		what = [_who(b, cache) for b, _q in gate.row_batches(row)] or [row.get("item_code")]
		out.append(
			_(
				"Only a Quality Manager may cancel this entry: row {0} put {1} into {2}, and cancelling takes it out of {2} again."
			).format(row.get("idx"), ", ".join(what), rej)
		)
	out = list(dict.fromkeys(out))
	if out:
		frappe.throw("<br>".join(escape_html(s) for s in out), title=_("Powder receipt"))
	return {"judged": True, "refused": out}


# ---------------------------------------------------------------- G4 on the Work Order


def fill_dry_target(doc, method=None):
	"""Work Order `before_validate`: a Dry Work Order with NO target warehouse gets Powder Receiving. A target that
	is set is never changed (`check_dry_target` judges it). Returns the warehouse it set, else None."""
	cfg = pr.settings()
	rcv = cfg.powder_receiving_warehouse
	if not rcv or doc.get("fg_warehouse") or not pr.is_powder_item(doc.get("production_item"), cfg):
		return None
	doc.fg_warehouse = rcv
	return rcv


def check_dry_target(doc, method=None):
	"""Work Order `validate`: a Dry Work Order's target warehouse must be Powder Receiving (decision 480). Refused,
	never overwritten: the form fills the target from defaults, so a silent default would replace a value a person
	chose. Returns True when judged and allowed, None when the rule does not apply."""
	cfg = pr.settings()
	rcv = cfg.powder_receiving_warehouse
	item = doc.get("production_item")
	if not rcv or not pr.is_powder_item(item, cfg):
		return None
	if doc.get("fg_warehouse") != rcv:
		frappe.throw(
			_(
				"Work Order {0} makes powder item {1}, so it is a Dry Work Order: its target warehouse must be {2}, not {3}."
			).format(doc.get("name") or _("(new)"), item, rcv, doc.get("fg_warehouse") or _("empty")),
			title=_("Powder receipt"),
		)
	return True


# ---------------------------------------------------------------- G3 output on the Work Order


def _laboratory_item(doc, cfg):
	"""The laboratory item when the Work Order being saved is a Laboratory Work Order (its own production item and
	BOM, `powder_receipt.laboratory_pair_of`), else None."""
	pair = pr.laboratory_pair_of(doc.get("production_item"), doc.get("bom_no"), cfg)
	return pair.get("laboratory_item") if pair else None


def fill_laboratory_target(doc, method=None):
	"""Work Order `before_validate`: a Laboratory Work Order with NO target warehouse gets the SFG powder warehouse
	(before ERPNext's company default fills it). A target that is set is never changed (`check_laboratory_target`
	judges it). Returns the warehouse it set, else None."""
	cfg = pr.settings()
	sfg = cfg.sfg_powder_warehouse
	if not sfg or doc.get("fg_warehouse") or not _laboratory_item(doc, cfg):
		return None
	doc.fg_warehouse = sfg
	return sfg


def check_laboratory_target(doc, method=None):
	"""Work Order `validate`: a Laboratory Work Order's target warehouse must be the SFG powder warehouse (F.5,
	review finding 7). Refused, never overwritten, as G4 does for a Dry Work Order. Returns True when judged and
	allowed, None when the rule does not apply."""
	cfg = pr.settings()
	sfg = cfg.sfg_powder_warehouse
	if not sfg:
		return None
	item = _laboratory_item(doc, cfg)
	if not item:
		return None
	if doc.get("fg_warehouse") != sfg:
		frappe.throw(
			_(
				"Work Order {0} makes laboratory item {1} from a powder item, so it is a Laboratory Work Order: its target warehouse must be {2}, not {3}."
			).format(doc.get("name") or _("(new)"), item, sfg, doc.get("fg_warehouse") or _("empty")),
			title=_("Powder receipt"),
		)
	return True
