"""The repo follows the versioning rule against its base branch
(AYDER_PLUGINS_BASE, default origin/main)."""
import os
import pathlib
import subprocess
import tomllib

import pytest

from check_versions import plugins_needing_bump

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _git(*args):
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True,
                          text=True)


def _version(text):
    return tomllib.loads(text)["plugin"]["version"]


def test_changed_plugins_bump_version():
    base = os.environ.get("AYDER_PLUGINS_BASE", "origin/main")
    mb = _git("merge-base", base, "HEAD")
    if mb.returncode != 0:
        pytest.skip(f"base ref {base!r} not available")
    mb = mb.stdout.strip()
    # Committed and uncommitted edits since the merge base, plus new files.
    changed = _git("diff", "--name-only", mb).stdout.split()
    changed += _git("ls-files", "--others", "--exclude-standard").stdout.split()
    head, base_versions = {}, {}
    for manifest in ROOT.glob("*/plugin.toml"):
        name = manifest.parent.name
        head[name] = _version(manifest.read_text())
        shown = _git("show", f"{mb}:{name}/plugin.toml")
        if shown.returncode == 0:
            base_versions[name] = _version(shown.stdout)
    stale = plugins_needing_bump(changed, base_versions, head)
    assert not stale, (
        "plugins changed without a version bump (see README, Versioning): "
        + ", ".join(f"{n} {b} -> {h}" for n, b, h in stale))
