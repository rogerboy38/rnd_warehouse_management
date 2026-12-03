# TASKS-428 F.3: the powder receipt's warehouses and the powder / laboratory item pairs. The readers and the
# validate live in powder_receipt.py.

from frappe.model.document import Document

from rnd_warehouse_management.rnd_warehouse_management.powder_receipt import validate_settings


class WarehouseQualitySettings(Document):
	def validate(self):
		validate_settings(self)
