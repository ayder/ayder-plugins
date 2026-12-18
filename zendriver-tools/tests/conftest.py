"""Shared fixtures: bare-name imports, an isolated ayder global plugin folder,
a staged project install, a local-only fixture server, and per-test browser
teardown (on failure too)."""
import atexit
import functools
import http.server
import os
import pathlib
import shutil
import sys
import tempfile
import threading

import pytest

# ayder binds its global plugin folder from Path.home() when
# ayder_cli.tools.plugin_manager is imported, and ayder_cli.tools.definition
# loads every plugin found there. Do both under an empty home, before any test
# module imports ayder, so the suite never runs a copy installed in the real
# ~/.ayder/plugins. HOME is restored at once: Chrome runs with the real one.
_EMPTY_HOME = tempfile.mkdtemp(prefix="zdt-test-home-")
atexit.register(shutil.rmtree, _EMPTY_HOME, True)
_real_home = os.environ.get("HOME")
os.environ["HOME"] = _EMPTY_HOME
try:
    import ayder_cli.tools.plugin_manager as _pm
    import ayder_cli.tools.definition  # noqa: F401  (global discovery runs here)
finally:
    if _real_home is None:
        os.environ.pop("HOME", None)
    else:
        os.environ["HOME"] = _real_home
assert str(_pm.GLOBAL_PLUGINS_DIR).startswith(_EMPTY_HOME), _pm.GLOBAL_PLUGINS_DIR

PLUGIN_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

FIXTURES = PLUGIN_ROOT / "tests" / "fixtures"
_STAGE_IGNORE = shutil.ignore_patterns(
    "tests", "__pycache__", ".pytest_cache", "*.pyc")


@pytest.fixture
def staged_project(tmp_path):
    """A temp project with this working tree's plugin copied into its
    .ayder/plugins, as `ayder plugin install --project` lays it out."""
    project = tmp_path / "project"
    shutil.copytree(PLUGIN_ROOT,
                    project / ".ayder" / "plugins" / "zendriver-tools",
                    ignore=_STAGE_IGNORE)
    return project


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):  # keep test output clean
        pass

    def do_GET(self):
        if self.path == "/__redirect_webmcp":
            self.send_response(302)
            self.send_header("Location", "/webmcp_instant.html")
            self.end_headers()
            return
        # /__hang: a response that never finishes while the test runs (a
        # page whose load never fires). Released when the server stops.
        if self.path.startswith("/__hang"):
            self.server.stopping.wait(60)
            return
        # /__slow/<file>: the fixture file, served after 0.8 s (a page whose
        # load event comes late).
        # /__delay/<ms>/<file>: the fixture file, served after <ms> ms.
        if self.path.startswith("/__delay/"):
            _, _, ms, rest = self.path.split("/", 3)
            self.server.stopping.wait(int(ms) / 1000)
            self.path = "/" + rest
            return super().do_GET()
        if self.path.startswith("/__slow/"):
            self.server.stopping.wait(0.8)
            self.path = self.path[len("/__slow"):]
        return super().do_GET()


@pytest.fixture
def fixture_server():
    handler = functools.partial(_QuietHandler, directory=str(FIXTURES))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    srv.stopping = threading.Event()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}"
    finally:
        srv.stopping.set()
        srv.shutdown()
        srv.server_close()


@pytest.fixture(autouse=True)
def browser_teardown(request, tmp_path, monkeypatch):
    """Browser tests: temp profiles root; afterwards end any recorded
    child with the plugin's clean close (Browser.close, wait for the exit,
    then terminate), remove temp dirs and its singleton folder, drain/stop/join/close the
    private loop and reset state — independent of plugin close/exit code."""
    is_browser = request.node.get_closest_marker("browser") is not None
    if is_browser:
        monkeypatch.setenv("AYDER_BROWSER_PROFILES_DIR",
                           str(tmp_path / "profiles"))
    yield
    if not is_browser:
        return
    import zendriver_tools_leftovers as zleft
    import zendriver_tools_state as state
    h, url, lo = state.handle, state.cdp_url, state.leftovers
    throwaway = (state.profile_dir
                 if state.profile_kind == "throwaway" else None)
    if lo is not None and h is not None and h.poll() is None:
        lo.read()
    # The plugin's loop stops first: otherwise its handler sees the last
    # tab go when Chrome closes and starts its own close, whose worker
    # clears the next test's browser state.
    state.reset_for_test()
    if h is not None:
        # The plugin's clean close: Browser.close, then terminate (D55).
        try:
            zleft.end_chrome(h, url)
        except Exception:
            pass
    # Chrome's singleton folder, as the plugin removes it (D55).
    if lo is not None and (h is None or h.poll() is not None):
        lo.remove()
    import shutil
    if throwaway is not None:
        shutil.rmtree(throwaway, ignore_errors=True)
    shutil.rmtree(tmp_path / "profiles", ignore_errors=True)
