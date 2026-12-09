"""
Quality Inspection Automation for Phase 5.2
Auto-creates Quality Inspection on Stock Entry (Manufacture) submission
"""
import frappe
from frappe.utils import now_datetime, nowdate

_OFF_WORDS = ("", "0", "false", "no", "off", "none", "null")


def _switch_on(value):
    """The site-config switch read with care (TASKS-365, VM3 S-1): a hand-edited `"0"` or `"false"` in quotes is OFF,
    as the number 0 and `false` are. Any text that is a zero number (`"0.0"`, `" 0 "`) is off too; other text is on."""
    if isinstance(value, str):
        text = value.strip().lower()
        if text in _OFF_WORDS:
            return False
        try:
            return float(text) != 0
        except ValueError:
            return True
    return bool(value)


def create_quality_inspection_on_manufacture(doc, method=None):
    """Auto-create Quality Inspection when a Manufacture Stock Entry is submitted"""
    # Only trigger for Manufacture purpose
    if doc.purpose != "Manufacture" and doc.stock_entry_type != "Manufacture":
        return

    # Switch (TASKS-335 D-10): site_config key `rnd_auto_quality_inspection`; absent = on (unchanged),
    # 0/false = no automatic inspection. No migrate, no DocType; a bench/site-config edit + restart.
    if not _switch_on(frappe.conf.get("rnd_auto_quality_inspection", 1)):
        return
    
    # Get finished goods items from the stock entry
    for item in doc.items:
        # Only create QI for finished goods (items with target warehouse, positive qty)
        if not item.t_warehouse or item.is_finished_item != 1:
            continue
        
        # Check if item has a quality inspection template
        qi_template = frappe.db.get_value("Item", item.item_code, "quality_inspection_template")
        if not qi_template:
            continue
        
        try:
            # Get template parameters
            template_doc = frappe.get_doc("Quality Inspection Template", qi_template)
            
            # Create Quality Inspection
            qi = frappe.get_doc({
                "doctype": "Quality Inspection",
                "inspection_type": "In Process",
                "reference_type": "Stock Entry",
                "reference_name": doc.name,
                "item_code": item.item_code,
                "item_name": item.item_name,
                "sample_size": 1,
                "inspected_by": frappe.session.user,
                "quality_inspection_template": qi_template,
                "batch_no": item.batch_no or "",
                "status": "Pending",
                "posting_date": nowdate(),
                "posting_time": now_datetime().strftime("%H:%M:%S"),
                "description": f"Auto-generated QI for {doc.name} - {item.item_code}"
            })
            
            # Copy readings from template
            if template_doc.item_quality_inspection_parameter:
                for param in template_doc.item_quality_inspection_parameter:
                    qi.append("readings", {
                        "specification": param.specification,
                        "value": "",
                        "min_value": param.min_value if hasattr(param, 'min_value') else 0,
                        "max_value": param.max_value if hasattr(param, 'max_value') else 0,
                        "status": "Pending"
                    })
            
            qi.insert(ignore_permissions=True)
            
            # Link QI back to Work Order if exists
            # `custom_work_order` is not shipped by any app's fixtures (TASKS-335): write it only
            # where a site has defined it, never raise 1054 after the inspection is already inserted.
            if doc.work_order and frappe.get_meta("Quality Inspection").has_field("custom_work_order"):
                qi.db_set("custom_work_order", doc.work_order)
            
            frappe.msgprint(
                f"Quality Inspection {qi.name} auto-created for {item.item_code}",
                title="QI Auto-Created",
                indicator="blue"
            )
            
        except Exception as e:
            # frappe.log_error(title, message): the class is the title, the detail is the message
            frappe.log_error(
                title="QI Auto-Creation Error",
                message=f"Failed to create QI for SE {doc.name}, Item {item.item_code}: {str(e)}",
            )


