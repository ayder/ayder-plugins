"""S1: the tool contract — the definitions, exact flags and schemas."""
import browser_definitions as bd

EXPECTED = {
    # name: (permission, safe_mode_blocked)
    "browser_open": ("http", True),
    "browser_navigate": ("http", True),
    "browser_read": ("r", False),
    "browser_click": ("x", True),
    "browser_screenshot": ("r", False),
    "browser_mouse": ("x", True),
    "browser_type": ("x", True),
    "browser_press": ("x", True),
    "browser_eval": ("x", True),
    "browser_console": ("r", False),
    "browser_close": ("w", True),
    "browser_webmcp_list": ("r", False),
    "browser_webmcp_call": ("x", True),
    "browser_run": ("x", True),
    "browser_tabs": ("r", False),
}

SUPPORTED_PARAMS = {
    "browser_open": {"url", "profile", "headless", "console", "webmcp",
                     "console_max_entries",
                     "device", "new_tab", "timeout_seconds"},
    "browser_navigate": {"url", "timeout_seconds"},
    "browser_read": {"selector", "max_chars", "timeout_seconds", "save_to",
                     "overwrite", "preview_chars", "settle"},
    "browser_screenshot": {"selector", "full_page", "max_dim", "save_to",
                           "overwrite", "timeout_seconds"},
    "browser_mouse": {"action", "selector", "x", "y", "button", "delta_x",
                      "delta_y", "timeout_seconds", "navigation_start_seconds"},
    "browser_click": {"selector", "timeout_seconds",
                      "navigation_start_seconds"},
    "browser_type": {"selector", "value", "timeout_seconds", "submit",
                     "navigation_start_seconds"},
    "browser_press": {"key", "selector", "modifiers", "commands",
                      "timeout_seconds", "navigation_start_seconds"},
    "browser_eval": {"script", "max_chars", "timeout_seconds", "save_to",
                     "save_in_project", "overwrite", "preview_chars",
                     "settle"},
    "browser_console": {"clear", "capture", "timeout_seconds"},
    "browser_close": {"tab", "timeout_seconds"},
    "browser_webmcp_list": {"max_chars", "timeout_seconds", "save_to",
                            "overwrite", "preview_chars"},
    "browser_webmcp_call": {"name", "arguments", "frame_id", "max_chars",
                            "timeout_seconds", "save_to", "save_in_project",
                            "overwrite", "preview_chars",
                            "navigation_start_seconds"},
    "browser_run": {"script", "script_path", "max_chars", "timeout_seconds",
                    "save_to", "save_in_project", "overwrite",
                    "preview_chars"},
    "browser_tabs": {"switch_to", "timeout_seconds"},
}

REQUIRED = {
    "browser_open": ["url"],
    "browser_navigate": ["url"],
    "browser_read": [],
    "browser_click": ["selector"],
    "browser_screenshot": [],
    "browser_mouse": ["action"],
    "browser_type": ["selector", "value"],
    "browser_press": ["key"],
    "browser_eval": ["script"],
    "browser_console": [],
    "browser_close": [],
    "browser_webmcp_list": [],
    "browser_webmcp_call": ["name"],
    "browser_run": [],
    "browser_tabs": [],
}


def test_definitions_with_exact_flags():
    defs = {td.name: td for td in bd.TOOL_DEFINITIONS}
    assert set(defs) == set(EXPECTED)
    for name, (perm, blocked) in EXPECTED.items():
        td = defs[name]
        assert td.permission == perm, name
        assert td.safe_mode_blocked is blocked, name
        assert td.tags == ("browser",), name
        assert td.func_ref == f"browser_tools:{name}", name


def test_schemas_publish_supported_parameters_only():
    for td in bd.TOOL_DEFINITIONS:
        props = set(td.parameters["properties"])
        assert props == SUPPORTED_PARAMS[td.name], td.name
        assert td.parameters.get("required", []) == REQUIRED[td.name], td.name
        assert td.parameters["type"] == "object"


def test_output_budget_and_prompt():
    defs = {td.name: td for td in bd.TOOL_DEFINITIONS}
    assert defs["browser_read"].max_result_chars == 0
    assert defs["browser_eval"].max_result_chars == 0
    prompt = defs["browser_open"].system_prompt
    assert prompt
    for needle in ("browser_open", "untrusted", "passwords", "headless=false"):
        assert needle in prompt, needle
    assert "ask" in prompt.lower()  # confirmation before consequential actions


def test_ranges_in_schemas():
    defs = {td.name: td for td in bd.TOOL_DEFINITIONS}
    for name in ("browser_open", "browser_navigate", "browser_read", "browser_screenshot",
                 "browser_click",
                 "browser_type", "browser_press", "browser_eval",
                 "browser_console", "browser_close", "browser_webmcp_list",
                 "browser_webmcp_call"):
        t = defs[name].parameters["properties"]["timeout_seconds"]
        assert t["minimum"] == 1 and "maximum" not in t   # spec §2.1
        assert t["type"] == "number"                      # review L1
        assert t["default"] == 30
        assert "default 30, no upper limit" in t["description"]
    for name in ("browser_read", "browser_eval"):
        m = defs[name].parameters["properties"]["max_chars"]
        assert m["minimum"] == 1 and "maximum" not in m   # review M2
        assert m["default"] == 20000
        assert "default 20000, no upper limit" in m["description"]


