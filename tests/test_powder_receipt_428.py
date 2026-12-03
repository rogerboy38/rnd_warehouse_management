"""TASKS-428 F.3, DB-free: the Single "Warehouse Quality Settings", its child "Powder Laboratory Pair", and the
readers of powder_receipt.py (settings, is_powder_item, laboratory_pair, is_dry_work_order) as INTERFACES.md fixes
them. Every allowing case is paired with the same case refused (or answered no) when one thing is changed."""

import ast
import csv
import importlib
import json
import os
import sys
import unittest
from unittest import mock

import frappe as real_frappe

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
PKG = os.path.join(ROOT, "rnd_warehouse_management")
MOD = os.path.join(PKG, "rnd_warehouse_management")
DT = os.path.join(MOD, "doctype")

from rnd_warehouse_management.rnd_warehouse_management import powder_receipt as pr  # noqa: E402

hooks = importlib.import_module("rnd_warehouse_management.hooks")

S = "Warehouse Quality Settings"


def load(path):
	with open(path, encoding="utf-8") as fh:
		return json.load(fh)


SETTINGS_JSON = os.path.join(DT, "warehouse_quality_settings", "warehouse_quality_settings.json")
PAIR_JSON = os.path.join(DT, "powder_laboratory_pair", "powder_laboratory_pair.json")


class Refused(Exception):
	pass


def fake(
	singles=None, pairs=(), pair_doctype=True, work_orders=None, bom_items=(), warehouses=None, has_flag=True
):
	"""singles: the Single's values; pairs: rows (dicts with parent/parenttype/parentfield/idx); work_orders: name ->
	{production_item, bom_no}; bom_items: {(bom, item)}; warehouses: name -> {is_group, custom_qc_hold}."""
	work_orders, warehouses = work_orders or {}, warehouses or {}
	f = mock.MagicMock()
	f._dict = real_frappe._dict
	f.db.get_singles_dict.side_effect = (
		lambda dt, *a, **k: real_frappe._dict(singles or {}) if dt == S else {}
	)

	def exists(dt, name=None, *a, **k):
		if dt == "DocType":
			return name == pr.PAIR_DOCTYPE and pair_doctype
		if dt == "BOM Item":
			return (name["parent"], name["item_code"]) in set(bom_items) and name.get("parenttype") == "BOM"
		raise AssertionError(dt)

	f.db.exists.side_effect = exists

	def get_all(dt, filters=None, fields=None, order_by=None, **k):
		assert dt == pr.PAIR_DOCTYPE, dt
		f.pair_filters = filters
		rows = [r for r in pairs if all(r.get(key) == val for key, val in (filters or {}).items())]
		rows.sort(key=lambda r: r.get("idx", 0))
		return [real_frappe._dict({fn: r.get(fn) for fn in fields}) for r in rows]

	f.get_all.side_effect = get_all

	def get_value(dt, name, field=None, as_dict=False, **k):
		if dt == "Work Order":
			wo = work_orders.get(name)
			return real_frappe._dict({fn: wo.get(fn) for fn in field}) if wo else None
		if dt == "Warehouse":
			return (warehouses.get(name) or {}).get(field)
		raise AssertionError(dt)

	f.db.get_value.side_effect = get_value
	meta = mock.MagicMock()
	meta.has_field.side_effect = lambda fn: has_flag
	f.get_meta.return_value = meta
	f.throw.side_effect = lambda msg, *a, **k: (_ for _ in ()).throw(Refused(msg))
	return f


def pair(powder, lab, idx=1, parent=S, parentfield="powder_laboratory_pairs"):
	return {
		"powder_item": powder,
		"laboratory_item": lab,
		"idx": idx,
		"parent": parent,
		"parenttype": parent,
		"parentfield": parentfield,
	}


class Case(unittest.TestCase):
	def run_with(self, f, fn, *args, **kw):
		with mock.patch.object(pr, "frappe", f), mock.patch.object(pr, "_", lambda s: s):
			return fn(*args, **kw)


