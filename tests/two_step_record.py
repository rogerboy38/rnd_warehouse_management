"""The Production Plan Confirmation record as the two-step versions' `enable` left it, frozen (not read from the
module): the states and transitions of e12b11a's `spec_states()` / `spec_transitions()` (Quality Engineer), and
63837e7's (the same with Quality Manager; checked equal when this file was written). For TASKS-537 item 7 (ruling 81):
`enable` of the one-confirmation head over a site one of those versions enabled.
"""

E12B11A_STATES = [
    {
        "state": "Draft",
        "doc_status": "0",
        "allow_edit": "Planeacion",
        "update_field": "amb_production_confirmed_by",
        "update_value": None,
        "evaluate_as_expression": 0,
        "send_email": 0,
    },
    {
        "state": "Draft",
        "doc_status": "0",
        "allow_edit": "Manufacturing User",
        "update_field": "amb_production_confirmed_by",
        "update_value": None,
        "evaluate_as_expression": 0,
        "send_email": 0,
    },
    {
        "state": "Awaiting Production",
        "doc_status": "0",
        "allow_edit": "Planeacion",
        "update_field": None,
        "update_value": None,
        "evaluate_as_expression": 0,
        "send_email": 0,
    },
    {
        "state": "Awaiting Production",
        "doc_status": "0",
        "allow_edit": "Manufacturing User",
        "update_field": None,
        "update_value": None,
        "evaluate_as_expression": 0,
        "send_email": 0,
    },
    {
        "state": "Awaiting Quality",
        "doc_status": "0",
        "allow_edit": "Planeacion",
        "update_field": "amb_production_confirmed_by",
        "update_value": "frappe.session.user",
        "evaluate_as_expression": 1,
        "send_email": 0,
    },
    {
        "state": "Awaiting Quality",
        "doc_status": "0",
        "allow_edit": "Manufacturing User",
        "update_field": "amb_production_confirmed_by",
        "update_value": "frappe.session.user",
        "evaluate_as_expression": 1,
        "send_email": 0,
    },
    {
        "state": "Confirmed",
        "doc_status": "0",
        "allow_edit": "Planeacion",
        "update_field": None,
        "update_value": None,
        "evaluate_as_expression": 0,
        "send_email": 0,
    },
    {
        "state": "Confirmed",
        "doc_status": "0",
        "allow_edit": "Manufacturing User",
        "update_field": None,
        "update_value": None,
        "evaluate_as_expression": 0,
        "send_email": 0,
    },
    {
        "state": "Submitted",
        "doc_status": "1",
        "allow_edit": "Planeacion",
        "update_field": None,
        "update_value": None,
        "evaluate_as_expression": 0,
        "send_email": 0,
    },
    {
        "state": "Submitted",
        "doc_status": "1",
        "allow_edit": "Manufacturing User",
        "update_field": None,
        "update_value": None,
        "evaluate_as_expression": 0,
        "send_email": 0,
    },
    {
        "state": "Cancelled",
        "doc_status": "2",
        "allow_edit": "Planeacion",
        "update_field": None,
        "update_value": None,
        "evaluate_as_expression": 0,
        "send_email": 0,
    },
    {
        "state": "Cancelled",
        "doc_status": "2",
        "allow_edit": "Manufacturing User",
        "update_field": None,
        "update_value": None,
        "evaluate_as_expression": 0,
        "send_email": 0,
    },
]

E12B11A_TRANSITIONS = [
    {
        "state": "Draft",
        "action": "Request Confirmation",
        "next_state": "Awaiting Production",
        "allowed": "Planeacion",
        "allow_self_approval": 1,
        "condition": None,
        "send_email_to_creator": 0,
    },
    {
        "state": "Awaiting Production",
        "action": "Confirm Production",
        "next_state": "Awaiting Quality",
        "allowed": "Manufacturing Manager",
        "allow_self_approval": 0,
        "condition": None,
        "send_email_to_creator": 0,
    },
    {
        "state": "Awaiting Quality",
        "action": "Confirm Quality",
        "next_state": "Confirmed",
        "allowed": "Quality Engineer",
        "allow_self_approval": 0,
        "condition": "doc.amb_production_confirmed_by != frappe.session.user",
        "send_email_to_creator": 0,
    },
    {
        "state": "Confirmed",
        "action": "Submit",
        "next_state": "Submitted",
        "allowed": "Planeacion",
        "allow_self_approval": 1,
        "condition": None,
        "send_email_to_creator": 0,
    },
    {
        "state": "Awaiting Production",
        "action": "Send Back",
        "next_state": "Draft",
        "allowed": "Manufacturing Manager",
        "allow_self_approval": 1,
        "condition": None,
        "send_email_to_creator": 0,
    },
    {
        "state": "Awaiting Production",
        "action": "Send Back",
        "next_state": "Draft",
        "allowed": "Quality Engineer",
        "allow_self_approval": 1,
        "condition": None,
        "send_email_to_creator": 0,
    },
    {
        "state": "Awaiting Quality",
        "action": "Send Back",
        "next_state": "Draft",
        "allowed": "Manufacturing Manager",
        "allow_self_approval": 1,
        "condition": None,
        "send_email_to_creator": 0,
    },
    {
        "state": "Awaiting Quality",
        "action": "Send Back",
        "next_state": "Draft",
        "allowed": "Quality Engineer",
        "allow_self_approval": 1,
        "condition": None,
        "send_email_to_creator": 0,
    },
    {
        "state": "Confirmed",
        "action": "Send Back",
        "next_state": "Draft",
        "allowed": "Manufacturing Manager",
        "allow_self_approval": 1,
        "condition": None,
        "send_email_to_creator": 0,
    },
    {
        "state": "Confirmed",
        "action": "Send Back",
        "next_state": "Draft",
        "allowed": "Quality Engineer",
        "allow_self_approval": 1,
        "condition": None,
        "send_email_to_creator": 0,
    },
]

# the rights each version's enable recorded on the Production Plan
E12B11A_RIGHTS = (("Manufacturing Manager", ("read", "write")), ("Quality Engineer", ("read", "write")))
V63837E7_RIGHTS = (("Manufacturing Manager", ("read", "write")), ("Quality Manager", ("read", "write")))


def two_step_record(quality_role="Quality Engineer", active=1, workflow="Production Plan Confirmation", fields=None):
    """The record as a dict for the record sites of test_t528_install: e12b11a's (Quality Engineer) or 63837e7's
    (Quality Manager)."""
    swap = {"Quality Engineer": quality_role}
    return {
        "doctype": "Workflow",
        "name": workflow,
        **(fields or {}),
        "is_active": active,
        "states": [dict(r) for r in E12B11A_STATES],
        "transitions": [dict(t, allowed=swap.get(t["allowed"], t["allowed"])) for t in E12B11A_TRANSITIONS],
    }
