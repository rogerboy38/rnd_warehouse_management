"""TASKS-482 H.2, pytest only: the phase-6 test plans here call whitelisted functions directly.

Those functions now start with require_roles(...), which reads the session's roles. Under `bench execute
...run_all_tests` the session is Administrator; under plain pytest there is no site and no session, and the check
fails closed. When (and only when) frappe has no session, this fixture gives the test the roles of a System
Manager desk user, as the documented bench run has. Frappe's own test runner does not read conftest files.
"""

from unittest import mock

import frappe
import pytest


@pytest.fixture(autouse=True)
def _t482_session_roles_without_a_site():
    if getattr(frappe.local, "session", None):
        yield
        return
    with mock.patch.object(frappe, "get_roles", return_value=["System Manager", "Desk User", "All"]):
        yield
