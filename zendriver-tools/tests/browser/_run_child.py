"""Child for the through-ayder browser_run test (M1). Run with `python -I`:
the plugin is reachable only through ayder's loader, from the copy staged
in <project>/.ayder/plugins, and ayder resolves script_path, a path
parameter, against the project root, as a session does.

argv: project, empty_home, scratch, script (JSON text)
"""
import json
import os
import sys

project, empty_home, scratch, script = sys.argv[1:5]

real_home = os.environ["HOME"]
os.environ["HOME"] = empty_home
from ayder_cli.core.context import ProjectContext  # noqa: E402
from ayder_cli.tools.registry import create_default_registry  # noqa: E402
os.environ["HOME"] = real_home

reg = create_default_registry(ProjectContext(root_dir=project,
                                             scratch_dir=scratch))


def call(name, args):
    try:
        r = reg.execute(name, args)
    except Exception as e:   # a refused path parameter
        return {"ok": False, "text": f"{type(e).__name__}: {e}"}
    return {"ok": r.is_success, "text": str(r)}


out = {"file": call("browser_run", {"script_path": "scripts/run.json"}),
       "inline": call("browser_run", {"script": json.loads(script)}),
       "outside": call("browser_run",
                       {"script_path": "../outside/run.json"})}
out["close"] = call("browser_close", {})
print(json.dumps(out), flush=True)
