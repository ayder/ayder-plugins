"""Exercise the actual Ayder registry without importing a live global plugin."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]

SCRIPT = r"""
import json, os
from pathlib import Path
from ayder_cli.core.context import ProjectContext
from ayder_cli.tools.registry import create_default_registry
from ayder_cli.tools.definition import TOOL_DEFINITIONS_BY_NAME as definitions
from ayder_cli.core.skills import plugin_skills
from ayder_cli.ui import describe_tool_action
r = create_default_registry(ProjectContext(root_dir=os.getcwd()))
def names(tag):
    return sorted(s['function']['name'] for s in r.get_schemas(frozenset({tag}))
                  if s['function']['name'].startswith('claude_'))
plugin = Path(r._registry['claude_send'].__code__.co_filename).parent
listed = r.execute("claude_sessions", {})
conflict = r.execute("claude_send", {"target":"other","pid":42,"message":"hello"})
print(json.dumps({
    "location": str(plugin),
    "schemas": names("claude-cli"), "core": names("core"),
    "prompt": r.get_system_prompts(frozenset({"claude-cli"})),
    "flags": {n:[definitions[n].permission, definitions[n].safe_mode_blocked]
              for n in names("claude-cli")},
    "pid_preview": describe_tool_action("claude_send", {"pid":42}),
    "session_preview": describe_tool_action("claude_send", {"target":"review"}),
    "listed": listed.is_success and 'No running' in listed,
    "conflict": conflict.is_error and 'exactly one' in conflict,
    "skills": [[s.name, s.problem] for s in plugin_skills(plugin.name, plugin)],
}))
"""


@pytest.mark.parametrize("scope", ["global", "project"])
def test_installed(tmp_path, scope):
    home = tmp_path / "home"
    project = tmp_path / "project"
    home.mkdir()
    project.mkdir()
    base = home if scope == "global" else project
    plugin = base / ".ayder/plugins/claude-tools"
    shutil.copytree(ROOT, plugin, ignore=shutil.ignore_patterns("tests", "__pycache__"))
    run = subprocess.run(
        [sys.executable, "-I", "-c", SCRIPT],
        cwd=project,
        env=dict(os.environ, HOME=str(home)),
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert run.returncode == 0, run.stderr
    out = json.loads(run.stdout.splitlines()[-1])
    assert Path(out["location"]) == plugin.resolve()
    assert out["schemas"] == ["claude_send", "claude_sessions"] and not out["core"]
    assert out["flags"] == {"claude_send": ["x", True], "claude_sessions": ["r", False]}
    assert "user authorization" in out["prompt"] and "untrusted" in out["prompt"]
    assert "42" in out["pid_preview"] and "review" in out["session_preview"]
    assert out["listed"] and out["conflict"]
    assert len(out["skills"]) == 1
    name, problem = out["skills"][0]
    assert name.endswith("claude-delegation") and not problem
