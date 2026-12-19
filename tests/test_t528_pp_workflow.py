"""The Production Plan confirmation workflow, DB-free, with Frappe 16.17.5's REAL workflow and document code.

Real: `frappe.model.workflow` (`apply_workflow`, `get_transitions`, `has_approval_access`, `validate_workflow`,
`set_workflow_state_on_action`, `can_cancel_document`, the condition and update-value evaluation by `safe_eval`),
`Document.save / insert / submit / cancel / discard / _save / check_if_latest / check_docstatus_transition /
run_before_save_methods / run_method / validate_workflow` and the hook composer (this app's hooks.py, resolved by
`frappe.get_attr`), `frappe.permissions.get_role_permissions` (the user's rights from the effective DocPerm rows),
`frappe.throw`, and the five submit routes: `frappe.desk.form.save.savedocs` (the form), `submit_cancel_or_update_docs`
(the list's bulk action), `frappe.api.v1.update_doc / create_doc / execute_doc_method` (REST), `frappe.client.submit`,
and a server-side `doc.submit()`. Stubbed: what reads or writes the database (the plan's row, its children, links,
naming, notifications, the Workflow record comes from this module's spec as the asserter writes it).

Run with `python -m pytest tests/test_t528_pp_workflow.py` from the repository root.
"""

import ast
import copy
import importlib
import json
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import frappe  # noqa: E402

with mock.patch.object(
    frappe, "logger"
):  # importing the REST and handler modules opens log files under ../logs otherwise
    import frappe.api.v1 as rest_v1  # noqa: E402
    import frappe.client as frappe_client  # noqa: E402
import frappe.desk.doctype.bulk_update.bulk_update as bulk  # noqa: E402
import frappe.desk.form.save as form_save  # noqa: E402
import frappe.model.document as fdoc  # noqa: E402
import frappe.model.workflow as fw  # noqa: E402
import frappe.permissions as perms  # noqa: E402
import frappe.utils.messages as fmessages  # noqa: E402
from frappe.core.doctype.version.version import Version  # noqa: E402
from frappe.model.document import Document  # noqa: E402

from rnd_warehouse_management.rnd_warehouse_management import pp_workflow as W  # noqa: E402

hooks = importlib.import_module("rnd_warehouse_management.hooks")
ERP = "/home/frappe/frappe-bench/apps/erpnext/erpnext"
PP_JSON = ERP + "/manufacturing/doctype/production_plan/production_plan.json"
PP_PY = ERP + "/manufacturing/doctype/production_plan/production_plan.py"
HOOK_PATH = "rnd_warehouse_management.rnd_warehouse_management.pp_workflow."

USERS = {
    "u-planner": {"Planeacion", "Manufacturing User"},
    "u-planner2": {"Planeacion", "Manufacturing User"},
    "u-prod": {"Manufacturing Manager"},
    "u-prod2": {"Manufacturing Manager"},
    "u-qual": {"Quality Engineer"},  # ruling 75's Quality role: confirms nothing since ruling 81
    "u-qm": {"Quality Manager"},  # the Quality role up to 63837e7: confirms nothing
    "u-both": {"Manufacturing Manager", "Quality Engineer"},
    "u-all": {"Planeacion", "Manufacturing User", "Manufacturing Manager", "Quality Engineer"},
    "u-mfg": {"Manufacturing User"},  # today's ordinary holder of the plan's submit right
    "u-none": set(),
}
USERS["Administrator"] = set().union(*USERS.values()) | {"System Manager", "Administrator"}  # Frappe: every role
NON_FINAL = (W.DRAFT, W.AWAIT_PRODUCTION, W.CONFIRMED)


def ident(text, *args, **kwargs):
    return text


def standard_pp_rows():
    if os.path.exists(PP_JSON):
        rows = json.load(open(PP_JSON))["permissions"]
    else:  # ERPNext 16.17.0's rows
        rows = [dict(role="Manufacturing User", read=1, write=1, create=1, submit=1, cancel=1, amend=1, delete=1)]
    return [frappe._dict(dict(r, permlevel=r.get("permlevel", 0), if_owner=r.get("if_owner", 0))) for r in rows]


class Row(frappe._dict):
    def as_dict(self):
        return frappe._dict(self)


def workflow_from_spec():
    """The Workflow record as the asserter writes it (states and transitions from the spec functions)."""
    return frappe._dict(
        name=W.WORKFLOW,
        **W.SPEC_FIELDS,
        is_active=1,
        states=[Row(r) for r in W.spec_states()],
        transitions=[Row(r, transition_tasks=None) for r in W.spec_transitions()],
    )


# the watched switches and one watched table (Assembly Items) are stored too, for ruling 73 (TASKS-532)
LINK_SWITCHES = ("for_warehouse", "sub_assembly_warehouse", "project", "company")  # Link fields of WATCHED_FIELDS
SELECT_SWITCHES = {"get_items_from": "Sales Order"}  # Select fields of WATCHED_FIELDS, as a plan built from SOs
DATA_FIELDS = (
    ("name", "owner", "docstatus", "workflow_state", W.CONFIRMER_FIELD, "modified", "amended_from", "status")
    + tuple(W.WATCHED_FIELDS)
    + ("po_items",)
)
ROW_META = frappe._dict(
    name="Production Plan Item",
    istable=1,
    fields=[
        frappe._dict(fieldname="item_code", fieldtype="Link", options="Item"),
        frappe._dict(fieldname="planned_qty", fieldtype="Data"),
    ],
)
ROW_META.get_field = lambda f: next((df for df in ROW_META.fields if df.fieldname == f), None)


class ItemRow(Document):
    """A row of Assembly Items (po_items) for Frappe's real get_diff."""

    def __init__(self, data):
        self.__dict__.update(
            doctype=ROW_META.name,
            flags=frappe._dict(),
            meta=ROW_META,
            _table_fieldnames={},
            _non_computed_table_fieldnames={},
        )
        self.__dict__.update(data)

    def as_dict(self, *a, **k):
        return frappe._dict({k: self.__dict__.get(k) for k in ("name", "item_code", "planned_qty")})


