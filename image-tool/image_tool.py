"""analyze_image: ask a vision model about local image files.

The images and the prompt go to a vision model in their own request; only the
model's text answer comes back into the conversation.
"""
import base64
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

import openai
from openai import DefaultHttpxClient, OpenAI

from ayder_cli.core.context import PathOutsideSandboxError
from ayder_cli.core.result import ToolError, ToolSuccess

from image_tool_settings import SettingsError, load_settings, resolve_endpoint

_SNIFF_BYTES = 512
ACCEPTED = "PNG, JPEG, WebP, GIF"
_MESSAGE_LIMIT = 500
_DATA_URL = re.compile(r"data:[\w/+.-]+;base64,[A-Za-z0-9+/=]*")
_LONG_BASE64 = re.compile(r"[A-Za-z0-9+/=]{200,}")
_HEIF_BRANDS = (b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1")
_FORMAT_NAMES = {
    "image/png": "PNG",
    "image/jpeg": "JPEG",
    "image/webp": "WebP",
    "image/gif": "GIF",
}


@dataclass(frozen=True)
class _File:
    given: str
    path: Path
    size: int


@dataclass(frozen=True)
class _Image:
    given: str
    media_type: str
    data: bytes

    @property
    def format_name(self) -> str:
        return _FORMAT_NAMES[self.media_type]


def media_type(head: bytes) -> str | None:
    """The media type of an accepted image, from the file's first bytes."""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    return None


def other_type(head: bytes) -> str:
    """A name for a file that is not an accepted image, for the refusal."""
    if head.startswith(b"BM"):
        return "BMP"
    if head[:4] in (b"II*\x00", b"MM\x00*"):
        return "TIFF"
    if head[4:8] == b"ftyp" and head[8:12] in _HEIF_BRANDS:
        return "HEIC"
    if head[4:8] == b"ftyp" and head[8:12] in (b"avif", b"avis"):
        return "AVIF"
    if head.startswith(b"%PDF"):
        return "PDF"
    text = head.lstrip().lower()
    if text.startswith(b"<svg") or (text.startswith(b"<?xml") and b"<svg" in text):
        return "SVG"
    return "unknown"


class _Refused(Exception):
    """Stops the call with ``error``; nothing is sent."""

    def __init__(self, error: ToolError):
        super().__init__(str(error))
        self.error = error


def human_size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.0f} KB"
    return f"{n / (1024 * 1024):.1f} MB"


def _inspect_file(given: str, project_ctx) -> _File:
    try:
        path = project_ctx.validate_path(given)
        info = path.stat()
    except PathOutsideSandboxError as e:
        raise _Refused(ToolError(f"Security Error: {e}", "security")) from None
    except FileNotFoundError:
        raise _Refused(ToolError(f"Image not found: {given}", "validation")) from None
    except (OSError, ValueError) as e:
        raise _Refused(ToolError(f"Cannot inspect {given}: {e}", "validation")) from None
    if stat.S_ISDIR(info.st_mode):
        raise _Refused(ToolError(f"{given} is a directory, not an image file.",
                                 "validation"))
    if not stat.S_ISREG(info.st_mode):
        raise _Refused(ToolError(f"{given} is not a regular file.", "validation"))
    return _File(given, path, info.st_size)


def _open_input(path, flags):
    # A replacement symlink or pipe must not redirect or stall the read.
    return os.open(path, flags | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))


def _read_image(source: _File) -> _Image:
    given = source.given
    try:
        with open(source.path, "rb", opener=_open_input) as stream:
            current = os.fstat(stream.fileno())
            if not stat.S_ISREG(current.st_mode) or current.st_size != source.size:
                raise _Refused(ToolError(f"{given} changed before reading.", "validation"))
            data = stream.read(source.size + 1)
            if len(data) != source.size:
                raise _Refused(ToolError(f"{given} changed while reading.", "validation"))
    except OSError as e:
        raise _Refused(ToolError(f"Cannot read {given}: {e.strerror}",
                                 "validation")) from None
    kind = media_type(data[:_SNIFF_BYTES])
    if kind is None:
        raise _Refused(ToolError(
            f"{given} is not an image the vision endpoint accepts (detected: "
            f"{other_type(data[:_SNIFF_BYTES])}). Accepted formats: {ACCEPTED}. "
            "Files are sent as stored, never converted.", "validation"))
    return _Image(given=given, media_type=kind, data=data)


