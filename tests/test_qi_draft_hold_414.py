"""TASKS-414 Part B.3 (decision 402), DB-free: a rejected Quality Inspection proposes a DRAFT Quality Hold for the
Batch AMB its lot links, behind the site switch `rnd_qi_draft_hold` (off by default)."""

import importlib
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)

from rnd_warehouse_management.rnd_warehouse_management import qi_automation as qa  # noqa: E402

hooks = importlib.import_module("rnd_warehouse_management.hooks")


class QI(dict):
	def __init__(self, status="Rejected", batch_no="B-1", name="QI-1"):
		super().__init__(status=status, batch_no=batch_no, name=name)


def site(switch=1, amb="LOT-1", hold_doctype=True, existing=False, insert_raises=None, has_function=True):
	f = mock.MagicMock()
	f.conf = {} if switch is None else {"rnd_qi_draft_hold": switch}
	made = []

	def exists(dt, filters=None):
		if dt == "DocType":
			return hold_doctype if filters == "Quality Hold" else True
		if dt == "Quality Hold":
			return existing
		raise AssertionError(dt)

	f.db.exists.side_effect = exists
	f.get_meta.return_value.has_field.return_value = True
	f.db.get_value.side_effect = lambda dt, name, field: amb if (dt, field) == ("Batch", "custom_batch_amb") else None

	def make_draft(lot, quality_inspection, reason):
		if insert_raises:
			raise insert_raises
		made.append({"lot": lot, "quality_inspection": quality_inspection, "reason": reason})
		return "QH-1"

	def get_attr(path):
		if not has_function:
			raise AttributeError(path)
		assert path == qa.DRAFT_FOR_INSPECTION, path
		return make_draft

	f.get_attr.side_effect = get_attr
	return f, made


def run(qi, **kw):
	f, made = site(**kw)
	with mock.patch.object(qa, "frappe", f):
		return qa.draft_hold_on_qi_rejection(qi, "on_submit"), made, f


class TestTheDraftHold(unittest.TestCase):
	def test_a_rejected_inspection_of_a_linked_lot_makes_one_draft(self):
		out, made, f = run(QI())
		self.assertEqual(out, "QH-1")
		self.assertEqual(
			made,
			[{"lot": "LOT-1", "quality_inspection": "QI-1", "reason": "Quality Inspection QI-1 rejected (lot B-1)"}],
		)
		# decision 416: the handler writes no origin and inserts no document itself; the lot app's function does
		f.get_doc.assert_not_called()
		f.get_attr.assert_called_once_with(
			"amb_w_spc.sfc_manufacturing.doctype.quality_hold.quality_hold.draft_for_inspection"
		)

	def test_a_lot_app_without_the_function_is_logged_and_never_fails_the_inspection(self):
		out, made, f = run(QI(), has_function=False)
		self.assertEqual((out, made), (None, []))
		self.assertEqual(f.log_error.call_args.kwargs["title"], "Quality Hold Proposal Error")

	def test_the_switch_is_off_by_default_and_off_words_are_off(self):
		for switch in (None, 0, "0", "false", "off"):
			with self.subTest(switch=switch):
				out, made, _f = run(QI(), switch=switch)
				self.assertEqual((out, made), (None, []))

	def test_nothing_for_an_accepted_inspection_or_one_without_a_lot(self):
		for qi in (QI(status="Accepted"), QI(batch_no=None)):
			with self.subTest(qi=qi):
				self.assertEqual(run(qi)[1], [])

	def test_nothing_when_the_lot_links_no_batch_amb_or_the_doctype_is_absent(self):
		self.assertEqual(run(QI(), amb=None)[1], [])
		self.assertEqual(run(QI(), hold_doctype=False)[1], [])

	def test_a_second_submit_of_the_same_inspection_makes_no_second_draft(self):
		self.assertEqual(run(QI(), existing=True)[1], [])

	def test_a_failure_is_logged_and_never_fails_the_inspection(self):
		out, made, f = run(QI(), insert_raises=RuntimeError("boom"))
		self.assertIsNone(out)
		f.log_error.assert_called_once()
		self.assertEqual(f.log_error.call_args.kwargs["title"], "Quality Hold Proposal Error")


class TestWiring(unittest.TestCase):
	def test_hooked_on_inspection_submit_beside_the_non_conformance(self):
		base = "rnd_warehouse_management.rnd_warehouse_management.qi_automation."
		self.assertEqual(
			hooks.doc_events["Quality Inspection"]["on_submit"],
			[base + "create_non_conformity_on_qi_failure", base + "draft_hold_on_qi_rejection"],
		)


if __name__ == "__main__":
	unittest.main()
