"""TASKS-482b ruling 3: a Movement Type Master with an approval threshold basis and no threshold is refused on save.

The refusal is in the controller's validate(), so it holds for the desk form, REST and data import alike (the field's
`mandatory_depends_on` was checked only on the desk form). Empty, None and 0 count as no threshold. The test saves a
real MovementTypeMaster instance through Frappe's own save-time trigger, `Document.run_before_save_methods()` with
`_action = "save"` (what `Document.save()` runs before it writes); the DB, hooks, notifications, webhooks and server
scripts are fakes. Run with `python -m pytest tests/test_t482b_threshold.py` from the repository root.
"""

import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import frappe  # noqa: E402
import frappe.model.document as frappe_document  # noqa: E402

from rnd_warehouse_management.rnd_warehouse_management.doctype.movement_type_master import (  # noqa: E402
    movement_type_master as mtm,
)

EN = "Movement type 311 has an approval threshold basis ({0}) but no approval threshold: enter the threshold or clear the basis."
ES = (
    "El tipo de movimiento 311 tiene una base de umbral de aprobación ({0}) pero no tiene umbral de aprobación: "
    "indique el umbral o borre la base."
)


def movement_type(**fields):
    """A real MovementTypeMaster (not a mock): its own validate() and the other controller methods run."""
    doc = mtm.MovementTypeMaster.__new__(mtm.MovementTypeMaster)
    doc.__dict__.update(
        doctype="Movement Type Master",
        meta=frappe._dict(),
        name="311",
        movement_code="311",
        category="Transfer Posting",
        stock_movement_type="Transfer",
        requires_source_warehouse=1,
        requires_target_warehouse=1,
        approval_threshold_basis=None,
        approval_threshold=None,
        flags=frappe._dict(),
        _action="save",
    )
    doc.__dict__.update(fields)
    return doc


class TestTheThresholdIsRequiredOnSave(unittest.TestCase):
    def setUp(self):
        self.db = mock.Mock()
        for target, name, value in (
            (frappe, "db", self.db),
            (frappe, "session", frappe._dict(user="planner@example.invalid")),
            (frappe, "get_doc_hooks", mock.Mock(return_value={})),
            (frappe, "flags", frappe._dict()),
            (frappe, "message_log", []),
            (frappe_document, "run_webhooks", mock.Mock()),
            (frappe_document, "run_server_script_for_doc_event", mock.Mock()),
            (mtm.MovementTypeMaster, "run_notifications", mock.Mock()),
        ):
            p = mock.patch.object(target, name, value, create=True)
            p.start()
            self.addCleanup(p.stop)

    def save(self, **fields):
        doc = movement_type(**fields)
        doc.run_before_save_methods()
        return doc

    def assert_refused(self, basis, basis_es, threshold):
        with self.assertRaises(frappe.ValidationError) as cm:
            self.save(approval_threshold_basis=basis, approval_threshold=threshold)
        self.assertEqual(
            str(cm.exception), EN.format(basis) + " / " + ES.format(basis_es)
        )
        self.assertEqual(self.db.mock_calls, [])
        self.assertEqual(
            frappe.message_log[-1].message, str(cm.exception)
        )  # the sentence reaches the user

    def test_a_basis_without_a_threshold_is_refused_in_english_and_spanish(self):
        for threshold in (None, "", 0, 0.0, "0", "0.0", " 0 "):
            with self.subTest(threshold=threshold):
                self.assert_refused("Quantity", "Cantidad", threshold)
                self.assert_refused("Value", "Valor", threshold)

    def test_the_refusal_is_a_validation_error_from_validate(self):
        doc = movement_type(approval_threshold_basis="Quantity", approval_threshold=0)
        with self.assertRaises(frappe.ValidationError):
            doc.validate()
        self.assertNotIsInstance(frappe.ValidationError("x"), frappe.PermissionError)

    def test_a_basis_with_a_threshold_saves(self):
        for basis in ("Quantity", "Value"):
            for threshold in (5, 0.5, 1000):
                doc = self.save(
                    approval_threshold_basis=basis, approval_threshold=threshold
                )
                self.assertEqual(
                    (doc.approval_threshold_basis, doc.approval_threshold),
                    (basis, threshold),
                )
                self.assertEqual(doc.modified_by, "planner@example.invalid")

    def test_no_basis_saves_with_or_without_a_threshold(self):
        for threshold in (None, "", 0, 7):
            doc = self.save(approval_threshold_basis="", approval_threshold=threshold)
            self.assertEqual(doc.approval_threshold, threshold)
        self.save()  # neither field set

    def test_a_threshold_given_as_text_is_read_as_a_number(self):
        # second read: Frappe casts the Float only at the database write, after validate()
        doc = self.save(approval_threshold_basis="Quantity", approval_threshold="5")
        self.assertEqual(doc.approval_threshold, "5")

    def test_a_negative_threshold_is_refused_like_zero(self):
        # TASKS-482c ruling 1: number or text, the same sentence as empty or 0
        for threshold in (-1, -0.5, "-1", " -2.5 "):
            with self.subTest(threshold=threshold):
                self.assert_refused("Quantity", "Cantidad", threshold)
                self.assert_refused("Value", "Valor", threshold)

    def test_the_smallest_positive_threshold_saves(self):
        for threshold in (0.001, "0.001", 0.0005, "1e-9", 0.000000001):
            with self.subTest(threshold=threshold):
                doc = self.save(approval_threshold_basis="Value", approval_threshold=threshold)
                self.assertEqual(doc.approval_threshold, threshold)

    def test_nan_inf_and_values_the_column_rounds_to_zero_are_refused(self):
        # second read: nan/inf would fail at the database with a raw error; below 1e-9 the decimal(21,9) column
        # stores 0, the state the ruling forbids
        for threshold in ("nan", "inf", "-inf", float("nan"), float("inf"), "1e-10", 0.0000000004, "abc"):
            with self.subTest(threshold=threshold):
                self.assert_refused("Quantity", "Cantidad", threshold)


if __name__ == "__main__":
    unittest.main()
