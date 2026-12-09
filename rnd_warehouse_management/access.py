"""TASKS-482 H.2: the role check that is the first statement of every whitelisted function of this app.

Each whitelisted function calls `require_roles(<CLASS>)` before it reads anything. A class is the tuple of roles
allowed in; tests/test_t482_role_checks.py holds the table function -> class and fails on any whitelisted function
that is not in the table or whose first statement is not its class's check. The rule for choosing a class: a
function that only reads gets the roles that may read the DocType whose data it returns; a function that writes or
acts gets the roles that may write the DocType it changes (the standard DocPerm rows of ERPNext 16 / this app).
"""

import frappe

SYSTEM_MANAGERS = ("System Manager",)
# Movement Type Master (this app): read = System Manager, Stock Manager, Stock User
MOVEMENT_TYPE_READERS = ("System Manager", "Stock Manager", "Stock User")
# Stock Entry Approval Rule (this app): read = System Manager, Warehouse Manager, Stock User
APPROVAL_RULE_READERS = ("System Manager", "Warehouse Manager", "Stock User")
# stock_entry.get_movement_type_details_for_ui serves the Stock Entry Approval Rule form (movement_type change), whose
# writers include Warehouse Manager: the union of the two reader classes above
MOVEMENT_TYPE_OR_RULE_READERS = (
    "System Manager",
    "Stock Manager",
    "Stock User",
    "Warehouse Manager",
)
# Stock Entry Audit Log (this app): read = System Manager, Warehouse Manager, Stock User, Auditor; create = System Manager
AUDIT_LOG_READERS = ("System Manager", "Warehouse Manager", "Stock User", "Auditor")
AUDIT_LOG_WRITERS = ("System Manager",)
# page "approval-dashboard" (this app): the page's roles
APPROVAL_DASHBOARD_ROLES = (
    "System Manager",
    "Stock User",
    "Warehouse Manager",
    "Warehouse Supervisor",
)
# Work Order (ERPNext): write = Manufacturing User; read = Manufacturing User, Stock User
WORK_ORDER_READERS = ("System Manager", "Manufacturing User", "Stock User")
WORK_ORDER_WRITERS = ("System Manager", "Manufacturing User")
# Warehouse (ERPNext): write = Item Manager; read = Item Manager, Stock/Sales/Purchase/Accounts/Manufacturing User
WAREHOUSE_READERS = (
    "System Manager",
    "Item Manager",
    "Stock User",
    "Sales User",
    "Purchase User",
    "Accounts User",
    "Manufacturing User",
)
WAREHOUSE_WRITERS = ("System Manager", "Item Manager")
# Stock Ledger Entry / Bin data (ERPNext Stock module)
STOCK_READERS = ("System Manager", "Stock Manager", "Stock User")
# batch genealogy and CoA read Batch (Item Manager), Quality Inspection (Quality Manager), Stock Ledger (Stock User)
TRACEABILITY_READERS = (
    "System Manager",
    "Item Manager",
    "Quality Manager",
    "Stock User",
)
# the batch quality status is a quality decision: Quality Inspection write = Quality Manager
QUALITY_WRITERS = ("System Manager", "Quality Manager")
# TASKS-482b ruling 1: two roles shipped by this app (created at install and at every migrate, install.py):
# "IoT Device" for the devices' API users, "IoT Reader" for people who read the IoT data. Desk User is in neither class.
IOT_DEVICE = "IoT Device"
IOT_READER = "IoT Reader"
IOT_READERS = ("System Manager", IOT_READER, IOT_DEVICE)
IOT_WRITERS = ("System Manager", IOT_DEVICE)

CLASSES = (
    "SYSTEM_MANAGERS",
    "MOVEMENT_TYPE_READERS",
    "APPROVAL_RULE_READERS",
    "MOVEMENT_TYPE_OR_RULE_READERS",
    "AUDIT_LOG_READERS",
    "AUDIT_LOG_WRITERS",
    "APPROVAL_DASHBOARD_ROLES",
    "WORK_ORDER_READERS",
    "WORK_ORDER_WRITERS",
    "WAREHOUSE_READERS",
    "WAREHOUSE_WRITERS",
    "STOCK_READERS",
    "TRACEABILITY_READERS",
    "QUALITY_WRITERS",
    "IOT_READERS",
    "IOT_WRITERS",
)


def require_roles(roles):
    """Return if the session user holds one of `roles`; otherwise raise frappe.PermissionError (HTTP 403)."""
    if set(roles) & set(frappe.get_roles()):
        return
    sentence = (
        "You do not have a role that may use this function (one of: {0}). / "
        "No tiene un rol que pueda usar esta función (uno de: {0}).".format(
            ", ".join(roles)
        )
    )
    # queue the sentence in _server_messages: without it the caller sees a bare 403 unless tracebacks are on.
    # msgprint only appends to the request's message log (no database read); failing to show it never stops
    # the refusal.
    try:
        frappe.msgprint(sentence, title="Not permitted / No permitido", indicator="red")
    except Exception:  # noqa: BLE001
        pass
    raise frappe.PermissionError(sentence)