class Plan(Document):
    """A Production Plan for Frappe's real Document code; its row lives in `site.store`."""

    def __init__(self, site, data):
        self.__dict__.update(
            doctype=W.DOCTYPE,
            flags=frappe._dict(),
            meta=site.meta,
            _table_fieldnames={},
            _non_computed_table_fieldnames={},
            _site=site,
        )
        for k, v in data.items():
            if k != "doctype":
                self.__dict__[k] = v
        self.__dict__["po_items"] = [r if isinstance(r, ItemRow) else ItemRow(r) for r in (data.get("po_items") or [])]
        self.__dict__.setdefault("docstatus", 0)
        self.__dict__["_original_modified"] = self.__dict__.get("modified")

    # --- what needs a site
    def _set_defaults(self):
        pass

    def set_user_and_timestamp(self):
        self.modified_by = frappe.session.user

    def check_if_locked(self):
        pass

    def set_parent_in_children(self):
        pass

    def set_name_in_children(self):
        pass

    def validate_higher_perm_levels(self):
        pass

    def _validate_links(self):
        pass

    def update_children(self):
        pass

    def reset_computed_child_tables(self):
        pass

    def set_title_field(self):
        pass

    def reset_seen(self):
        pass

    def run_notifications(self, method):
        pass

    def get_all_children(self, parenttype=None):
        return []

    def set_new_name(self, *a, **k):
        if not self.get("name"):
            self.name = f"PP-9999-{len(self._site.store) + 1:03d}"

    def validate_update_after_submit(self):
        pass

    def copy_attachments_from_amended_from(self):
        pass

    def validate_amended_from(self):
        pass

    def db_update(self):
        self._site.write(self)

    def db_insert(self, *a, **k):
        self._site.write(self)

    def run_post_save_methods(self):
        self._site.events.append(("saved", self.name, self.get("_action")))
        if self._action in ("save", "submit"):  # Frappe's run_post_save_methods: on_update first, then the Version
            self.run_method("on_update")
        self.save_version()  # Frappe's own (document.py): returns at once while the meta's track_changes is off

    def _validate(self):
        # Frappe's own step of `_validate` that concerns the workflow (the field-level ones need the meta's fields)
        self.validate_workflow()

    def check_permission(self, permtype="read", permlevel=None):
        self._site.check(permtype)

    def load_from_db(self):
        self.__dict__.update(copy.deepcopy(self._site.store[self.name]))
        self.__dict__["po_items"] = [ItemRow(r) for r in self.__dict__.get("po_items") or []]
        self.__dict__["_original_modified"] = self.__dict__.get("modified")
        return self

    def as_dict(self, *a, **k):
        return frappe._dict({k: self.__dict__.get(k) for k in DATA_FIELDS})

    def add_comment(self, comment_type="Comment", text=None, *a, **k):
        self._site.comments.append((self.name, comment_type, text, frappe.session.user))

    def db_set(self, fieldname, value=None, update_modified=True, *a, **k):
        if isinstance(fieldname, dict):
            self.__dict__.update(fieldname)
        else:
            self.__dict__[fieldname] = value
        row = self._site.store[self.name]
        row.update({fieldname: value} if not isinstance(fieldname, dict) else fieldname)
        if update_modified:
            row["modified"] = self._site.tick()


WA_MODULE = "frappe.workflow.doctype.workflow_action.workflow_action"


class NewAction(frappe._dict):
    """A Workflow Action as Frappe's create_workflow_actions_for_roles builds it; its insert lands in `site.actions`."""

    def __init__(self, site, data):
        super().__init__(data, permitted_roles=[])
        self._site = site

    def append(self, field, row):
        self[field].append(row)

    def insert(self, ignore_permissions=False):
        site = self.pop("_site")
        site.actions.append(
            dict(
                name=f"WA-NEW-{len(site.actions) + 1}",
                reference_doctype=self.reference_doctype,
                reference_name=self.reference_name,
                workflow_state=self.workflow_state,
                status=self.status,
                roles={r["role"] for r in self.permitted_roles},
            )
        )
        site.inserted.append(site.actions[-1]["name"])


