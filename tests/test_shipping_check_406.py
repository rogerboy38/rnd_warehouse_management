"""TASKS-406, DB-free: the shipping check on Delivery Note and Sales Invoice with stock update (decisions 295, 297,
298, 323). Every allowed case also asserts the check's verdict (`judged`), so a test fails when the check body is
removed or unhooked; each refusal names the row, the Batch, the record and which check failed."""

import importlib
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)

from rnd_warehouse_management.rnd_warehouse_management import qc_hold_gate as g  # noqa: E402
from rnd_warehouse_management.rnd_warehouse_management import shipping_check as s  # noqa: E402

hooks = importlib.import_module("rnd_warehouse_management.hooks")

CUSTOMER = "CUST-A"


class Refused(Exception):
	pass


class Flags(dict):
	ignore_validate = False


class Doc(dict):
	def __init__(self, doctype="Delivery Note", rows=(), packed=(), customer=CUSTOMER, action="submit", **more):
		super().__init__(doctype=doctype, items=list(rows), packed_items=list(packed), customer=customer, **more)
		self._action = action
		self.name = "SHIP-1"
		self.flags = Flags()
		self.add_comment = mock.MagicMock()


def row(batch=None, item="IT", qty=5, idx=1, warehouse="Stores", bundle=None):
	return {"idx": idx, "item_code": item, "batch_no": batch, "qty": qty, "warehouse": warehouse,
		"serial_and_batch_bundle": bundle}


