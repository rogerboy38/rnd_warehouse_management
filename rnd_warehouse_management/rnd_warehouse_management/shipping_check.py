"""Shipping check (TASKS-406; Hugh's decisions 295, 297, 298, 323; VM3's F9).

A Delivery Note, and a Sales Invoice that updates stock, is refused at submit when one of the lots it ships fails
one of three checks, each with its own message:

  1. the lot is RELEASED: its Batch AMB `quality_status` is Passed and no record on the way up `parent_batch_amb` is
     on a hand hold ("Hold action", decision 323; loop guard as in the QC hold gate). This is the QC hold gate's own
     verdict (`qc_hold_gate.batch_verdict`), reused as it is;
  2. a COA AMB of the lot is in state Certificate Shared (submitted, docstatus 1) with result Pass. "Of the lot"
     walks up (decision 297): a certificate on a lot covers its sub-lots and containers. The certificate that counts
     is that of the NEAREST record on the way up that has a certificate IN FORCE (decision 388), and a certificate is
     in force only as the certificates app itself decides for a release (decision 395): its
     `amb_w_tds.certificate_rules.standing_certificates`, called late-bound (state, docstatus, a result that maps to
     a lot status, and the two-person record: approved by a recorded person other than its recorded filler). A
     certificate shared before that record existed does not count. Where amb_w_tds is not installed, check 2
     refuses;
  3. the document's customer is on that certificate's customers list (`custom_coa_customers`, rows of Customer
     Item, field `customer`). When several shared Pass certificates stand on that record, one that lists the
     customer is enough (for ruling).

Rows judged: every row of `items` and of `packed_items` (the stock rows of a product bundle; for ruling) that names a
lot (its `batch_no`, or the batches of its Serial and Batch Bundle). As in the QC hold gate (decision 69), it fails
closed: a lot whose Batch links no Batch AMB is refused (check 1), and a row of a batch-tracked item that names no lot
is refused (ERPNext would pick the lot itself while posting, after this hook). A row of an item that is not batch-
tracked is not judged. A return (`is_return`) and a Sales Invoice without `update_stock` are not judged: no stock
leaves. A row out of a warehouse flagged QC hold is judged by the same three checks, no more (for ruling).

Switch (for ruling): the site config key `amb_shipping_check` (`bench --site <site> set-config amb_shipping_check 1`).
Off (absent, 0) by default, so installing the code changes nothing until it is turned on; no DocType, Custom Field,
fixture or migrate.

Override: the QC hold gate's role `QC Hold Override` (decisions 69, 301, 304; no new role). An override leaves the
same record as the Stock Entry gate: ONE Info Comment on the document, written at `on_submit` (`qc_hold_gate._record`).

WHERE: as the Stock Entry gate, `before_validate` when the action is submit (Frappe 16.17.5 runs it even under
`ignore_validate`) and again at `on_submit` (second line, after the ledger). Cancel is not judged: it brings stock
back.
"""

import frappe
from frappe import _
from frappe.utils import cint

from rnd_warehouse_management.rnd_warehouse_management import qc_hold_gate as gate

SWITCH = "amb_shipping_check"
CERTIFICATE = "COA AMB"
CERTIFICATE_STATE_FIELD = "workflow_state_1"
# the workflow state field of each certificate type (amb_w_tds certificate_rules.STATE_FIELD), read for the message
STATE_FIELDS = {CERTIFICATE: CERTIFICATE_STATE_FIELD, "COA AMB2": "workflow_state"}
SHARED = "Certificate Shared"
CUSTOMERS_TABLE = "custom_coa_customers"
CUSTOMER_ROW = "Customer Item"
SHIPPING_DOCTYPES = ("Delivery Note", "Sales Invoice")
ROW_TABLES = ("items", "packed_items")
# the names of the three checks; translated where a message is built (a module-level `_()` needs a site)
CHECKS = {
	1: "released",
	2: "a COA AMB of the lot is Certificate Shared",
	3: "the customer is on the certificate's customers list",
}


def is_on():
	return bool(cint(frappe.conf.get(SWITCH)))


def ships_stock(doc):
	"""True when the document takes stock out: a Delivery Note, or a Sales Invoice with `update_stock`; not a return."""
	if cint(doc.get("is_return")):
		return False
	if doc.get("doctype") == "Sales Invoice":
		return bool(cint(doc.get("update_stock")))
	return doc.get("doctype") == "Delivery Note"