class TestDocTypes(unittest.TestCase):
	def test_the_single_has_the_interface_fields(self):
		d = load(SETTINGS_JSON)
		self.assertEqual((d["name"], d["issingle"], d["module"]), (S, 1, "RND Warehouse Management"))
		by = {x["fieldname"]: x for x in d["fields"]}
		for fn in pr.WAREHOUSE_FIELDS:
			self.assertEqual((by[fn]["fieldtype"], by[fn]["options"]), ("Link", "Warehouse"), fn)
			self.assertIn('"is_group","=",0', by[fn]["link_filters"].replace(" ", ""), fn)
		self.assertEqual(by["kg_per_cunete"]["fieldtype"], "Float")
		self.assertEqual(
			(by["powder_laboratory_pairs"]["fieldtype"], by["powder_laboratory_pairs"]["options"]),
			("Table", "Powder Laboratory Pair"),
		)
		self.assertEqual(d["field_order"], [x["fieldname"] for x in d["fields"]])
		self.assertTrue(d.get("track_changes"))
		self.assertFalse(any(x.get("default") for x in d["fields"]), "no settings value is shipped")

	def test_the_child_has_the_two_item_links(self):
		d = load(PAIR_JSON)
		self.assertEqual(
			(d["name"], d["istable"], d["module"]), ("Powder Laboratory Pair", 1, "RND Warehouse Management")
		)
		by = {x["fieldname"]: x for x in d["fields"]}
		for fn in ("powder_item", "laboratory_item"):
			self.assertEqual((by[fn]["fieldtype"], by[fn]["options"], by[fn]["reqd"]), ("Link", "Item", 1))
		self.assertEqual(d["permissions"], [])

	def test_only_quality_manager_and_system_manager_hold_rights(self):
		perms = load(SETTINGS_JSON)["permissions"]
		self.assertEqual(sorted(p["role"] for p in perms), sorted(pr.WRITE_ROLES))
		for p in perms:
			self.assertEqual((p.get("read"), p.get("write"), p.get("permlevel", 0)), (1, 1, 0), p["role"])

	def test_the_module_folder_and_the_controller(self):
		with open(os.path.join(PKG, "modules.txt"), encoding="utf-8") as fh:
			self.assertIn("RND Warehouse Management", fh.read().splitlines())
		mod = importlib.import_module(
			"rnd_warehouse_management.rnd_warehouse_management.doctype.warehouse_quality_settings.warehouse_quality_settings"
		)
		doc = mock.MagicMock()
		with mock.patch.object(mod, "validate_settings") as v:
			mod.WarehouseQualitySettings.validate(doc)
		v.assert_called_once_with(doc)
		importlib.import_module(
			"rnd_warehouse_management.rnd_warehouse_management.doctype.powder_laboratory_pair.powder_laboratory_pair"
		).PowderLaboratoryPair  # noqa: B018

	def test_no_warehouse_record_and_no_settings_value_is_a_fixture(self):
		shipped = {x["doctype"] for x in hooks.fixtures}
		for dt in ("Warehouse", S, "Powder Laboratory Pair", "Singles", "Warehouse Type"):
			self.assertNotIn(dt, shipped)
		names = " ".join(os.listdir(os.path.join(PKG, "fixtures")))
		for word in ("warehouse.json", "warehouse_quality", "singles", "powder"):
			self.assertNotIn(word, names)


