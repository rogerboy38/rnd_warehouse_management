"""Custom DocPerm rows added the framework's own way, recorded so that exactly those rows can be taken back.

The way (Frappe 16.17.5 `frappe/permissions.py`, as the Role Permission Manager does it):

  * `setup_custom_perms(doctype)`: when the DocType has no Custom DocPerm row yet, its standard rows are first copied
    unchanged into Custom DocPerm. A bare Custom DocPerm set REPLACES the standard rows (`Meta.set_custom_permissions`),
    so without the copy a DocType that runs on its standard rows would lose them all;
  * `add_permission(doctype, role, 0, "read")`: one new row, for a role with no row at level 0 (if-owner off) yet;
  * then EVERY flag of the row it has just made set exactly (the rights asked 1, all others 0) by
    `update_custom_docperm`, by the row's own name (never by role, which could find another row of the same role),
    then `validate_permissions_for_doctype`. Exactly, because a bare Custom DocPerm takes its DocType's defaults
    (custom_docperm.json: read 1 AND export 1), so a "read-only" row made by `add_permission` alone carries export.

Add-only: a row that already exists for the role (level 0, if-owner off) gets only the rights asked that it lacks
(recorded, and taken back by `revoke`); no flag of it is ever removed by `grant`, nothing is ever deleted by `grant`. What `grant` made is kept in a site default (`key`), so `revoke` removes those rows and
nothing else: the copy of the standard rows only while what is left on the site is exactly that copy, untouched.
"""

import functools
import json

import frappe
import frappe.cache_manager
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
    "mask",
)


def stored_default(key):
    """A global site default (parent `__default`) as STORED in tabDefaultValue, read from the database; never from
    the defaults cache (`frappe.db.get_default` reads `defaults::__default` of the client cache, which a rollback does
    not undo: `set_default` clears it, the next read refills it from the uncommitted row, and that copy outlives a
    rollback). The first row by creation, as `get_defaults_for` orders them."""
    return frappe.db.get_value(
        "DefaultValue", {"parent": "__default", "defkey": key}, "defvalue", order_by="creation asc"
    )


def forget_cached_defaults():
    """Drop the cached global defaults (Frappe 16.17.5 `frappe.cache_manager.clear_defaults_cache`, the call
    `set_default` / `clear_default` make): the next reader loads them from the database again."""
    frappe.cache_manager.clear_defaults_cache("__default")


def undo_on_fault(fn):
    """On any exception: roll the transaction back, drop the cached global defaults (the rollback does not), re-raise.
    Without it a fault after a `set_default` leaves the database clean but the cache holding the record of rows that
    were never kept."""

    @functools.wraps(fn)
    def run(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except BaseException:
            frappe.db.rollback()
            forget_cached_defaults()
            raise

    return run


def _load(key):
    raw = stored_default(key)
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
            lacking = [r for r in FLAGS if r in rights and not cint(have.get(r))]
            if not lacking:
                say(f"{doctype}: role {role} already has a level-0 row ({held}); left as it is")
                continue
            update_custom_docperm(have.name, {r: 1 for r in lacking})
            validate_permissions_for_doctype(doctype)
            raised = entry.setdefault("raised", {})
            raised[have.name] = sorted(set(raised.get(have.name, [])) | set(lacking))
            say(f"{doctype}: role {role} already has a level-0 row ({held}); added only {', '.join(lacking)}")
            continue
        name = add_permission(doctype, role, 0, "read")
        update_custom_docperm(name, {f: int(f in rights) for f in FLAGS})
        validate_permissions_for_doctype(doctype)
        entry["added"].append(name)
        added.append(name)
        say(f"{doctype}: row added for role {role}, level 0: {', '.join(r for r in FLAGS if r in rights)}")
    frappe.db.set_default(key, json.dumps(record))
    frappe.clear_cache(doctype=doctype)
    return added


def take_back_roles(key, doctype, keep, say=print):
    """Take back, on `doctype`, what `grant` recorded under `key` for a role NOT in `keep` (a role that no longer
    needs it): the rows it added for that role, the flags it added to that role's existing rows. The rest of the
    record (the copy, the other roles) stays. Returns the number of rows removed."""
    from frappe.core.doctype.custom_docperm.custom_docperm import update_custom_docperm

    record = _load(key)
    if not record or doctype not in record:
        return 0
    entry = record[doctype]
    removed = 0
    for name in list(entry.get("added", [])):
        role = frappe.db.get_value("Custom DocPerm", name, "role")
        if role is None:  # gone already
            entry["added"].remove(name)
        elif role not in keep:
            frappe.delete_doc("Custom DocPerm", name, ignore_permissions=True, force=True)
            entry["added"].remove(name)
            removed += 1
            say(f"{doctype}: row {name} of role {role} (recorded by an earlier grant) taken back")
    raised = entry.get("raised") or {}
    for name in list(raised):
        role = frappe.db.get_value("Custom DocPerm", name, "role")
        if role is not None and role not in keep:
            update_custom_docperm(name, {f: 0 for f in raised[name]})
            say(f"{doctype}: the right(s) added to row {name} of role {role} taken back: {', '.join(raised[name])}")
        if role is None or role not in keep:
            del raised[name]
    frappe.db.set_default(key, json.dumps(record))
    frappe.clear_cache(doctype=doctype)
    return removed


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
    """Take back what `grant` recorded under `key`: the rows it added, the rights it added to existing rows; the copy of the standard rows only when what is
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
        for name, flags in (entry.get("raised") or {}).items():
            if frappe.db.exists("Custom DocPerm", name):
                from frappe.core.doctype.custom_docperm.custom_docperm import update_custom_docperm

                update_custom_docperm(name, {f: 0 for f in flags})
                say(f"{doctype}: the right(s) added to row {name} taken back: {', '.join(flags)}")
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
