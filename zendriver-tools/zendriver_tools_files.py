"""Where saved and spilled results go (spec §3.1-3.2, D34). Pure Python.

The project context is ayder's injected ProjectContext, used only through
its `root` and `scratch_dir` attributes, so this module imports nothing from
ayder_cli. Resolving (resolve_save_path) only checks and returns a path, so a
refused path is reported before any browser work; writing (write_new) is a
separate step after it.

Base folders:
- save_to: the session scratch directory; with in_project, the project root.
  Without a scratch directory, <root>/.ayder/browser/results.
- spill: <scratch>/browser, or <root>/.ayder/browser/results.
A path may not leave its base, symlinks resolved first. An existing file is
replaced only with overwrite, by a temporary file renamed over it; a folder
is never replaced.
"""
import json
import os
import re
import secrets
import tempfile
from pathlib import Path

RESULTS = (".ayder", "browser", "results")


class SaveRefused(Exception):
    """A save_to path, or a spill folder, that may not be written."""


# A lone half of a surrogate pair, such as '😀'.slice(0, 1) gives: UTF-8
# cannot encode it, so no file write or answer may carry it raw (review N1).
_SURROGATE = re.compile("[\ud800-\udfff]")


def escape_surrogates(json_text):
    """JSON text with each lone surrogate written as its \\udXXX escape:
    valid JSON that loses nothing. In JSON text from json.dumps such a
    character can only be inside a string."""
    return _SURROGATE.sub(lambda m: "\\u%04x" % ord(m.group()), json_text)


def replace_surrogates(text):
    """Plain text with each lone surrogate replaced by U+FFFD."""
    return _SURROGATE.sub("\ufffd", text)


def json_text(value):
    """json.dumps(value, ensure_ascii=False), safe to encode as UTF-8."""
    return escape_surrogates(json.dumps(value, ensure_ascii=False))


def _real(path):
    return Path(os.path.realpath(path))


def _results_dir(project_ctx):
    """<root>/.ayder/browser/results, refused when a symlink takes it out of
    the project root."""
    root = _real(project_ctx.root)
    base = Path(project_ctx.root).joinpath(*RESULTS)
    if not _real(base).is_relative_to(root):
        raise SaveRefused(
            f"{base} resolves outside the project root {root}; "
            "nothing was written")
    return base


def save_base(project_ctx, in_project=False):
    """The folder a relative save_to is resolved against."""
    if in_project:
        return Path(project_ctx.root)
    if project_ctx.scratch_dir is not None:
        return Path(project_ctx.scratch_dir)
    return _results_dir(project_ctx)


def spill_dir(project_ctx):
    if project_ctx.scratch_dir is not None:
        base = Path(project_ctx.scratch_dir)
        folder = base / "browser"
        if not _real(folder).is_relative_to(_real(base)):
            raise SaveRefused(
                f"{folder} resolves outside the scratch directory {base}")
        return folder
    return _results_dir(project_ctx)


def resolve_save_path(save_to, project_ctx, in_project=False, overwrite=False):
    """Check save_to and return the absolute path to write. Writes nothing.

    Raises SaveRefused for: no project context, an empty or non-string path,
    a path starting with ~, a path naming a folder, a path that leaves its
    base folder (through .., an absolute path, or a symlink), and, without
    overwrite, a path that already exists. With overwrite, an existing
    regular file is accepted."""
    if project_ctx is None:
        raise SaveRefused(
            "save_to needs ayder's project context; it is only available "
            "when the tool runs inside ayder")
    if not isinstance(save_to, str) or not save_to.strip():
        raise SaveRefused("save_to must be a non-empty relative file path")
    if save_to.startswith("~"):
        raise SaveRefused(
            "save_to must not start with ~; give a path relative to "
            + ("the project root" if in_project else "the scratch directory"))
    base = save_base(project_ctx, in_project)
    real_base = _real(base)
    where = "the project root" if in_project else "its folder"
    if save_to.endswith(("/", os.sep)):
        raise SaveRefused(f"save_to {save_to!r} names a folder, not a file")
    target = Path(save_to) if os.path.isabs(save_to) else base / save_to
    real = _real(target)
    if not real.is_relative_to(real_base):
        raise SaveRefused(
            f"save_to {save_to!r} resolves outside {where} {real_base}")
    if real == real_base or real.is_dir():
        raise SaveRefused(f"save_to {save_to!r} names a folder, not a file")
    # A folder on the way that is an existing file would fail at write
    # time, after the browser call ran (review M6): refuse it now.
    for parent in reversed(real.parents):
        if parent.is_relative_to(real_base) and os.path.lexists(parent) \
                and not parent.is_dir():
            raise SaveRefused(
                f"save_to {save_to!r} runs through {parent}, which is a "
                "file, not a folder")
    if overwrite:
        if os.path.lexists(real) and not real.is_file():
            raise SaveRefused(
                f"save_to {real} exists and is not a regular file")
        return real
    if os.path.lexists(target) or os.path.lexists(real):
        raise SaveRefused(
            f"save_to {real} already exists; pass overwrite=true to replace "
            "it, or choose another path")
    return real


def write_new(path, text):
    """Create `path` exclusively (never through a final symlink), creating
    its parent folders, and write `text` as UTF-8. Returns (characters,
    bytes). Raises OSError (FileExistsError when the file appeared)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    return _create(path, text)


def write_new_atomic(path, data):
    """Publish complete bytes only if the destination is still free."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tmp") as tmp:
        tmp.write(data)
        tmp.flush()
        os.link(tmp.name, path)


def write_replace(path, text):
    """Write `text` to `path`, replacing a file that is there: a temporary
    file in the same folder, renamed over it, so a reader never sees a
    partial file and a failure leaves the old one. Creates the parent
    folders. Returns (characters, bytes). Raises OSError."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{secrets.token_hex(6)}.tmp"
    try:
        result = _create(tmp, text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return result


def _create(path, text):
    """Create `path` exclusively in an existing folder and write `text`
    (str, as UTF-8, or bytes as they are)."""
    data = text if isinstance(text, bytes) else text.encode("utf-8")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    try:
        view = memoryview(data)
        while view:
            n = os.write(fd, view)
            view = view[n:]
    finally:
        os.close(fd)
    return len(text), len(data)


def write_spill(project_ctx, tool, ext, text, now):
    """Write `text` to a new spill file named <YYYYmmdd-HHMMSS>-<tool>.<ext>,
    then -2, -3 and so on when taken. `now` (a datetime) is the clock.
    Returns the path. Raises SaveRefused or OSError."""
    folder = spill_dir(project_ctx)
    # Made once, outside the loop: a FileExistsError from mkdir (a file in
    # the folder's place) is a failure, not a taken name.
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"{now:%Y%m%d-%H%M%S}-{tool}"
    n = 1
    while True:
        name = f"{stem}.{ext}" if n == 1 else f"{stem}-{n}.{ext}"
        try:
            _create(folder / name, text)
        except FileExistsError:
            n += 1
            continue
        return folder / name
