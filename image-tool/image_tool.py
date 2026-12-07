"""analyze_image: ask a vision model about local image files.

The images and the prompt go to a vision model in their own request; only the
model's text answer comes back into the conversation.
"""
import base64
from dataclasses import dataclass
from pathlib import Path

from openai import OpenAI

from ayder_cli.core.context import PathOutsideSandboxError
from ayder_cli.core.result import ToolError, ToolSuccess

from image_tool_settings import SettingsError, load_settings, resolve_endpoint

_SNIFF_BYTES = 512
ACCEPTED = "PNG, JPEG, WebP, GIF"
_HEIF_BRANDS = (b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1")
_FORMAT_NAMES = {
    "image/png": "PNG",
    "image/jpeg": "JPEG",
    "image/webp": "WebP",
    "image/gif": "GIF",
}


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


def _read_image(given: str, project_ctx) -> _Image:
    try:
        path = (project_ctx.validate_path(given) if project_ctx is not None
                else Path(given).expanduser().resolve())
    except PathOutsideSandboxError as e:
        raise _Refused(ToolError(f"Security Error: {e}", "security")) from None
    if not path.exists():
        raise _Refused(ToolError(f"Image not found: {given}", "validation"))
    if path.is_dir():
        raise _Refused(ToolError(f"{given} is a directory, not an image file.",
                                 "validation"))
    try:
        data = path.read_bytes()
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


def _size_line(image: _Image) -> str:
    n = len(image.data)
    return (f"- {image.given}: file {n} bytes ({human_size(n)}), "
            f"base64 {base64_size(n)} bytes")


def _check_limits(images: list[_Image], settings) -> None:
    over = [im for im in images if base64_size(len(im.data)) > settings.max_image_bytes]
    if over:
        raise _Refused(ToolError(
            f"Image too large to send: its base64 size is over max_image_bytes "
            f"({settings.max_image_bytes} bytes).\n"
            + "\n".join(_size_line(im) for im in over)
            + f"\nNothing was sent. If your endpoint accepts larger images, raise "
            f"max_image_bytes in {settings.path}.", "validation"))
    total = sum(base64_size(len(im.data)) for im in images)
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


def _header(endpoint, images: list[_Image]) -> str:
    lines = [f"analyze_image: {endpoint.model} via profile {endpoint.profile}"]
    for number, image in enumerate(images, 1):
        lines.append(f"{number}. {image.given}  {image.format_name}  "
                     f"{human_size(len(image.data))}")
    return "\n".join(lines)


def analyze_image(
    paths: list[str] | str, prompt: str, project_ctx=None
) -> ToolSuccess | ToolError:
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
        endpoint = resolve_endpoint(settings)
    except SettingsError as e:
        return ToolError(str(e), "validation")
    try:
        images = [_read_image(given, project_ctx) for given in paths]
        _check_limits(images, settings)
    except _Refused as refused:
        return refused.error

    # One attempt: a failure goes back to the agent, which can call again.
    client = OpenAI(base_url=endpoint.url, api_key=endpoint.api_key or "none",
                    timeout=settings.timeout_seconds, max_retries=0)
    response = client.chat.completions.create(
        model=endpoint.model,
        messages=[{"role": "user", "content": _request_content(prompt, images)}],
    )
    answer = response.choices[0].message.content
    return ToolSuccess(f"{_header(endpoint, images)}\n\n{answer}")
