"""S18 / AC-13 (reduced): failed start is cleaned up; retry starts one browser."""
import glob
import os
import tempfile
import time

import pytest

import browser_tools as bt
import zendriver_tools_state as state
from ayder_cli.core.result import ToolError, ToolSuccess

pytestmark = pytest.mark.browser


@pytest.fixture
def own_tmpdir(tmp_path, monkeypatch):
    """This test's own temporary folder. _launch makes a throwaway profile
    with tempfile.mkdtemp(), which follows tempfile.tempdir, so the
    before/after counts below see only this test's ayder-zendriver-*
    folders. Another process launching Chrome at the same moment cannot
    fail them."""
    d = tmp_path / "tmp"
    d.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(d))
    return d


def test_failed_start_cleanup_and_retry(fixture_server, tmp_path, monkeypatch,
                                        own_tmpdir):
    stub = tmp_path / "stub-chrome"
    pidfile = tmp_path / "stub.pid"
    # It writes its pid, then becomes a process that never answers.
    stub.write_text(f"#!/bin/sh\necho $$ > '{pidfile}'\nexec sleep 30\n")
    os.chmod(stub, 0o755)
    monkeypatch.setenv("AYDER_BROWSER_EXECUTABLE", str(stub))
    before = set(glob.glob(os.path.join(tempfile.gettempdir(), "ayder-zendriver-*")))
    t0 = time.monotonic()
    r = bt.browser_open(url=fixture_server + "/page.html", timeout_seconds=3)
    elapsed = time.monotonic() - t0
    assert isinstance(r, ToolError), r
    assert elapsed < 13
    assert state.browser is None
    after = set(glob.glob(os.path.join(tempfile.gettempdir(), "ayder-zendriver-*")))
    assert after - before == set()       # no throwaway dir left behind
    # The never-answering stub was ended and reaped, not orphaned (the gap
    # found with the pid 49899 orphan, plan 5.11).
    stub_pid = pidfile.read_text().strip()
    assert stub_pid.isdigit()
    assert _process_row(stub_pid) == ""
    # retry with real Chrome: exactly one running browser
    monkeypatch.delenv("AYDER_BROWSER_EXECUTABLE")
    r = bt.browser_open(url=fixture_server + "/page.html")
    assert isinstance(r, ToolSuccess), r
    assert state.browser is not None and state.handle.poll() is None
    # The launch used this test's own folder, so the counts above are its.
    assert os.path.dirname(state.profile_dir) == str(own_tmpdir)


def _process_row(pid):
    """ps's row for pid: empty when no such process exists (a reaped
    child is gone; an unreaped one shows as defunct)."""
    import subprocess
    return subprocess.run(["ps", "-p", pid, "-o", "pid=,stat=,command="],
                          capture_output=True, text=True).stdout.strip()


def _chrome_children():
    """PIDs of Chrome processes this test process launched (live ones only:
    a reaped child is gone from the table, an unreaped one shows as defunct)."""
    import subprocess
    out = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,stat=,command="],
                         capture_output=True, text=True).stdout
    pids = set()
    for line in out.splitlines():
        parts = line.split(None, 3)
        if len(parts) == 4 and parts[1] == str(os.getpid()) \
                and "--user-data-dir" in parts[3]:
            pids.add((int(parts[0]), parts[2]))
    return pids


def test_first_open_timeout_leaves_no_dead_browser(fixture_server, own_tmpdir):
    """X1 / AC-7b: Chrome started, the first navigation never finishes. The
    failed open leaves no browser in state, so the next open starts a fresh
    one; the dead Chrome is gone."""
    before = set(glob.glob(os.path.join(tempfile.gettempdir(), "ayder-zendriver-*")))
    t0 = time.monotonic()
    r = bt.browser_open(url=fixture_server + "/__hang", timeout_seconds=3)
    assert isinstance(r, ToolError), r
    assert time.monotonic() - t0 < 13
    assert state.browser is None and state.tab is None
    assert state.handle is None and state.profile_dir is None
    assert state.profile_kind is None and state.headless_setting is None
    assert state.webmcp_setting is None and state.device_setting is None
    assert not state.webmcp_tools and not state.console_buffer
    assert state.console_auto is True and state.console_capture is False
    assert _chrome_children() == set()   # the dead Chrome was reaped
    after = set(glob.glob(os.path.join(tempfile.gettempdir(), "ayder-zendriver-*")))
    assert after - before == set()       # throwaway profile deleted
    r = bt.browser_open(url=fixture_server + "/page.html")
    assert isinstance(r, ToolSuccess), r
    assert state.browser is not None and state.handle.poll() is None
    assert {pid for pid, _ in _chrome_children()} == {state.handle.pid}


def test_a_chrome_that_exits_at_start_fails_at_once(fixture_server, tmp_path,
                                                    monkeypatch, own_tmpdir):
    """Review M3: the connection attempts cover the deadline, so a Chrome
    that has exited must be noticed while connecting, and reported with its
    exit code and what it printed, not as a deadline."""
    stub = tmp_path / "stub-chrome"
    stub.write_text("#!/bin/sh\necho 'error while loading shared libraries: "
                    "libnss3.so' >&2\nexit 127\n")
    os.chmod(stub, 0o755)
    monkeypatch.setenv("AYDER_BROWSER_EXECUTABLE", str(stub))
    before = set(glob.glob(os.path.join(tempfile.gettempdir(), "ayder-zendriver-*")))
    t0 = time.monotonic()
    r = bt.browser_open(url=fixture_server + "/page.html", timeout_seconds=30)
    elapsed = time.monotonic() - t0
    assert isinstance(r, ToolError) and r.category == "execution", r
    # About 0.5 s on an idle machine; the bound only has to stay far
    # below the 30 s deadline the call would otherwise wait out.
    assert elapsed < 10, elapsed
    assert "exit code 127" in str(r), str(r)
    assert "libnss3.so" in str(r), str(r)
    assert "deadline" not in str(r)
    assert state.browser is None
    after = set(glob.glob(os.path.join(tempfile.gettempdir(), "ayder-zendriver-*")))
    assert after - before == set()
    monkeypatch.delenv("AYDER_BROWSER_EXECUTABLE")
    assert isinstance(bt.browser_open(url=fixture_server + "/page.html"),
                      ToolSuccess)
