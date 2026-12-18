"""Real local socket, process and filesystem tests using only a temporary registry."""

import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import claude_cli_agent as client  # noqa: E402


@contextmanager
def isolated_home(home):
    old = os.environ.copy()
    os.environ["HOME"] = str(home)
    os.environ.pop("CLAUDE_CODE_MESSAGING_SOCKET", None)
    try:
        yield
    finally:
        os.environ.update(old)


class Inbox:
    def __init__(self, home, server):
        self.folder = home / ".claude/sessions"
        self.folder.mkdir(parents=True, mode=0o700)
        self.server = server
        self.pid = os.getpid()
        self.sock = home / "inbox"
        server.bind(str(self.sock))
        server.listen(4)
        server.settimeout(3)
        self.key = self.folder / f"{self.pid}.test.key"
        self.key.write_text(json.dumps({"peerToken": "test-key-only"}))
        self.key.chmod(0o600)
        self.record()

    def record(self, **fields):
        data = {
            "pid": self.pid,
            "messagingSocketPath": str(self.sock),
            "name": "sample",
            "cwd": "/example",
            "peerProtocol": 1,
        }
        data.update(fields)
        (self.folder / f"{data['pid']}.json").write_text(json.dumps(data))

    def receive(self):
        conn, _ = self.server.accept()
        with conn, conn.makefile("rb") as stream:
            conn.settimeout(2)
            auth = json.loads(stream.readline())
            assert auth == {"type": "auth", "token": "test-key-only"}
            line = json.loads(stream.readline())
            assert line["type"] == "user" and line["message"]["role"] == "user"
            assert not stream.read()
            return line["message"]["content"]

    def no_connection(self):
        self.server.setblocking(False)
        with pytest.raises(BlockingIOError):
            self.server.accept()


@pytest.fixture
def inbox():
    # Keep the socket address short even under long system pytest paths.
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp, isolated_home(tmp):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
            yield Inbox(Path(tmp), server)


def test_discovery_isolates_invalid_and_stale_records(inbox):
    for i, record in enumerate([b"[]", b"\xff", b"{", b"null", b'{"pid":true}']):
        (inbox.folder / f"{i}.json").write_bytes(record)
    inbox.record(pid=2147483647)
    inbox.record(name="untrusted\nname", status="busy")
    result = client.claude_sessions()
    header, rows = result.splitlines()
    assert "Untrusted" in header and "test-key-only" not in result
    assert json.loads(rows) == [
        {
            "name": "untrusted\nname",
            "status": "busy",
            "pid": inbox.pid,
            "cwd": "/example",
        }
    ]
    inbox.no_connection()


@pytest.mark.parametrize(
    "args",
    [
        {},
        {"pid": 0},
        {"pid": True},
        {"pid": -1},
        {"pid": None},
        {"pid": 1.5},
        {"session": False},
        {"session": "  "},
        {"session": None},
        {"pid": os.getpid(), "session": "other"},
        {"session": "sample", "pid": os.getpid()},
        {"session": "sample", "wait_seconds": True},
        {"session": "sample", "wait_seconds": 1.2},
        {"session": "sample", "wait_seconds": 901},
        {"session": "sample", "wait_seconds": -1},
    ],
)
def test_no_implicit_or_conflicting_target(inbox, args):
    result = client.claude_send(prompt="hello", **args)
    assert result.is_error and result.category == "validation"
    inbox.no_connection()


@pytest.mark.parametrize("arg", [None, " ", False, 1])
def test_invalid_prompt(inbox, arg):
    assert client.claude_send(prompt=arg, session="sample").is_error
    inbox.no_connection()