class Site:
	"""The sandbox's data, in memory: Batch -> Batch AMB, Batch AMB records, COA AMB certificates, customers."""

	def __init__(self, switch=1, roles=("Sales User",), batch_items=("IT",), coa_installed=True, amb_fields=None, rule=None):
		self.amb_of, self.lots, self.certs, self.customers = {}, {}, [], {}
		self.certs2 = []  # COA AMB2 (the internal certificate): no customers list, no shared state
		self.switch, self.roles, self.batch_items, self.coa_installed = switch, roles, batch_items, coa_installed
		self.amb_fields = ("status_source", "parent_batch_amb") if amb_fields is None else amb_fields
		self.rule = rule  # None: the stand-in below; else a callable (the certificates app's real rule, cross-app)

	def lot(self, name, status="Passed", parent=None, source=None):
		self.lots[name] = {"quality_status": status, "parent_batch_amb": parent, "status_source": source}
		return self

	def batch(self, batch, amb):
		self.amb_of[batch] = amb
		return self

	def cert(self, name, lot, state="Certificate Shared", docstatus=1, customers=(CUSTOMER,), result="Pass",
			filled_by="filler-a", approved_by="approver-b"):
		self.certs.append(
			{"name": name, "batch_reference": lot, "workflow_state_1": state, "docstatus": docstatus, "result": result,
				"filled_by": filled_by, "approved_by": approved_by}
		)
		self.customers[name] = list(customers)
		return self

	def cert2(self, name, lot, state="Approved", docstatus=0, result="Pass", filled_by="filler-a",
			approved_by="approver-b"):
		"""A COA AMB2 of `lot`: its state field is `workflow_state`; it stands only Approved at docstatus 0."""
		self.certs2.append(
			{"name": name, "batch_reference": lot, "workflow_state": state, "docstatus": docstatus, "result": result,
				"filled_by": filled_by, "approved_by": approved_by}
		)
		return self

	def frappe(self):
		f = mock.MagicMock()
		f.conf = {"amb_shipping_check": self.switch} if self.switch is not None else {}
		f.throw.side_effect = lambda msg, *a, **k: (_ for _ in ()).throw(Refused(msg))
		f.get_roles.return_value = list(self.roles)
		f.session.user = "user-a"
		f.utils.flt = float

		def get_meta(dt):
			m = mock.MagicMock()
			m.has_field.side_effect = lambda fn: dt != "Batch AMB" or fn in self.amb_fields
			return m

		f.get_meta.side_effect = get_meta
		f.db.exists.side_effect = lambda dt, name=None: name != "COA AMB" or self.coa_installed
		f.get_installed_apps.return_value = ["frappe", "erpnext"] + (["amb_w_tds"] if self.coa_installed else [])
		f.get_attr.side_effect = lambda path: (self.rule or self.standing) if path == s.STANDING_RULE else None
		f.utils.escape_html = lambda text: text

		def get_value(dt, name, field=None, as_dict=False):
			if dt == "Batch":
				return self.amb_of.get(name)
			if dt == "Item":
				return 1 if name in self.batch_items else 0
			if dt == "COA AMB":
				(c,) = [c for c in self.certs if c["name"] == name]
				return {"workflow_state_1": c["workflow_state_1"], "docstatus": c["docstatus"]}
			if dt == "COA AMB2":  # its own state field, for the check-2 message
				(c,) = [c for c in self.certs2 if c["name"] == name]
				return {"workflow_state": c["workflow_state"], "docstatus": c["docstatus"]}
			if dt == "Batch AMB":
				rec = self.lots.get(name)
				if rec is None:
					return None
				if as_dict:
					assert all(k in self.amb_fields or k == "quality_status" for k in field), field  # no absent column
					return {k: rec.get(k) for k in field}
				return rec.get(field)
			raise AssertionError((dt, name, field))

		f.db.get_value.side_effect = get_value

		def get_all(dt, filters=None, fields=None, **k):
			if dt == "Serial and Batch Entry":
				return []
			if dt == "COA AMB":  # the shape the certificates app's real rule asks for (cross-app tests)
				return [
					{"name": c["name"], "overall_result": c["result"], "approval_date": None, "modified": None,
						"approved_by": c["approved_by"], "filled_by": c["filled_by"]}
					for c in self.certs
					if c["batch_reference"] == filters["batch_reference"]
					and c["workflow_state_1"] == filters["workflow_state_1"]
					and c["docstatus"] == filters["docstatus"]
				]
			if dt == "COA AMB2":  # the same shape, its own state field (the real rule's STATE_FIELD)
				assert "workflow_state_1" not in filters, filters
				return [
					{"name": c["name"], "overall_result": c["result"], "approval_date": None, "modified": None,
						"approved_by": c["approved_by"], "filled_by": c["filled_by"]}
					for c in self.certs2
					if c["batch_reference"] == filters["batch_reference"]
					and c["workflow_state"] == filters["workflow_state"]
					and c["docstatus"] == filters["docstatus"]
				]
			if dt == "Customer Item":
				assert filters["parentfield"] == "custom_coa_customers" and filters["parenttype"] == "COA AMB"
				return [{"customer": c} for c in self.customers.get(filters["parent"], [])]
			raise AssertionError(dt)

		f.get_all.side_effect = get_all
		return f

	def standing(self, lot, doctype, name):
		"""The stand-in for amb_w_tds `standing_certificates` (decision 395): COA AMB Approved at docstatus 0 or
		Certificate Shared at docstatus 1, a result that maps to a lot status, approved by a recorded person other
		than its recorded filler; COA AMB2 only Approved at docstatus 0 (it has no shared state). TestTheRealRuleAgrees
		fails when this and the real rule differ."""
		out = []
		for c in self.certs2:
			if c["batch_reference"] != lot or (c["workflow_state"], c["docstatus"]) != ("Approved", 0):
				continue
			if c["result"] not in ("Pass", "Fail", "Partial"):
				continue
			if not (c["approved_by"] and c["filled_by"] and c["approved_by"] != c["filled_by"]):
				continue
			out.append({"doctype": "COA AMB2", "name": c["name"], "result": c["result"]})
		for c in self.certs:
			if c["batch_reference"] != lot or (c["workflow_state_1"], c["docstatus"]) not in (("Approved", 0), ("Certificate Shared", 1)):
				continue
			if c["result"] not in ("Pass", "Fail", "Partial"):
				continue
			if not (c["approved_by"] and c["filled_by"] and c["approved_by"] != c["filled_by"]):
				continue
			out.append({"doctype": "COA AMB", "name": c["name"], "result": c["result"]})
		return out

	def run(self, doc, method="before_validate"):
		f = self.frappe()
		with mock.patch.object(s, "frappe", f), mock.patch.object(g, "frappe", f), \
			mock.patch.object(s, "_", lambda x: x), mock.patch.object(g, "_", lambda x: x):
			return s.check_shipping(doc, method)


def released_lot(site, cert=True, **cert_kw):
	"""A lot L (Passed) with its Batch B-L, and (by default) a shared COA AMB listing the customer."""
	site.lot("L").batch("B-L", "L")
	if cert:
		site.cert("COA-1", "L", **cert_kw)
	return site


