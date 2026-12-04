"""Chrome leaves no singleton folder behind, and a throwaway profile starts
without the component updater (phase 5, 5.7; D55, spec §8.4), in real
Chrome.

Chrome's app-bundle clone is not asserted: its main executable is a hard
link to the installed one, so no clone can be told to be a given Chrome's,
and with other Chromes starting at the same time no count of new clones,
url_fetcher or Unpacker folders can be either."""

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

import browser_tools as bt
import zendriver_tools_state as state
from ayder_cli.core.result import ToolError, ToolSuccess

pytestmark = pytest.mark.browser
macos = pytest.mark.skipif(sys.platform != "darwin",
                           reason="the singleton folder is macOS's")

HERE = Path(__file__).resolve().parent
PLUGIN_ROOT = HERE.parents[1]

# Folders the component updater puts in a fresh profile within seconds.
COMPONENTS = {"CertificateRevocation", "Crowd Deny", "FileTypePolicies",
              "OriginTrials", "PKIMetadata", "SafetyTips", "WidevineCdm",
              "ZxcvbnData"}


def _ok(r):
    assert isinstance(r, ToolSuccess), r
    return str(r)


def _gone(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


def _singleton():
    folder = state.leftovers.singleton
    assert folder is not None and os.path.isdir(folder), folder
    return folder


def _args(pid):
    """The Chrome's switches, from its full command line."""
    line = subprocess.run(["ps", "-ww", "-o", "command=", "-p", str(pid)],
                          capture_output=True, text=True).stdout.strip()
    # The last switch is followed by the start URL.
    return ["--" + part.split(" ")[0] for part in line.split(" --")[1:]]


def _features(args):
    return [a for a in args if a.startswith("--disable-features=")]


@macos
def test_a_clean_close_is_quick_and_leaves_no_singleton_folder(
        fixture_server):
    _ok(bt.browser_open(url=f"{fixture_server}/page.html"))
    pid = state.handle.pid
    singleton = _singleton()
    t0 = time.monotonic()
    assert _ok(bt.browser_close()) == "browser closed"
    took = time.monotonic() - t0
    assert took < 2, took
    assert _gone(pid)
    assert not os.path.exists(singleton)


@macos
def test_a_chrome_killed_from_outside_has_its_folder_removed_when_reported(
        fixture_server):
    """D49: the next tool call reports the lost browser and removes the
    singleton folder the killed Chrome left."""
    _ok(bt.browser_open(url=f"{fixture_server}/page.html"))
    singleton = _singleton()
    os.kill(state.handle.pid, signal.SIGKILL)
    state.handle.wait(timeout=10)
    assert os.path.isdir(singleton)         # Chrome left it
    r = bt.browser_eval(script="1")
    assert isinstance(r, ToolError) and "no longer running" in str(r), r
    assert not os.path.exists(singleton)


@macos
def test_the_plugins_exit_closes_chrome_and_removes_its_folder(
        fixture_server, tmp_path):
    env = os.environ.copy()
    env["AYDER_BROWSER_PROFILES_DIR"] = str(tmp_path / "profiles")
    env["PYTHONPATH"] = str(PLUGIN_ROOT)
    child = subprocess.Popen(
        [sys.executable, str(HERE / "_leftovers_child.py"),
         fixture_server + "/page.html"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env)
    record = {}
    try:
        record = json.loads(child.stdout.readline())
        assert record.get("singleton"), record
        assert os.path.isdir(record["singleton"])
        child.stdin.write("\n")             # ack: allow normal exit
        child.stdin.flush()
        assert child.wait(timeout=60) == 0
        assert _gone(record["pid"])
        assert not os.path.exists(record["singleton"])
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=10)
        # A failure must not leave the child's Chrome running.
        if record.get("pid") and not _gone(record["pid"]):
            os.kill(record["pid"], signal.SIGKILL)


def _components(seconds):
    """The updater's folders in the current profile, waiting up to
    seconds for the first."""
    end = time.monotonic() + seconds
    while True:
        found = COMPONENTS & set(os.listdir(state.profile_dir))
        if found or time.monotonic() >= end:
            return found
        time.sleep(0.5)


def test_only_a_throwaway_profile_starts_without_the_updater_apps_or_clone(
        fixture_server):
    """The user's decisions: a throwaway profile starts with
    --disable-component-update, --disable-default-apps and
    MacAppCodeSignClone in the one --disable-features switch; a named
    profile has none of them and keeps the updater, which fills it within
    seconds. The throwaway profile gets none of those folders in twice
    that time."""
    _ok(bt.browser_open(url=f"{fixture_server}/page.html",
                        profile="updater"))
    args = _args(state.handle.pid)
    assert "--disable-component-update" not in args
    assert "--disable-default-apps" not in args
    assert len(_features(args)) == 1, args
    assert "MacAppCodeSignClone" not in _features(args)[0]
    t0 = time.monotonic()
    assert _components(60)
    took = time.monotonic() - t0
    _ok(bt.browser_close())
    _ok(bt.browser_open(url=f"{fixture_server}/page.html"))
    args = _args(state.handle.pid)
    assert "--disable-component-update" in args
    assert "--disable-default-apps" in args
    assert len(_features(args)) == 1, args
    assert "MacAppCodeSignClone" in _features(args)[0].split("=", 1)[1] \
        .split(",")
    assert _components(max(5.0, 2 * took)) == set()


def _temp_entries():
    """What Chrome may leave, with birth times: the clones in X, and in T
    the dot-prefixed CRX files and the updater's url_fetcher and Unpacker
    folders."""
    # The user's own temp folder, which Chrome uses whatever TMPDIR says.
    user_t = os.path.realpath(subprocess.run(
        ["getconf", "DARWIN_USER_TEMP_DIR"], capture_output=True,
        text=True).stdout.strip())
    x = os.path.join(os.path.dirname(user_t), "X",
                     "com.google.Chrome.code_sign_clone")
    found = {}
    for folder, keep in ((x, lambda n: n.startswith("code_sign_clone.")),
                         (user_t, lambda n: n.startswith(
                             (".com.google.Chrome.",
                              "com.google.Chrome.chrome_chrome_")))):
        try:
            names = os.listdir(folder)
        except FileNotFoundError:
            continue
        for name in names:
            if keep(name):
                try:
                    found[os.path.join(folder, name)] = os.stat(
                        os.path.join(folder, name)).st_birthtime
                except FileNotFoundError:
                    pass
    return found


@macos
def test_a_killed_throwaway_chrome_leaves_no_clone_crx_or_updater_folder(
        fixture_server):
    """Killed 2 s after its start, so Chrome removes nothing itself. Only
    entries born within this Chrome's start window count: another worker's
    Chrome may add entries at the same time."""
    before = _temp_entries()
    start = time.time()
    _ok(bt.browser_open(url=f"{fixture_server}/page.html"))
    time.sleep(2)
    os.kill(state.handle.pid, signal.SIGKILL)
    state.handle.wait(timeout=10)
    end = time.time()
    r = bt.browser_eval(script="1")       # reports and cleans up (D49)
    assert isinstance(r, ToolError) and "no longer running" in str(r), r
    born = {path for path, t in _temp_entries().items()
            if path not in before and start - 0.5 <= t <= end + 0.5}
    assert born == set()
