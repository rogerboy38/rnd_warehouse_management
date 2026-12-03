"""
Stock Entry customizations for RND Warehouse Management
"""
import frappe
from frappe.model.document import Document

class CustomStockEntry(Document):
	"""Custom Stock Entry with warehouse management features"""
	
	def before_save(self):
		"""Execute before saving the Stock Entry"""
		super().before_save()
		self.validate_sap_movement_type()
		self.set_zone_status()
		self.validate_signatures()
	
	def before_submit(self):
		"""Execute before submitting the Stock Entry"""
		super().before_submit()
		self.validate_required_signatures()
		self.validate_warehouse_permissions()
	
	def on_submit(self):
		"""Execute after submitting the Stock Entry"""
		super().on_submit()
		self.update_work_order_zone_status()
		self.update_warehouse_utilization()
		self.log_temperature_compliance()
	
	def on_cancel(self):
		"""Execute after cancelling the Stock Entry"""
		super().on_cancel()
		self.reverse_warehouse_utilization()
		self.log_cancellation_reason()

	def validate_sap_movement_type(self):
		"""Validate SAP movement type mapping"""
		if self.custom_movement_type and not self.custom_sap_movement_type:
			# Map internal movement type to SAP code
			movement_type_doc = frappe.get_doc("Movement Type", self.custom_movement_type)
			if movement_type_doc and movement_type_doc.sap_movement_code:
				self.custom_sap_movement_type = movement_type_doc.sap_movement_code
	
	def set_zone_status(self):
		"""Set Red/Green zone status based on warehouses"""
		if self.to_warehouse:
			to_wh = frappe.get_doc("Warehouse", self.to_warehouse)
			if hasattr(to_wh, 'custom_is_zone_warehouse') and to_wh.custom_is_zone_warehouse:
				self.custom_zone_type = to_wh.custom_zone_type
	
	def validate_signatures(self):
		"""Validate required signatures based on movement type"""
		if self.custom_movement_type:
			movement_type = frappe.get_doc("Movement Type", self.custom_movement_type)
			if movement_type.requires_dual_signature:
				if not self.custom_operator_signature:
					frappe.throw("Operator signature is required for this movement type")
				if not self.custom_supervisor_signature:
					frappe.throw("Supervisor signature is required for this movement type")
	
	def validate_required_signatures(self):
		"""Validate all required signatures before submission"""
		if self.custom_movement_type:
			movement_type = frappe.get_doc("Movement Type", self.custom_movement_type)
			if movement_type.requires_dual_signature:
				if not self.custom_operator_signature:
					frappe.throw("Cannot submit: Operator signature is missing")
				if not self.custom_supervisor_signature:
					frappe.throw("Cannot submit: Supervisor signature is missing")
	
	def validate_warehouse_permissions(self):
		"""Validate user has permission for source/destination warehouses"""
		# Implementation depends on your permission structure
		pass
	
	def update_work_order_zone_status(self):
		"""Update work order with zone completion status"""
		if self.work_order and self.custom_zone_type:
			wo = frappe.get_doc("Work Order", self.work_order)
			if not hasattr(wo, 'custom_zone_status'):
				frappe.db.set_value("Work Order", self.work_order, "custom_zone_status", {})
			
			zone_status = frappe.parse_json(wo.custom_zone_status) if wo.custom_zone_status else {}
			zone_status[self.custom_zone_type] = "Completed"
			frappe.db.set_value("Work Order", self.work_order, "custom_zone_status", frappe.as_json(zone_status))
	
	def update_warehouse_utilization(self):
		"""Update warehouse utilization after stock movement"""
		warehouses_to_update = set()
		if self.from_warehouse:
			warehouses_to_update.add(self.from_warehouse)
		if self.to_warehouse:
			warehouses_to_update.add(self.to_warehouse)
		
		for warehouse in warehouses_to_update:
			self._update_single_warehouse_utilization(warehouse)
	
	def _update_single_warehouse_utilization(self, warehouse_name):
		"""Update utilization for a single warehouse"""
		from frappe.utils import now_datetime
		
		# Calculate current stock value in warehouse
		result = frappe.db.sql("""
			SELECT SUM(actual_qty * valuation_rate) as total_value
			FROM `tabStock Ledger Entry`
			WHERE warehouse = %s AND is_cancelled = 0
		""", warehouse_name)
		
		total_value = result[0][0] if result and result[0][0] else 0
		
		# Get warehouse capacity
		wh = frappe.get_doc("Warehouse", warehouse_name)
		if hasattr(wh, 'custom_max_capacity') and wh.custom_max_capacity:
			utilization = (total_value / wh.custom_max_capacity) * 100 if wh.custom_max_capacity > 0 else 0
			
			# Update warehouse
			frappe.db.set_value("Warehouse", warehouse_name, {
				"custom_current_utilization": round(utilization, 2),
				"custom_last_capacity_update": now_datetime()
			})
	
	def reverse_warehouse_utilization(self):
		"""Reverse warehouse utilization updates on cancellation"""
		# On cancellation, utilization will be recalculated on next stock movement
		# We just need to trigger a recalculation
		warehouses_to_update = set()
		if self.from_warehouse:
			warehouses_to_update.add(self.from_warehouse)
		if self.to_warehouse:
			warehouses_to_update.add(self.to_warehouse)
		
		for warehouse in warehouses_to_update:
			self._update_single_warehouse_utilization(warehouse)
	
	def log_temperature_compliance(self):
		"""Log temperature compliance for temperature-controlled warehouses"""
		if self.to_warehouse:
			wh = frappe.get_doc("Warehouse", self.to_warehouse)
			if hasattr(wh, 'custom_requires_monitoring') and wh.custom_requires_monitoring:
				# Check if temperature is within range at time of submission
				current_temp = wh.custom_current_temperature if hasattr(wh, 'custom_current_temperature') else None
				min_temp = wh.custom_min_temperature if hasattr(wh, 'custom_min_temperature') else None
				max_temp = wh.custom_max_temperature if hasattr(wh, 'custom_max_temperature') else None
				
				if current_temp is not None and min_temp is not None and max_temp is not None:
					if min_temp <= current_temp <= max_temp:
						status = "Within Range"
					else:
						status = "Out of Range"
					
					# Create compliance log
					frappe.get_doc({
						"doctype": "Temperature Compliance Log",
						"warehouse": self.to_warehouse,
						"stock_entry": self.name,
						"temperature": current_temp,
						"min_threshold": min_temp,
						"max_threshold": max_temp,
						"status": status,
						"timestamp": now_datetime()
					}).insert(ignore_permissions=True)
	
	def log_cancellation_reason(self):
		"""Log reason for stock entry cancellation"""
		# This would be implemented based on your business requirements
		pass