class TestSettings(Case):
	def test_values_and_none_when_empty(self):
		f = fake(
			singles={"powder_receiving_warehouse": "RCV - X", "qc_hold_warehouse": "", "kg_per_cunete": 0},
			pairs=[
				pair("P2", "L2", idx=2),
				pair("P1", "L1", idx=1),
				pair("PX", "LX", parent="Other"),
				pair("PY", "LY", parentfield="other_table"),
			],
		)
		s = self.run_with(f, pr.settings)
		self.assertEqual(s.powder_receiving_warehouse, "RCV - X")
		for key in (
			"powder_rejected_warehouse",
			"qc_hold_warehouse",
			"sfg_powder_warehouse",
			"kg_per_cunete",
		):
			self.assertIsNone(s[key], key)
		self.assertEqual(
			[(p.powder_item, p.laboratory_item) for p in s.powder_laboratory_pairs],
			[("P1", "L1"), ("P2", "L2")],
		)
		self.assertEqual(
			f.pair_filters, {"parent": S, "parenttype": S, "parentfield": "powder_laboratory_pairs"}
		)
		self.assertIsInstance(s, real_frappe._dict)

	def test_kg_per_cunete_when_set(self):
		s = self.run_with(fake(singles={"kg_per_cunete": "25"}), pr.settings)
		self.assertEqual(s.kg_per_cunete, 25.0)

	def test_before_migrate_every_key_is_empty(self):
		s = self.run_with(fake(singles=None, pairs=[pair("P1", "L1")], pair_doctype=False), pr.settings)
		self.assertEqual(s.powder_laboratory_pairs, [])
		self.assertTrue(all(s[k] is None for k in pr.WAREHOUSE_FIELDS))


class TestRecognition(Case):
	PAIRS = [pair("P1", "L1"), pair("P2", "L2", idx=2), pair("P3", "L1", idx=3)]
	WOS = {
		"WO-DRY": {"production_item": "P1", "bom_no": "BOM-P1"},
		"WO-LAB": {"production_item": "L1", "bom_no": "BOM-L1"},
		"WO-LAB3": {"production_item": "L1", "bom_no": "BOM-L1-FROM-P3"},
		"WO-LAB-NOBOM": {"production_item": "L1", "bom_no": None},
		"WO-LAB-WRONG": {"production_item": "L1", "bom_no": "BOM-L1-OTHER"},
		"WO-MIX": {"production_item": "MIX", "bom_no": "BOM-MIX"},
	}
	BOMS = {
		("BOM-L1", "P1"),
		("BOM-L1-FROM-P3", "P3"),
		("BOM-L1-OTHER", "OTHER"),
		("BOM-MIX", "L1"),
		("BOM-MIX", "P1"),
	}

	def f(self, pairs=None):
		return fake(pairs=self.PAIRS if pairs is None else pairs, work_orders=self.WOS, bom_items=self.BOMS)

	def test_is_powder_item(self):
		self.assertTrue(self.run_with(self.f(), pr.is_powder_item, "P1"))
		self.assertFalse(self.run_with(self.f(), pr.is_powder_item, "L1"))
		self.assertFalse(self.run_with(self.f(), pr.is_powder_item, None))
		self.assertFalse(self.run_with(self.f(pairs=[]), pr.is_powder_item, "P1"))

	def test_laboratory_pair_needs_the_lab_item_and_a_bom_that_consumes_its_powder(self):
		self.assertEqual(
			dict(self.run_with(self.f(), pr.laboratory_pair, "WO-LAB")),
			{"powder_item": "P1", "laboratory_item": "L1"},
		)
		self.assertEqual(self.run_with(self.f(), pr.laboratory_pair, "WO-LAB3").powder_item, "P3")
		for wo in ("WO-LAB-NOBOM", "WO-LAB-WRONG", "WO-MIX", "WO-DRY", "NO-SUCH", None):
			self.assertIsNone(self.run_with(self.f(), pr.laboratory_pair, wo), wo)
		self.assertIsNone(self.run_with(self.f(pairs=[]), pr.laboratory_pair, "WO-LAB"))

	def test_is_dry_work_order(self):
		self.assertTrue(self.run_with(self.f(), pr.is_dry_work_order, "WO-DRY"))
		for wo in ("WO-LAB", "WO-MIX", "NO-SUCH", None):
			self.assertFalse(self.run_with(self.f(), pr.is_dry_work_order, wo), wo)
		self.assertFalse(self.run_with(self.f(pairs=[]), pr.is_dry_work_order, "WO-DRY"))


class Doc(dict):
	pass


GOOD = {
	"RCV": {"is_group": 0, "custom_qc_hold": 1},
	"REJ": {"is_group": 0, "custom_qc_hold": 1},
	"QC6": {"is_group": 0, "custom_qc_hold": 1},
	"SFG": {"is_group": 0, "custom_qc_hold": 0},
	"GRP": {"is_group": 1, "custom_qc_hold": 0},
	"NOFLAG": {"is_group": 0, "custom_qc_hold": 0},
}