class Site:
    """The plans, the users and their roles, the active workflow, and Frappe's real code around them."""

    def __init__(self, active=True, hooks_on=True, workflow=None, extra_rows=None, track_changes=1):
        self.store = {}
        self.events = []
        self.comments = []
        self.versions = []
        self.clock_n = 0
        # TASKS-541 setter-time check: the Track Changes Property Setter (creation, modified); TASKS-544 item 2: an
        # enabled site always has one (made by `enable` before any plan moved); None = a site without one
        self.track_setter = dict(creation=0, modified=0) if track_changes else None
        self.record = []  # TASKS-541: the Version rows as the site stores them (owner, data), read back by get_all
        self.inserted = []  # Workflow Action rows made by create_workflow_actions_for_roles
        self.actions = []  # Workflow Action rows: name, reference_doctype, reference_name, workflow_state, status, roles
        self.track_changes = track_changes
        self.n = 0
        self.active = active
        self.workflow = workflow or workflow_from_spec()
        self.custom_rows = None
        self.extra_rows = (
            extra_rows
            if extra_rows is not None
            else [frappe._dict(role=role, permlevel=0, if_owner=0, read=1, write=1) for role, _r in W.CONFIRMER_RIGHTS]
        )
        self.meta = frappe._dict(
            name=W.DOCTYPE,
            issingle=0,
            istable=0,
            is_virtual=0,
            is_submittable=1,
            queue_in_background=0,
            track_seen=0,
            track_changes=track_changes,
            get_workflow=lambda: fw.get_workflow_name(W.DOCTYPE),
            # the plan's fields Version's get_diff walks: the two the workflow writes, as the site has them (Workflow's
            # on_update makes workflow_state a Link to Workflow State; the asserter makes the confirmer a Link to User)
            fields=[
                frappe._dict(fieldname="status", fieldtype="Select", options="Draft\nSubmitted\nCancelled"),
                frappe._dict(fieldname="workflow_state", fieldtype="Link", options="Workflow State", hidden=1),
                frappe._dict(fieldname=W.CONFIRMER_FIELD, fieldtype="Link", options="User", hidden=1),
            ]
            + [
                frappe._dict(
                    fieldname=f,
                    fieldtype="Link" if f in LINK_SWITCHES else "Select" if f in SELECT_SWITCHES else "Check",
                    options="Warehouse",
                )
                for f in W.WATCHED_FIELDS
            ]
            + [frappe._dict(fieldname="po_items", fieldtype="Table", options="Production Plan Item")],
        )
        self.meta.get_field = lambda f: next((df for df in self.meta.fields if df.fieldname == f), None)
        events = {ev: (p if isinstance(p, list) else [p]) for ev, p in hooks.doc_events.get(W.DOCTYPE, {}).items()}
        self.doc_events = {W.DOCTYPE: events if hooks_on else {}}

    def tick(self):
        self.n += 1
        return f"2026-12-16 10:00:{self.n:02d}.000000"

    def add(self, owner="u-planner", state=W.DRAFT, docstatus=0, by=None, requested_by=None, **more):
        """A plan as stored. In a state past the request, its Version rows as the workflow wrote them (TASKS-541):
        the request by `requested_by` (default the creator), then the Production steps by `by` (default u-prod).
        requested_by=False: no row (a plan moved without a record)."""
        name = f"PP-9999-{len(self.store) + 1:03d}"
        if docstatus == 0 and requested_by is not False and state in (W.AWAIT_PRODUCTION, W.AWAIT_QUALITY, W.CONFIRMED):
            self.put_version(name, requested_by or owner, [["workflow_state", W.DRAFT, W.AWAIT_PRODUCTION]])
            if state != W.AWAIT_PRODUCTION:
                self.put_version(name, by or "u-prod", [["workflow_state", W.AWAIT_PRODUCTION, state]])
        self.store[name] = dict(
            name=name,
            owner=owner,
            docstatus=docstatus,
            workflow_state=state,
            modified=self.tick(),
            status={0: "Draft", 1: "Submitted", 2: "Cancelled"}[docstatus],
            **{W.CONFIRMER_FIELD: by},
            **{f: (None if f in LINK_SWITCHES else SELECT_SWITCHES.get(f, 0)) for f in W.WATCHED_FIELDS},
            po_items=[{"name": "row-1", "item_code": "ITEM-9999-A", "planned_qty": "40"}],
        )
        self.store[name].update(more)
        return name

    def db(self):
        db = mock.MagicMock(_disable_transaction_control=0)
        fallback = db.get_value

        def get_value(doctype, filters=None, fieldname="name", *a, **k):
            if doctype == "Property Setter" and filters == W.TRACK_FILTERS:
                if not self.track_setter:
                    return None
                setter = frappe._dict(name="Production Plan-main-track_changes", value="1")
                setter.update(self.track_setter)
                return setter.get(fieldname) if isinstance(fieldname, str) else setter
            return fallback(doctype, filters, fieldname, *a, **k)

        db.get_value = mock.MagicMock(side_effect=get_value)
        fallback_exists = db.exists

        def exists(doctype, name=None, *a, **k):  # TASKS-544 item 1: a Version row's owner, a User of the site
            if doctype == "User" and isinstance(name, str):
                return name if name in USERS else None
            return fallback_exists(doctype, name, *a, **k)

        db.exists = mock.MagicMock(side_effect=exists)
        return db

    def clock(self):
        """The site's one clock for Version rows and the Track Changes setter (creation / modified)."""
        self.clock_n += 1
        return self.clock_n

    def retick_track_changes(self, created=True):
        """Customize Form ticks Track Changes again: its setter made anew (creation) or changed (modified)."""
        now = self.clock()
        self.track_setter = dict(creation=now if created else 0, modified=now)

    def put_version(self, name, owner, changed, **data):
        self.record.append(
            dict(
                name=f"VER-{len(self.record) + 1:03d}",
                ref_doctype=W.DOCTYPE,
                docname=name,
                owner=owner,
                creation=self.clock(),
                data=json.dumps(dict(changed=changed, added=[], removed=[], row_changed=[], **data)),
            )
        )

    def save_version_row(self, version, **k):
        """Frappe's Version.insert, as the site stores it: the owner is the session user."""
        self.versions.append((version.ref_doctype, version.docname, version.get_data()))
        data = version.get_data()
        self.put_version(
            version.docname,
            frappe.session.user,
            data.pop("changed", []),
            **{k: v for k, v in data.items() if k not in ("added", "removed", "row_changed")},
        )
        self.record[-1]["data"] = version.data

    def write(self, doc):
        row = {k: doc.__dict__.get(k) for k in DATA_FIELDS}
        row["po_items"] = [dict(r.as_dict()) for r in row["po_items"] or []]
        row["docstatus"] = int(doc.docstatus)
        row["modified"] = self.tick()
        self.store[doc.name] = row
        doc.__dict__["modified"] = row["modified"]

    def row(self, name):
        return self.store[name]

    # --- Frappe's lookups, answered from here
    def get_doc(self, *args, **kwargs):
        first = args[0] if args else kwargs
        if isinstance(first, Document):
            return first
        if isinstance(first, dict) and first.get("doctype") == "Workflow Action":
            return NewAction(self, first)  # Frappe's create_workflow_actions_for_roles
        if isinstance(first, dict):
            data = dict(first)
            return Plan(self, data)
        if first == "Workflow":
            return self.workflow
        if first == W.DOCTYPE:
            name = args[1]
            if name not in self.store:
                raise frappe.DoesNotExistError(f"Production Plan {name} not found")
            return Plan(self, copy.deepcopy(self.store[name]))
        raise AssertionError(f"unexpected get_doc{args}")

    def new_doc(self, doctype, **data):
        if doctype == "Version":  # Frappe's real Version controller; its insert is caught here
            version = Version.__new__(Version)
            version.__dict__.update(doctype="Version", flags=frappe._dict(), _site=self)
            return version
        plan = Plan(self, data)
        plan.__dict__["__islocal"] = 1
        plan.__dict__["owner"] = frappe.session.user
        return plan

    def get_meta(self, doctype, cached=True):
        if doctype == W.DOCTYPE:
            return self.meta
        if doctype == ROW_META.name:
            return ROW_META
        return frappe._dict(name=doctype, show_title_field_in_link=0)  # Workflow State, User: as in their JSON

    def get_all(self, doctype, filters=None, pluck=None, **k):
        if doctype == "Workflow Transition":  # Frappe's get_allowed_roles / get_next_possible_transitions
            wanted = {f: v for f, _op, v in filters}
            assert wanted.pop("parent") == self.workflow.name
            rows = [frappe._dict(t) for t in self.workflow.transitions if all(t.get(f) == v for f, v in wanted.items())]
            return [r[pluck] for r in rows] if pluck else rows
        if doctype == "Version":  # newest first, as `order_by="creation desc, name desc"` reads them
            assert k.get("order_by") == "creation desc, name desc", k
            rows = [r for r in reversed(self.record) if all(r.get(f) == v for f, v in filters.items())]
            return [frappe._dict((f, r[f]) for f in k["fields"]) for r in rows]
        if doctype == "Workflow Action":
            rows = [a for a in self.actions if all(a.get(f) == v for f, v in (filters or {}).items())]
            rows = rows[: k.get("limit") or None]
        elif doctype == "Workflow Action Permitted Role":
            (action,) = [a for a in self.actions if a["name"] == filters["parent"]]
            rows = [{"role": r} for r in sorted(action["roles"])][: k.get("limit") or None]
        else:
            raise AssertionError(f"unexpected get_all {doctype}")
        return [r[pluck] for r in rows] if pluck else rows

    def action_by_role(self, doc, allowed_roles):
        """Frappe's get_workflow_action_by_role (one qb join): an Open row of the plan holding one of the roles, by
        role, the first."""
        hits = sorted(
            (role, a["name"])
            for a in self.actions
            if a["reference_doctype"] == doc.get("doctype")
            and a["reference_name"] == doc.get("name")
            and a["status"] == "Open"
            for role in a["roles"]
            if role in allowed_roles
        )
        return [frappe._dict(name=hits[0][1], role=hits[0][0])] if hits else []

    def cached_value(self, doctype, name, field, *a, **k):
        if doctype == "Workflow":  # get_workflow_state_field, send_email_alert
            return self.workflow.get(field) if field != "workflow_state_field" else "workflow_state"
        if doctype == "Workflow Document State":  # get_state_optional_field_value
            return 0
        if doctype == "User" and field == "follow_created_documents":  # Document.insert, outside install
            return 0
        raise AssertionError(f"unexpected get_cached_value {doctype}")

    def complete_action(self, user, workflow_action):
        """Frappe's update_completed_workflow_actions_using_role, on the rows here (its body is one qb UPDATE)."""
        (row,) = workflow_action
        (action,) = [a for a in self.actions if a["name"] == row.name]
        action.update(status="Completed", completed_by=user or frappe.session.user, completed_by_role=row.role)

    def rows(self):
        rows = standard_pp_rows()
        return rows + list(self.extra_rows)

    def check(self, ptype):
        frappe.local.role_permissions = {}
        meta = frappe._dict(name=W.DOCTYPE, permissions=self.rows())
        if not perms.get_role_permissions(meta, frappe.session.user).get(ptype):
            raise frappe.PermissionError(f"no {ptype} on Production Plan for {frappe.session.user}")

    def workflow_name(self, doctype):
        return W.WORKFLOW if (self.active and doctype == W.DOCTYPE) else None

    # --- the context
    def __enter__(self):
        self._saved = {
            k: getattr(frappe.local, k, None)
            for k in ("flags", "message_log", "session", "lang", "role_permissions", "form_dict", "request")
        }
        # in_install also stops save_version: a site with Track Changes on is a site after install
        frappe.local.flags = frappe._dict(in_install=None if self.track_changes else "rnd_test", currently_saving=[])
        frappe.local.message_log = []
        frappe.local.session = frappe._dict(user="Administrator", data=frappe._dict())
        frappe.local.lang = "en"
        frappe.local.role_permissions = {}
        frappe.local.form_dict = frappe._dict()
        frappe.local.request = frappe._dict(method="POST")
        self.patchers = [
            mock.patch.object(fw, "get_workflow_name", side_effect=self.workflow_name),
            mock.patch.object(frappe, "get_cached_doc", side_effect=lambda dt, name=None, **k: self.workflow),
            mock.patch.object(frappe, "get_doc", side_effect=self.get_doc),
            mock.patch.object(frappe, "new_doc", side_effect=self.new_doc),
            mock.patch.object(frappe, "in_test", False),
            # get_attr asks for the installed apps once in_install is off (the Track Changes site)
            mock.patch.object(
                frappe, "get_installed_apps", lambda **k: ["frappe", "erpnext", "rnd_warehouse_management"]
            ),  # `_save` sets flags.ignore_version = frappe.in_test
            mock.patch.object(Version, "insert", lambda version, **k: self.save_version_row(version)),
            mock.patch.object(frappe, "get_meta", side_effect=self.get_meta),
            mock.patch.object(frappe, "get_all", side_effect=self.get_all),
            mock.patch(
                "frappe.workflow.doctype.workflow_action.workflow_action.update_completed_workflow_actions_using_role",
                side_effect=self.complete_action,
            ),
            mock.patch(WA_MODULE + ".get_workflow_action_by_role", side_effect=self.action_by_role),
            mock.patch(WA_MODULE + ".get_workflow_name", side_effect=self.workflow_name),
            mock.patch.object(frappe, "get_cached_value", side_effect=self.cached_value),
            mock.patch.object(
                frappe,
                "get_roles",
                side_effect=lambda user=None: sorted(USERS.get(user or frappe.session.user, set()) | {"All", "Guest"}),
            ),
            mock.patch.object(frappe, "get_doc_hooks", side_effect=lambda: self.doc_events),
            mock.patch.object(frappe, "db", self.db()),
            mock.patch.object(frappe, "publish_progress", lambda *a, **k: None),
            mock.patch.object(frappe, "log_error", lambda *a, **k: None),
            mock.patch.object(frappe, "get_system_settings", return_value=0),
            mock.patch.object(perms, "get_doctype_ptype_map", return_value={}),
            mock.patch.object(fdoc, "run_webhooks", lambda doc, method: None),
            mock.patch.object(fdoc, "run_server_script_for_doc_event", lambda doc, method: None),
            mock.patch.object(fdoc, "_", side_effect=ident),
            mock.patch.object(fw, "_", side_effect=ident),
            mock.patch.object(W, "_", side_effect=ident),
            mock.patch.object(bulk, "_", side_effect=ident),
            mock.patch.object(frappe, "_", side_effect=ident),
            mock.patch.object(fmessages, "_", side_effect=ident),
            mock.patch("frappe.utils.html_utils.clean_html", side_effect=lambda text: text),
            mock.patch.object(form_save, "capture_doc", lambda *a, **k: None),
            mock.patch.object(form_save, "set_local_name", lambda doc: None),
            mock.patch.object(form_save, "run_onload", lambda doc: None),
            mock.patch.object(form_save, "send_updated_docs", lambda doc: None),
            mock.patch.object(form_save, "add_data_to_monitor", lambda **k: None),
        ]
        for p in self.patchers:
            p.start()
        return self

    def __exit__(self, *exc):
        for p in reversed(self.patchers):
            p.stop()
        for k, v in self._saved.items():
            setattr(frappe.local, k, v)
        return False

    # --- acting as a user
    def as_user(self, user):
        frappe.local.session = frappe._dict(user=user, data=frappe._dict())
        frappe.local.role_permissions = {}
        frappe.local.message_log = []

    def act(self, user, name, action):
        self.as_user(user)
        return fw.apply_workflow(self.get_doc(W.DOCTYPE, name), action)

    def to_confirmed(self, owner="u-planner", prod="u-prod"):
        name = self.add(owner=owner)
        self.act(owner, name, W.REQUEST)
        self.act(prod, name, W.CONFIRM_PRODUCTION)
        return name


