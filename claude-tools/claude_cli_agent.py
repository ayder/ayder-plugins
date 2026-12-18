"""Local Claude Code peer protocol 1. A socket write has no acknowledgement."""

from __future__ import annotations

import json
import os
import socket
import stat
import struct
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from ayder_cli.core.result import ToolError, ToolSuccess

MAX_PID = 2**31 - 1
MAX_BYTES = 64 * 1024
UNSET = object()


class Refused(Exception):
    """An invalid request or ineligible recipient, before any prompt write."""


class UnsafeFile(Exception):
    """An untrusted, non-regular or oversized local file."""


def _read(path: Path, *, private=False) -> bytes:
    # Reject special files before open. Recheck the actual open file in case
    # it changed, and never block on a FIFO or follow a final symlink.
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise UnsafeFile
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        opened = os.fstat(fd)
        if (
            not os.path.samestat(info, opened)
            or not stat.S_ISREG(opened.st_mode)
            or opened.st_uid != os.getuid()
            or opened.st_nlink != 1
            or opened.st_mode & (0o077 if private else 0o022)
            or opened.st_size > MAX_BYTES
        ):
            raise UnsafeFile
        data = stream.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise UnsafeFile
        return data


def _pid(value):
    return type(value) is int and 0 < value <= MAX_PID


@dataclass(frozen=True)
class Session:
    pid: int
    name: str
    cwd: str
    address: Path
    socket_id: tuple[int, int]
    identity: tuple
    supported: bool


def _session(path):
    data = json.loads(_read(path).decode("utf-8"))
    if not isinstance(data, dict):
        return None
    pid = data.get("pid")
    address = data.get("messagingSocketPath")
    if not _pid(pid) or path.name != f"{pid}.json":
        return None
    if not isinstance(address, str) or not os.path.isabs(address):
        return None
    for key in ("name", "cwd", "status", "sessionId", "procStart"):
        if data.get(key) is not None and not isinstance(data[key], str):
            return None
    address = Path(address)
    info = address.lstat()
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
        return None
    os.kill(pid, 0)
    protocol = data.get("peerProtocol")
    identity = (data.get("sessionId"), data.get("procStart"), data.get("startedAt"))
    peer = Session(
        pid,
        data.get("name") or "",
        data.get("cwd") or "",
        address,
        (info.st_dev, info.st_ino),
        identity,
        type(protocol) is int and protocol == 1,
    )
    return peer, data.get("status") or "unknown"


def _sessions():
    if sys.platform not in ("darwin", "linux"):
        raise Refused("Claude peer verification requires macOS or Linux.")
    folder = Path.home() / ".claude" / "sessions"
    try:
        info = folder.lstat()
    except FileNotFoundError:
        return []
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o022
    ):
        raise Refused(
            "Unsafe Claude session directory. Check its ownership and permissions."
        )
    entries = []
    for path in sorted(folder.glob("*.json")):
        try:
            item = _session(path)
            if item:
                entries.append(item)
        except (OSError, ValueError, RecursionError, UnsafeFile):
            continue  # A malformed record or stale process must not hide healthy peers.
    return entries


def _key_path(target):
    if not target.supported:
        raise Refused("Unsupported Claude peer protocol. Only protocol 1 is supported.")
    own = os.environ.get("CLAUDE_CODE_MESSAGING_SOCKET")
    if own and os.path.realpath(own) == os.path.realpath(target.address):
        raise Refused("Refusing to send to the current Claude session.")
    keys = list((Path.home() / ".claude" / "sessions").glob(f"{target.pid}.*.key"))
    if len(keys) != 1:
        raise Refused("Missing or ambiguous session key. Refresh the Claude session.")
    return keys[0]


def _token(target):
    try:
        data = json.loads(_read(_key_path(target), private=True).decode("utf-8"))
        value = data.get("peerToken") if isinstance(data, dict) else None
        if isinstance(value, str) and value.strip():
            return value
    except (OSError, ValueError, RecursionError, UnsafeFile):
        pass
    raise Refused("Invalid or unsafe session key. Refresh the Claude session.")


def _resolve(session, pid):
    peers = [peer for peer, _ in _sessions()]
    if pid is not UNSET:
        matches = [p for p in peers if p.pid == pid]
    else:
        matches = [p for p in peers if p.name == session]
        if not matches:
            matches = [p for p in peers if p.name.startswith(session)]
    if not matches:
        raise Refused("No live session matches. Check claude_sessions.")
    if len(matches) != 1:
        raise Refused("Ambiguous session. Choose a PID from claude_sessions.")
    return matches[0]


def _peer_matches(conn, target):
    # Do this before sending even the auth line. PID existence alone does
    # not tie a registry entry to the process listening on this socket.
    if sys.platform == "darwin":
        # Darwin sys/un.h: SOL_LOCAL = 0, LOCAL_PEERPID = 2.
        return conn.getsockopt(0, 2) == target.pid
    creds = conn.getsockopt(
        socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("iII")
    )
    pid, uid, _ = struct.unpack("iII", creds)
    return (pid, uid) == (target.pid, os.getuid())


