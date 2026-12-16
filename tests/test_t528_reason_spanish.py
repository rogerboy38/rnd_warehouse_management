"""The reason text of plan_defaults (what the plan audit's W6 shows) in Spanish at its source (owner's ruling, point
10): Frappe 16.17.5's real `_` with Frappe's real CSV reader on this app's translations/es.csv.

Run with `python -m pytest tests/test_t528_reason_spanish.py` from the repository root.
"""

import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
APP = os.path.join(ROOT, "rnd_warehouse_management")

import frappe  # noqa: E402

from rnd_warehouse_management.rnd_warehouse_management import plan_defaults as pd  # noqa: E402

ES = os.path.join(APP, "translations", "es.csv")


class TestTheReasonInSpanishAtItsSource(unittest.TestCase):
    def translate(self):
        from frappe.translate import get_translation_dict_from_file

        table = get_translation_dict_from_file(ES, "es", "rnd_warehouse_management")  # Frappe's own CSV reader
        return mock.patch(
            "frappe.translate.get_all_translations", side_effect=lambda lang: table if lang == "es" else {}
        )

    def setUp(self):
        self._lang = getattr(frappe.local, "lang", None)
        frappe.local.lang = "en"

    def tearDown(self):
        frappe.local.lang = self._lang

    def test_the_three_reasons(self):
        rows = [
            dict(plant_code="Mix", item_code=None, item_group=None),
            dict(plant_code="Juice", item_code="ITEM-9", item_group=None),
            dict(plant_code="Juice", item_code="ITEM-9", item_group=None),
            dict(plant_code="Powder", item_code="ITEM-7", item_group=None),
        ]
        with self.translate():
            self.assertEqual(
                pd.match_row(rows, "Pulp", "ITEM-1", None, lang="es")[1],
                "ninguna fila de Valores de las Órdenes de Trabajo del Plan AMB es de la planta Pulp",
            )
            self.assertEqual(
                pd.match_row(rows, "Juice", "ITEM-9", None, lang="es")[1],
                "2 filas de Valores de las Órdenes de Trabajo del Plan AMB coinciden con la planta Juice y el artículo ITEM-9: no se aplica ninguna",
            )
            self.assertEqual(
                pd.match_row(rows, "Powder", "ITEM-1", None, lang="es")[1],
                "ninguna fila de Valores de las Órdenes de Trabajo del Plan AMB de la planta Powder coincide con el artículo ITEM-1 o su grupo",
            )

    def test_without_lang_the_sessions_language_as_before(self):
        with self.translate():
            self.assertEqual(
                pd.match_row([], "Juice", "ITEM-1", None)[1],
                "no row of AMB Plan Work Order Defaults is for plant Juice",
            )
            frappe.local.lang = "es"
            self.assertTrue(pd.match_row([], "Juice", "ITEM-1", None)[1].startswith("ninguna fila de "))


if __name__ == "__main__":
    unittest.main()
