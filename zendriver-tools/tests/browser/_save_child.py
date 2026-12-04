"""Child for the through-ayder save_to test (M1). Run with `python -I`: the
plugin is reachable only through ayder's loader, from the copy staged in
<project>/.ayder/plugins, and ayder injects a ProjectContext with a scratch
directory, as a session does.

argv: project, empty_home, scratch, url
"""
import json
import os
import sys

project, empty_home, scratch, url = sys.argv[1:5]

real_home = os.environ["HOME"]
os.environ["HOME"] = empty_home
from ayder_cli.core.context import ProjectContext  # noqa: E402
from ayder_cli.tools.registry import create_default_registry  # noqa: E402
os.environ["HOME"] = real_home

reg = create_default_registry(ProjectContext(root_dir=project,
                                             scratch_dir=scratch))


def call(name, args):
    r = reg.execute(name, args)
    return {"ok": r.is_success, "text": str(r)}


out = {"open": call("browser_open", {"url": url})}
out["eval"] = call("browser_eval", {"script": "({a: 1})",
                                    "save_to": "out/r.json"})
out["close"] = call("browser_close", {})
print(json.dumps(out), flush=True)