def base64_size(n: int) -> int:
    """Bytes a file of ``n`` bytes takes as base64, which endpoints measure."""
    return 4 * ((n + 2) // 3)


def _size_line(image: _File) -> str:
    n = image.size
    return (f"- {image.given}: file {n} bytes ({human_size(n)}), "
            f"base64 {base64_size(n)} bytes")


def _check_limits(images: list[_File], settings) -> None:
    over = [im for im in images if base64_size(im.size) > settings.max_image_bytes]
    if over:
        raise _Refused(ToolError(
            f"Image too large to send: its base64 size is over max_image_bytes "
            f"({settings.max_image_bytes} bytes).\n"
            + "\n".join(_size_line(im) for im in over)
            + f"\nNothing was sent. If your endpoint accepts larger images, raise "
            f"max_image_bytes in {settings.path}.", "validation"))
    total = sum(base64_size(im.size) for im in images)
    if total > settings.max_request_bytes:
        raise _Refused(ToolError(
            f"Images too large to send together: {total} bytes as base64, over "
            f"max_request_bytes ({settings.max_request_bytes} bytes).\n"
            + "\n".join(_size_line(im) for im in images)
            + f"\nNothing was sent. Send fewer images per call, or raise "
            f"max_request_bytes in {settings.path} if your endpoint accepts "
            "larger requests.", "validation"))


def _request_content(prompt: str, images: list[_Image]) -> list[dict]:
    content: list[dict] = [{"type": "text", "text": prompt}]
    for number, image in enumerate(images, 1):
        encoded = base64.b64encode(image.data).decode("ascii")
        content.append({"type": "text", "text": f"Image {number}: {image.given}"})
        content.append({"type": "image_url",
                        "image_url": {"url": f"data:{image.media_type};base64,{encoded}"}})
    return content


def _redact(text: str, endpoint, images: list[_Image]) -> str:
    """Preserve answer formatting while removing echoed request data."""
    text = _DATA_URL.sub("data:<image>", text)
    for image in images:
        if base64_size(len(image.data)) <= len(text):
            encoded = base64.b64encode(image.data).decode("ascii")
            text = text.replace(encoded, "<base64>")
    if endpoint.api_key:
        text = text.replace(endpoint.api_key, "<api key>")
    return text


def _clean(text: str, endpoint, images: list[_Image]) -> str:
    """Keep endpoint diagnostics short and on one line."""
    text = _LONG_BASE64.sub("<base64>", _redact(text, endpoint, images))
    text = " ".join(text.split())
    if len(text) > _MESSAGE_LIMIT:
        text = text[:_MESSAGE_LIMIT] + "..."
    return text


def _status_message(error: "openai.APIStatusError") -> str:
    body = error.body
    if isinstance(body, dict):
        for value in (body.get("message"), body.get("error")):
            if isinstance(value, dict):
                value = value.get("message")
            if isinstance(value, str) and value.strip():
                return value
    if isinstance(body, str) and body.strip():
        return body
    return error.message or ""


def _answer_text(response) -> str:
    choices = getattr(response, "choices", None) or []
    message = getattr(choices[0], "message", None) if choices else None
    content = getattr(message, "content", None)
    if isinstance(content, list):   # some endpoints answer in parts
        content = "".join(p["text"] for p in content
                          if isinstance(p, dict) and isinstance(p.get("text"), str))
    return content.strip() if isinstance(content, str) else ""


def _send(prompt: str, images: list[_Image], settings, endpoint) -> ToolSuccess | ToolError:
    where = f"the vision endpoint at {endpoint.host}"
    who = f"model {endpoint.model}, profile {endpoint.profile}"
    # One attempt: a failure goes back to the agent, which can call again.
    try:
        # A 307/308 redirect could forward the image to another endpoint.
        with OpenAI(base_url=endpoint.url, api_key=endpoint.api_key or "none",
                    timeout=settings.timeout_seconds, max_retries=0,
                    http_client=DefaultHttpxClient(follow_redirects=False)) as client:
            response = client.chat.completions.create(
                model=endpoint.model,
                messages=[{"role": "user", "content": _request_content(prompt, images)}],
            )
        answer = _redact(_answer_text(response), endpoint, images)
    except openai.APITimeoutError:
        return ToolError(
            f"{where.capitalize()} did not answer within {settings.timeout_seconds} "
            f"seconds ({who}). Raise timeout_seconds in {settings.path} for a slow "
            "model.", "execution")
    except openai.APIConnectionError as e:
        reason = _clean(str(e.__cause__ or e), endpoint, images)
        return ToolError(f"Cannot reach {where} ({who}): {reason}", "execution")
    except openai.APIStatusError as e:
        text = (f"{where.capitalize()} refused the request: HTTP {e.status_code}: "
                f"{_clean(_status_message(e), endpoint, images)} ({who}).")
        if e.status_code == 400:
            text += (f" If this model does not accept images, set profile and model "
                     f"in {settings.path} to a vision model.")
        return ToolError(text, "execution")
    except Exception as e:  # noqa: BLE001 - keep image data and the key out of ayder's traceback log
        return ToolError(f"The vision request to {endpoint.host} failed ({who}): "
                         f"{type(e).__name__}: {_clean(str(e), endpoint, images)}", "execution")

    if not answer:
        return ToolError(f"The vision model returned an empty answer ({who}).",
                         "execution")
    return ToolSuccess(f"{_header(endpoint, images)}\n\n{answer}")


def _header(endpoint, images: list[_Image]) -> str:
    lines = [f"analyze_image: {endpoint.model} via profile {endpoint.profile}"]
    for number, image in enumerate(images, 1):
        lines.append(f"{number}. {image.given}  {image.format_name}  "
                     f"{human_size(len(image.data))}")
    return "\n".join(lines)


def analyze_image(
    paths: list[str] | str, prompt: str, project_ctx=None, app=None
) -> ToolSuccess | ToolError:
    """``app`` is ayder's TUI handle, injected when present: its profile and
    model are the session's live choice (/provider, /model)."""
    if project_ctx is None:
        return ToolError("A project context is required to validate image paths.", "security")
    if isinstance(paths, str):
        paths = [paths]
    if not (isinstance(paths, list) and paths
            and all(isinstance(p, str) and p.strip() for p in paths)):
        return ToolError("paths must name at least one image file.", "validation")
    if not (isinstance(prompt, str) and prompt.strip()):
        return ToolError("prompt must say what the vision model should look for "
                         "or answer.", "validation")
    try:
        settings = load_settings()
        endpoint = resolve_endpoint(settings, app)
    except SettingsError as e:
        return ToolError(str(e), "validation")
    try:
        files = [_inspect_file(given, project_ctx) for given in paths]
        _check_limits(files, settings)
        images = [_read_image(source) for source in files]
    except _Refused as refused:
        return refused.error
    return _send(prompt, images, settings, endpoint)
