"""Custom DocPerm rows added the framework's own way, recorded so that exactly those rows can be taken back.

The way (Frappe 16.17.5 `frappe/permissions.py`, as the Role Permission Manager does it):

  * `setup_custom_perms(doctype)`: when the DocType has no Custom DocPerm row yet, its standard rows are first copied
    unchanged into Custom DocPerm. A bare Custom DocPerm set REPLACES the standard rows (`Meta.set_custom_permissions`),
    so without the copy a DocType that runs on its standard rows would lose them all;
  * `add_permission(doctype, role, 0, "read")`: one new row, for a role with no row at level 0 (if-owner off) yet;
  * further rights of a row it has just made: `update_custom_docperm`, by the row's own name (never by role, which
    could find another row of the same role), then `validate_permissions_for_doctype`.

Add-only: a row that already exists for the role (level 0, if-owner off) is left exactly as it is, and said. Nothing
is ever deleted by `grant`. What `grant` made is kept in a site default (`key`), so `revoke` removes those rows and
nothing else: the copy of the standard rows only while what is left on the site is exactly that copy, untouched.
"""

import json

import frappe
import frappe.defaults
from frappe.utils import cint

FLAGS = (
    "read",
    "write",
    "create",
    "delete",
    "submit",
    "cancel",
    "amend",
    "report",
    "export",
    "import",
    "share",
    "print",
    "email",
    "select",
)


def _load(key):
    raw = frappe.db.get_default(key)
    if not raw:
        return {}
    try:
        record = json.loads(raw)
    except Exception:
        return None
    return record if isinstance(record, dict) else None


def _row_of(doctype, role):
    return frappe.db.get_value(
        "Custom DocPerm",
        {"parent": doctype, "role": role, "permlevel": 0, "if_owner": 0},
        ["name", *FLAGS],
        as_dict=True,
    )


def grant(key, doctype, rows, say=print):
    """Give each (role, rights) of `rows` a level-0 Custom DocPerm row on `doctype`, the framework's way; add-only.
    `rights` is a tuple of right names, "read" always among them. Returns the list of row names added."""
    from frappe.core.doctype.custom_docperm.custom_docperm import update_custom_docperm
    from frappe.core.doctype.doctype.doctype import validate_permissions_for_doctype
    from frappe.permissions import add_permission, setup_custom_perms

    record = _load(key)
    if record is None:
        say(f"the record `{key}` (a site default) cannot be read: nothing was changed on {doctype}")
        return []
    if not frappe.db.exists("DocType", doctype):
        say(f"{doctype} is not installed on this site: nothing was changed")
        return []
    entry = record.setdefault(doctype, {"copied": [], "added": []})
    if setup_custom_perms(doctype):
        copied = frappe.get_all("Custom DocPerm", filters={"parent": doctype}, pluck="name")
        entry["copied"] = list(copied)
        say(f"{doctype}: its {len(copied)} standard row(s) copied unchanged into Custom DocPerm (none existed)")
    added = []
    for role, rights in rows:
        if not frappe.db.exists("Role", role):
            say(f"{doctype}: role {role} does not exist on this site; no row made for it")
            continue
        have = _row_of(doctype, role)
        if have:
            held = ", ".join(f for f in FLAGS if cint(have.get(f))) or "no right"
            say(f"{doctype}: role {role} already has a level-0 row ({held}); left as it is")
            continue
        name = add_permission(doctype, role, 0, "read")
        more = {r: 1 for r in rights if r != "read"}
        if more:
            update_custom_docperm(name, more)
            validate_permissions_for_doctype(doctype)
        entry["added"].append(name)
        added.append(name)
        say(f"{doctype}: row added for role {role}, level 0: {', '.join(r for r in FLAGS if r in rights)}")
    frappe.db.set_default(key, json.dumps(record))
    frappe.clear_cache(doctype=doctype)
    return added


def _sig(row):
    return (row["role"], cint(row.get("permlevel")), cint(row.get("if_owner")), tuple(cint(row.get(f)) for f in FLAGS))


def _is_plain_copy(doctype, names):
    fields = ["name", "role", "permlevel", "if_owner", *FLAGS]
    custom = sorted(
        _sig(r)
        for r in frappe.get_all("Custom DocPerm", filters={"parent": doctype, "name": ["in", names]}, fields=fields)
    )
    standard = sorted(_sig(r) for r in frappe.get_all("DocPerm", filters={"parent": doctype}, fields=fields))
    return bool(names) and custom == standard


def revoke(key, say=print):
    """Take back what `grant` recorded under `key`: the rows it added; the copy of the standard rows only when what is
    left of the DocType's Custom DocPerm is exactly that copy, unchanged (a person's row would otherwise stand alone
    and replace the standard rows for everybody)."""
    record = _load(key)
    if record is None:
        say(f"the record `{key}` (a site default) cannot be read: nothing was removed")
        return 0
    removed = 0
    for doctype, entry in record.items():
        gone = 0
        for name in entry.get("added", []):
            if frappe.db.exists("Custom DocPerm", name):
                frappe.delete_doc("Custom DocPerm", name, ignore_permissions=True, force=True)
                gone += 1
        removed += gone
        copied = entry.get("copied") or []
        if copied:
            left = frappe.get_all("Custom DocPerm", filters={"parent": doctype}, pluck="name")
            if left and set(left) == set(copied) and _is_plain_copy(doctype, left):
                for name in left:
                    frappe.delete_doc("Custom DocPerm", name, ignore_permissions=True, force=True)
                say(
                    f"{doctype}: the copy of the standard rows removed ({len(left)} rows); it runs on its standard rows"
                )
            elif left:
                say(
                    f"{doctype}: the copy of the standard rows KEPT ({len(left)} rows): a row was added or changed since"
                )
        frappe.clear_cache(doctype=doctype)
        say(f"{doctype}: {gone} recorded row(s) taken back")
    frappe.defaults.clear_default(key=key, parent="__default")
    return removed
