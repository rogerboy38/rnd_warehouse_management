"""TASKS-482c ruling 2: the Work Order permission query escapes the user name.

`work_order.get_permission_query_conditions(user)` returns SQL text that Frappe splices into every Work Order list
query. The user name is passed through `frappe.db.escape` (Frappe's MariaDB escape, used here for real, with no
connection), so a name with a quote stays inside one SQL string literal. DB-free: the session, roles and the database
object are fakes; the escape function is Frappe's own. Run with
`python -m pytest tests/test_t482c_work_order_query.py` from the repository root.
"""

import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import frappe  # noqa: E402
from frappe.database.mariadb.database import MariaDBDatabase  # noqa: E402

from rnd_warehouse_management.rnd_warehouse_management import work_order  # noqa: E402

QUOTED = "o'brien@example.invalid"
INJECTION = "x' OR '1'='1"


def sql_string_literals(sql):
    """The single-quoted string literals of `sql`, honouring backslash escapes and doubled quotes."""
    out, i, n = [], 0, len(sql)
    while i < n:
        if sql[i] != "'":
            i += 1
            continue
        i += 1
        buf = []
        while i < n:
            c = sql[i]
            if c == "\\" and i + 1 < n:
                buf.append(sql[i + 1])
                i += 2
                continue
            if c == "'":
                if i + 1 < n and sql[i + 1] == "'":
                    buf.append("'")
                    i += 2
                    continue
                break
            buf.append(c)
            i += 1
        out.append("".join(buf))
        i += 1
    return out


class TestTheUserNameIsEscaped(unittest.TestCase):
    def setUp(self):
        self.db = mock.Mock()
        self.db.escape = mock.Mock(side_effect=MariaDBDatabase.escape)
        for name, value in (
            ("db", self.db),
            ("session", frappe._dict(user="Administrator")),
            ("get_roles", mock.Mock(return_value=["Manufacturing User"])),
        ):
            p = mock.patch.object(frappe, name, value, create=True)
            p.start()
            self.addCleanup(p.stop)

    def condition(self, user):
        return work_order.get_permission_query_conditions(user)

    def test_a_plain_name_is_one_quoted_literal(self):
        sql = self.condition("planner@example.invalid")
        self.assertEqual(
            sql, "(`tabWork Order`.owner = 'planner@example.invalid' OR `tabWork Order`.docstatus = 1)"
        )
        self.db.escape.assert_called_once_with("planner@example.invalid")

    def test_a_name_with_a_quote_stays_inside_its_literal(self):
        for user in (QUOTED, INJECTION):
            with self.subTest(user=user):
                sql = self.condition(user)
                self.assertEqual(sql_string_literals(sql), [user])
                # the text outside the literal is exactly the fixed condition
                outside = sql.replace(MariaDBDatabase.escape(user), "<user>")
                self.assertEqual(
                    outside, "(`tabWork Order`.owner = <user> OR `tabWork Order`.docstatus = 1)"
                )
                self.assertNotIn("'1'='1", outside)

    def test_a_percent_in_the_name_is_doubled_for_the_parameterised_query(self):
        # second read: Frappe 16 runs list queries with a params dict, so the driver turns '%%' back into '%';
        # the default percent=True of frappe.db.escape is what core's own ToDo and Note hooks use
        sql = self.condition("a%b@example.invalid")
        self.assertIn("'a%%b@example.invalid'", sql)
        self.assertEqual(sql % {}, "(`tabWork Order`.owner = 'a%b@example.invalid' OR `tabWork Order`.docstatus = 1)")

    def test_the_session_user_is_escaped_when_no_user_is_given(self):
        frappe.session.user = QUOTED
        sql = self.condition(None)
        self.assertEqual(sql_string_literals(sql), [QUOTED])

    def test_other_roles_are_unchanged(self):
        frappe.get_roles.return_value = ["Stock User"]
        self.assertEqual(self.condition(QUOTED), "(`tabWork Order`.docstatus = 1)")
        frappe.get_roles.return_value = ["Production Manager"]
        self.assertEqual(self.condition(QUOTED), "1=1")
        frappe.get_roles.return_value = ["Accounts User"]
        self.assertEqual(self.condition(QUOTED), "0=1")


if __name__ == "__main__":
    unittest.main()