class TestTheThreeChecks(unittest.TestCase):
	def test_a_released_lot_with_a_shared_certificate_listing_the_customer_is_allowed(self):
		out = released_lot(Site()).run(Doc(rows=[row("B-L")]))
		self.assertEqual((out["judged"], out["refused"]), (True, []))

	def test_a_pending_lot_is_refused_by_check_1(self):
		site = released_lot(Site())
		site.lots["L"]["quality_status"] = "Pending"
		with self.assertRaises(Refused) as caught:
			site.run(Doc(rows=[row("B-L")]))
		text = str(caught.exception)
		self.assertIn("row 1 of items: Batch B-L, lot record L: check 1 (released): quality status is Pending", text)

	def test_passed_but_the_only_certificate_is_approved_not_shared_is_refused_by_check_2(self):
		site = released_lot(Site(), state="Approved", docstatus=0)
		with self.assertRaises(Refused) as caught:
			site.run(Doc(rows=[row("B-L")]))
		self.assertIn("check 2 (a COA AMB of the lot is Certificate Shared): the certificate in force on lot record L, the nearest record with one, is not a Certificate Shared COA AMB with result Pass: COA AMB COA-1 (Approved, Pass)", str(caught.exception))

	def test_a_cancelled_certificate_does_not_count(self):
		site = released_lot(Site(), docstatus=2)
		with self.assertRaises(Refused) as caught:
			site.run(Doc(rows=[row("B-L")]))
		self.assertIn("check 2", str(caught.exception))

	def test_shared_but_the_customer_is_not_listed_is_refused_by_check_3(self):
		site = released_lot(Site(), customers=("CUST-B",))
		with self.assertRaises(Refused) as caught:
			site.run(Doc(rows=[row("B-L")]))
		self.assertIn("check 3 (the customer is on the certificate's customers list): customer CUST-A is not on the customers list of COA AMB COA-1", str(caught.exception))

	def test_an_empty_customers_list_refuses_every_shipment(self):
		site = released_lot(Site(), customers=())
		with self.assertRaises(Refused) as caught:
			site.run(Doc(rows=[row("B-L")]))
		self.assertIn("check 3", str(caught.exception))

	def test_one_of_several_shared_certificates_listing_the_customer_is_enough(self):
		site = released_lot(Site(), customers=("CUST-B",)).cert("COA-2", "L", customers=(CUSTOMER,))
		self.assertEqual(site.run(Doc(rows=[row("B-L")]))["refused"], [])


class TestDecision395(unittest.TestCase):
	"""A certificate counts only if the certificates app's own rule would count it for a release."""

	def test_a_shared_certificate_with_no_filler_recorded_does_not_satisfy_check_2(self):
		site = released_lot(Site(), filled_by=None)
		with self.assertRaises(Refused) as caught:
			site.run(Doc(rows=[row("B-L")]))
		self.assertIn("check 2 (a COA AMB of the lot is Certificate Shared): no certificate of lot record L or of a record above it is in force", str(caught.exception))

	def test_a_certificate_approved_by_its_own_filler_does_not_count(self):
		site = released_lot(Site(), filled_by="same-c", approved_by="same-c")
		with self.assertRaises(Refused) as caught:
			site.run(Doc(rows=[row("B-L")]))
		self.assertIn("check 2", str(caught.exception))

	def test_a_certificate_not_in_force_on_a_nearer_record_does_not_hide_the_one_above(self):
		"""The nearest record WITH A CERTIFICATE IN FORCE decides: a sub-lot's certificate with no filler recorded
		is not in force, so the lot's shared one decides."""
		site = Site().lot("L").lot("SUB", parent="L").lot("C", parent="SUB").batch("B-C", "C")
		site.cert("COA-L", "L").cert("COA-SUB", "SUB", filled_by=None)
		self.assertEqual(site.run(Doc(rows=[row("B-C")]))["refused"], [])

	def test_the_rule_is_looked_up_late_and_called_with_the_record_only(self):
		calls = []
		site = released_lot(Site())
		site.rule = lambda lot, doctype, name: calls.append((lot, doctype, name)) or site.standing(lot, doctype, name)
		site.run(Doc(rows=[row("B-L")]))
		self.assertEqual(calls, [("L", None, None)])
		import inspect

		self.assertNotIn("import amb_w_tds", inspect.getsource(s))  # never imported at module load