# Hooks
def on_update_after_submit(doc, method=None):
	"""Hook: After updating submitted Stock Entry"""
	pass

def get_permission_query_conditions(user):
	"""Permission query conditions for Stock Entry - FIXED VERSION"""
	if not user:
		user = frappe.session.user
	
	user_roles = frappe.get_roles(user)
	
	# Define role-based warehouse access
	role_warehouse_access = {
		"Warehouse Manager": "1=1",  # Access to all
		"Stock User": "1=1",        # Access to all
		"Production Manager": "(`tabStock Entry`.purpose in ('Material Issue', 'Material Transfer'))",
		"Sales User": "(`tabStock Entry`.purpose = 'Material Issue' AND `tabStock Entry`.to_warehouse LIKE '%FG%')"
	}
	
	# Check for full access roles first (Warehouse Manager, Stock User)
	full_access_roles = ["Warehouse Manager", "Stock User"]
	has_full_access = any(role in full_access_roles for role in user_roles)
	
	if has_full_access:
		return "1=1"
	
	# For non-full-access users, apply role-specific conditions
	conditions = []
	for role in user_roles:
		if role in role_warehouse_access:
			condition = role_warehouse_access[role]
			if condition not in conditions:  # Avoid duplicates
				conditions.append(condition)
	
	return " OR ".join(conditions) if conditions else "0=1"


def can_approve(user, stock_entry):
    """Check if user can approve the stock entry
    
    Args:
        user: The user to check approval permission for
        stock_entry: The stock entry document or name
        
    Returns:
        bool: True if user can approve, False otherwise
    """
    if not user:
        user = frappe.session.user
    
    if isinstance(stock_entry, str):
        stock_entry = frappe.get_doc("Stock Entry", stock_entry)
    
    user_roles = frappe.get_roles(user)
    
    # System Manager can always approve
    if "System Manager" in user_roles:
        return True
    
    # Stock Manager can approve
    if "Stock Manager" in user_roles:
        return True
    
    # Warehouse Manager can approve
    if "Warehouse Manager" in user_roles:
        return True
        
    # Check approval rules if they exist
    try:
        approval_rules = frappe.get_all("Stock Entry Approval Rule",
            filters={"enabled": 1},
            fields=["approver_role", "movement_type"]
        )
        
        for rule in approval_rules:
            if rule.approver_role in user_roles:
                if not rule.movement_type or rule.movement_type == stock_entry.get("custom_movement_type"):
                    return True
    except Exception:
        pass
    
    return False