@pytest.mark.parametrize(
    "case",
    [
        "self",
        "unknown protocol",
        "boolean protocol",
        "missing key",
        "multiple keys",
        "symlink key",
        "public key",
        "invalid key",
        "symlink socket",
        "file as socket",
        "symlink metadata",
        "unsafe registry",
    ],
)
def test_refuse_unsafe_targets_before_connect(inbox, case):
    if case == "self":
        os.environ["CLAUDE_CODE_MESSAGING_SOCKET"] = str(inbox.sock)
    elif case == "unknown protocol":
        inbox.record(peerProtocol=2)
    elif case == "boolean protocol":
        inbox.record(peerProtocol=True)
    elif case == "missing key":
        inbox.key.unlink()
    elif case == "multiple keys":
        (inbox.folder / f"{inbox.pid}.other.key").write_text("{}")
    elif case == "symlink key":
        inbox.key.symlink_to(inbox.key.rename(inbox.folder / "original"))
    elif case == "public key":
        inbox.key.chmod(0o644)
    elif case == "invalid key":
        inbox.key.write_text("[]")
    elif case == "symlink socket":
        alias = inbox.folder / "alias"
        alias.symlink_to(inbox.sock)
        inbox.record(messagingSocketPath=str(alias))
    elif case == "file as socket":
        inbox.record(messagingSocketPath=str(inbox.key))
    elif case == "symlink metadata":
        record = inbox.folder / f"{inbox.pid}.json"
        record.symlink_to(record.rename(inbox.folder / "original"))
    else:
        inbox.folder.chmod(0o777)
    result = client.claude_send(prompt="hello", session="sample")
    assert result.is_error and "test-key-only" not in result
    inbox.no_connection()


def test_wrong_socket_pid_gets_no_bytes_and_ambiguous_prefix_is_refused(inbox):
    with subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(10)"]
    ) as other:
        try:
            inbox.record(pid=other.pid, name="sample two")
            key = inbox.folder / f"{other.pid}.test.key"
            key.write_bytes(inbox.key.read_bytes())
            key.chmod(0o600)
            assert "Ambiguous" in client.claude_send(prompt="hi", session="sam")
            result = client.claude_send(prompt="hi", pid=other.pid)
            assert result.is_error and "mismatch" in result
            conn, _ = inbox.server.accept()
            with conn:
                assert conn.recv(100) == b""
            assert client.claude_send(prompt="exact", session="sample").is_success
            assert inbox.receive() == "exact"
            inbox.no_connection()
        finally:
            other.terminate()


@pytest.mark.parametrize("selector", ["pid", "prefix"])
def test_send_once_without_claiming_delivery(inbox, selector):
    args = {"pid": inbox.pid} if selector == "pid" else {"session": "sam"}
    result = client.claude_send(prompt="hello\n世界", **args)
    assert (
        result.is_success and "unconfirmed" in result and "test-key-only" not in result
    )
    assert inbox.receive() == "hello\n世界"
    inbox.no_connection()


@pytest.mark.parametrize(
    "case",
    [
        "ok",
        "partial",
        "peer error",
        "wrong id",
        "missing",
        "invalid result",
        "unknown status",
        "oversize",
        "link",
        "fifo",
        "malformed",
        "no reply",
    ],
)
def test_private_correlated_reply_and_cleanup(inbox, case):
    seconds = 1 if case in ("no reply", "malformed") else 3
    result = []
    worker = threading.Thread(
        target=lambda: result.append(
            client.claude_send(
                prompt="return a summary", session="sample", wait_seconds=seconds
            )
        )
    )
    worker.start()
    try:
        text = inbox.receive()
        job = re.search(r'"id":"([0-9a-f]+)"', text)[1]
        path = Path(json.loads(re.search(r'rename it to (".*?reply.json")', text)[1]))
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
        payload = dict(id=job, status="ok", result="summary")
        if case == "wrong id":
            payload["id"] = "other"
        elif case == "peer error":
            payload["status"] = "error"
        elif case == "unknown status":
            payload["status"] = "done"
        elif case == "missing":
            payload = {}
        elif case == "invalid result":
            payload["result"] = []
        if case == "link":
            path.symlink_to(inbox.key)
        elif case == "fifo":
            os.mkfifo(path)
        elif case == "oversize":
            path.write_bytes(b"a" * 65537)
        elif case == "malformed":
            path.write_text("{")
        elif case == "partial":
            path.write_text("{")
            time.sleep(0.25)
            path.write_text(json.dumps(payload))
        elif case != "no reply":
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload))
            tmp.replace(path)
    finally:
        worker.join(5)
    assert not worker.is_alive()
    (reply,) = result
    assert job in reply and "test-key-only" not in reply
    assert reply.is_success == (case in ("ok", "partial")), reply
    if case in ("ok", "partial", "peer error"):
        assert "Untrusted" in reply and "summary" in reply
    if case == "no reply":
        assert "unconfirmed" in reply and "delivered" not in reply
    assert not path.parent.exists()
    inbox.no_connection()