class TestDecision413(unittest.TestCase):
	"""TASKS-419: the tests the verifier found missing (the code was right; no test failed without the rule)."""

	def in_force(self, site):
		"""The certificates app says every certificate of the record is in force; state and docstatus are then this
		check's own tests (check 2 needs a COA AMB that IS Certificate Shared, submitted)."""
		site.rule = lambda lot, doctype, name: [
			{"doctype": "COA AMB", "name": c["name"], "result": c["result"]} for c in site.certs if c["batch_reference"] == lot
		]
		return site

	def test_s3b_the_nearest_certificate_in_force_is_approved_pass_and_not_yet_shared(self):
		# Approved with result Pass, in force, not yet Certificate Shared: check 2 refuses. Three shapes, so that
		# dropping the state test alone, or the docstatus test alone, turns one of them red.
		for state, docstatus in (("Approved", 0), ("Approved", 1), ("Certificate Shared", 0)):
			with self.subTest(state=state, docstatus=docstatus):
				site = self.in_force(released_lot(Site(), state=state, docstatus=docstatus))
				with self.assertRaises(Refused) as caught:
					site.run(Doc(rows=[row("B-L")]))
				self.assertIn(
					"check 2 (a COA AMB of the lot is Certificate Shared): the certificate in force on lot record L, "
					f"the nearest record with one, is not a Certificate Shared COA AMB with result Pass: COA AMB COA-1 ({state}, Pass)",
					str(caught.exception),
				)
		# ... and the same certificate once it is Certificate Shared, submitted: allowed
		site = self.in_force(released_lot(Site()))
		self.assertEqual(site.run(Doc(rows=[row("B-L")]))["refused"], [])

	def test_s11_a_delivery_note_to_an_internal_customer_is_judged_like_any_other(self):
		"""Decision 404: no exemption. The internal customer is on no certificate's list: refused at check 3; a
		Pending lot to an internal customer: refused at check 1; the document is judged, not skipped."""
		internal = dict(is_internal_customer=1, represents_company="CO-2")
		site = released_lot(Site())
		with self.assertRaises(Refused) as caught:
			site.run(Doc(rows=[row("B-L")], customer="INTERNAL-1", **internal))
		self.assertIn("check 3 (the customer is on the certificate's customers list): customer INTERNAL-1 is not on", str(caught.exception))
		site = Site().lot("L", status="Pending").batch("B-L", "L")
		with self.assertRaises(Refused) as caught:
			site.run(Doc(rows=[row("B-L")], customer="INTERNAL-1", **internal))
		self.assertIn("check 1 (released): quality status is Pending", str(caught.exception))
		# listed on the certificate, an internal customer passes as any customer does, and IS judged
		site = released_lot(Site(), customers=("INTERNAL-1",))
		out = site.run(Doc(rows=[row("B-L")], customer="INTERNAL-1", **internal))
		self.assertEqual((out["judged"], out["refused"]), (True, []))
		# the same for a Sales Invoice with stock update
		site = Site().lot("L", status="Pending").batch("B-L", "L")
		with self.assertRaises(Refused):
			site.run(Doc("Sales Invoice", rows=[row("B-L")], customer="INTERNAL-1", update_stock=1, **internal))


class TestTheMessage(unittest.TestCase):
	def test_one_failing_lot_per_line_as_an_html_list_each_line_escaped(self):
		site = Site().lot("L", status="Pending").lot("M", status="Failed").batch("B-L", "L").batch("B-M", "M")
		escaped = []
		f = site.frappe()
		f.utils.escape_html = lambda text: escaped.append(text) or text.replace("<", "&lt;")
		with mock.patch.object(s, "frappe", f), mock.patch.object(g, "frappe", f), \
			mock.patch.object(s, "_", lambda x: x), mock.patch.object(g, "_", lambda x: x):
			with self.assertRaises(Refused) as caught:
				s.check_shipping(Doc(rows=[row("B-L"), row("B-M", idx=2)]), "before_validate")
		text = str(caught.exception)
		self.assertEqual(text.count("<li>"), 2)
		self.assertIn("<ul><li>row 1 of items: Batch B-L, lot record L: check 1", text)
		self.assertIn("</li><li>row 2 of items: Batch B-M, lot record M: check 1", text)
		self.assertNotIn("\n", text)
		self.assertEqual(len(escaped), 5)  # the heading and both halves of each line


