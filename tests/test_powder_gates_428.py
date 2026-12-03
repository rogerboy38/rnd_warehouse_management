"""TASKS-428 F.4, DB-free: the powder receipt's stock gates G1-G4 (powder_gates.py) and the QC hold gate's Repack
exemption (F.7's split). The certificates app's `receipt_states` and `specification_type` are stubbed. Every allowed
case also asserts the gates' verdict (which gate judged), so a test fails when a gate's body is removed or unhooked,
and is paired with the same entry refused when one thing changes."""

import ast
import importlib
import os
import sys
import types
import unittest
from unittest import mock

import frappe as real_frappe

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)

from rnd_warehouse_management.rnd_warehouse_management import powder_gates as pg  # noqa: E402
from rnd_warehouse_management.rnd_warehouse_management import powder_receipt as pr  # noqa: E402
from rnd_warehouse_management.rnd_warehouse_management import qc_hold_gate as g  # noqa: E402

hooks = importlib.import_module("rnd_warehouse_management.hooks")

RCV, REJ, QC6, SFG, WIP, STORES = "RCV", "REJ", "QC6", "SFG", "WIP", "STORES"
POWDER, LAB, MIX = "P0303", "A0303", "MIX-1"
SETTINGS = {
	"powder_receiving_warehouse": RCV,
	"powder_rejected_warehouse": REJ,
	"qc_hold_warehouse": QC6,
	"sfg_powder_warehouse": SFG,
	"kg_per_cunete": 25,
}
PAIRS = [
	{
		"powder_item": POWDER,
		"laboratory_item": LAB,
		"idx": 1,
		"parent": pr.SETTINGS_DOCTYPE,
		"parenttype": pr.SETTINGS_DOCTYPE,
		"parentfield": pr.PAIRS_FIELD,
	}
]


class Refused(Exception):
	pass


class Flags(dict):
	def __init__(self, ignore_validate=False):
		super().__init__()
		self.ignore_validate = ignore_validate


class Doc(dict):
	def __init__(
		self,
		rows,
		purpose="Material Transfer",
		work_order=None,
		ignore_validate=False,
		action="submit",
		**more,
	):
		super().__init__(items=rows, purpose=purpose, work_order=work_order, **more)
		self._action = action
		self.name = "SE-1"
		self.flags = Flags(ignore_validate)
		self.add_comment = mock.MagicMock()

	def split(self, container="C2"):
		"""The lot app's server code flags its split's Repack (powder_lots._repack)."""
		self.flags[g.SPLIT_FLAG] = container
		return self


def row(s=None, t=None, batch=None, item=POWDER, qty=25, idx=1, bundle=None, finished=0):
	return {
		"idx": idx,
		"item_code": item,
		"s_warehouse": s,
		"t_warehouse": t,
		"batch_no": batch,
		"qty": qty,
		"serial_and_batch_bundle": bundle,
		"is_finished_item": finished,
	}


class Site:
	"""The sandbox's data in memory. Containers are level-3 Batch AMB records; each has one stock Batch B-<name>."""

	def __init__(
		self, settings=None, pairs=None, roles=("Stock User",), tds=True, states=None, spec_types=None
	):
		self.settings = dict(SETTINGS) if settings is None else settings
		self.pairs = PAIRS if pairs is None else pairs
		self.roles, self.tds = roles, tds
		self.states = {} if states is None else states  # container -> (state, certificate)
		self.spec_types = {} if spec_types is None else spec_types  # specification -> "Receipt" | "Analysis"
		self.amb_of, self.lots, self.certs, self.bundles = {}, {}, {}, {}
		self.hold = {RCV, REJ, QC6}
		self.batch_items = {POWDER, LAB}
		self.work_orders = {
			"WO-DRY": {"production_item": POWDER, "bom_no": "BOM-DRY"},
			"WO-LAB": {"production_item": LAB, "bom_no": "BOM-LAB"},
			"WO-MIX": {"production_item": MIX, "bom_no": "BOM-MIX"},
		}
		self.bom_items = {("BOM-LAB", POWDER), ("BOM-MIX", LAB)}
		self.state_calls = []

	def lot(self, name, level="3", status="Pending", parent=None, source="", released=(None, None)):
		self.lots[name] = {
			"custom_batch_level": level,
			"quality_status": status,
			"parent_batch_amb": parent,
			"status_source": source,
			"released_by_doctype": released[0],
			"released_by": released[1],
		}
		self.amb_of["B-" + name] = name
		return self

	def released(self, name, cert="CERT-A", doctype="COA AMB2", spec="SPEC-AN", source="Inherited"):
		"""The record (and the Lot above it) Passed by a certificate on `spec`."""
		self.lots[name].update(
			quality_status="Passed", status_source=source, released_by_doctype=doctype, released_by=cert
		)
		self.certs[(doctype, cert)] = {"name": cert, "linked_tds": spec}
		return self

	def frappe(self):
		f = mock.MagicMock()
		f._dict = real_frappe._dict
		f.db.get_singles_dict.side_effect = lambda dt, *a, **k: real_frappe._dict(self.settings)

		def exists(dt, name=None, *a, **k):
			if dt == "DocType":
				return name in (pr.PAIR_DOCTYPE, "Batch AMB")
			if dt == "BOM Item":
				return (name["parent"], name["item_code"]) in self.bom_items
			raise AssertionError(dt)

		f.db.exists.side_effect = exists

		def get_all(dt, filters=None, fields=None, order_by=None, **k):
			if dt == pr.PAIR_DOCTYPE:
				return [real_frappe._dict({fn: p.get(fn) for fn in fields}) for p in self.pairs]
			if dt == "Serial and Batch Entry":
				return [
					real_frappe._dict(batch_no=b, qty=q) for b, q in self.bundles.get(filters["parent"], [])
				]
			raise AssertionError(dt)

		f.get_all.side_effect = get_all

		def get_value(dt, name, field=None, as_dict=False, **k):
			if dt == "Warehouse":
				return 1 if name in self.hold else 0
			if dt == "Item":
				return 1 if name in self.batch_items else 0
			if dt == "Batch":
				return self.amb_of.get(name)
			if dt == "Work Order":
				wo = self.work_orders.get(name)
				if wo is None:
					return None
				return (
					real_frappe._dict({fn: wo.get(fn) for fn in field})
					if isinstance(field, list)
					else wo.get(field)
				)
			if dt == "Batch AMB":
				r = self.lots.get(name)
				if r is None:
					return None
				return (
					real_frappe._dict({fn: r.get(fn) for fn in field})
					if isinstance(field, (list, tuple))
					else r.get(field)
				)
			if dt in ("COA AMB", "COA AMB2"):
				c = self.certs.get((dt, name))
				return real_frappe._dict({fn: c.get(fn) for fn in field}) if c else None
			raise AssertionError(dt)

		f.db.get_value.side_effect = get_value
		meta = mock.MagicMock()
		meta.has_field.return_value = True
		f.get_meta.return_value = meta
		f.get_roles.return_value = list(self.roles)
		f.get_installed_apps.return_value = ["frappe", "erpnext", "amb_w_spc"] + (
			["amb_w_tds"] if self.tds else []
		)

		def receipt_states(names):
			self.state_calls.append(list(names))
			out = {}
			for n in names:
				state, cert = self.states.get(n, ("pending", None))
				out[n] = {"state": state, "certificate": cert}
			return out

		def specification_type(spec):
			return "Receipt" if self.spec_types.get(spec) == "Receipt" else "Analysis"

		readers = {pg.RECEIPT_STATES: receipt_states, pg.SPECIFICATION_TYPE: specification_type}

		def get_attr(path):
			if path not in readers:
				raise AttributeError(path)
			return readers[path]

		f.get_attr.side_effect = get_attr
		f.session.user = "u@x"
		f.utils.flt = float
		f.throw.side_effect = lambda msg, *a, **k: (_ for _ in ()).throw(Refused(msg))
		return f