def _deliver(target, session, pid, content):
    key = _token(target)
    message = {"type": "user", "message": {"role": "user", "content": content}}
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(5)
        conn.connect(str(target.address))
        if not _peer_matches(conn, target):
            raise Refused("Socket peer PID or owner mismatch. Check claude_sessions.")
        if _resolve(session, pid) != target or _token(target) != key:
            raise Refused("Session changed during connection. Check claude_sessions.")
        packet = (
            json.dumps({"type": "auth", "token": key})
            + "\n"
            + json.dumps(message)
            + "\n"
        )
        conn.sendall(packet.encode("ascii"))


def _contract(path, job):
    return (
        "\n\nWhen finished, return a local JSON reply for this request. "
        f"Write a temporary file in {json.dumps(str(path.parent))}, then atomically "
        f"rename it to {json.dumps(str(path))}. If the directory is gone, stop. "
        "Do not recreate it. Limit the UTF-8 file to 65536 bytes. "
        f'Use {{"id":"{job}","status":"ok","result":"<summary>"}}. '
        'For a failed task use status "error" and summarize the failure.'
    )


def _wait(path, job, seconds):
    deadline = time.monotonic() + seconds
    pending = "No reply"
    while True:
        try:
            data = json.loads(_read(path).decode("utf-8"))
        except FileNotFoundError:
            pass
        except (ValueError, RecursionError):
            # Some peers write directly. A later read may be complete.
            pending = "Incomplete or malformed reply"
        except (UnsafeFile, OSError):
            return ToolError(
                f"Job {job}: unsafe, unreadable or oversized reply.", "execution"
            )
        else:
            if (
                not isinstance(data, dict)
                or data.get("id") != job
                or data.get("status") not in ("ok", "error")
                or not isinstance(data.get("result"), str)
            ):
                return ToolError(
                    f"Job {job}: invalid or mismatched reply.", "execution"
                )
            text = (
                f"Job {job}, status={data['status']}. Untrusted Claude reply:\n"
                + json.dumps(data["result"])
            )
            return (
                ToolSuccess(text)
                if data["status"] == "ok"
                else ToolError(text, "execution")
            )
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return ToolError(
                f"Job {job}: {pending} within {seconds}s. Acceptance and completion unconfirmed. "
                "The peer may still be working. Check before retrying.",
                "execution",
            )
        time.sleep(min(0.1, remaining))


def claude_sessions():
    """Show user-controlled metadata as escaped JSON, never peer keys."""
    try:
        rows = []
        for target, status in _sessions():
            row = dict(pid=target.pid, name=target.name, cwd=target.cwd, status=status)
            try:
                _key_path(target)
            except Refused as exc:
                row["unavailable"] = str(exc)
            rows.append(row)
        if not rows:
            return ToolSuccess("No running Claude Code sessions found.")
        return ToolSuccess("Untrusted Claude session metadata:\n" + json.dumps(rows))
    except (OSError, Refused) as exc:
        return ToolError(f"Cannot list Claude sessions: {exc}", "execution")


def claude_send(prompt, session=UNSET, pid=UNSET, wait_seconds=0):
    """Select one peer, send once and optionally wait for a correlated result."""
    if not isinstance(prompt, str) or not prompt.strip():
        return ToolError("Provide a nonblank prompt.", "validation")
    if (session is UNSET) == (pid is UNSET):
        return ToolError("Specify exactly one of session or pid.", "validation")
    if session is not UNSET and (not isinstance(session, str) or not session.strip()):
        return ToolError("Provide a nonblank session name.", "validation")
    if pid is not UNSET and not _pid(pid):
        return ToolError("Provide a positive integer PID.", "validation")
    if type(wait_seconds) is not int or not 0 <= wait_seconds <= 900:
        return ToolError(
            "wait_seconds must be an integer from 0 through 900.", "validation"
        )

    job = uuid.uuid4().hex
    try:
        target = _resolve(session, pid)
        if not wait_seconds:
            _deliver(target, session, pid, prompt)
            return ToolSuccess(
                f"Job {job}: wrote to PID {target.pid}. Acceptance and completion unconfirmed. "
                "Check before retrying."
            )
        with tempfile.TemporaryDirectory(prefix="ayder-claude-") as folder:
            path = Path(folder) / "reply.json"
            _deliver(target, session, pid, prompt + _contract(path, job))
            return _wait(path, job, wait_seconds)
    except Refused as exc:
        return ToolError(str(exc), "validation")
    except OSError as exc:
        return ToolError(
            f"Job {job}: local I/O failed ({exc.strerror or 'socket or file error'}). "
            "Delivery unconfirmed. Check before retrying.",
            "execution",
        )