def _chain(amb, cache):
	"""The names on the walk up from `amb`, `amb` first. With `status_source` the QC hold gate's walk (it has already
	passed check 1); without it (a site whose Batch AMB has no hand hold) but with `parent_batch_amb`, its own walk
	of that field alone, with the same loop guard (TASKS-406 review, finding 1); with neither, the one record."""
	has_source, has_parent = gate._amb_fields(cache)
	if has_source:
		rows, _held, _missing = gate.walk_up(amb, cache)
		return list(rows) or [amb]
	if not has_parent:
		return [amb]
	names, name = [], amb
	while name and name not in names:
		names.append(name)
		name = frappe.db.get_value("Batch AMB", name, gate.PARENT_FIELD)
	return names


PASS = "Pass"
TDS_APP = "amb_w_tds"
# decision 395: the certificates app's own rule for a certificate in force (amb_w_tds/certificate_rules.py,
# `standing_certificates(lot, doctype, name)`: "EVERY other certificate of the same lot record that still stands";
# with doctype and name None, every one). Looked up when called, never imported at module load: this app installs
# without amb_w_tds, and check 2 then refuses. TASKS-482d ruling 4: the call in _standing_rule names it as a literal;
# the tests check the two agree.
STANDING_RULE = "amb_w_tds.certificate_rules.standing_certificates"


def _tds_installed():
	return TDS_APP in frappe.get_installed_apps()


def _standing_rule():
	"""The certificates app's rule, or None when that app is not installed or does not provide it."""
	if not _tds_installed():
		return None
	try:
		return frappe.get_attr("amb_w_tds.certificate_rules.standing_certificates")
	except (ImportError, AttributeError):
		return None


def governing_certificates(names):
	"""(record, [certificate rows]) of the NEAREST record of `names` (in walk order) with a certificate in force, by
	the certificates app's own rule (decision 395); (None, []) when none is; None when that rule cannot be reached.
	Each row: {"doctype", "name", "result", "state", "docstatus"}; the state and docstatus of a COA AMB are read
	here, for check 2."""
	rule = _standing_rule()
	if rule is None:
		return None
	for name in names:
		standing = rule(name, None, None)
		if not standing:
			continue
		rows = []
		for c in standing:
			state, docstatus = None, None
			field = STATE_FIELDS.get(c.get("doctype"))
			if field:
				got = frappe.db.get_value(c["doctype"], c["name"], [field, "docstatus"], as_dict=True) or {}
				state, docstatus = got.get(field), got.get("docstatus")
			rows.append(dict(c, state=state, docstatus=docstatus))
		return name, rows
	return None, []


def listed_customers(certificate):
	return {
		r["customer"]
		for r in frappe.get_all(
			CUSTOMER_ROW,
			filters={"parenttype": CERTIFICATE, "parent": certificate, "parentfield": CUSTOMERS_TABLE},
			fields=["customer"],
		)
		if r.get("customer")
	}


def lot_verdict(batch, customer, cache):
	"""(check, why, status, record): check None when the lot passes all three, else the number of the first that
	fails. `record` is the lot record the Batch links (None when it links none)."""
	ok, why, status = gate.batch_verdict(batch, cache)
	amb = frappe.db.get_value("Batch", batch, gate.BATCH_AMB_FIELD) if frappe.get_meta("Batch").has_field(
		gate.BATCH_AMB_FIELD
	) else None
	if not ok:
		return 1, why, status, amb
	names = _chain(amb, cache)
	governing = governing_certificates(names)
	if governing is None:
		# TASKS-500 A6 (REPLY-482d point 3): say which of the two it is; both refuse, as before
		if _tds_installed():
			return (
				2,
				_("the certificates app (amb_w_tds) is installed but does not provide its certificate rule ({0}): no certificate can be judged").format(STANDING_RULE),
				"no certificate rule",
				amb,
			)
		return 2, _("the certificates app (amb_w_tds) is not installed: no certificate can be judged"), "no certificates app", amb
	record, standing = governing
	if not record:
		return (
			2,
			_("no certificate of lot record {0} or of a record above it is in force (a {1} COA AMB, approved by a person other than the one who filled it)").format(amb, SHARED),
			"no shared certificate",
			amb,
		)
	certificates = [
		c["name"]
		for c in standing
		if c.get("doctype") == CERTIFICATE
		and c.get("state") == SHARED
		and int(c.get("docstatus") or 0) == 1
		and c.get("result") == PASS
	]
	if not certificates:
		return (
			2,
			_(
				"the certificate in force on lot record {0}, the nearest record with one, is not a {1} COA AMB with result {2}: {3}"
			).format(
				record,
				SHARED,
				PASS,
				", ".join(f"{c.get('doctype')} {c['name']} ({c.get('state') or '-'}, {c.get('result') or '-'})" for c in standing),
			),
			"no shared Pass certificate",
			amb,
		)
	for name in certificates:
		if customer and customer in listed_customers(name):
			return None, "", status, amb
	return (
		3,
		_("customer {0} is not on the customers list of {1}").format(
			customer or _("(none)"), ", ".join(f"{CERTIFICATE} {n}" for n in certificates)
		),
		"customer not listed",
		amb,
	)


