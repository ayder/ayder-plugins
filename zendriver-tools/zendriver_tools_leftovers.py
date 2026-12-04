"""Ending the Chrome this plugin started cleanly, and removing the
singleton folder it leaves on macOS (D55, spec §8.4).

A clean close is Browser.close, then Chrome exits by itself. Every exit
the plugin controls ends Chrome that way (browser_close, the last tab, the
plugin's exit, the test teardown), and terminates it only after
CLOSE_WAIT_SECONDS.

Chrome on macOS keeps SingletonSocket and SingletonCookie in a folder
$TMPDIR/com.google.Chrome.XXXXXX, where $TMPDIR is the user's own temp
folder (/var/folders/../T, whatever TMPDIR says). The profile's
SingletonSocket link points into it, so it is known for the Chrome the
plugin started. It is removed once that Chrome has exited, on every path,
and only when no running process holds a file in it, checked at removal
time.

What remains: Chrome's app-bundle clone ($TMPDIR/../X/
com.google.Chrome.code_sign_clone/code_sign_clone.XXXXXX). Its main
executable is a hard link to the installed one, so neither lsof's names
nor its open-file check can tell which Chrome a clone belongs to, and the
plugin does not remove clones. A Chrome killed from outside, or one that
crashed, leaves its clone (phase 5, 5.7).

Imports nothing from the plugin, so state, the launch, the close and the
test teardown can all use it.
"""

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading

log = logging.getLogger("zendriver_tools")

DARWIN = sys.platform == "darwin"

# After Browser.close, how long Chrome may take to exit by itself before it
# is terminated; a clean exit takes about 0.2 s.
CLOSE_WAIT_SECONDS = 5
SEND_SECONDS = 2
LSOF_SECONDS = 10

_SINGLETON = re.compile(r"^com\.google\.Chrome\.[A-Za-z0-9]{6}$")
_USER_TEMP = re.compile(r"^/(?:private/)?var/folders/[^/]+/[^/]+/T$")


def send_browser_close(ws_url):
    """Send Browser.close over a plain synchronous websocket (no event
    loop, so the exit handler may use it, D12). False when it could not be
    sent."""
    if not ws_url:
        return False
    try:
        from websockets.sync.client import connect
        with connect(ws_url, open_timeout=SEND_SECONDS,
                     close_timeout=SEND_SECONDS,
                     max_size=None) as ws:
            ws.send(json.dumps({"id": 1, "method": "Browser.close"}))
            try:
                ws.recv(timeout=SEND_SECONDS)
            except Exception:
                pass    # Chrome may close the socket before it answers
        return True
    except Exception:
        return False


def end_chrome(handle, ws_url):
    """End a running Chrome cleanly: Browser.close, wait up to
    CLOSE_WAIT_SECONDS for it to exit by itself, then terminate and kill."""
    if handle is None or handle.poll() is not None:
        return
    if send_browser_close(ws_url):
        try:
            handle.wait(timeout=CLOSE_WAIT_SECONDS)
            return
        except subprocess.TimeoutExpired:
            pass
    try:
        handle.terminate()
        try:
            handle.wait(timeout=5)
        except subprocess.TimeoutExpired:
            handle.kill()
            handle.wait(timeout=2)
    except Exception:
        pass


def singleton_dir_of(profile_dir):
    """The singleton folder the profile's SingletonSocket link points into,
    or None: only com.google.Chrome.XXXXXX in the user's own temp folder."""
    if not DARWIN or profile_dir is None:
        return None
    try:
        target = os.readlink(os.path.join(str(profile_dir), "SingletonSocket"))
    except OSError:
        return None
    directory = os.path.dirname(target)
    parent = os.path.dirname(directory)
    if not (_SINGLETON.match(os.path.basename(directory))
            and _USER_TEMP.match(parent)):
        return None
    try:
        if os.stat(parent).st_uid != os.getuid():
            return None
    except OSError:
        return None
    return directory


def holders(directory):
    """The pids of the running processes that hold a file under directory;
    None when lsof cannot tell."""
    try:
        r = subprocess.run(["lsof", "-t", "+D", directory],
                           capture_output=True, text=True,
                           timeout=LSOF_SECONDS)
    except (OSError, subprocess.SubprocessError):
        return None
    pids = {int(x) for x in r.stdout.split() if x.isdigit()}
    # lsof exits 1 with no output when nothing is open there.
    if not pids and r.returncode not in (0, 1):
        return None
    return pids


class Leftovers:
    """The singleton folder of one Chrome this plugin started."""

    def __init__(self, profile_dir):
        self.profile_dir = profile_dir
        self.singleton = None
        self._lock = threading.Lock()

    def read(self):
        """Record the singleton folder if it is not known yet; call while
        Chrome runs (its profile's link goes when the profile does)."""
        with self._lock:
            if self.singleton is None:
                self.singleton = singleton_dir_of(self.profile_dir)

    def remove(self):
        """Remove it once Chrome has exited: only if it is still an exact
        match and no running process holds a file in it (when lsof cannot
        tell, it is kept). A failure is logged, never raised."""
        with self._lock:
            path, self.singleton = self.singleton, None
        if path is None:
            return
        try:
            if not os.path.isdir(path) or os.path.islink(path):
                return
            if holders(path) != set():
                log.info("zendriver-tools: kept %s, which a running process "
                         "may still use", path)
                return
            shutil.rmtree(path)
        except Exception as e:
            log.warning("zendriver-tools: could not remove %s: %s", path, e)
