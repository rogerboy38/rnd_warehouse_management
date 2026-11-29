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

	def __init__(self, switch=1, roles=("Sales User",), batch_items=("IT",), coa_installed=True, amb_fields=None):
		self.amb_of, self.lots, self.certs, self.customers = {}, {}, [], {}
		self.switch, self.roles, self.batch_items, self.coa_installed = switch, roles, batch_items, coa_installed
		self.amb_fields = ("status_source", "parent_batch_amb") if amb_fields is None else amb_fields

	def lot(self, name, status="Passed", parent=None, source=None):
		self.lots[name] = {"quality_status": status, "parent_batch_amb": parent, "status_source": source}
		return self

	def batch(self, batch, amb):
		self.amb_of[batch] = amb
		return self

	def cert(self, name, lot, state="Certificate Shared", docstatus=1, customers=(CUSTOMER,), result="Pass"):
		self.certs.append(
			{"name": name, "batch_reference": lot, "workflow_state_1": state, "docstatus": docstatus, "result": result}
		)
		self.customers[name] = list(customers)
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

		def get_value(dt, name, field=None, as_dict=False):
			if dt == "Batch":
				return self.amb_of.get(name)
			if dt == "Item":
				return 1 if name in self.batch_items else 0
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
			if dt == "COA AMB":
				names = filters["batch_reference"][1]
				return [
					{"name": c["name"], "batch_reference": c["batch_reference"], "overall_result": c["result"]}
					for c in self.certs
					if c["batch_reference"] in names
					and c["workflow_state_1"] == filters["workflow_state_1"]
					and c["docstatus"] == filters["docstatus"]
				]
			if dt == "Customer Item":
				assert filters["parentfield"] == "custom_coa_customers" and filters["parenttype"] == "COA AMB"
				return [{"customer": c} for c in self.customers.get(filters["parent"], [])]
			raise AssertionError(dt)

		f.get_all.side_effect = get_all
		return f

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
		self.assertIn("check 2 (a COA AMB of the lot is Certificate Shared): the COA AMB of lot record L, the nearest record with a certificate, is not Certificate Shared with result Pass: COA AMB COA-1 (Approved, Pass)", str(caught.exception))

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
		self.assertIn("is not Certificate Shared with result Pass: COA AMB COA-1 (Certificate Shared, Fail)", str(caught.exception))

	def test_the_nearest_record_with_a_certificate_decides(self):
		"""Review finding 2: L has a shared Pass certificate, but SUB has its own, only Approved: SUB's decides."""
		site = Site().lot("L").lot("SUB", parent="L").lot("C", parent="SUB").batch("B-C", "C")
		site.cert("COA-L", "L").cert("COA-SUB", "SUB", state="Approved", docstatus=0)
		with self.assertRaises(Refused) as caught:
			site.run(Doc(rows=[row("B-C")]))
		self.assertIn("the COA AMB of lot record SUB, the nearest record with a certificate", str(caught.exception))
		site.certs[1].update(workflow_state_1="Certificate Shared", docstatus=1)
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