def patched(site):
	f = site.frappe()
	ident = lambda s: s  # noqa: E731
	return f, [mock.patch.object(m, "frappe", f) for m in (pg, pr, g)] + [
		mock.patch.object(m, "_", ident) for m in (pg, pr, g)
	]


def run_gates(site, doc, method="before_submit"):
	"""-> (verdict or None, refusal text or None)"""
	f, patches = patched(site)
	for p in patches:
		p.start()
	try:
		return pg.check_powder_gates(doc, method), None
	except Refused as e:
		return None, str(e)
	finally:
		for p in patches:
			p.stop()


def payload_document(payload):
	"""A real Frappe 16.17.5 Document built from a client payload, with no site: only the child-table and
	column set-up (which read the DocType's meta) are skipped. `BaseDocument.update` is the real one."""
	from frappe.model.document import Document

	class PayloadDoc(Document):
		_table_fieldnames = ()

		def init_child_tables(self):
			pass

		def init_valid_columns(self):
			pass

	doc = PayloadDoc(payload)
	doc._action = "submit"
	return doc


class Case(unittest.TestCase):
	def allowed(self, site, doc, gate, method="before_submit"):
		v, refused = run_gates(site, doc, method)
		self.assertIsNone(refused, refused)
		self.assertIsNotNone(v, "the gates did not run")
		self.assertIn(gate, v["judged"])
		self.assertEqual(v["refused"], [])
		return v

	def refused(self, site, doc, *words, method="before_submit"):
		v, refused = run_gates(site, doc, method)
		self.assertIsNotNone(refused, "not refused")
		for w in words:
			self.assertIn(w, refused)
		return refused


def site_with_containers(**kw):
	s = Site(**kw)
	s.lot("LOT", level="1").lot("SUB", level="2", parent="LOT")
	for c in ("C1", "C2", "C3"):
		s.lot(c, parent="SUB")
	return s