# Module-level functions for doc_events hooks in hooks.py
# These wrapper functions are called by Frappe's doc_events system

def before_save(doc, method):
    """Hook for before_save event - called by hooks.py doc_events"""
    # The CustomStockEntry class methods handle the actual logic
    # This wrapper is needed because doc_events expects module-level functions
    pass

def before_validate(doc, method):
    """QC hold gate, first line for a submit: Frappe runs before_validate for save and submit BEFORE it honours
    `doc.flags.ignore_validate`, so this one is not skipped by a caller that turned validation off (TASKS-342)."""
    from rnd_warehouse_management.rnd_warehouse_management.qc_hold_gate import check_qc_hold_release
    check_qc_hold_release(doc, method)

def before_submit(doc, method):
    """Hook for before_submit event (the QC hold gate now runs at before_validate): the powder receipt's stock
    gates G1-G4 (TASKS-428 F.4), inert while Warehouse Quality Settings is empty"""
    from rnd_warehouse_management.rnd_warehouse_management.powder_gates import check_powder_gates
    check_powder_gates(doc, method)

def on_submit(doc, method):
    """Hook for on_submit event - QC hold second line, the powder gates' second line (only when ignore_validate
    skipped before_submit, TASKS-428 F.4), then Phase 5.2: Auto-create QI on Manufacture"""
    from rnd_warehouse_management.rnd_warehouse_management.qc_hold_gate import check_qc_hold_release
    check_qc_hold_release(doc, method)
    from rnd_warehouse_management.rnd_warehouse_management.powder_gates import check_powder_gates
    check_powder_gates(doc, method)
    from rnd_warehouse_management.rnd_warehouse_management.qi_automation import create_quality_inspection_on_manufacture
    create_quality_inspection_on_manufacture(doc, method)

def before_cancel(doc, method):
    """Hook for before_cancel event: QC hold gate for a cancel that takes a lot out of a hold warehouse, then G2 at a
    cancel (TASKS-428 review finding 4): a cancel that takes stock out of Powder Rejected needs Quality Manager"""
    from rnd_warehouse_management.rnd_warehouse_management.qc_hold_gate import check_qc_hold_release
    check_qc_hold_release(doc, method)
    from rnd_warehouse_management.rnd_warehouse_management.powder_gates import check_rejected_cancel
    check_rejected_cancel(doc, method)

def on_cancel(doc, method):
    """Hook for on_cancel event: QC hold second line and G2's second line at a cancel, only when ignore_validate
    skipped before_cancel"""
    from rnd_warehouse_management.rnd_warehouse_management.qc_hold_gate import check_qc_hold_release
    check_qc_hold_release(doc, method)
    from rnd_warehouse_management.rnd_warehouse_management.powder_gates import check_rejected_cancel
    check_rejected_cancel(doc, method)

def on_update_after_submit(doc, method):
    """Hook for on_update_after_submit event"""
    pass


# Whitelisted API functions for UI
@frappe.whitelist()
def get_movement_type_details_for_ui(movement_type):
    """Get movement type details for UI - called from stock_entry.js
    
    Args:
        movement_type: The Movement Type Master code (e.g., '561', '311')
        
    Returns:
        dict: Movement type details including stock_entry_type, description, etc.
    """
    if not movement_type:
        return {}
    
    try:
        movement_doc = frappe.get_doc("Movement Type Master", movement_type)
        return {
            "stock_entry_type": movement_doc.erpnext_stock_entry_purpose or "",
            "description": movement_doc.description or "",
            "description_es": movement_doc.get("description_es") or movement_doc.description or "",
            "requires_batch": movement_doc.get("requires_batch") or 0,
            "requires_serial_no": movement_doc.get("requires_serial_no") or 0,
            "requires_source_warehouse": movement_doc.get("requires_source_warehouse") or 0,
            "requires_target_warehouse": movement_doc.get("requires_target_warehouse") or 0
        }
    except frappe.DoesNotExistError:
        frappe.log_error(f"Movement Type Master {movement_type} not found", "get_movement_type_details_for_ui")
        return {}
    except Exception as e:
        frappe.log_error(f"Error getting movement type details: {str(e)}", "get_movement_type_details_for_ui")
        return {}