def test_save_to_is_never_a_path_parameter():
    """D34: ayder would resolve a path parameter against the project root;
    the tools resolve save_to themselves, inside the scratch directory."""
    for td in bd.TOOL_DEFINITIONS:
        assert "save_to" not in td.path_parameters, td.name
        assert "save_in_project" not in td.path_parameters, td.name


def test_save_parameters_schema():
    defs = {td.name: td for td in bd.TOOL_DEFINITIONS}
    for name in ("browser_read", "browser_eval", "browser_webmcp_list",
                 "browser_webmcp_call"):
        p = defs[name].parameters["properties"]["save_to"]
        assert p["type"] == "string"
        assert "untrusted" in p["description"].lower()
    for name in ("browser_eval", "browser_webmcp_call"):
        p = defs[name].parameters["properties"]["save_in_project"]
        assert p["type"] == "boolean" and p["default"] is False


def test_lifted_limit_parameters_schema():
    """Step 1.11b: today's values are the defaults the agent can change."""
    defs = {td.name: td for td in bd.TOOL_DEFINITIONS}
    for name in ("browser_read", "browser_eval", "browser_webmcp_list",
                 "browser_webmcp_call"):
        props = defs[name].parameters["properties"]
        o = props["overwrite"]
        assert o["type"] == "boolean" and o["default"] is False, name
        pc = props["preview_chars"]
        assert pc["type"] == "integer" and pc["minimum"] == 0, name
        assert pc["default"] == 500 and "maximum" not in pc, name
    for name in ("browser_click", "browser_press", "browser_type",
                 "browser_webmcp_call"):
        n = defs[name].parameters["properties"]["navigation_start_seconds"]
        assert n["type"] == "number" and n["minimum"] == 0, name
        assert n["default"] == 0.3 and "maximum" not in n, name


def test_navigation_start_description_says_when_to_raise_it():
    """Spec §2.1: a navigation that starts too late cannot be detected."""
    defs = {td.name: td for td in bd.TOOL_DEFINITIONS}
    for name in ("browser_click", "browser_press", "browser_type",
                 "browser_webmcp_call"):
        d = defs[name].parameters["properties"]["navigation_start_seconds"]
        text = d["description"]
        assert "page changes after the tool returned" in text, name
        assert "raise navigation_start_seconds" in text, name


def test_settle_schema():
    """Step 2.2 (spec §6): true, false or an options object. anyOf, not a
    type list: ayder's Gemini conversion keeps only a list's first type."""
    defs = {td.name: td for td in bd.TOOL_DEFINITIONS}
    for name in ("browser_read", "browser_eval"):
        s = defs[name].parameters["properties"]["settle"]
        assert "type" not in s, name
        assert s["default"] is False, name
        boolean, obj = s["anyOf"]
        assert boolean == {"type": "boolean"}, name
        assert obj["type"] == "object", name
        assert obj["additionalProperties"] is False, name
        props = obj["properties"]
        assert set(props) == {"max_scrolls", "idle_ms",
                              "max_wait_per_scroll_seconds",
                              "image_wait_seconds", "selector"}, name
        assert props["max_scrolls"] == {
            "type": "integer", "minimum": 0, "default": 30,
            "description": props["max_scrolls"]["description"]}, name
        for key, default in (("idle_ms", 300),
                             ("max_wait_per_scroll_seconds", 1),
                             ("image_wait_seconds", 2)):
            assert props[key]["type"] == "number", (name, key)
            assert props[key]["minimum"] == 0, (name, key)
            assert props[key]["default"] == default, (name, key)
        for p in props.values():
            assert "maximum" not in p, name
        assert props["selector"]["type"] == "string", name
        d = s["description"]
        for needle in ("timeout_seconds", "max_scrolls", "selector",
                       "lazy"):
            assert needle in d, (name, needle)


def test_browser_run_definition():
    """Spec §4.6: the script file is a path parameter ayder resolves in the
    project; the run's timeout defaults to 60 with no upper limit; the
    whole output reaches the agent (max_result_chars=0)."""
    td = {td.name: td for td in bd.TOOL_DEFINITIONS}["browser_run"]
    assert td.path_parameters == ("script_path",)
    assert td.max_result_chars == 0
    t = td.parameters["properties"]["timeout_seconds"]
    assert t["minimum"] == 1 and "maximum" not in t and t["default"] == 60
    assert "default 60, no upper limit" in t["description"]
    assert td.parameters["properties"]["script"]["type"] == "object"
    # D47: the agent is told that a retried container acts again.
    assert "run the whole container again" in td.description