def settings_doc(**over):
	d = Doc(
		powder_receiving_warehouse="RCV",
		powder_rejected_warehouse="REJ",
		qc_hold_warehouse="QC6",
		sfg_powder_warehouse="SFG",
		kg_per_cunete=25,
		powder_laboratory_pairs=[{"idx": 1, "powder_item": "P1", "laboratory_item": "L1"}],
	)
	d.update(over)
	return d


class TestValidate(Case):
	def check(self, doc, has_flag=True):
		f = fake(warehouses=GOOD, has_flag=has_flag)
		return self.run_with(f, pr.validate_settings, doc), f

	def test_a_good_settings_passes_without_warning(self):
		warnings, f = self.check(settings_doc())
		self.assertEqual(warnings, [])
		f.msgprint.assert_not_called()

	def test_each_warehouse_must_be_a_leaf(self):
		for fn in pr.WAREHOUSE_FIELDS:
			with self.assertRaises(Refused, msg=fn) as cm:
				self.check(settings_doc(**{fn: "GRP"}))
			self.assertIn("group warehouse", str(cm.exception))

	def test_one_warehouse_in_two_fields_is_refused(self):
		with self.assertRaises(Refused):
			self.check(settings_doc(qc_hold_warehouse="RCV"))

	def test_negative_kg_and_a_pair_of_one_item_are_refused(self):
		with self.assertRaises(Refused):
			self.check(settings_doc(kg_per_cunete=-1))
		with self.assertRaises(Refused):
			self.check(
				settings_doc(
					powder_laboratory_pairs=[{"idx": 1, "powder_item": "P1", "laboratory_item": "P1"}]
				)
			)

	def test_a_hold_warehouse_without_the_flag_is_a_warning_not_a_refusal(self):
		for fn in pr.HOLD_WAREHOUSE_FIELDS:
			warnings, f = self.check(settings_doc(**{fn: "NOFLAG"}))
			self.assertEqual(len(warnings), 1, fn)
			self.assertIn("NOFLAG", warnings[0])
			f.msgprint.assert_called_once()
		warnings, _f = self.check(settings_doc(sfg_powder_warehouse="NOFLAG"))
		self.assertEqual(warnings, [], "SFG Aloe Vera Powder is not a hold warehouse")

	def test_without_the_flag_field_the_three_hold_warehouses_warn(self):
		warnings, _f = self.check(settings_doc(), has_flag=False)
		self.assertEqual(len(warnings), 3)

	def test_empty_settings_pass(self):
		warnings, _f = self.check(Doc())
		self.assertEqual(warnings, [])


def _literals(path):
	out = []
	with open(path, encoding="utf-8") as fh:
		tree = ast.parse(fh.read())
	for node in ast.walk(tree):
		if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "_" and node.args:
			if isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
				out.append(node.args[0].value)
	return out


def spanish():
	with open(os.path.join(PKG, "translations", "es.csv"), encoding="utf-8", newline="") as fh:
		rows = list(csv.reader(fh))
	for r in rows:
		assert len(r) == 3 and r[0] and r[1] and r[0] != r[1], r
	return {r[0]: r[1] for r in rows}


class TestSpanish(unittest.TestCase):
	def test_every_sentence_and_label_of_f3_is_in_spanish(self):
		es = spanish()
		wanted = list(_literals(os.path.join(MOD, "powder_receipt.py"))) + list(pr._LABELS.values())
		for path in (SETTINGS_JSON, PAIR_JSON):
			d = load(path)
			wanted += [d["name"], d["description"]]
			wanted += [x[k] for x in d["fields"] for k in ("label", "description") if x.get(k)]
		missing = [w for w in wanted if w not in es]
		self.assertEqual(missing, [])
		for src in wanted:
			self.assertEqual(
				sorted(src.count("{%d}" % i) for i in range(5)),
				sorted(es[src].count("{%d}" % i) for i in range(5)),
				src,
			)


if __name__ == "__main__":
	unittest.main()
