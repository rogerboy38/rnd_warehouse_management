from .__version__ import __version__ as app_version

app_name = "rnd_warehouse_management"
app_title = "RND Warehouse Management"
app_publisher = "MiniMax Agent"
app_description = "Professional warehouse management system with SAP-style movement types, dual-signature workflows, and Red/Green zone logic for ERPNext"
app_icon = "fa fa-warehouse"
app_color = "#3498db"
app_email = "support@minimax.com"
app_license = "MIT"

required_apps = ["frappe", "erpnext"]

# Override Workspace to prevent orphan deletion during bench migrate
override_doctype_class = {
    "Stock Entry Audit Log": "rnd_warehouse_management.rnd_warehouse_management.doctype.stock_entry_audit_log.stock_entry_audit_log.StockEntryAuditLog",
    "Stock Entry Approval Rule": "rnd_warehouse_management.rnd_warehouse_management.doctype.stock_entry_approval_rule.stock_entry_approval_rule.StockEntryApprovalRule",
    "Movement Type Master": "rnd_warehouse_management.rnd_warehouse_management.doctype.movement_type_master.movement_type_master.MovementTypeMaster",
}

# Run workspace orphan fix before migration (Frappe GitHub Issue #37799)
# before_migrate = ["amb_w_tds.patches.v13_5.restore_amb_workspaces.execute"]

has_website_permission = {
    "Warehouse": "rnd_warehouse_management.permissions.warehouse_query",
    "Stock Entry": "rnd_warehouse_management.permissions.stock_entry_query"
}

website_route_rules = [
    {"from_route": "/warehouse-dashboard", "to_route": "rnd_warehouse_management/dashboard"},
    {"from_route": "/gi-gt-slip/<path:name>", "to_route": "rnd_warehouse_management/print-gi-gt-slip"}
]

# Include JS and CSS
app_include_css = ["/assets/rnd_warehouse_management/css/warehouse_management.css"]
app_include_js = [
    "/assets/rnd_warehouse_management/js/warehouse_management.js"
]

web_include_css = []
web_include_js = []

# Include Specific DocType Assets
doctype_js = {
    "Stock Entry": "public/js/stock_entry.js",
    "Work Order": "public/js/work_order.js"
}

doctype_list_js = {
    "Stock Entry": "public/js/stock_entry_list.js"
}

# DocType Event Hooks
doc_events = {
    "Stock Entry": {
        "before_insert": "rnd_warehouse_management.rnd_warehouse_management.workflow_utils.reset_workflow_state_on_amend",
        "before_validate": "rnd_warehouse_management.rnd_warehouse_management.stock_entry.before_validate",
        "before_save": "rnd_warehouse_management.rnd_warehouse_management.stock_entry.before_save",
        "before_submit": "rnd_warehouse_management.rnd_warehouse_management.stock_entry.before_submit",
        "on_submit": "rnd_warehouse_management.rnd_warehouse_management.stock_entry.on_submit",
        "before_cancel": "rnd_warehouse_management.rnd_warehouse_management.stock_entry.before_cancel",
        "on_cancel": "rnd_warehouse_management.rnd_warehouse_management.stock_entry.on_cancel",
        "on_update_after_submit": "rnd_warehouse_management.rnd_warehouse_management.stock_entry.on_update_after_submit"
    },
    "Work Order": {
        "before_insert": [
            "rnd_warehouse_management.rnd_warehouse_management.workflow_utils.reset_workflow_state_on_amend",
            # TASKS-500 A3: the plant defaults of a plan-made order; inert while "AMB Plan Work Order Defaults" has no row
            "rnd_warehouse_management.rnd_warehouse_management.plan_defaults.before_insert",
        ],
        "after_insert": "rnd_warehouse_management.rnd_warehouse_management.plan_defaults.after_insert",
        "before_save": "rnd_warehouse_management.rnd_warehouse_management.work_order.before_save",
        "on_submit": "rnd_warehouse_management.rnd_warehouse_management.work_order.on_submit"
    },
    # the Production Plan confirmation workflow: every hook is inert until its Workflow record is active (pp_workflow)
    "Production Plan": {
        "before_insert": "rnd_warehouse_management.rnd_warehouse_management.pp_workflow.before_insert",
        "before_validate": "rnd_warehouse_management.rnd_warehouse_management.pp_workflow.before_validate",
        "before_cancel": "rnd_warehouse_management.rnd_warehouse_management.pp_workflow.before_cancel",
        "on_discard": "rnd_warehouse_management.rnd_warehouse_management.pp_workflow.on_discard",
        "on_update": "rnd_warehouse_management.rnd_warehouse_management.pp_workflow.on_update",
    },
    # TASKS-544 item 3 (ruling 91): the Production Plan Track Changes setting is locked while its workflow is on
    "Property Setter": {
        "before_validate": "rnd_warehouse_management.rnd_warehouse_management.pp_workflow.property_setter_before_validate",
        "on_trash": "rnd_warehouse_management.rnd_warehouse_management.pp_workflow.property_setter_on_trash",
    },
    # owner ruling in the TASKS-544 session, "Lock the workflow too": the Production Plan confirmation's Workflow
    "Workflow": {
        "before_validate": "rnd_warehouse_management.rnd_warehouse_management.pp_workflow.workflow_before_validate",
        "on_trash": "rnd_warehouse_management.rnd_warehouse_management.pp_workflow.workflow_on_trash",
        "before_rename": "rnd_warehouse_management.rnd_warehouse_management.pp_workflow.workflow_before_rename",
    },
    "Warehouse": {
        # TASKS-344 H-3: before_validate runs before Frappe honours ignore_validate; before_save does not
        "before_validate": "rnd_warehouse_management.rnd_warehouse_management.warehouse.before_validate",
        "before_save": "rnd_warehouse_management.rnd_warehouse_management.warehouse.before_save"
    },
    "Quality Inspection": {
        "on_submit": [
            "rnd_warehouse_management.rnd_warehouse_management.qi_automation.create_non_conformity_on_qi_failure",
            # TASKS-414 Part B.3 (decision 402): a draft Quality Hold; inert until site config rnd_qi_draft_hold is 1
            "rnd_warehouse_management.rnd_warehouse_management.qi_automation.draft_hold_on_qi_rejection",
        ]
    },
    # TASKS-406 (decisions 295, 297, 298, 323): the shipping check; inert until site config amb_shipping_check is 1
    "Delivery Note": {
        "before_validate": "rnd_warehouse_management.rnd_warehouse_management.shipping_check.check_shipping",
        "on_submit": "rnd_warehouse_management.rnd_warehouse_management.shipping_check.check_shipping"
    },
    "Sales Invoice": {
        "before_validate": "rnd_warehouse_management.rnd_warehouse_management.shipping_check.check_shipping",
        "on_submit": "rnd_warehouse_management.rnd_warehouse_management.shipping_check.check_shipping"
    }
}

