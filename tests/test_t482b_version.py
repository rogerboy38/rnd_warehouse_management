"""TASKS-482b ruling 4, TASKS-482d ruling 3: the app states version 2.4.1 everywhere, and the patch folder v2_4
matches it.

Where the app states its version: `rnd_warehouse_management/__version__.py` (hooks.py imports it as app_version),
`pyproject.toml`, and the newest entry of `CHANGELOG.md`. DB-free, files only.
Run with `python -m pytest tests/test_t482b_version.py` from the repository root.
"""

import ast
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(ROOT, "rnd_warehouse_management")
VERSION = "2.4.1"


def read(*parts):
    with open(os.path.join(*parts), encoding="utf8") as f:
        return f.read()


class TestVersion(unittest.TestCase):
    def test_version_py(self):
        self.assertEqual(
            re.fullmatch(
                r'__version__ = "([^"]+)"\n?', read(PKG, "__version__.py")
            ).group(1),
            VERSION,
        )

    def test_pyproject(self):
        self.assertEqual(
            re.search(
                r'^version = "([^"]+)"', read(ROOT, "pyproject.toml"), re.M
            ).group(1),
            VERSION,
        )

    def test_hooks_take_the_version_from_version_py(self):
        tree = ast.parse(read(PKG, "hooks.py"))
        imports = [ast.unparse(n) for n in tree.body if isinstance(n, ast.ImportFrom)]
        self.assertIn("from .__version__ import __version__ as app_version", imports)
        assigned = [
            t.id
            for n in tree.body
            if isinstance(n, ast.Assign)
            for t in n.targets
            if isinstance(t, ast.Name)
        ]
        self.assertNotIn("app_version", assigned)

    def test_the_newest_changelog_entry_is_this_version(self):
        entries = re.findall(r"^## \[([^\]]+)\]", read(ROOT, "CHANGELOG.md"), re.M)
        self.assertEqual(entries[:2], [VERSION, "2.4.0"])
        self.assertNotIn("Unreleased", entries)
        self.assertEqual(entries.count(VERSION), 1)

    def test_the_patch_folders_do_not_run_ahead_of_the_version(self):
        major_minor = tuple(int(x) for x in VERSION.split(".")[:2])
        folders = [
            d
            for d in os.listdir(os.path.join(PKG, "patches"))
            if re.fullmatch(r"v\d+_\d+", d)
        ]
        self.assertIn("v2_4", folders)
        self.assertEqual(
            max(tuple(int(x) for x in d[1:].split("_")) for d in folders), major_minor
        )


if __name__ == "__main__":
    unittest.main()