class TestG1(Case):
	def test_receivable_container_goes_to_qc006_and_nowhere_else(self):
		s = site_with_containers(states={"C1": ("receivable", "RC-1")})
		self.allowed(s, Doc([row(RCV, QC6, "B-C1")]), "G1")
		self.assertEqual(s.state_calls, [["C1"]])
		self.refused(s, Doc([row(RCV, REJ, "B-C1")]), "C1", "RC-1", "every check OK", QC6)
		self.refused(s, Doc([row(RCV, STORES, "B-C1")]), "C1", STORES, QC6, REJ)

	def test_rejected_container_goes_to_powder_rejected_only(self):
		s = site_with_containers(states={"C3": ("rejected", "RC-3")})
		self.allowed(s, Doc([row(RCV, REJ, "B-C3")]), "G1")
		self.refused(s, Doc([row(RCV, QC6, "B-C3")]), "C3", "RC-3", "Not OK", REJ)

	def test_pending_container_goes_nowhere_naming_the_missing_certificate(self):
		s = site_with_containers()
		self.refused(
			s,
			Doc([row(RCV, QC6, "B-C2")]),
			"Container C2",
			"no approved Receipt certificate with every check OK",
		)
		self.refused(
			s,
			Doc([row(RCV, REJ, "B-C2")]),
			"Container C2",
			"no approved Receipt certificate with a check Not OK",
		)

	def test_an_unknown_state_is_pending(self):
		s = site_with_containers(states={"C1": ("approved", "RC-1")})
		self.refused(s, Doc([row(RCV, QC6, "B-C1")]), "no approved Receipt certificate")

	def test_consumption_or_issue_out_of_receiving_is_refused(self):
		s = site_with_containers(states={"C1": ("receivable", "RC-1")})
		self.refused(s, Doc([row(RCV, None, "B-C1")], purpose="Material Issue"), "C1", "no warehouse")
		self.refused(s, Doc([row(RCV, None, "B-C1")], purpose="Repack"), "C1")

	def test_a_batch_of_no_container_is_refused(self):
		s = site_with_containers(states={"SUB": ("receivable", "RC-S")})
		s.amb_of["B-FREE"] = None
		self.refused(
			s,
			Doc([row(RCV, QC6, "B-SUB")]),
			"Batch B-SUB (lot record SUB)",
			"not the stock Batch of a Container",
		)
		self.refused(s, Doc([row(RCV, QC6, "B-FREE")]), "Batch B-FREE", "not the stock Batch of a Container")

	def test_a_batch_item_row_without_a_batch_is_refused_a_non_batch_item_is_not_judged(self):
		s = site_with_containers()
		self.refused(s, Doc([row(RCV, QC6, None)]), "without naming a Batch")
		self.allowed(s, Doc([row(RCV, QC6, None, item="PALLET")]), "G1")

	def test_the_bundle_is_read_per_row(self):
		s = site_with_containers(states={"C1": ("receivable", "RC-1")})
		s.bundles["BUN-1"] = [("B-C1", 25), ("B-C2", 25)]
		self.refused(s, Doc([row(RCV, QC6, None, bundle="BUN-1")]), "Container C2")
		s.states["C2"] = ("receivable", "RC-2")
		self.allowed(s, Doc([row(RCV, QC6, None, bundle="BUN-1")]), "G1")
		self.assertEqual(sorted(s.state_calls[-1]), ["C1", "C2"])

	def test_without_the_certificates_app_every_move_out_is_refused(self):
		s = site_with_containers(states={"C1": ("receivable", "RC-1")}, tds=False)
		self.refused(s, Doc([row(RCV, QC6, "B-C1")]), "C1", "certificates app")

	def test_moves_that_do_not_leave_receiving_are_not_g1(self):
		s = site_with_containers()
		self.allowed(s, Doc([row(None, RCV, "B-C1")], purpose="Material Receipt"), "G1")
		self.allowed(s, Doc([row(RCV, RCV, "B-C1")]), "G1")
		self.allowed(s, Doc([row(STORES, QC6, "B-C1")]), "G1")
		self.assertEqual(s.state_calls, [])

	def test_the_flagged_split_repack_inside_receiving_is_exempt_and_only_it(self):
		s = site_with_containers()
		split = [row(RCV, None, "B-C2", idx=1), row(None, RCV, "B-C3", idx=2, finished=1)]
		self.allowed(s, Doc(split, purpose="Repack").split(), "G1")
		self.refused(
			s,
			Doc(
				[row(RCV, None, "B-C2", idx=1), row(None, QC6, "B-C3", idx=2, finished=1)], purpose="Repack"
			).split(),
			"C2",
		)
		self.refused(s, Doc(split, purpose="Material Transfer").split(), "C2")
		# more rows than one source row and one finished row: not the split
		self.refused(
			s, Doc([*split, row(RCV, None, "B-C1", idx=3)], purpose="Repack").split(), "Container C1"
		)
		self.refused(
			s,
			Doc([row(RCV, None, "B-C2", idx=1), row(RCV, None, "B-C1", idx=2)], purpose="Repack").split(),
			"Container C2",
		)

	def test_review_2_a_repack_inside_receiving_without_the_flag_is_judged(self):
		"""Review finding 2: Container C2's Batch (pending, or rejected) poured into receivable Container C1's Batch
		inside Receiving; then C1's Batch could go to QC-006 under C1's certificate. Without the lot app's flag the
		Repack is judged by G1 like any other entry: C2 cannot leave Receiving (its row has no target)."""
		for state in (("pending", None), ("rejected", "RC-2")):
			s = site_with_containers(states={"C1": ("receivable", "RC-1"), "C2": state})
			pour = [row(RCV, None, "B-C2", idx=1), row(None, RCV, "B-C1", idx=2, finished=1)]
			self.refused(s, Doc(pour, purpose="Repack"), "Container C2 cannot leave RCV")
			self.allowed(s, Doc(pour, purpose="Repack").split(), "G1")  # the same rows as the lot app's split

	def test_a_flag_sent_as_data_is_not_the_flag(self):
		"""Only `doc.flags` counts. A key "powder_split" in the document's data (what a client can send) is not it;
		and Frappe drops a "flags" key of a client payload (RESERVED_KEYWORDS), shown with a real Frappe Document."""
		s = site_with_containers()
		pour = [row(RCV, None, "B-C2", idx=1), row(None, RCV, "B-C1", idx=2, finished=1)]
		self.refused(s, Doc(pour, purpose="Repack", powder_split="C2"), "Container C2")
		doc = payload_document(
			{
				"doctype": "Stock Entry",
				"purpose": "Repack",
				"items": pour,
				"flags": {g.SPLIT_FLAG: "C2"},
				g.SPLIT_FLAG: "C2",
			}
		)
		self.assertEqual(doc.get(g.SPLIT_FLAG), "C2")  # the data key is on the document ...
		self.assertIsNone(g.split_flag(doc))  # ... the flag is not
		self.refused(s, doc, "Container C2")
		doc.update({"flags": {g.SPLIT_FLAG: "C2"}})
		doc.set("flags", {g.SPLIT_FLAG: "C2"})
		self.refused(s, doc, "Container C2")
		doc.flags[g.SPLIT_FLAG] = "C2"  # what only server code can do
		self.allowed(s, doc, "G1")

	def test_an_empty_flag_or_no_receiving_in_settings_is_not_the_split(self):
		s = site_with_containers()
		split = [row(RCV, None, "B-C2", idx=1), row(None, RCV, "B-C3", idx=2, finished=1)]
		self.refused(s, Doc(split, purpose="Repack").split(""), "Container C2")
		self.assertFalse(g.split_repack(Doc(split, purpose="Repack").split(), split, ""))
		self.assertFalse(g.split_repack(Doc(split, purpose="Repack").split(), split, QC6))

	def test_header_warehouses_are_resolved_as_erpnext_will(self):
		s = site_with_containers()
		self.refused(s, Doc([row(None, None, "B-C2")], from_warehouse=RCV, to_warehouse=QC6), "Container C2")

	def test_inert_without_receiving_in_settings(self):
		s = site_with_containers()
		s.settings = {}
		v, refused = run_gates(s, Doc([row(RCV, STORES, "B-C2")]))
		self.assertIsNone(refused)
		self.assertEqual(v["judged"], [])