# Fixtures
fixtures = [
    # MIGCH-P1-5/C8: hand-made site DocType this app depends on (validate_sap_movement_type
    # reads it). Shipped as fixtures so fresh installs are self-contained (was: undocumented
    # site surgery; crash fingerprint on clean installs). 14 rows as of 2026-07-14.
    {"doctype": "DocType",        "filters": [["name", "=", "Movement Type"]]},
    {"doctype": "Movement Type"},
    {"doctype": "Custom Field",    "filters": [["module", "=", "RND"]]},
    {"doctype": "Property Setter", "filters": [["module", "=", "RND"]]},
    {"doctype": "Workflow",        "filters": [["document_type", "in", ["Work Order", "Stock Entry"]]]},
    # 2.2.0: masters and the role used by "Work Order Scheduling" (name filters, never bare doctypes)
    {"doctype": "Workflow State",  "filters": [["name", "in", ["Draft", "Scheduled", "Cancelled"]]]},
    {"doctype": "Workflow Action Master", "filters": [["name", "in", ["Schedule", "Cancel"]]]},
    {"doctype": "Role",            "filters": [["name", "in", ["Planeacion", "QC Hold Override"]]]},
    {"doctype": "Notification",    "filters": [["module", "=", "RND"], ["is_standard", "=", 0]]},
]

override_whitelisted_methods = {
    "erpnext.stock.doctype.stock_entry.stock_entry.make_stock_entry": "rnd_warehouse_management.rnd_warehouse_management.stock_entry.make_custom_stock_entry"
}

scheduler_events = {
    "cron": {
        "*/5 * * * *": [
            "rnd_warehouse_management.rnd_warehouse_management.warehouse_monitoring.run_temperature_monitoring"
        ]
    },
    "hourly": [
        "rnd_warehouse_management.rnd_warehouse_management.tasks.update_zone_status"
    ],
    "daily": [
        "rnd_warehouse_management.rnd_warehouse_management.tasks.cleanup_expired_signatures",
        "rnd_warehouse_management.rnd_warehouse_management.tasks.generate_warehouse_reports",
    ]
}

after_install = "rnd_warehouse_management.install.after_install"
# 2.2.0: map existing Work Orders to "Work Order Scheduling" (runs after sync_fixtures; idempotent)
# 2.4.1 (TASKS-482b ruling 1): create the IoT roles when missing (idempotent; also called by after_install)
after_migrate = [
    "rnd_warehouse_management.rnd_warehouse_management.workflow_utils.after_migrate_work_order_workflow",
    "rnd_warehouse_management.install.ensure_app_roles",
]
after_uninstall = "rnd_warehouse_management.uninstall.after_uninstall"

boot_session = "rnd_warehouse_management.boot.boot_session"

permission_query_conditions = {
    "Stock Entry": "rnd_warehouse_management.rnd_warehouse_management.stock_entry.get_permission_query_conditions",
    "Work Order": "rnd_warehouse_management.rnd_warehouse_management.work_order.get_permission_query_conditions"
}

jinja = {
    "methods": [
        "rnd_warehouse_management.rnd_warehouse_management.utils.get_signature_image",
        "rnd_warehouse_management.rnd_warehouse_management.utils.format_sap_movement_type",
        "rnd_warehouse_management.rnd_warehouse_management.utils.get_zone_status_badge"
    ]
}