class TestHooksHaveNoDuplicateKey(unittest.TestCase):
	def test_no_dict_literal_in_hooks_py_repeats_a_key(self):
		"""A repeated key in a dict literal is dropped silently (the last one wins): a second "Delivery Note" in
		doc_events would unhook the first, and the wiring test above would still pass."""
		import ast

		path = os.path.join(ROOT, "rnd_warehouse_management", "hooks.py")
		with open(path, encoding="utf-8") as fh:
			tree = ast.parse(fh.read())
		repeated = []
		for node in ast.walk(tree):
			if isinstance(node, ast.Dict):
				keys = [k.value for k in node.keys if isinstance(k, ast.Constant)]
				repeated += sorted({k for k in keys if keys.count(k) > 1})
		self.assertEqual(repeated, [])

	def test_the_check_catches_a_repeat(self):
		import ast

		tree = ast.parse('doc_events = {"Delivery Note": {}, "Stock Entry": {}, "Delivery Note": {}}')
		(d,) = [n for n in ast.walk(tree) if isinstance(n, ast.Dict) and n.keys]
		keys = [k.value for k in d.keys]
		self.assertEqual(sorted({k for k in keys if keys.count(k) > 1}), ["Delivery Note"])


class TestTheRealRuleAgrees(unittest.TestCase):
	"""Cross-app: the certificates app's real `standing_certificates` (from its clone or an installed bench) on the
	same in-memory data, against the stand-in. Skipped where amb_w_tds cannot be imported."""

	@classmethod
	def setUpClass(cls):
		for path in (os.environ.get("AMB_W_TDS_PATH"), os.path.join(ROOT, "..", "tds")):
			if path and os.path.isdir(path) and path not in sys.path:
				sys.path.insert(0, os.path.abspath(path))
		try:
			cls.rules = importlib.import_module("amb_w_tds.certificate_rules")
		except Exception as e:  # noqa: BLE001
			raise unittest.SkipTest(f"amb_w_tds not importable here: {e}")

	CASES = (
		dict(),
		dict(filled_by=None),
		dict(approved_by=None),
		dict(filled_by="same-c", approved_by="same-c"),
		dict(state="Approved", docstatus=0),
		dict(state="Certificate Shared", docstatus=2),
		dict(state="Draft", docstatus=0),
		dict(result="Fail"),
		dict(result=""),
	)

	CASES2 = (
		dict(),
		dict(filled_by=None),
		dict(approved_by=None),
		dict(filled_by="same-c", approved_by="same-c"),
		dict(state="Approved", docstatus=1),
		dict(state="Certificate Shared", docstatus=1),
		dict(state="Approved", docstatus=2),
		dict(state="Draft", docstatus=0),
		dict(result="Fail"),
		dict(result="Partial"),
		dict(result="No Tests"),
	)

	def test_with_coa_amb2_the_stand_in_and_the_real_rule_give_the_same_certificates(self):
		"""Order aside (check 2 does not depend on it): the same set, COA AMB2 alone and beside a COA AMB."""
		for beside in (None, dict(), dict(state="Approved", docstatus=0), dict(filled_by=None)):
			for case in self.CASES2:
				with self.subTest(case=case, beside=beside):
					site = Site().lot("L").batch("B-L", "L").cert2("C2-1", "L", **case)
					if beside is not None:
						site.cert("COA-1", "L", **beside)
					f = site.frappe()
					with mock.patch.object(self.rules, "frappe", f):
						real = self.rules.standing_certificates("L", None, None)
					self.assertEqual(
						sorted((c["doctype"], c["name"], c["result"]) for c in real),
						sorted((c["doctype"], c["name"], c["result"]) for c in site.standing("L", None, None)),
					)
		# the cases are not vacuous: an Approved COA AMB2 stands, a Draft does not
		site = Site().lot("L").cert2("C2-1", "L")
		self.assertEqual(site.standing("L", None, None), [{"doctype": "COA AMB2", "name": "C2-1", "result": "Pass"}])

	def test_the_check_with_the_real_rule_and_a_coa_amb2_nearer(self):
		site = Site().lot("L").lot("SUB", parent="L").batch("B-S", "SUB").cert("COA-L", "L").cert2("C2-SUB", "SUB")
		f = site.frappe()
		site.rule = lambda lot, doctype, name: self._call(f, lot, doctype, name)
		with self.assertRaises(Refused) as caught:
			site.run(Doc(rows=[row("B-S")]))
		self.assertIn("lot record SUB, the nearest record with one", str(caught.exception))
		site.certs2[0]["filled_by"] = None  # not in force by the real rule: the lot's COA AMB decides
		self.assertEqual(site.run(Doc(rows=[row("B-S")]))["refused"], [])

	def real(self, site):
		f = site.frappe()
		with mock.patch.object(self.rules, "frappe", f):
			return lambda lot, doctype, name: self.rules.standing_certificates(lot, doctype, name)

	def test_the_stand_in_and_the_real_rule_give_the_same_certificates(self):
		for case in self.CASES:
			with self.subTest(case=case):
				site = Site().lot("L").batch("B-L", "L").cert("COA-1", "L", **case)
				f = site.frappe()
				with mock.patch.object(self.rules, "frappe", f):
					real = self.rules.standing_certificates("L", None, None)
				self.assertEqual(
					[(c["doctype"], c["name"], c["result"]) for c in real],
					[(c["doctype"], c["name"], c["result"]) for c in site.standing("L", None, None)],
				)

	def test_the_check_with_the_real_rule(self):
		f_holder = {}
		for case, refused in ((dict(), False), (dict(filled_by=None), True)):
			with self.subTest(case=case):
				site = Site().lot("L").batch("B-L", "L").cert("COA-1", "L", **case)
				f = site.frappe()
				site.rule = lambda lot, doctype, name, f=f: self._call(f, lot, doctype, name)
				f_holder["f"] = f
				if refused:
					with self.assertRaises(Refused):
						site.run(Doc(rows=[row("B-L")]))
				else:
					self.assertEqual(site.run(Doc(rows=[row("B-L")]))["refused"], [])

	def _call(self, f, lot, doctype, name):
		with mock.patch.object(self.rules, "frappe", f):
			return self.rules.standing_certificates(lot, doctype, name)