# ---------------------------------------------------------------------------------------------------------------
# the record
# ---------------------------------------------------------------------------------------------------------------


class TestTheRecord(unittest.TestCase):
    def test_state_names_are_exactly_the_five_of_ruling_81(self):
        self.assertEqual(list(W.STATES), ["Draft", "Awaiting Production", "Confirmed", "Submitted", "Cancelled"])
        self.assertNotIn("Awaiting Quality", {r["state"] for r in W.spec_states()})
        self.assertNotIn(
            "Awaiting Quality", {r[k] for r in W.spec_transitions() for k in ("state", "next_state")}
        )  # not reachable, not left from

    def test_draft_is_the_first_state_of_docstatus_0_and_each_state_has_its_docstatus(self):
        states = W.spec_states()
        self.assertEqual(states[0]["state"], "Draft")  # Frappe maps docstatus 0 to the FIRST state of docstatus 0
        first = {}
        for r in states:
            first.setdefault(r["doc_status"], r["state"])
        self.assertEqual(first, {"0": "Draft", "1": "Submitted", "2": "Cancelled"})

    def test_the_transitions_are_exactly_these(self):
        self.assertEqual(
            sorted((r["state"], r["action"], r["next_state"], r["allowed"]) for r in W.spec_transitions()),
            sorted(
                [
                    ("Draft", "Request Confirmation", "Awaiting Production", "Planeacion"),
                    ("Awaiting Production", "Confirm Production", "Confirmed", "Manufacturing Manager"),
                    ("Confirmed", "Submit", "Submitted", "Planeacion"),
                    ("Awaiting Production", "Send Back", "Draft", "Manufacturing Manager"),
                    ("Confirmed", "Send Back", "Draft", "Manufacturing Manager"),
                ]
            ),
        )
        self.assertFalse([r for r in W.spec_transitions() if r["condition"]])  # no condition left (ruling 81)
        self.assertEqual(
            [r for r in W.spec_transitions() if r["next_state"] == "Submitted"],
            [r for r in W.spec_transitions() if (r["state"], r["action"]) == ("Confirmed", "Submit")],
        )  # the only submit
        self.assertEqual(
            {r["allowed"] for r in W.spec_transitions() if r["action"] in ("Request Confirmation", "Submit")},
            {"Planeacion"},
        )

    def test_self_approval_off_on_both_confirmations_on_for_the_planners_own_steps(self):
        for r in W.spec_transitions():
            want = 0 if r["action"] == "Confirm Production" else 1
            self.assertEqual(r["allow_self_approval"], want, r)

    def test_entering_confirmed_records_the_confirmer_and_draft_empties_it(self):
        by_state = {r["state"]: r for r in W.spec_states()}
        self.assertEqual(
            (by_state["Confirmed"]["update_field"], by_state["Confirmed"]["update_value"]),
            (W.CONFIRMER_FIELD, "frappe.session.user"),
        )
        self.assertEqual(by_state["Confirmed"]["evaluate_as_expression"], 1)
        self.assertEqual(
            (by_state["Draft"]["update_field"], by_state["Draft"]["update_value"]), (W.CONFIRMER_FIELD, None)
        )

    def test_send_back_from_every_waiting_state_by_production_only(self):
        back = {(r["state"], r["allowed"]) for r in W.spec_transitions() if r["action"] == "Send Back"}
        self.assertEqual(back, {(s, "Manufacturing Manager") for s in NON_FINAL[1:]})
        self.assertTrue(all(r["next_state"] == "Draft" for r in W.spec_transitions() if r["action"] == "Send Back"))

    def test_no_transition_into_cancelled_so_the_standard_cancel_stays(self):
        self.assertNotIn("Cancelled", {r["next_state"] for r in W.spec_transitions()})

    def test_the_planner_edits_in_every_waiting_state_no_lock(self):
        self.assertEqual(
            list(dict.fromkeys(r["state"] for r in W.spec_states() if r["doc_status"] == "0")), list(NON_FINAL)
        )
        for state in NON_FINAL:
            self.assertIn("Planeacion", {r["allow_edit"] for r in W.spec_states() if r["state"] == state})

    def test_list_keeps_the_plans_own_status_and_no_mail(self):
        self.assertEqual((W.SPEC_FIELDS["override_status"], W.SPEC_FIELDS["send_email_alert"]), (1, 0))
        self.assertTrue(all(r["send_email"] == 0 for r in W.spec_states()))