class TestG2(Case):
	def test_only_a_quality_manager_takes_stock_out_of_powder_rejected(self):
		s = site_with_containers()
		self.refused(s, Doc([row(REJ, STORES, "B-C3")]), "Only a Quality Manager", REJ, "Container C3")
		self.refused(s, Doc([row(REJ, None, "B-C3")], purpose="Material Issue"), "Only a Quality Manager")
		s.roles = ("Stock User", "Quality Manager")
		self.allowed(s, Doc([row(REJ, STORES, "B-C3")]), "G2")

	def test_other_roles_do_not_pass(self):
		s = site_with_containers(roles=("Stock Manager", "QC Hold Override", "Quality User"))
		self.refused(s, Doc([row(REJ, STORES, "B-C3")]), "Only a Quality Manager")

	def test_moves_into_or_within_rejected_are_not_g2(self):
		s = site_with_containers()
		self.allowed(s, Doc([row(REJ, REJ, "B-C3")]), "G2")
		self.allowed(s, Doc([row(STORES, REJ, "B-C3")]), "G2")

	def test_inert_without_rejected_in_settings(self):
		s = site_with_containers()
		s.settings = {k: v for k, v in SETTINGS.items() if k != "powder_rejected_warehouse"}
		v, refused = run_gates(s, Doc([row(REJ, STORES, "B-C3")]))
		self.assertIsNone(refused)
		self.assertNotIn("G2", v["judged"])


def run_cancel(site, doc, method="before_cancel"):
	"""-> (verdict or None, refusal text or None) of G2 at a cancel"""
	f, patches = patched(site)
	for p in patches:
		p.start()
	try:
		return pg.check_rejected_cancel(doc, method), None
	except Refused as e:
		return None, str(e)
	finally:
		for p in patches:
			p.stop()


class TestG2AtCancel(unittest.TestCase):
	"""Review finding 4: cancelling an entry that put stock INTO Powder Rejected takes it out again."""

	def cancel(self, rows, **kw):
		return Doc(rows, action="cancel", **kw)

	def test_a_cancel_that_takes_stock_out_of_rejected_needs_a_quality_manager(self):
		s = site_with_containers()
		into_rejected = self.cancel([row(RCV, REJ, "B-C3", idx=2)])
		_v, refused = run_cancel(s, into_rejected)
		self.assertIn(
			"Only a Quality Manager may cancel this entry: row 2 put Container C3 into REJ", refused
		)
		v, refused = run_cancel(site_with_containers(roles=("Quality Manager",)), into_rejected)
		self.assertIsNone(refused)
		self.assertEqual(v, {"judged": True, "refused": []})
		for roles in (("Stock Manager",), ("QC Hold Override",), ("System Manager",)):
			self.assertIsNotNone(run_cancel(site_with_containers(roles=roles), into_rejected)[1], roles)

	def test_any_row_into_rejected_from_anywhere_or_from_nowhere(self):
		s = site_with_containers()
		for src in (QC6, STORES, None):
			_v, refused = run_cancel(s, self.cancel([row(src, REJ, "B-C1")], purpose="Material Receipt"))
			self.assertIn("into REJ", refused, src)
		_v, refused = run_cancel(s, self.cancel([row(RCV, REJ, None, item="PALLET")]))
		self.assertIn("put PALLET into REJ", refused)

	def test_rows_that_do_not_put_stock_into_rejected_are_not_judged(self):
		s = site_with_containers()
		for r in (
			row(REJ, REJ, "B-C1"),
			row(REJ, STORES, "B-C1"),
			row(RCV, QC6, "B-C1"),
			row(None, RCV, "B-C1"),
		):
			v, refused = run_cancel(s, self.cancel([r]))
			self.assertIsNone(refused, r)
			self.assertEqual(v, {"judged": True, "refused": []})

	def test_where_it_runs_and_inert_without_rejected(self):
		s = site_with_containers()
		bad = [row(RCV, REJ, "B-C3")]
		self.assertEqual(run_cancel(s, self.cancel(bad), "on_cancel"), (None, None))
		self.assertIsNotNone(run_cancel(s, self.cancel(bad, ignore_validate=True), "on_cancel")[1])
		for method in ("before_submit", "on_submit", "before_validate", None):
			self.assertEqual(run_cancel(s, self.cancel(bad), method), (None, None), method)
		s.settings = {"powder_receiving_warehouse": RCV}
		self.assertEqual(run_cancel(s, self.cancel(bad)), ({"judged": False, "refused": []}, None))

	def test_one_sentence_per_row_escaped(self):
		s = site_with_containers()
		s.lot("<b>X</b>", parent="SUB")
		_v, refused = run_cancel(
			s, self.cancel([row(RCV, REJ, "B-C3", idx=1), row(RCV, REJ, "B-<b>X</b>", idx=2)])
		)
		self.assertEqual(len(refused.split("<br>")), 2)
		self.assertIn("&lt;b&gt;X&lt;/b&gt;", refused)


