"""plugins_needing_bump: which changed plugins kept their version."""
from check_versions import plugins_needing_bump

BASE = {"zt": "1.0.0", "pt": "1.0.0"}


def test_shipped_change_without_bump():
    assert plugins_needing_bump(["zt/browser_tools.py"], BASE,
                                {"zt": "1.0.0", "pt": "1.0.0"}) == [
        ("zt", "1.0.0", "1.0.0")]


def test_shipped_change_with_bump():
    assert plugins_needing_bump(["zt/browser_tools.py"], BASE,
                                {"zt": "1.0.1", "pt": "1.0.0"}) == []


def test_tests_and_pycache_only_need_no_bump():
    changed = ["zt/tests/unit/test_x.py", "zt/__pycache__/a.pyc",
               "zt/sub/__pycache__/b.pyc"]
    assert plugins_needing_bump(changed, BASE, BASE) == []


def test_new_plugin_needs_no_bump():
    assert plugins_needing_bump(["new/plugin.toml"], BASE,
                                {**BASE, "new": "0.1.0"}) == []


def test_lower_version_needs_bump():
    assert plugins_needing_bump(["zt/plugin.toml"], BASE,
                                {"zt": "0.9.9", "pt": "1.0.0"}) == [
        ("zt", "1.0.0", "0.9.9")]


def test_numeric_not_string_compare():
    assert plugins_needing_bump(["zt/a.py"], {"zt": "1.9.0"},
                                {"zt": "1.10.0"}) == []


def test_unparseable_version_needs_bump():
    assert plugins_needing_bump(["zt/a.py"], BASE,
                                {"zt": "1.1.0-beta", "pt": "1.0.0"}) == [
        ("zt", "1.0.0", "1.1.0-beta")]


def test_paths_outside_plugins_ignored():
    assert plugins_needing_bump(["README.md", "docs/x.md", "tests/t.py"],
                                BASE, BASE) == []