def create_non_conformity_on_qi_failure(doc, method=None):
    """Auto-create Non-Conformity when Quality Inspection is rejected"""
    if doc.status != "Rejected":
        return
    
    # Check if NC already exists for this QI
    existing_nc = frappe.db.exists("Non Conformance", {"custom_quality_inspection": doc.name})
    if existing_nc:
        return
    
    try:
        # Get failed parameters
        failed_params = []
        if hasattr(doc, 'readings'):
            for reading in doc.readings:
                if reading.status == "Rejected":
                    failed_params.append(f"{reading.specification}: {reading.reading_1} (Range: {reading.min_value}-{reading.max_value})")
        
        nc = frappe.get_doc({
            "doctype": "Non Conformance",
            "title": f"QI Failure - {doc.item_code} - {doc.name}",
            "nc_type": "Product Non-Conformity",
            "description": f"Quality Inspection {doc.name} REJECTED for item {doc.item_code}.\n\nFailed Parameters:\n" + "\n".join(failed_params),
            "custom_quality_inspection": doc.name,
            "custom_batch_no": doc.batch_no or "",
            "custom_item_code": doc.item_code or "",
            "status": "Open"
        })
        nc.insert(ignore_permissions=True)
        
        frappe.msgprint(
            f"Non-Conformity {nc.name} auto-created for rejected QI {doc.name}",
            title="NC Auto-Created",
            indicator="red"
        )
        
    except Exception as e:
        frappe.log_error(
            title="NC Auto-Creation Error",
            message=f"Failed to create NC for QI {doc.name}: {str(e)}",
        )


# TASKS-414 Part B.3 (decision 402): a rejected Quality Inspection proposes a hold. Site config switch, OFF by
# default; read with `_switch_on` like the other switches of this module.
DRAFT_HOLD_SWITCH = "rnd_qi_draft_hold"
HOLD_DOCTYPE = "Quality Hold"  # amb_w_spc (TASKS-414 Part B.1); read by name, the app is not imported
# TASKS-419 (decision 416): amb_w_spc's server-only function that makes the inspection's draft (not whitelisted).
# TASKS-482d ruling 4: the call in draft_hold_on_qi_rejection names it as a literal; the tests check the two agree.
DRAFT_FOR_INSPECTION = "amb_w_spc.sfc_manufacturing.doctype.quality_hold.quality_hold.draft_for_inspection"


def draft_hold_on_qi_rejection(doc, method=None):
    """Quality Inspection `on_submit` (decision 402): when the inspection is Rejected and its lot (`batch_no`) links a
    Batch AMB, create a DRAFT Quality Hold for that record: origin "Quality Inspection", linked to the inspection,
    the reason naming it. A draft is not in force: Quality submits it (and is then checked as any placer) or
    discards it. Nothing when the switch is off, the lot links no Batch AMB, the Quality Hold DocType is absent, or a
    hold already names this inspection. Returns the draft's name or None. A failure to propose (also: an amb_w_spc
    without `draft_for_inspection`) is logged under a stable title and never fails the inspection's submit (as the
    Non Conformance proposal above). The draft is made by amb_w_spc's `draft_for_inspection` (decision 416): the
    server sets origin and the link; a hand-made hold cannot carry them, so it cannot suppress this draft."""
    if not _switch_on(frappe.conf.get(DRAFT_HOLD_SWITCH, 0)):
        return None
    if doc.get("status") != "Rejected" or not doc.get("batch_no"):
        return None
    if not frappe.db.exists("DocType", HOLD_DOCTYPE):
        return None
    if not frappe.get_meta("Batch").has_field("custom_batch_amb"):
        return None
    lot = frappe.db.get_value("Batch", doc.get("batch_no"), "custom_batch_amb")
    if not lot:
        return None
    if frappe.db.exists(HOLD_DOCTYPE, {"quality_inspection": doc.get("name"), "docstatus": ["<", 2]}):
        return None
    try:
        # TASKS-419 (decision 416): the draft is made by the lot app's own server function, looked up when called.
        # It marks the document with a key a client cannot send, and only a hold made through it keeps origin
        # "Quality Inspection" and the link to the inspection; a hold made any other way is "By hand" with no link.
        # It inserts a draft (a system proposal, whoever submits the inspection); submitting it is Quality's act.
        make_draft = frappe.get_attr("amb_w_spc.sfc_manufacturing.doctype.quality_hold.quality_hold.draft_for_inspection")
        name = make_draft(
            lot, doc.get("name"), f"Quality Inspection {doc.get('name')} rejected (lot {doc.get('batch_no')})"
        )
        frappe.msgprint(
            f"A draft Quality Hold {name} for lot record {lot} was proposed: Quality submits it to put the lot on hold.",
            title="Quality Hold proposed",
            indicator="orange",
        )
        return name
    except Exception as e:
        frappe.log_error(
            title="Quality Hold Proposal Error",
            message=f"Failed to propose a Quality Hold for QI {doc.get('name')}: {str(e)}",
        )
        return None
