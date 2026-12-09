"""TASKS-482 H.3: the fixed checks of a Movement Type Master, evaluated for one stock-entry data set.

The checks are ordinary fields of the movement type (allowed source / target warehouses, required lot quality
status, required signatures, approval threshold) plus the named rule of H.4; nothing stored on a record is ever run. `evaluate_fixed_checks`
returns {"passed": True} or the first refusal as one English and one Spanish sentence. It is NOT called from Stock
Entry save or submit: the Stock Entry flow does not read Movement Type Master today, and wiring it belongs to the
scan-to-move design. It is not whitelisted.

The stock-entry data set is a dict shaped like a Stock Entry: from_warehouse, to_warehouse, items (rows with
s_warehouse, t_warehouse, qty / transfer_qty, amount / basic_amount, batch_no / serial_and_batch_bundle), the
signature fields and custom_approval_status.
"""

import json

import frappe
from frappe.utils import flt

from rnd_warehouse_management.rnd_warehouse_management.doctype.movement_type_master import (
    movement_type_rules,
)

NONE_EN, NONE_ES = "(none)", "(ninguno)"

# (check field on Movement Type Master, Signature field on Stock Entry, English name, Spanish name)
SIGNATURES = (
    (
        "requires_warehouse_supervisor_signature",
        "custom_warehouse_supervisor_signature",
        "Warehouse Supervisor",
        "supervisor de almacén",
    ),
    (
        "requires_kitting_supervisor_signature",
        "custom_kitting_supervisor_signature",
        "Kitting Supervisor",
        "supervisor de kitting",
    ),
    (
        "requires_supervisor_signature",
        "custom_supervisor_signature",
        "Supervisor",
        "supervisor",
    ),
    (
        "requires_operator_signature",
        "custom_operator_signature",
        "Operator",
        "operador",
    ),
)

# (check name, table field, header field, row field, English side, Spanish side)
WAREHOUSE_SIDES = (
    (
        "source_warehouse",
        "allowed_source_warehouses",
        "from_warehouse",
        "s_warehouse",
        "source",
        "origen",
    ),
    (
        "target_warehouse",
        "allowed_target_warehouses",
        "to_warehouse",
        "t_warehouse",
        "target",
        "destino",
    ),
)

THRESHOLD_BASIS = {"Quantity": ("quantity", "cantidad"), "Value": ("value", "valor")}

# the Batch quality status values the app writes (batch_traceability) and their Spanish names
STATUS_ES = {"Pending": "Pendiente", "On Hold": "En espera", "Passed": "Aprobado"}


def is_approved(se):
    """Approved = the shipped workflow's state (workflow_state) or the approval status field says Approved."""
    return (
        se.get("workflow_state") == "Approved"
        or se.get("custom_approval_status") == "Approved"
    )


def _status_es(status):
    return STATUS_ES.get(status, status)


def passed():
    return {"passed": True}


def refused(check, en, es):
    return {
        "passed": False,
        "check": check,
        "en": en,
        "es": es,
        "reason": f"{en} / {es}",
    }


def evaluate_fixed_checks(movement_type, stock_entry):
    """Return {"passed": True} or {"passed": False, "check", "en", "es", "reason"} for the first failing check."""
    mt = (
        frappe.get_doc("Movement Type Master", movement_type)
        if isinstance(movement_type, str)
        else movement_type
    )
    se = frappe._dict(
        json.loads(stock_entry) if isinstance(stock_entry, str) else stock_entry or {}
    )
    items = [frappe._dict(r) for r in (se.get("items") or [])]
    code = mt.get("movement_code") or mt.get("name")

    for check, table, header, row_field, side_en, side_es in WAREHOUSE_SIDES:
        allowed = [
            r.get("warehouse") for r in (mt.get(table) or []) if r.get("warehouse")
        ]
        if not allowed:
            continue
        used = [r.get(row_field) or se.get(header) for r in items] or [se.get(header)]
        for warehouse in used:
            if not warehouse or not _within(warehouse, allowed):
                return refused(
                    check,
                    f"Warehouse {warehouse or NONE_EN} is not an allowed {side_en} warehouse "
                    f"for movement type {code}.",
                    f"El almacén {warehouse or NONE_ES} no es un almacén de {side_es} permitido "
                    f"para el tipo de movimiento {code}.",
                )

    required = mt.get("required_lot_quality_status")
    if required and not frappe.db.has_column("Batch", "custom_quality_status"):
        return refused(
            "lot_quality_status",
            f"Movement type {code} requires lot quality status {required}, "
            "and this site has no lot quality status field on Batch.",
            f"El tipo de movimiento {code} requiere el estado de calidad de lote {_status_es(required)} "
            "y este sitio no tiene el campo de estado de calidad en Lote.",
        )
    if required:
        for row in items:
            for batch in _batches(row):
                status = frappe.db.get_value("Batch", batch, "custom_quality_status")
                if status != required:
                    return refused(
                        "lot_quality_status",
                        f"Lot {batch} has quality status {status or NONE_EN}, "
                        f"and movement type {code} requires {required}.",
                        f"El lote {batch} tiene estado de calidad {_status_es(status) or NONE_ES} "
                        f"y el tipo de movimiento {code} requiere {_status_es(required)}.",
                    )

    for flag, field, name_en, name_es in SIGNATURES:
        if mt.get(flag) and not se.get(field):
            return refused(
                "signature",
                f"Movement type {code} requires the {name_en} signature, and the stock entry does not have it.",
                f"El tipo de movimiento {code} requiere la firma del {name_es} y la entrada de almacén no la tiene.",
            )

    basis = mt.get("approval_threshold_basis")
    if basis in THRESHOLD_BASIS:
        threshold = flt(mt.get("approval_threshold"))
        if basis == "Quantity":
            total = sum(flt(r.get("transfer_qty") or r.get("qty")) for r in items)
        else:
            total = sum(flt(r.get("amount") or r.get("basic_amount")) for r in items)
        if total > threshold and not is_approved(se):
            word_en, word_es = THRESHOLD_BASIS[basis]
            return refused(
                "approval_threshold",
                f"The total {word_en} {_num(total)} of the stock entry is above the approval threshold "
                f"{_num(threshold)} of movement type {code}, and the entry is not approved.",
                f"El total de {word_es} {_num(total)} de la entrada de almacén supera el umbral de aprobación "
                f"{_num(threshold)} del tipo de movimiento {code} y la entrada no está aprobada.",
            )

    name = mt.get("named_rule")
    if name:
        out = movement_type_rules.apply_named_rule(name, code, se, items)
        if out:
            return refused("named_rule", *out)

    return passed()


def _within(warehouse, allowed):
    """True if `warehouse` is in `allowed` or under a group warehouse of `allowed` (nested set lft/rgt)."""
    if warehouse in allowed:
        return True
    inner = None
    for name in allowed:
        group = frappe.db.get_value("Warehouse", name, ["is_group", "lft", "rgt"])
        if not group or not group[0]:
            continue
        if inner is None:
            inner = frappe.db.get_value("Warehouse", warehouse, ["lft", "rgt"]) or ()
        if len(inner) == 2 and group[1] < inner[0] and inner[1] < group[2]:
            return True
    return False


def _batches(row):
    if row.get("batch_no"):
        return [row.batch_no]
    if row.get("serial_and_batch_bundle"):
        return [
            b
            for b in frappe.get_all(
                "Serial and Batch Entry",
                filters={"parent": row.serial_and_batch_bundle},
                pluck="batch_no",
            )
            if b
        ]
    return []


def _num(x):
    x = flt(x)
    return str(int(x)) if x == int(x) else f"{x:g}"