class TestTheWalkUp(unittest.TestCase):
	def test_the_walk_up_holds_on_a_site_without_status_source(self):
		"""Review finding 1: the sandbox's Batch AMB has parent_batch_amb but no status_source."""
		site = Site(amb_fields=("parent_batch_amb",)).lot("L").lot("SUB", parent="L").lot("C", parent="SUB")
		site.batch("B-C", "C").cert("COA-1", "L")
		out = site.run(Doc(rows=[row("B-C")]))
		self.assertEqual((out["judged"], out["refused"]), (True, []))
		site.lots["SUB"]["parent_batch_amb"] = "C"  # a loop ends the walk
		site.lots["C"]["parent_batch_amb"] = "SUB"
		with self.assertRaises(Refused):
			site.run(Doc(rows=[row("B-C")]))

	def test_a_shared_fail_certificate_does_not_count(self):
		"""Review finding 2."""
		site = released_lot(Site(), result="Fail")
		with self.assertRaises(Refused) as caught:
			site.run(Doc(rows=[row("B-L")]))
		self.assertIn("is not a Certificate Shared COA AMB with result Pass: COA AMB COA-1 (Certificate Shared, Fail)", str(caught.exception))

	def test_the_nearest_record_with_a_certificate_decides(self):
		"""Review finding 2: L has a shared Pass certificate, but SUB has its own, only Approved: SUB's decides."""
		site = Site().lot("L").lot("SUB", parent="L").lot("C", parent="SUB").batch("B-C", "C")
		site.cert("COA-L", "L").cert("COA-SUB", "SUB", state="Approved", docstatus=0)
		with self.assertRaises(Refused) as caught:
			site.run(Doc(rows=[row("B-C")]))
		self.assertIn("the certificate in force on lot record SUB, the nearest record with one", str(caught.exception))
		site.certs[1].update(workflow_state_1="Certificate Shared", docstatus=1)
		self.assertEqual(site.run(Doc(rows=[row("B-C")]))["refused"], [])

	def test_a_sub_lots_own_approved_coa_amb2_is_the_nearest_record_and_refuses_check_2(self):
		"""Decision 388 as built with 395 (a change from TASKS-406, which read COA AMB only): an Approved COA AMB2 of
		the sub-lot is a certificate in force by the certificates app's rule, so the sub-lot is the nearest record
		with a certificate; a COA AMB2 is never Certificate Shared and lists no customer, so check 2 refuses, even
		with a shared Pass COA AMB listing the customer on the lot above."""
		site = Site().lot("L").lot("SUB", parent="L").lot("C", parent="SUB").batch("B-C", "C")
		site.cert("COA-L", "L").cert2("C2-SUB", "SUB")
		with self.assertRaises(Refused) as caught:
			site.run(Doc(rows=[row("B-C")]))
		text = str(caught.exception)
		self.assertIn("check 2 (a COA AMB of the lot is Certificate Shared): the certificate in force on lot record SUB, the nearest record with one", text)
		self.assertIn("COA AMB2 C2-SUB (Approved, Pass)", text)  # its own type and state, not "COA AMB" and "-"
		# not in force (no filler recorded, a Draft, submitted): it does not hide the lot's shared certificate
		for case in (dict(filled_by=None), dict(state="Draft"), dict(state="Approved", docstatus=1)):
			with self.subTest(case=case):
				site.certs2[:] = []
				site.cert2("C2-SUB", "SUB", **case)
				self.assertEqual(site.run(Doc(rows=[row("B-C")]))["refused"], [])
		# a COA AMB2 beside a shared Pass COA AMB on the same record: the COA AMB is enough
		site.certs2[:] = []
		site.cert2("C2-L", "L")
		self.assertEqual(site.run(Doc(rows=[row("B-C")]))["refused"], [])

	def test_a_certificate_on_the_lot_covers_a_container_two_levels_down(self):
		site = Site().lot("L").lot("SUB", parent="L").lot("C", parent="SUB").batch("B-C", "C").cert("COA-1", "L")
		out = site.run(Doc(rows=[row("B-C")]))
		self.assertEqual((out["judged"], out["refused"]), (True, []))
		del site.certs[:]  # the same container with no certificate above it
		with self.assertRaises(Refused):
			site.run(Doc(rows=[row("B-C")]))

	def test_a_held_ancestor_above_a_passed_container_is_refused_naming_it(self):
		site = Site().lot("L", source="Hold action").lot("SUB", parent="L").lot("C", parent="SUB")
		site.batch("B-C", "C").cert("COA-1", "L")
		with self.assertRaises(Refused) as caught:
			site.run(Doc(rows=[row("B-C")]))
		self.assertIn("check 1 (released): the lot record L above its lot record C is on a hold (Hold action)", str(caught.exception))

	def test_a_loop_in_the_records_ends_the_walk(self):
		site = Site().lot("A", parent="B").lot("B", parent="A").batch("B-A", "A").cert("COA-1", "B")
		self.assertEqual(site.run(Doc(rows=[row("B-A")]))["refused"], [])