# ---------------------------------------------------------------------------------------------------------------
# rulings 1-3 with Frappe's real workflow
# ---------------------------------------------------------------------------------------------------------------


class TestTheConfirmations(unittest.TestCase):
    def test_the_whole_path(self):
        with Site() as s:
            name = s.to_confirmed()
            self.assertEqual(s.row(name)["workflow_state"], "Confirmed")
            self.assertEqual(s.row(name)[W.CONFIRMER_FIELD], "u-prod")
            s.act("u-planner", name, W.SUBMIT)
            self.assertEqual((s.row(name)["workflow_state"], s.row(name)["docstatus"]), ("Submitted", 1))
            self.assertEqual([c[2] for c in s.comments], ["Awaiting Production", "Confirmed", "Submitted"])

    def test_the_creator_cannot_confirm_even_with_every_role(self):
        with Site() as s:
            name = s.add(owner="u-all")
            s.act("u-all", name, W.REQUEST)  # the planner's own step: allowed
            with self.assertRaises(frappe.ValidationError) as caught:
                s.act("u-all", name, W.CONFIRM_PRODUCTION)
            self.assertIn("Self approval is not allowed", str(caught.exception))  # Frappe's own allow_self_approval
            self.assertEqual(s.row(name)["workflow_state"], "Awaiting Production")
            s.act("u-prod", name, W.CONFIRM_PRODUCTION)
            self.assertEqual(s.row(name)["workflow_state"], "Confirmed")

    def test_administrator_who_created_it_cannot_confirm_either(self):
        # has_approval_access lets Administrator through; the hook does not
        with Site() as s:
            name = s.add(owner="Administrator", state=W.AWAIT_PRODUCTION)
            with self.assertRaises(fw.WorkflowPermissionError) as caught:
                s.act("Administrator", name, W.CONFIRM_PRODUCTION)
            self.assertIn("its confirmation must come from another user", str(caught.exception))
            self.assertEqual(s.row(name)["workflow_state"], "Awaiting Production")

    def test_the_former_quality_roles_can_act_nowhere(self):
        """Ruling 81: no state offers Quality Engineer or Quality Manager an action, Frappe refuses each action to
        them, and Awaiting Quality is no state of the workflow. (This app gives them no right on the plan any more;
        a site may give them read and write by its own rows, as here: still no action.)"""
        with Site() as s:
            for user in ("u-qual", "u-qm"):
                s.as_user(user)
                for ptype in ("read", "write"):
                    with self.assertRaises(frappe.PermissionError):
                        s.check(ptype)
        site_rows = [frappe._dict(role=r, permlevel=0, if_owner=0, read=1, write=1) for r in W.FORMER_QUALITY]
        for state in NON_FINAL:
            for user in ("u-qual", "u-qm"):
                with self.subTest(state=state, user=user), Site(extra_rows=self.confirmer_rows() + site_rows) as s:
                    name = s.add(owner="u-planner", state=state, by="u-prod" if state == W.CONFIRMED else None)
                    s.as_user(user)
                    self.assertEqual(fw.get_transitions(s.get_doc(W.DOCTYPE, name)), [])
                    for action in W.ACTIONS:
                        with self.assertRaises(fw.WorkflowTransitionError):
                            s.act(user, name, action)
                    self.assertEqual(s.row(name)["workflow_state"], state)

    @staticmethod
    def confirmer_rows():
        return [frappe._dict(role=role, permlevel=0, if_owner=0, read=1, write=1) for role, _r in W.CONFIRMER_RIGHTS]

    def test_one_user_may_confirm_and_send_back_and_confirm_again(self):
        """The rule "one user cannot give both confirmations" is gone with the second confirmation."""
        with Site() as s:
            name = s.add(owner="u-planner")
            s.act("u-planner", name, W.REQUEST)
            s.act("u-both", name, W.CONFIRM_PRODUCTION)
            self.assertEqual((s.row(name)["workflow_state"], s.row(name)[W.CONFIRMER_FIELD]), ("Confirmed", "u-both"))
            s.act("u-both", name, W.SEND_BACK)
            s.act("u-planner", name, W.REQUEST)
            s.act("u-both", name, W.CONFIRM_PRODUCTION)
            self.assertEqual(s.row(name)["workflow_state"], "Confirmed")

    def test_a_plan_left_in_awaiting_quality_has_no_action_until_enable_moves_it(self):
        """A plan left in the removed state (before `enable` ran again) is stranded: Frappe offers nobody an action."""
        site_rows = [frappe._dict(role=r, permlevel=0, if_owner=0, read=1, write=1) for r in W.FORMER_QUALITY]
        with Site(extra_rows=self.confirmer_rows() + site_rows) as s:
            name = s.add(owner="u-planner", state=W.AWAIT_QUALITY, by="u-prod")
            for user in ("u-planner", "u-prod", "u-qual", "u-qm"):
                s.as_user(user)
                self.assertEqual(fw.get_transitions(s.get_doc(W.DOCTYPE, name)), [])

    def test_production_cannot_skip_to_submitted_and_the_planner_cannot_confirm(self):
        with Site() as s:
            name = s.add(owner="u-planner2", state=W.AWAIT_PRODUCTION)
            for user in ("u-planner", "u-mfg"):
                with self.assertRaises(fw.WorkflowTransitionError):
                    s.act(user, name, W.CONFIRM_PRODUCTION)
            with self.assertRaises(fw.WorkflowTransitionError):
                s.act("u-prod", name, W.SUBMIT)
            self.assertEqual(s.row(name)["workflow_state"], "Awaiting Production")

    def test_a_send_back_clears_the_confirmer_and_production_is_needed_again(self):
        for at in (W.AWAIT_PRODUCTION, W.CONFIRMED):
            with self.subTest(at=at), Site() as s:
                name = s.add(owner="u-planner")
                s.act("u-planner", name, W.REQUEST)
                if at == W.CONFIRMED:
                    s.act("u-prod", name, W.CONFIRM_PRODUCTION)
                s.act("u-prod", name, W.SEND_BACK)
                self.assertEqual((s.row(name)["workflow_state"], s.row(name)[W.CONFIRMER_FIELD]), ("Draft", None))
                s.act("u-planner", name, W.REQUEST)
                with self.assertRaises(fw.WorkflowTransitionError):
                    s.act("u-planner", name, W.SUBMIT)  # Production first again
                s.act("u-prod2", name, W.CONFIRM_PRODUCTION)
                self.assertEqual(s.row(name)[W.CONFIRMER_FIELD], "u-prod2")

    def test_the_planner_may_edit_while_waiting(self):
        for state in NON_FINAL:
            with self.subTest(state=state), Site() as s:
                name = s.add(owner="u-planner", state=state, by="u-prod" if state == W.CONFIRMED else None)
                s.as_user("u-planner")
                doc = s.get_doc(W.DOCTYPE, name)
                doc.status = "Draft"  # any field the planner changes
                doc.save()
                self.assertEqual(s.row(name)["workflow_state"], state)

    def test_the_confirmer_field_cannot_be_written_by_hand(self):
        with Site() as s:
            name = s.add(owner="u-planner", state=W.CONFIRMED, by="u-both")
            s.as_user("u-both")
            doc = s.get_doc(W.DOCTYPE, name)
            doc.set(W.CONFIRMER_FIELD, "u-prod")  # REST write of another name as the confirmer
            with self.assertRaises(fw.WorkflowPermissionError):
                doc.save()
            self.assertEqual(s.row(name)[W.CONFIRMER_FIELD], "u-both")

    def test_a_production_step_by_raw_save_must_record_the_confirmer(self):
        with Site() as s:
            name = s.add(owner="u-planner", state=W.AWAIT_PRODUCTION)
            s.as_user("u-prod")
            doc = s.get_doc(W.DOCTYPE, name)
            doc.workflow_state = W.CONFIRMED  # no confirmer: nobody would know who confirmed
            with self.assertRaises(fw.WorkflowPermissionError):
                doc.save()
            doc = s.get_doc(W.DOCTYPE, name)
            doc.workflow_state = W.CONFIRMED
            doc.set(W.CONFIRMER_FIELD, "u-prod")
            doc.save()  # the same as the action: Frappe checks the role, the hook the confirmer
            self.assertEqual(s.row(name)["workflow_state"], "Confirmed")

    def test_a_send_back_by_raw_save_must_clear_the_confirmer(self):
        with Site() as s:
            name = s.add(owner="u-planner", state=W.CONFIRMED, by="u-prod")
            s.as_user("u-prod2")
            doc = s.get_doc(W.DOCTYPE, name)
            doc.workflow_state = W.DRAFT  # the confirmer kept on a Draft plan
            with self.assertRaises(fw.WorkflowPermissionError):
                doc.save()
            self.assertEqual((s.row(name)["workflow_state"], s.row(name)[W.CONFIRMER_FIELD]), ("Confirmed", "u-prod"))

    def test_a_raw_jump_of_state_is_refused_by_frappe(self):
        with Site() as s:
            name = s.add(owner="u-planner", state=W.AWAIT_PRODUCTION)
            s.as_user("u-planner")
            doc = s.get_doc(W.DOCTYPE, name)
            doc.workflow_state = W.CONFIRMED
            with self.assertRaises(fw.WorkflowPermissionError):
                doc.save()

    def test_an_amended_plan_starts_again_from_draft(self):
        with Site(track_changes=0) as s:  # save_version would compare with the amended plan, not stored here
            s.as_user("u-planner")
            doc = s.new_doc(
                W.DOCTYPE, amended_from="PP-9999-OLD", workflow_state="Cancelled", **{W.CONFIRMER_FIELD: "u-prod"}
            )
            doc.insert()
            self.assertEqual((s.row(doc.name)["workflow_state"], s.row(doc.name)[W.CONFIRMER_FIELD]), ("Draft", None))

    def test_a_new_plan_gets_draft(self):
        with Site() as s:
            s.as_user("u-planner")
            doc = s.new_doc(W.DOCTYPE)
            doc.insert()
            self.assertEqual(s.row(doc.name)["workflow_state"], "Draft")


