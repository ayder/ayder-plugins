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
A path may not leave its base, symlinks resolved first, and an existing
file is never overwritten.
"""
import os
from pathlib import Path

RESULTS = (".ayder", "browser", "results")


class SaveRefused(Exception):
    """A save_to path, or a spill folder, that may not be written."""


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


def resolve_save_path(save_to, project_ctx, in_project=False):
    """Check save_to and return the absolute path to create. Writes nothing.

    Raises SaveRefused for: no project context, an empty or non-string path,
    a path starting with ~, a path naming a folder, a path that leaves its
    base folder (through .., an absolute path, or a symlink), and a path that
    already exists."""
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
    if os.path.lexists(target) or os.path.lexists(real):
        raise SaveRefused(
            f"save_to {real} already exists; files are never overwritten")
    return real


def write_new(path, text):
    """Create `path` exclusively (never through a final symlink), creating
    its parent folders, and write `text` as UTF-8. Returns (characters,
    bytes). Raises OSError (FileExistsError when the file appeared)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    return _create(path, text)


def _create(path, text):
    """Create `path` exclusively in an existing folder and write `text`."""
    data = text.encode("utf-8")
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