class TestG3(Case):
	def lab(self, rows, purpose="Material Transfer for Manufacture", wo="WO-LAB"):
		return Doc(rows, purpose=purpose, work_order=wo)

	def test_refused_before_the_analysis_allowed_after(self):
		s = site_with_containers()
		self.refused(
			s, self.lab([row(QC6, WIP, "B-C1")]), "Container C1", "Laboratory Work Order WO-LAB", "Analysis"
		)
		s.released("C1")
		self.allowed(s, self.lab([row(QC6, WIP, "B-C1")]), "G3")

	def test_every_lab_purpose_is_judged(self):
		s = site_with_containers()
		for purpose in pg.LAB_PURPOSES:
			self.refused(s, self.lab([row(QC6, None, "B-C1")], purpose=purpose), "Container C1")

	def test_released_by_a_receipt_certificate_is_refused(self):
		s = site_with_containers(spec_types={"SPEC-RCPT": "Receipt"})
		s.released("C1", cert="RC-1", spec="SPEC-RCPT")
		self.refused(s, self.lab([row(QC6, WIP, "B-C1")]), "RC-1", "a Receipt certificate")

	def test_a_coa_amb_release_passes_and_an_own_certificate_too(self):
		s = site_with_containers()
		s.released("C1", cert="COA-1", doctype="COA AMB", source="Own certificate")
		self.allowed(s, self.lab([row(QC6, WIP, "B-C1")]), "G3")

	def test_a_passed_status_without_a_certificate_is_refused(self):
		s = site_with_containers()
		s.lots["C1"].update(quality_status="Passed", status_source="")
		self.refused(s, self.lab([row(QC6, WIP, "B-C1")]), "does not come from a certificate")
		s.lots["C1"].update(status_source="Inherited", released_by_doctype=None, released_by=None)
		self.refused(s, self.lab([row(QC6, WIP, "B-C1")]), "names no certificate")
		s.lots["C1"].update(released_by_doctype="COA AMB2", released_by="GONE")
		self.refused(s, self.lab([row(QC6, WIP, "B-C1")]), "GONE", "does not exist")

	def test_a_hand_hold_above_is_refused_even_when_passed(self):
		s = site_with_containers()
		s.released("C1")
		s.lots["SUB"].update(status_source="Hold action")
		self.refused(s, self.lab([row(QC6, WIP, "B-C1")]), "SUB", "hold")

	def test_without_the_certificates_app_a_release_is_not_accepted(self):
		s = site_with_containers(tds=False)
		s.released("C1")
		self.refused(s, self.lab([row(QC6, WIP, "B-C1")]), "certificates app")

	def test_not_a_laboratory_work_order_is_not_g3(self):
		s = site_with_containers()
		for wo in ("WO-MIX", "WO-DRY", None):
			v, refused = run_gates(s, self.lab([row(QC6, WIP, "B-C1")], wo=wo))
			self.assertIsNone(refused, wo)
			self.assertNotIn("G3", v["judged"], wo)
		v, _r = run_gates(s, self.lab([row(QC6, WIP, "B-C1")], purpose="Material Transfer"))
		self.assertNotIn("G3", v["judged"])

	def test_rows_not_from_qc006_are_not_g3_and_a_batch_item_without_batch_is_refused(self):
		s = site_with_containers()
		self.allowed(s, self.lab([row(STORES, WIP, "B-C1", item="WATER")]), "G3")
		self.refused(s, self.lab([row(QC6, WIP, None)]), "without naming a Batch")

	def test_inert_without_qc006_or_pairs(self):
		for settings, pairs in (
			({k: v for k, v in SETTINGS.items() if k != "qc_hold_warehouse"}, None),
			(None, []),
		):
			s = site_with_containers(settings=settings, pairs=pairs)
			v, refused = run_gates(s, self.lab([row(QC6, WIP, "B-C1")]))
			self.assertIsNone(refused)
			self.assertNotIn("G3", v["judged"])


class TestG4Movement(Case):
	def dry(self, rows):
		return Doc(rows, purpose="Manufacture", work_order="WO-DRY")

	def test_the_finished_powder_goes_to_receiving_on_a_container_batch(self):
		s = site_with_containers()
		self.allowed(
			s,
			self.dry([row(STORES, None, None, item="JUICE"), row(None, RCV, "B-C1", idx=2, finished=1)]),
			"G4",
		)
		self.refused(
			s, self.dry([row(None, STORES, "B-C1", idx=2, finished=1)]), "Dry Work Order WO-DRY", STORES, RCV
		)

	def test_a_finished_row_without_the_flag_is_found_by_its_item(self):
		s = site_with_containers()
		self.refused(s, self.dry([row(None, STORES, "B-C1", idx=2, finished=0)]), STORES)

	def test_a_finished_batch_of_no_container_or_no_batch_is_refused(self):
		s = site_with_containers()
		self.refused(s, self.dry([row(None, RCV, "B-SUB", finished=1)]), "not the stock Batch of a Container")
		self.refused(s, self.dry([row(None, RCV, None, finished=1)]), "names no Batch")

	def test_not_a_dry_work_order_or_not_a_manufacture_is_not_g4(self):
		s = site_with_containers()
		s.released("C1")
		v, refused = run_gates(
			s,
			Doc([row(None, SFG, "B-C1", item=LAB, finished=1)], purpose="Manufacture", work_order="WO-LAB"),
		)
		self.assertIsNone(refused)
		self.assertNotIn("G4", v["judged"])
		v, refused = run_gates(
			s, Doc([row(None, STORES, "B-C1", finished=1)], purpose="Material Receipt", work_order="WO-DRY")
		)
		self.assertNotIn("G4", v["judged"])


class TestG3Output(Case):
	"""Review finding 7: a Laboratory Work Order's Manufacture puts its laboratory item (A030x) into the settings'
	SFG powder warehouse, and nowhere else."""

	def lab(self, rows, purpose="Manufacture", wo="WO-LAB"):
		return Doc(rows, purpose=purpose, work_order=wo)

	def test_the_laboratory_item_goes_to_the_sfg_powder_warehouse_only(self):
		s = site_with_containers()
		consumed = row(WIP, None, "B-C1", idx=1)
		self.allowed(
			s, self.lab([consumed, row(None, SFG, "B-C1", item=LAB, idx=2, finished=1)]), "G3 output"
		)
		for t in (STORES, RCV, QC6):
			self.refused(
				s,
				self.lab([consumed, row(None, t, "B-C1", item=LAB, idx=2, finished=1)]),
				"Row 2 puts laboratory item A0303 of Laboratory Work Order WO-LAB into " + t,
				"must go to SFG",
			)

	def test_a_finished_row_without_the_flag_is_found_by_its_item(self):
		s = site_with_containers()
		self.refused(s, self.lab([row(None, STORES, "B-C1", item=LAB, finished=0)]), STORES, "SFG")

	def test_rows_of_other_items_or_consumed_rows_are_not_judged(self):
		s = site_with_containers()
		rows = [
			row(WIP, None, "B-C1", idx=1),
			row(None, STORES, None, item="SCRAP", idx=2),
			row(STORES, WIP, "B-C1", item=LAB, idx=3),
			row(None, SFG, "B-C1", item=LAB, idx=4, finished=1),
		]
		self.allowed(s, self.lab(rows), "G3 output")

	def test_not_a_laboratory_work_order_or_not_a_manufacture_is_not_judged(self):
		s = site_with_containers()
		bad = [row(None, STORES, "B-C1", item=LAB, finished=1)]
		for doc in (
			self.lab(bad, wo="WO-MIX"),
			self.lab(bad, wo=None),
			self.lab(bad, purpose="Material Receipt"),
		):
			v, refused = run_gates(s, doc)
			self.assertIsNone(refused)
			self.assertNotIn("G3 output", v["judged"])
		s.bom_items.discard(
			("BOM-LAB", POWDER)
		)  # its BOM does not consume the powder item: not a Laboratory WO
		v, refused = run_gates(s, self.lab(bad))
		self.assertIsNone(refused)
		self.assertNotIn("G3 output", v["judged"])

	def test_inert_without_sfg_or_pairs(self):
		bad = [row(None, STORES, "B-C1", item=LAB, finished=1)]
		for settings, pairs in (({**SETTINGS, "sfg_powder_warehouse": None}, None), (None, [])):
			s = site_with_containers(settings=settings, pairs=pairs)
			v, refused = run_gates(s, self.lab(bad))
			self.assertIsNone(refused)
			self.assertNotIn("G3 output", v["judged"])