# ---------------------------------------------------------------------------------------------------------------
# ruling 5: every submit route, from every non-final state
# ---------------------------------------------------------------------------------------------------------------


def route_form(s, name):
    form_save.savedocs(json.dumps(s.row(name)), "Submit")


def route_bulk(s, name):
    failed = bulk.submit_cancel_or_update_docs(W.DOCTYPE, json.dumps([name]), "submit")
    if failed:
        raise frappe.ValidationError(f"bulk failed: {failed}")


def route_rest_update(s, name):
    with mock.patch.object(rest_v1, "get_request_form_data", return_value={"docstatus": 1}):
        rest_v1.update_doc(W.DOCTYPE, name)


def route_rest_run_method(s, name):
    frappe.local.request = frappe._dict(method="POST")
    rest_v1.execute_doc_method(W.DOCTYPE, name, "submit")


def route_client_submit(s, name):
    frappe_client.submit(json.dumps(s.row(name)))


def route_server(s, name):
    frappe.get_doc(W.DOCTYPE, name).submit()


def route_server_ignore_validate(s, name):
    doc = frappe.get_doc(W.DOCTYPE, name)
    doc.flags.ignore_validate = True  # Frappe then skips before_submit, never before_validate
    doc.submit()


ROUTES = {
    "form": route_form,
    "list bulk": route_bulk,
    "REST update docstatus 1": route_rest_update,
    "REST run_method submit": route_rest_run_method,
    "frappe.client.submit": route_client_submit,
    "server submit()": route_server,
    "server submit() under ignore_validate": route_server_ignore_validate,
}


def rest_put(name, data):
    with mock.patch.object(rest_v1, "get_request_form_data", return_value=data):
        return rest_v1.update_doc(W.DOCTYPE, name)


class TestTheOwnerCannotBeRewritten(unittest.TestCase):
    """B1: Frappe 16.17.5 does not protect `owner` on update. While the switch is on no save may change it, and the
    creator check reads the stored owner (the second read's X1, X2 and the two-step variant)."""

    def test_x1_one_put_with_a_forged_owner_is_refused(self):
        with Site() as s:
            name = s.add(owner="u-all", state=W.AWAIT_PRODUCTION)
            s.as_user("u-all")
            with self.assertRaises(fw.WorkflowPermissionError) as caught:
                rest_put(name, {"workflow_state": W.CONFIRMED, W.CONFIRMER_FIELD: "u-all", "owner": "u-planner"})
            self.assertIn("cannot be changed", str(caught.exception))
            self.assertEqual(
                (s.row(name)["workflow_state"], s.row(name)["owner"], s.row(name)[W.CONFIRMER_FIELD]),
                (W.AWAIT_PRODUCTION, "u-all", None),
            )

    def test_x2_an_administrator_creator_neither(self):
        with Site() as s:
            name = s.add(owner="Administrator", state=W.AWAIT_PRODUCTION)
            s.as_user("Administrator")
            with self.assertRaises(fw.WorkflowPermissionError):
                rest_put(
                    name, {"workflow_state": W.CONFIRMED, W.CONFIRMER_FIELD: "Administrator", "owner": "u-planner"}
                )
            self.assertEqual(
                (s.row(name)["workflow_state"], s.row(name)["owner"]), (W.AWAIT_PRODUCTION, "Administrator")
            )

    def test_two_steps_an_ordinary_save_of_the_owner_then_the_workflow_action(self):
        for route in ("rest", "form"):
            with self.subTest(route=route), Site() as s:
                name = s.add(owner="u-all", state=W.AWAIT_PRODUCTION)
                s.as_user("u-all")
                with self.assertRaises(fw.WorkflowPermissionError) as caught:
                    if route == "rest":
                        rest_put(name, {"owner": "u-planner"})
                    else:
                        form_save.savedocs(json.dumps(dict(s.row(name), owner="u-planner", doctype=W.DOCTYPE)), "Save")
                self.assertIn("cannot be changed", str(caught.exception))
                self.assertEqual(s.row(name)["owner"], "u-all")
                with self.assertRaises(frappe.ValidationError):
                    s.act("u-all", name, W.CONFIRM_PRODUCTION)  # Frappe's own self-approval check and the hook
                self.assertEqual(s.row(name)["workflow_state"], W.AWAIT_PRODUCTION)

    def test_an_unchanged_owner_still_saves(self):
        with Site() as s:
            name = s.add(owner="u-planner", state=W.AWAIT_PRODUCTION)
            s.as_user("u-planner")
            rest_put(name, {"owner": "u-planner", "status": "Draft"})
            form_save.savedocs(json.dumps(dict(s.row(name), doctype=W.DOCTYPE)), "Save")
            s.act("u-prod", name, W.CONFIRM_PRODUCTION)
            self.assertEqual((s.row(name)["workflow_state"], s.row(name)["owner"]), (W.CONFIRMED, "u-planner"))

    def test_switch_off_the_owner_change_is_as_today(self):
        with Site(active=False) as s:
            name = s.add(owner="u-planner")
            s.as_user("u-planner")
            rest_put(name, {"owner": "u-planner2"})
            self.assertEqual(s.row(name)["owner"], "u-planner2")


