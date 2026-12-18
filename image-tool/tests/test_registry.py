"""ayder loads the plugin: a fresh isolated process builds the real registry
from a project-installed copy."""
import json
import os
import subprocess
import sys

SCRIPT = r"""
import json, os
from ayder_cli.core.context import ProjectContext
from ayder_cli.tools.registry import create_default_registry
reg = create_default_registry(ProjectContext(root_dir=os.getcwd()))
defs = {td.name: td for td in reg._dynamic_definitions if "image-tool" in td.tags}
td = defs.get("analyze_image")
print(json.dumps({
    "names": sorted(defs),
    "flags": [td.permission, td.safe_mode_blocked] if td else None,
    "required": td.parameters["required"] if td else None,
    "handler_file": reg._registry["analyze_image"].__code__.co_filename
                    if "analyze_image" in reg._registry else None,
}))
"""


def test_project_install_registers_analyze_image(tmp_path, staged_project):
    env = os.environ.copy()
    env["HOME"] = str(tmp_path / "home")   # isolate global plugins and config
    (tmp_path / "home").mkdir()
    r = subprocess.run([sys.executable, "-I", "-c", SCRIPT],
                       cwd=staged_project, env=env,
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout.strip().splitlines()[-1])
    assert out["names"] == ["analyze_image"]
    assert out["flags"] == ["http", True]
    assert out["required"] == ["paths", "prompt"]
    installed = str(staged_project / ".ayder" / "plugins" / "image-tool")
    assert out["handler_file"].startswith(installed), out["handler_file"]