class WO(dict):
	def __getattr__(self, k):
		return self.get(k)

	def __setattr__(self, k, v):
		self[k] = v


class TestG4WorkOrder(unittest.TestCase):
	def call(self, site, fn, doc):
		f, patches = patched(site)
		for p in patches:
			p.start()
		try:
			return fn(doc, "x"), None
		except Refused as e:
			return None, str(e)
		finally:
			for p in patches:
				p.stop()

	def test_an_empty_target_is_filled_a_chosen_one_never(self):
		s = Site()
		d = WO(production_item=POWDER, fg_warehouse=None)
		self.assertEqual(self.call(s, pg.fill_dry_target, d)[0], RCV)
		self.assertEqual(d.fg_warehouse, RCV)
		d = WO(production_item=POWDER, fg_warehouse=STORES)
		self.assertIsNone(self.call(s, pg.fill_dry_target, d)[0])
		self.assertEqual(d.fg_warehouse, STORES)
		d = WO(production_item=MIX, fg_warehouse=None)
		self.call(s, pg.fill_dry_target, d)
		self.assertIsNone(d.fg_warehouse)

	def test_another_target_is_refused(self):
		s = Site()
		self.assertTrue(
			self.call(s, pg.check_dry_target, WO(name="WO-9", production_item=POWDER, fg_warehouse=RCV))[0]
		)
		_v, refused = self.call(
			s, pg.check_dry_target, WO(name="WO-9", production_item=POWDER, fg_warehouse=STORES)
		)
		self.assertIn("WO-9", refused)
		self.assertIn(RCV, refused)
		self.assertIn(STORES, refused)
		self.assertIsNone(self.call(s, pg.check_dry_target, WO(production_item=MIX, fg_warehouse=STORES))[0])

	def test_inert_while_the_settings_are_empty(self):
		s = Site(settings={}, pairs=[])
		d = WO(production_item=POWDER, fg_warehouse=None)
		self.assertIsNone(self.call(s, pg.fill_dry_target, d)[0])
		self.assertEqual(
			self.call(s, pg.check_dry_target, WO(production_item=POWDER, fg_warehouse=STORES)), (None, None)
		)


class TestLaboratoryWorkOrderTarget(TestG4WorkOrder):
	"""Review finding 7 on the Work Order: a Laboratory Work Order's target is the SFG powder warehouse; filled only
	when empty, refused when different (as G4 for a Dry Work Order)."""

	def lab(self, **kw):
		return WO(production_item=LAB, bom_no="BOM-LAB", **kw)

	def test_an_empty_target_is_filled_a_chosen_one_never(self):
		s = Site()
		d = self.lab(fg_warehouse=None)
		self.assertEqual(self.call(s, pg.fill_laboratory_target, d)[0], SFG)
		self.assertEqual(d.fg_warehouse, SFG)
		d = self.lab(fg_warehouse=STORES)
		self.assertIsNone(self.call(s, pg.fill_laboratory_target, d)[0])
		self.assertEqual(d.fg_warehouse, STORES)
		for d in (
			WO(production_item=MIX, bom_no="BOM-MIX", fg_warehouse=None),
			WO(production_item=LAB, bom_no="BOM-MIX", fg_warehouse=None),
			WO(production_item=LAB, bom_no=None, fg_warehouse=None),
			WO(production_item=POWDER, bom_no="BOM-DRY", fg_warehouse=None),
		):
			self.call(s, pg.fill_laboratory_target, d)
			self.assertIsNone(d.fg_warehouse, d)

	def test_another_target_is_refused(self):
		s = Site()
		self.assertTrue(self.call(s, pg.check_laboratory_target, self.lab(name="WO-8", fg_warehouse=SFG))[0])
		_v, refused = self.call(s, pg.check_laboratory_target, self.lab(name="WO-8", fg_warehouse=STORES))
		for w in ("WO-8", LAB, "Laboratory Work Order", SFG, STORES):
			self.assertIn(w, refused)
		_v, refused = self.call(s, pg.check_laboratory_target, self.lab(fg_warehouse=None))
		self.assertIn("(new)", refused)
		self.assertIn("empty", refused)
		self.assertEqual(
			self.call(
				s, pg.check_laboratory_target, WO(production_item=LAB, bom_no="BOM-MIX", fg_warehouse=STORES)
			),
			(None, None),
		)
		self.assertEqual(
			self.call(
				s, pg.check_laboratory_target, WO(production_item=MIX, bom_no="BOM-MIX", fg_warehouse=STORES)
			),
			(None, None),
		)

	def test_the_work_order_is_judged_on_its_own_values_not_the_stored_ones(self):
		s = Site()
		s.work_orders["WO-8"] = {"production_item": MIX, "bom_no": "BOM-MIX"}
		_v, refused = self.call(s, pg.check_laboratory_target, self.lab(name="WO-8", fg_warehouse=STORES))
		self.assertIsNotNone(refused)

	def test_inert_while_the_settings_are_empty(self):
		for settings in ({}, {**SETTINGS, "sfg_powder_warehouse": None}):
			s = Site(settings=settings)
			d = self.lab(fg_warehouse=None)
			self.assertIsNone(self.call(s, pg.fill_laboratory_target, d)[0])
			self.assertIsNone(d.fg_warehouse)
			self.assertEqual(
				self.call(s, pg.check_laboratory_target, self.lab(fg_warehouse=STORES)), (None, None)
			)
		s = Site(pairs=[])
		self.assertEqual(
			self.call(s, pg.check_laboratory_target, self.lab(fg_warehouse=STORES)), (None, None)
		)