class TestVersionsOnceTrackChangesIsOn(unittest.TestCase):
    """C2 reads Version rows. With Track Changes on (what `enable` sets), Frappe's own save_version and Version's
    get_diff write one Version per workflow step, carrying workflow_state old -> new; with it off, none."""

    def changed(self, s):
        return [{c[0]: (c[1], c[2]) for c in data["changed"]} for _dt, _name, data in s.versions]

    def test_each_confirmation_and_send_back_leaves_a_version_of_workflow_state(self):
        with Site(track_changes=1) as s:
            name = s.add(owner="u-planner")
            s.act("u-planner", name, W.REQUEST)
            s.act("u-prod", name, W.CONFIRM_PRODUCTION)
            s.act("u-prod2", name, W.SEND_BACK)
            self.assertEqual({(dt, n) for dt, n, _d in s.versions}, {(W.DOCTYPE, name)})
            self.assertEqual(
                self.changed(s),
                [
                    {"workflow_state": ("Draft", "Awaiting Production")},
                    {"workflow_state": ("Awaiting Production", "Confirmed"), W.CONFIRMER_FIELD: ("", "u-prod")},
                    {"workflow_state": ("Confirmed", "Draft"), W.CONFIRMER_FIELD: ("u-prod", "")},
                ],
            )

    def test_the_submit_leaves_one_too(self):
        with Site(track_changes=1) as s:
            name = s.to_confirmed()
            s.act("u-planner", name, W.SUBMIT)
            last = self.changed(s)[-1]
            self.assertEqual(last["workflow_state"], ("Confirmed", "Submitted"))
            self.assertEqual(last["docstatus"], (0, 1))

    def test_with_track_changes_off_no_version_and_the_confirmation_fails_closed(self):
        with Site(track_changes=0) as s:
            name = s.add(owner="u-planner")
            s.act("u-planner", name, W.REQUEST)
            self.assertEqual(s.versions, [])
            with self.assertRaises(fw.WorkflowPermissionError) as e:  # ruling 84: no record of the request
                s.act("u-prod", name, W.CONFIRM_PRODUCTION)
            self.assertIn("Track Changes is off on Production Plan", str(e.exception))  # SF-b: the cause named
            self.assertEqual(s.store[name]["workflow_state"], W.AWAIT_PRODUCTION)

    def test_the_workflow_comment_is_the_next_state_name_in_the_actors_language(self):
        # apply_workflow ends with doc.add_comment("Workflow", _(next_state.state)): `_` at that moment, i.e. in the
        # language of the acting user's request (frappe.local.lang)
        with Site() as s:
            name = s.add(owner="u-planner")
            with mock.patch.object(fw, "_", side_effect=lambda text, *a, **k: f"{frappe.local.lang}:{text}"):
                frappe.local.lang = "es"
                s.act("u-planner", name, W.REQUEST)
                frappe.local.lang = "en"
                s.act("u-prod", name, W.CONFIRM_PRODUCTION)
            self.assertEqual(
                [(c[1], c[2], c[3]) for c in s.comments],
                [("Workflow", "es:Awaiting Production", "u-planner"), ("Workflow", "en:Confirmed", "u-prod")],
            )


class TestNoSubmitWithoutTheConfirmation(unittest.TestCase):
    def seed(self, s, state):
        by = "u-prod" if state == W.CONFIRMED else None
        return s.add(owner="u-planner", state=state, by=by)

    def test_every_route_from_every_non_final_state_is_refused(self):
        for state in NON_FINAL:
            for label, route in ROUTES.items():
                for user in ("u-mfg", "u-planner", "Administrator"):
                    with self.subTest(state=state, route=label, user=user), Site() as s:
                        name = self.seed(s, state)
                        s.as_user(user)
                        with self.assertRaises(frappe.ValidationError) as caught:
                            route(s, name)
                        said = str(caught.exception) + " ".join(str(m.get("message")) for m in frappe.local.message_log)
                        self.assertIn(f"cannot be submitted from the state {state}", said)  # this app's refusal
                        self.assertEqual((s.row(name)["docstatus"], s.row(name)["workflow_state"]), (0, state))

    def test_the_workflow_alone_stops_none_of_them(self):
        """Red proof of the hook: the same routes with the workflow active and this app's hooks absent."""
        for state in NON_FINAL:
            for label, route in ROUTES.items():
                with self.subTest(state=state, route=label), Site(hooks_on=False) as s:
                    name = self.seed(s, state)
                    s.as_user("u-mfg")
                    route(s, name)
                    # Frappe's set_workflow_state_on_action then stamps the first docstatus-1 state on it
                    self.assertEqual((s.row(name)["docstatus"], s.row(name)["workflow_state"]), (1, "Submitted"))

    def test_the_rest_insert_of_a_submitted_plan(self):
        for hooks_on in (True, False):
            with self.subTest(hooks_on=hooks_on), Site(hooks_on=hooks_on) as s:
                s.as_user("u-mfg")
                with mock.patch.object(rest_v1, "get_request_form_data", return_value={"docstatus": 1}):
                    if hooks_on:
                        with self.assertRaises(fw.WorkflowPermissionError):
                            rest_v1.create_doc(W.DOCTYPE)
                        self.assertEqual(s.store, {})
                    else:
                        rest_v1.create_doc(W.DOCTYPE)  # the workflow alone lets it in, already Submitted
                        (row,) = s.store.values()
                        self.assertEqual((row["docstatus"], row["workflow_state"]), (1, "Submitted"))

    def test_the_direct_state_variant_is_stopped_by_frappe_itself(self):
        with Site(hooks_on=False) as s:
            name = self.seed(s, W.AWAIT_PRODUCTION)
            s.as_user("u-planner")
            doc = frappe.get_doc(W.DOCTYPE, name)
            doc.workflow_state = W.SUBMITTED
            with self.assertRaises(fw.WorkflowPermissionError):
                doc.submit()

    def test_a_submit_naming_submitted_before_the_confirmation_is_refused_by_this_apps_check(self):
        """Not only by Frappe's own transition check: the hook names the state it came from (ruling 81: only
        Confirmed)."""
        for state in (W.DRAFT, W.AWAIT_PRODUCTION):
            with self.subTest(state=state), Site() as s:
                name = self.seed(s, state)
                s.as_user("u-planner")
                doc = frappe.get_doc(W.DOCTYPE, name)
                doc.workflow_state = W.SUBMITTED
                with self.assertRaises(fw.WorkflowPermissionError) as caught:
                    doc.submit()
                self.assertIn(f"cannot be submitted from the state {state}", str(caught.exception))
                self.assertEqual(s.row(name)["docstatus"], 0)

    def test_the_workflow_submit_after_the_confirmation_passes_and_only_for_the_planner(self):
        with Site() as s:
            name = s.to_confirmed()
            with self.assertRaises(fw.WorkflowTransitionError):
                s.act("u-mfg", name, W.SUBMIT)  # holds the submit right, not the planner role
            s.act("u-planner2", name, W.SUBMIT)
            self.assertEqual((s.row(name)["docstatus"], s.row(name)["workflow_state"]), (1, "Submitted"))

    def test_the_planner_naming_submitted_from_confirmed_is_the_same_as_the_action(self):
        with Site() as s:
            name = self.seed(s, W.CONFIRMED)
            s.as_user("u-planner")
            doc = frappe.get_doc(W.DOCTYPE, name)
            doc.workflow_state = W.SUBMITTED
            doc.submit()
            self.assertEqual(s.row(name)["docstatus"], 1)