class TestFailClosed(unittest.TestCase):
	def test_a_batch_with_no_batch_amb_is_refused(self):
		site = Site().batch("B-X", None)
		with self.assertRaises(Refused) as caught:
			site.run(Doc(rows=[row("B-X")]))
		self.assertIn("Batch B-X, lot record none: check 1 (released): no Batch AMB is linked", str(caught.exception))

	def test_a_batch_tracked_row_with_no_lot_is_refused_and_a_plain_item_is_not_judged(self):
		with self.assertRaises(Refused) as caught:
			Site().run(Doc(rows=[row(None, item="IT")]))
		self.assertIn("row 1 of items: item IT, no lot named", str(caught.exception))
		out = Site().run(Doc(rows=[row(None, item="PLAIN")]))
		self.assertEqual((out["judged"], out["refused"]), (True, []))

	def test_a_packed_row_without_a_warehouse_takes_its_parent_rows(self):
		"""Review finding 7: in the override record."""
		site = Site(roles=("QC Hold Override",)).lot("L", status="Pending").batch("B-L", "L")
		parent = dict(row(None, item="BUNDLE"), name="ROW-1", warehouse="Finished")
		packed = dict(row("B-L"), warehouse=None, parent_detail_docname="ROW-1")
		doc = Doc(rows=[parent], packed=[packed])
		site.run(doc, "on_submit")
		self.assertIn("from Finished", doc.add_comment.call_args[0][1])

	def test_the_rows_of_a_product_bundle_are_judged(self):
		site = released_lot(Site())
		site.lots["L"]["quality_status"] = "Failed"
		with self.assertRaises(Refused) as caught:
			site.run(Doc(rows=[row(None, item="BUNDLE")], packed=[row("B-L", idx=1)]))
		self.assertIn("row 1 of packed_items: Batch B-L", str(caught.exception))

	def test_without_the_certificate_app_check_2_refuses(self):
		site = released_lot(Site(coa_installed=False))
		with self.assertRaises(Refused) as caught:
			site.run(Doc(rows=[row("B-L")]))
		self.assertIn("check 2", str(caught.exception))