class TestWhereItRuns(Case):
	def test_on_submit_only_when_validation_was_skipped(self):
		s = site_with_containers()
		bad = [row(RCV, QC6, "B-C2")]
		self.assertEqual(run_gates(s, Doc(bad), "on_submit"), (None, None))
		self.refused(s, Doc(bad, ignore_validate=True), "Container C2", method="on_submit")
		for method in ("before_validate", "validate", "before_cancel", "on_cancel", None):
			self.assertEqual(run_gates(s, Doc(bad), method), (None, None), method)

	def test_one_sentence_per_refusal_all_in_one_message(self):
		s = site_with_containers()
		text = self.refused(
			s,
			Doc(
				[
					row(RCV, QC6, "B-C1", idx=1),
					row(RCV, QC6, "B-C1", idx=2),
					row(REJ, STORES, "B-C3", idx=3),
					row(RCV, QC6, "B-SUB", idx=4),
					row(RCV, QC6, "B-SUB", idx=5),
				]
			),
		)
		self.assertEqual(text.count("Container C1 cannot leave"), 1)
		self.assertEqual(text.count("Batch B-SUB (lot record SUB) cannot leave"), 1)
		self.assertEqual(len(text.split("<br>")), 3)

	def test_names_are_escaped(self):
		s = site_with_containers()
		s.lot("<b>X</b>", parent="SUB")
		text = self.refused(s, Doc([row(RCV, QC6, "B-<b>X</b>")]))
		self.assertIn("&lt;b&gt;X&lt;/b&gt;", text)


class TestWiring(Case):
	"""Through the real hooks.py and the real wrapper modules: unhook an event and its test fails."""

	def resolve(self, doctype, event):
		paths = hooks.doc_events[doctype][event]
		paths = paths if isinstance(paths, list) else [paths]
		return [getattr(importlib.import_module(p.rpartition(".")[0]), p.rpartition(".")[2]) for p in paths]

	def call(self, doctype, event, doc, site):
		f, patches = patched(site)
		for p in patches:
			p.start()
		qi = mock.patch(
			"rnd_warehouse_management.rnd_warehouse_management.qi_automation.create_quality_inspection_on_manufacture"
		)
		qi.start()
		try:
			for fn in self.resolve(doctype, event):
				fn(doc, event)
			return False
		except Refused:
			return True
		finally:
			qi.stop()
			for p in patches:
				p.stop()

	def test_stock_entry_events_reach_the_gates(self):
		s = site_with_containers()
		s.hold = set()  # the QC hold gate stays out of the way
		self.assertTrue(self.call("Stock Entry", "before_submit", Doc([row(RCV, QC6, "B-C2")]), s))
		self.assertTrue(
			self.call("Stock Entry", "on_submit", Doc([row(RCV, QC6, "B-C2")], ignore_validate=True), s)
		)
		s.states["C2"] = ("receivable", "RC-2")
		self.assertFalse(self.call("Stock Entry", "before_submit", Doc([row(RCV, QC6, "B-C2")]), s))

	def test_stock_entry_cancel_events_reach_g2(self):
		"""The QC hold gate's cancel line does not judge a Receiving -> Rejected row (both carry the hold flag); G2
		at a cancel does, at before_cancel and (validation skipped) at on_cancel."""
		s = site_with_containers()
		into_rejected = [row(RCV, REJ, "B-C3")]
		f, patches = patched(s)
		for p in patches:
			p.start()
		try:
			qc = g.check_qc_hold_release(Doc(into_rejected, action="cancel"), "before_cancel")
		finally:
			for p in patches:
				p.stop()
		self.assertEqual(qc["refused"], [])  # the QC hold gate alone lets it through (review DEFECT_9)
		self.assertTrue(self.call("Stock Entry", "before_cancel", Doc(into_rejected, action="cancel"), s))
		self.assertTrue(
			self.call(
				"Stock Entry", "on_cancel", Doc(into_rejected, action="cancel", ignore_validate=True), s
			)
		)
		self.assertFalse(self.call("Stock Entry", "on_cancel", Doc(into_rejected, action="cancel"), s))
		s.roles = ("Quality Manager",)
		self.assertFalse(self.call("Stock Entry", "before_cancel", Doc(into_rejected, action="cancel"), s))

	def test_work_order_events_reach_the_laboratory_target(self):
		s = Site()
		d = WO(production_item=LAB, bom_no="BOM-LAB", fg_warehouse=None)
		self.assertFalse(self.call("Work Order", "before_validate", d, s))
		self.assertEqual(d.fg_warehouse, SFG)
		self.assertTrue(
			self.call(
				"Work Order", "validate", WO(production_item=LAB, bom_no="BOM-LAB", fg_warehouse=STORES), s
			)
		)

	def test_stock_entry_events_reach_the_laboratory_output(self):
		s = site_with_containers()
		s.hold = set()
		bad = Doc(
			[row(None, STORES, "B-C1", item=LAB, finished=1)], purpose="Manufacture", work_order="WO-LAB"
		)
		self.assertTrue(self.call("Stock Entry", "before_submit", bad, s))

	def test_work_order_events_reach_g4(self):
		s = Site()
		d = WO(production_item=POWDER, fg_warehouse=None)
		self.assertFalse(self.call("Work Order", "before_validate", d, s))
		self.assertEqual(d.fg_warehouse, RCV)
		self.assertTrue(
			self.call("Work Order", "validate", WO(production_item=POWDER, fg_warehouse=STORES), s)
		)