# ---------------------------------------------------------------------------------------------------------------
# ruling 6: after Submitted, the plan's own actions as today
# ---------------------------------------------------------------------------------------------------------------


@unittest.skipUnless(os.path.exists(PP_PY), "the bench's ERPNext source is not here")
class TestAfterSubmitNothingChanges(unittest.TestCase):
    AFTER_SUBMIT = (
        "make_work_order",
        "make_material_request",
        "set_status",
        "update_produced_pending_qty",
        "calculate_total_produced_qty",
        "update_ordered_status",
        "update_requested_status",
        "update_bin_qty",
        "update_sales_order",
        "on_submit",
        "on_cancel",
        "on_discard",
        "delete_draft_work_order",
        "add_reference_to_raw_materials",
        "update_stock_reservation",
    )

    def methods(self):
        tree = ast.parse(open(PP_PY).read())
        (cls,) = [n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "ProductionPlan"]
        return {n.name: n for n in cls.body if isinstance(n, ast.FunctionDef)}

    def test_the_plans_own_actions_change_it_by_db_set_only_never_by_a_save(self):
        """The workflow runs only inside the plan's own save / submit (validate_workflow); these never call one on
        the plan, so a Submitted plan's buttons and status changes do not reach the workflow nor this app's hooks."""
        methods = self.methods()
        for name in self.AFTER_SUBMIT:
            with self.subTest(method=name):
                calls = [
                    ast.unparse(c.func)
                    for c in ast.walk(methods[name])
                    if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)
                ]
                self.assertFalse(
                    [c for c in calls if c in ("self.save", "self.submit", "self.cancel", "self.insert")], calls
                )
        self.assertIn(
            "self.db_set", [ast.unparse(c.func) for c in ast.walk(methods["set_status"]) if isinstance(c, ast.Call)]
        )

    def test_this_apps_hooks_on_the_plan_are_only_these(self):
        self.assertEqual(
            {ev: (p if isinstance(p, list) else [p]) for ev, p in hooks.doc_events["Production Plan"].items()},
            {
                "before_insert": [HOOK_PATH + "before_insert"],
                "before_validate": [HOOK_PATH + "before_validate"],
                "before_cancel": [HOOK_PATH + "before_cancel"],
                "on_discard": [HOOK_PATH + "on_discard"],
                "on_update": [HOOK_PATH + "on_update"],  # TASKS-532 ruling 73
            },
        )

    def test_an_update_after_submit_save_keeps_submitted(self):
        with Site() as s:
            name = s.add(owner="u-planner", state=W.SUBMITTED, docstatus=1)
            s.as_user("u-mfg")
            doc = frappe.get_doc(W.DOCTYPE, name)
            doc.status = "Closed"
            doc.save()  # Frappe's update_after_submit path, with the workflow and this app's hooks
            self.assertEqual(
                (s.row(name)["docstatus"], s.row(name)["workflow_state"], s.row(name)["status"]),
                (1, "Submitted", "Closed"),
            )

    def test_close_and_reopen_by_db_set_do_not_touch_the_state(self):
        with Site() as s:
            name = s.add(owner="u-planner", state=W.SUBMITTED, docstatus=1)
            s.as_user("u-mfg")
            doc = frappe.get_doc(W.DOCTYPE, name)
            with mock.patch.object(fw, "validate_workflow") as v, mock.patch.object(W, "before_validate") as b:
                doc.db_set("status", "Closed")
                doc.db_set("status", "Submitted")
            self.assertEqual((v.call_count, b.call_count), (0, 0))
            self.assertEqual(s.row(name)["workflow_state"], "Submitted")

    def test_the_standard_cancel_stays_reachable_and_gives_cancelled(self):
        with Site() as s:
            self.assertTrue(fw.can_cancel_document(W.DOCTYPE))  # the form keeps its Cancel button
            name = s.add(owner="u-planner", state=W.SUBMITTED, docstatus=1)
            s.as_user("u-mfg")  # today's holder of cancel
            form_save.cancel(W.DOCTYPE, name, "workflow_state", "Submitted")  # what the form sends
            self.assertEqual((s.row(name)["docstatus"], s.row(name)["workflow_state"]), (2, "Cancelled"))

    def test_a_discarded_draft_gets_cancelled_without_moving_modified(self):
        with Site() as s:
            name = s.add(owner="u-planner", state=W.CONFIRMED, by="u-prod")
            s.as_user("u-planner")
            doc = frappe.get_doc(W.DOCTYPE, name)
            calls, modified_after_docstatus = [], []
            real = Plan.db_set

            def db_set(doc, *a, **k):
                calls.append((a, k))
                real(doc, *a, **k)
                if a[:1] == ("docstatus",):
                    modified_after_docstatus.append(s.row(name)["modified"])

            with mock.patch.object(Plan, "db_set", db_set):
                doc.discard()
            row = s.row(name)
            self.assertEqual((row["docstatus"], row["workflow_state"]), (2, "Cancelled"))
            self.assertIn(((W.STATE_FIELD, W.CANCELLED), {"update_modified": False}), calls)  # R21
            self.assertEqual(
                [c for c in calls if c[0][:1] == (W.STATE_FIELD,)],
                [((W.STATE_FIELD, W.CANCELLED), {"update_modified": False})],
            )
            # Frappe's discard moves `modified` once itself (db_set docstatus); the state write adds no second move
            self.assertEqual(row["modified"], modified_after_docstatus[0])


# ---------------------------------------------------------------------------------------------------------------
# the switch
# ---------------------------------------------------------------------------------------------------------------


class TestSwitchOffIsToday(unittest.TestCase):
    def test_every_route_submits_from_draft_as_today(self):
        for label, route in ROUTES.items():
            with self.subTest(route=label), Site(active=False) as s:
                name = s.add(owner="u-planner", state=None)
                s.as_user("u-mfg")
                route(s, name)
                self.assertEqual((s.row(name)["docstatus"], s.row(name)["workflow_state"]), (1, None))

    def test_the_hooks_do_nothing_and_read_nothing_else(self):
        with Site(active=False) as s:
            plan = Plan(
                s,
                dict(
                    name="PP-9999-X",
                    owner="u-planner",
                    docstatus=0,
                    workflow_state="Cancelled",
                    amended_from="PP-9999-W",
                    **{W.CONFIRMER_FIELD: "u-x"},
                ),
            )
            plan.__dict__["_action"] = "submit"
            before = dict(plan.__dict__)
            db = frappe.db
            for hook in (W.before_insert, W.before_validate, W.before_cancel, W.on_discard, W.on_update):
                hook(plan)
            self.assertEqual(dict(plan.__dict__), before)
            self.assertEqual(db.method_calls, [])
            self.assertEqual(s.store, {})

    def test_cancel_and_amend_as_today(self):
        with Site(active=False) as s:
            name = s.add(owner="u-planner", state=None, docstatus=1)
            s.as_user("u-mfg")
            frappe.get_doc(W.DOCTYPE, name).cancel()
            self.assertEqual((s.row(name)["docstatus"], s.row(name)["workflow_state"]), (2, None))


if __name__ == "__main__":
    unittest.main()