class TestWhichDocumentsAndWhen(unittest.TestCase):
	def test_a_sales_invoice_with_update_stock_is_checked_both_ways(self):
		site = released_lot(Site())
		out = site.run(Doc("Sales Invoice", rows=[row("B-L")], update_stock=1))
		self.assertEqual((out["judged"], out["refused"]), (True, []))
		site.lots["L"]["quality_status"] = "Pending"
		with self.assertRaises(Refused):
			site.run(Doc("Sales Invoice", rows=[row("B-L")], update_stock=1))

	def test_a_sales_invoice_without_update_stock_is_not_checked(self):
		site = Site().lot("L", status="Pending").batch("B-L", "L")
		out = site.run(Doc("Sales Invoice", rows=[row("B-L")], update_stock=0))
		self.assertEqual(out["judged"], False)

	def test_a_return_is_not_checked(self):
		site = Site().lot("L", status="Pending").batch("B-L", "L")
		self.assertEqual(site.run(Doc(rows=[row("B-L")], is_return=1))["judged"], False)

	def test_the_switch_off_refuses_nothing(self):
		for switch in (None, 0, "0"):
			with self.subTest(switch=switch):
				site = Site(switch=switch).lot("L", status="Pending").batch("B-L", "L")
				out = site.run(Doc(rows=[row("B-L")]))
				self.assertEqual((out["judged"], out["why"]), (False, "switch off"))
		site = Site(switch=1).lot("L", status="Pending").batch("B-L", "L")
		with self.assertRaises(Refused):  # ... and on, the same document is refused
			site.run(Doc(rows=[row("B-L")]))

	def test_a_plain_save_and_a_cancel_are_not_judged(self):
		site = Site().lot("L", status="Pending").batch("B-L", "L")
		self.assertIsNone(site.run(Doc(rows=[row("B-L")], action="save")))
		self.assertIsNone(site.run(Doc(rows=[row("B-L")]), method="before_cancel"))

	def test_on_submit_is_a_second_line(self):
		site = Site().lot("L", status="Pending").batch("B-L", "L")
		with self.assertRaises(Refused):
			site.run(Doc(rows=[row("B-L")]), method="on_submit")


class TestOverride(unittest.TestCase):
	def test_the_override_user_is_allowed_with_the_stock_entry_gates_record(self):
		site = Site(roles=("QC Hold Override",)).lot("L", status="Pending").batch("B-L", "L")
		doc = Doc(rows=[row("B-L")])
		out = site.run(doc, "before_validate")
		self.assertEqual((out["overridden"], out["refused"][0]), (True, "row 1 of items: Batch B-L, lot record L"))
		doc.add_comment.assert_not_called()  # recorded at on_submit only, as the Stock Entry gate does
		site.run(doc, "on_submit")
		site.run(doc, "on_submit")
		doc.add_comment.assert_called_once()
		kind, text = doc.add_comment.call_args[0]
		self.assertEqual(kind, "Info")
		self.assertIn("QC hold override (submit) by user-a: row 1 of items: Batch B-L, lot record L (status Pending, qty 5.0, from Stores)", text)


	def test_an_override_under_a_hand_hold_passes_and_leaves_its_record(self):
		"""TASKS-414 (decision 401): QC Hold Override still passes the shipping check under a hand hold, recorded: ONE
		Info Comment at on_submit naming the held record; without the role the same document is refused."""
		site = Site(roles=("QC Hold Override",)).lot("L", status="Hold", source="Hold action").lot("S", parent="L")
		site.batch("B-S", "S").cert("COA-L", "L")
		doc = Doc(rows=[row("B-S")])
		out = site.run(doc, "before_validate")
		self.assertEqual((out["judged"], out["overridden"]), (True, True))
		self.assertEqual(out["refused"], ["row 1 of items: Batch B-S, lot record S"])
		doc.add_comment.assert_not_called()  # recorded at on_submit, once
		site.run(doc, "on_submit")
		site.run(doc, "on_submit")
		doc.add_comment.assert_called_once()
		kind, text = doc.add_comment.call_args[0]
		self.assertEqual(kind, "Info")
		self.assertIn("QC hold override (submit) by user-a: row 1 of items: Batch B-S, lot record S (status Hold action on L", text)
		site.roles = ("Sales User",)
		with self.assertRaises(Refused) as caught:
			site.run(Doc(rows=[row("B-S")]))
		self.assertIn("check 1 (released)", str(caught.exception))


class TestWiring(unittest.TestCase):
	def test_hooked_on_delivery_note_and_sales_invoice_at_submit_only(self):
		path = "rnd_warehouse_management.rnd_warehouse_management.shipping_check.check_shipping"
		for doctype in ("Delivery Note", "Sales Invoice"):
			with self.subTest(doctype=doctype):
				self.assertEqual(hooks.doc_events[doctype], {"before_validate": path, "on_submit": path})

	def test_no_new_role_and_no_new_setting(self):
		self.assertEqual(s.gate.OVERRIDE_ROLE, "QC Hold Override")
		self.assertEqual(s.SWITCH, "amb_shipping_check")


if __name__ == "__main__":
	unittest.main()
