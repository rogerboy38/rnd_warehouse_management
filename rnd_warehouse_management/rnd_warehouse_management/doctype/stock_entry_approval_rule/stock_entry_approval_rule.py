# Copyright (c) 2025, MiniMax Agent and contributors
# For license information, please see license.txt

import frappe
from rnd_warehouse_management.access import APPROVAL_RULE_READERS, require_roles
from frappe.model.document import Document
from frappe import _

class StockEntryApprovalRule(Document):
	"""Stock Entry Approval Rule DocType"""
	
	def validate(self):
		"""Validate the approval rule"""
		# TASKS-482 H.1: retired field; a save (form, REST, data import) never stores text in it
		self.conditional_logic = None
		self.validate_approval_level()
		self.validate_unique_rule()
	
	def validate_approval_level(self):
		"""Validate approval level is within acceptable range"""
		if self.approval_level < 1 or self.approval_level > 5:
			frappe.throw(_("Approval Level must be between 1 and 5"))
	
	def validate_unique_rule(self):
		"""Validate that no duplicate rule exists for same movement type and level"""
		if self.is_new():
			filters = {
				"movement_type": self.movement_type,
				"approval_level": self.approval_level,
				"enabled": 1
			}
		else:
			filters = {
				"movement_type": self.movement_type,
				"approval_level": self.approval_level,
				"enabled": 1,
				"name": ["!=", self.name]
			}
		
		existing = frappe.db.exists("Stock Entry Approval Rule", filters)
		if existing:
			frappe.throw(_("An active approval rule already exists for Movement Type {0} at Level {1}").format(
				self.movement_type, self.approval_level))


@frappe.whitelist()
def get_approval_rules_for_movement_type(movement_type, stock_entry_data=None):
	"""Get all applicable approval rules for a movement type"""
	require_roles(APPROVAL_RULE_READERS)
	if not movement_type:
		return []
	
	# Get all enabled rules for this movement type
	rules = frappe.get_all(
		"Stock Entry Approval Rule",
		filters={"movement_type": movement_type, "enabled": 1},
		fields=["name", "approval_level", "approver_role", "approver_user", 
				"approval_sequence", "escalation_days"],
		order_by="approval_level asc"
	)
	
	# TASKS-482 H.1: the stored `conditional_logic` text is never evaluated (it was eval'd with the real frappe);
	# `stock_entry_data` is accepted for callers and ignored, so every enabled rule applies.
	return rules


@frappe.whitelist()
def get_next_approvers(movement_type, current_level=0, stock_entry_data=None):
	"""Get next approvers for a stock entry"""
	require_roles(APPROVAL_RULE_READERS)
	next_level = int(current_level) + 1
	
	# Get rules for next level
	rules = frappe.get_all(
		"Stock Entry Approval Rule",
		filters={
			"movement_type": movement_type,
			"approval_level": next_level,
			"enabled": 1
		},
		fields=["name", "approver_role", "approver_user", "approval_sequence", "send_notification"]
	)
	
	if not rules:
		return None
	
	# TASKS-482 H.1: no stored expression is evaluated; `stock_entry_data` is accepted and ignored.

	# Build approver list
	approvers = []
	for rule in rules:
		if rule.approver_user:
			approvers.append({
				"user": rule.approver_user,
				"role": rule.approver_role,
				"sequence": rule.approval_sequence,
				"send_notification": rule.send_notification
			})
		else:
			# Get all users with the approver role
			users_with_role = frappe.get_all(
				"Has Role",
				filters={"role": rule.approver_role, "parenttype": "User"},
				fields=["parent as user"]
			)
			
			for user in users_with_role:
				approvers.append({
					"user": user.user,
					"role": rule.approver_role,
					"sequence": rule.approval_sequence,
					"send_notification": rule.send_notification
				})
	
	return approvers