def refusals(doc):
	"""[(label, warehouse, why, status, qty)] per lot that fails, in the QC hold gate's record shape (label names the
	row, the Batch, the record and the check)."""
	customer = doc.get("customer")
	cache, out, seen = {}, [], {}
	# a packed row with no warehouse posts from its parent row's (ERPNext `get_item_list`; review finding 7)
	parent_wh = {r.get("name"): r.get("warehouse") for r in doc.get("items") or []}
	for table in ROW_TABLES:
		for row in doc.get(table) or []:
			wh = row.get("warehouse") or parent_wh.get(row.get("parent_detail_docname"))
			where = _("row {0} of {1}").format(row.get("idx") or "?", table)
			batches = gate.row_batches(row)
			if not batches:
				if frappe.db.get_value("Item", row.get("item_code"), "has_batch_no"):
					out.append(
						(
							_("{0}: item {1}, no lot named").format(where, row.get("item_code")),
							wh,
							_("check 1 ({0}): no lot is named on the row").format(_(CHECKS[1])),
							"no lot named",
							abs(row.get("qty") or 0),
						)
					)
				continue
			for batch, qty in batches:
				if batch not in seen:
					seen[batch] = lot_verdict(batch, customer, cache)
				check, why, status, amb = seen[batch]
				if check is None:
					continue
				out.append(
					(
						_("{0}: Batch {1}, lot record {2}").format(where, batch, amb or _("none")),
						wh,
						_("check {0} ({1}): {2}").format(check, _(CHECKS[check]), why),
						status,
						qty,
					)
				)
	return out


_METHODS = ("before_validate", "on_submit")


def check_shipping(doc, method=None):
	"""doc_events hook for Delivery Note and Sales Invoice. Returns {"judged", "refused", "overridden"} (None when the
	method is not one of the two, or a plain save), so a test can see that the check really judged."""
	if method not in _METHODS:
		return None
	if method == "before_validate" and getattr(doc, "_action", None) != "submit":
		return None
	if not is_on():
		return {"judged": False, "why": "switch off", "refused": [], "overridden": False}
	if not ships_stock(doc):
		return {"judged": False, "why": "no stock leaves", "refused": [], "overridden": False}
	bad = refusals(doc)
	result = {"judged": True, "refused": [b[0] for b in bad], "overridden": False}
	if not bad:
		return result
	if gate.OVERRIDE_ROLE in frappe.get_roles():
		gate._record(doc, "submit", bad, method)
		result["overridden"] = True
		return result
	# TASKS-414 A.3: the desk dialog renders the message as HTML, where "\n" is no line break: one failing lot per
	# line as an HTML list, each line escaped (a Batch or record name is data)
	esc = frappe.utils.escape_html
	lines = "".join(f"<li>{esc(label)}: {esc(why)}</li>" for label, _w, why, _s, _q in bad)
	frappe.throw(
		esc(
			_(
				"This {0} ships lots that are not released for shipping. A lot ships only when it is released, a COA AMB of it is Certificate Shared, and the customer is on that certificate's customers list:"
			).format(_(doc.get("doctype") or "document"))
		)
		+ f"<ul>{lines}</ul>",
		title=_("Shipping check"),
	)