class TestQcHoldGateRepackExemption(unittest.TestCase):
	"""F.7: the lot app's flagged split stays in Powder Receiving; the QC hold gate does not refuse it. Any other
	Repack (review finding 1) is judged like any other entry, at submit and at cancel."""

	def gate(self, doc, method="before_validate", site=None):
		s = site or site_with_containers()
		f, patches = patched(s)
		for p in patches:
			p.start()
		try:
			return g.check_qc_hold_release(doc, method), None
		except Refused as e:
			return None, str(e)
		finally:
			for p in patches:
				p.stop()

	SPLIT = staticmethod(
		lambda wh=RCV: [row(wh, None, "B-C2", idx=1), row(None, wh, "B-C3", idx=2, finished=1)]
	)

	def test_the_split_is_not_judged_on_submit_or_cancel(self):
		v, refused = self.gate(Doc(self.SPLIT(), purpose="Repack").split())
		self.assertIsNone(refused)
		self.assertEqual(v["refused"], [])
		v, refused = self.gate(Doc(self.SPLIT(), purpose="Repack", action="cancel").split(), "before_cancel")
		self.assertIsNone(refused)
		self.assertEqual(v["refused"], [])

	def test_the_same_rows_without_the_flag_are_judged_on_submit_and_cancel(self):
		self.assertIn("B-C2", self.gate(Doc(self.SPLIT(), purpose="Repack"))[1])
		# cancelling takes the new Batch B-C3 (Pending) out of Receiving again
		self.assertIn(
			"B-C3", self.gate(Doc(self.SPLIT(), purpose="Repack", action="cancel"), "before_cancel")[1]
		)

	def test_review_1_a_repack_in_qc006_is_judged_with_or_without_the_flag(self):
		"""Review finding 1: in QC-006 a Repack puts a Failed lot's Batch into a Passed lot's Batch; the Failed stock
		would then leave QC-006 as Passed. Refused as at the base (d330fd5), the flag or not; and the cancel of a
		Repack that put a Failed lot's Batch into QC-006 is refused too."""
		s = site_with_containers()
		s.lots["C1"]["quality_status"] = "Failed"
		s.lots["C2"]["quality_status"] = "Passed"
		bad_into_good = [row(QC6, None, "B-C1", idx=1), row(None, QC6, "B-C2", idx=2, finished=1)]
		for doc in (Doc(bad_into_good, purpose="Repack"), Doc(bad_into_good, purpose="Repack").split("C1")):
			_v, refused = self.gate(doc, site=s)
			self.assertIn("B-C1 (QC6): quality status is Failed", refused)
		good_into_bad = [row(QC6, None, "B-C2", idx=1), row(None, QC6, "B-C1", idx=2, finished=1)]
		for doc in (
			Doc(good_into_bad, purpose="Repack", action="cancel"),
			Doc(good_into_bad, purpose="Repack", action="cancel").split("C2"),
		):
			_v, refused = self.gate(doc, "before_cancel", site=s)
			self.assertIn("B-C1 (QC6): quality status is Failed", refused)

	def test_the_flag_with_anything_else_changed_is_judged(self):
		self.assertTrue(self.gate(Doc(self.SPLIT(), purpose="Material Transfer").split())[1])
		other = [row(RCV, None, "B-C2", idx=1), row(None, STORES, "B-C3", idx=2, finished=1)]
		self.assertTrue(self.gate(Doc(other, purpose="Repack").split())[1])
		self.assertTrue(
			self.gate(Doc([*self.SPLIT(), row(RCV, None, "B-C1", idx=3)], purpose="Repack").split())[1]
		)
		# Powder Rejected is a hold warehouse too, but not Receiving
		self.assertTrue(self.gate(Doc(self.SPLIT(REJ), purpose="Repack").split())[1])
		s = site_with_containers()
		s.settings = {}
		self.assertTrue(self.gate(Doc(self.SPLIT(), purpose="Repack").split(), site=s)[1])

	def test_split_repack(self):
		def split(rows, purpose="Repack", flag="C2"):
			return g.split_repack(Doc(rows, purpose=purpose).split(flag), rows, RCV)

		self.assertTrue(split(self.SPLIT()))
		self.assertTrue(split(list(reversed(self.SPLIT()))))
		self.assertFalse(split(self.SPLIT(), flag=None))
		self.assertFalse(split(self.SPLIT(), flag=""))
		self.assertFalse(g.split_repack(Doc(self.SPLIT(), purpose="Repack"), self.SPLIT(), RCV))
		self.assertFalse(split(self.SPLIT(), purpose="Manufacture"))
		self.assertFalse(split(self.SPLIT(QC6)))
		self.assertFalse(split([]))
		self.assertFalse(split(self.SPLIT()[:1]), "takes without putting back")
		self.assertFalse(split(self.SPLIT()[1:]), "puts without taking")
		self.assertFalse(split([*self.SPLIT(), row(None, None, "B-C1", idx=3)]), "a third row")
		self.assertFalse(split([row(RCV, None, "B-C2"), row(RCV, None, "B-C3", idx=2)]), "two source rows")
		self.assertFalse(split([row(None, RCV, "B-C2"), row(None, RCV, "B-C3", idx=2)]), "two finished rows")
		self.assertFalse(
			split([row(RCV, RCV, "B-C2"), row(None, RCV, "B-C3", idx=2)]), "a row with both sides"
		)
		doc = types.SimpleNamespace(
			get=lambda k: "Repack" if k == "stock_entry_type" else None, flags={g.SPLIT_FLAG: "C2"}
		)
		self.assertTrue(g.split_repack(doc, self.SPLIT(), RCV))

	def test_receiving_is_read_from_the_settings_when_not_given(self):
		s = site_with_containers()
		f, patches = patched(s)
		for p in patches:
			p.start()
		try:
			self.assertTrue(g.split_repack(Doc(self.SPLIT(), purpose="Repack").split(), self.SPLIT()))
			s.settings = {"powder_receiving_warehouse": QC6}
			self.assertFalse(g.split_repack(Doc(self.SPLIT(), purpose="Repack").split(), self.SPLIT()))
		finally:
			for p in patches:
				p.stop()


class TestSpanish(unittest.TestCase):
	def test_every_sentence_of_the_gates_and_every_verdict_g3_carries_is_in_spanish(self):
		import test_powder_receipt_428 as f3

		es = f3.spanish()
		with open(g.__file__, encoding="utf-8") as fh:
			(verdict,) = [n for n in ast.parse(fh.read()).body if getattr(n, "name", None) == "batch_verdict"]
		wanted = f3._literals(pg.__file__) + [
			n.args[0].value
			for n in ast.walk(verdict)
			if isinstance(n, ast.Call)
			and getattr(n.func, "id", None) == "_"
			and isinstance(n.args[0], ast.Constant)
		]
		self.assertEqual([w for w in wanted if w not in es], [])
		for src in wanted:
			self.assertEqual(
				[src.count("{%d}" % i) for i in range(6)], [es[src].count("{%d}" % i) for i in range(6)], src
			)


if __name__ == "__main__":
	unittest.main()
