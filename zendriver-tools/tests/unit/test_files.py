"""F1 file destinations (spec §3.1-3.2, D34): pure path rules on a real
ayder ProjectContext over temporary folders."""
import datetime
import os

import pytest

from ayder_cli.core.context import ProjectContext

import zendriver_tools_files as zf

NOW = datetime.datetime(2026, 12, 4, 13, 5, 9)


@pytest.fixture
def ctx(tmp_path):
    root = tmp_path / "project"
    scratch = tmp_path / "scratch"
    root.mkdir()
    scratch.mkdir()
    return ProjectContext(str(root), scratch_dir=scratch)


@pytest.fixture
def ctx_no_scratch(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    return ProjectContext(str(root))


# --- resolving --------------------------------------------------------------

def test_relative_path_goes_under_scratch(ctx):
    p = zf.resolve_save_path("bim/products.json", ctx)
    assert p == ctx.scratch_dir / "bim" / "products.json"
    assert not p.exists()                    # resolving writes nothing
    assert not (ctx.scratch_dir / "bim").exists()


def test_in_project_goes_under_root(ctx):
    p = zf.resolve_save_path("out/r.json", ctx, in_project=True)
    assert p == ctx.root / "out" / "r.json"


def test_no_scratch_defaults_to_ayder_results(ctx_no_scratch):
    p = zf.resolve_save_path("r.json", ctx_no_scratch)
    assert p == ctx_no_scratch.root / ".ayder" / "browser" / "results" / "r.json"


def test_absolute_path_inside_base_is_accepted(ctx):
    target = ctx.scratch_dir / "a" / "b.txt"
    assert zf.resolve_save_path(str(target), ctx) == target


def test_dot_dot_that_stays_inside_is_accepted(ctx):
    p = zf.resolve_save_path("a/../b.json", ctx)
    assert p == ctx.scratch_dir / "b.json"


# --- refused ----------------------------------------------------------------

@pytest.mark.parametrize("bad", ["../x.json", "a/../../x.json"])
def test_dot_dot_that_escapes_is_refused(ctx, bad):
    with pytest.raises(zf.SaveRefused, match="outside"):
        zf.resolve_save_path(bad, ctx)


def test_absolute_path_outside_base_is_refused(ctx, tmp_path):
    with pytest.raises(zf.SaveRefused, match="outside"):
        zf.resolve_save_path(str(tmp_path / "elsewhere.json"), ctx)
    # the project root is outside the scratch base
    with pytest.raises(zf.SaveRefused, match="outside"):
        zf.resolve_save_path(str(ctx.root / "x.json"), ctx)


def test_symlink_pointing_outside_is_refused(ctx, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    os.symlink(outside, ctx.scratch_dir / "link")
    with pytest.raises(zf.SaveRefused, match="outside"):
        zf.resolve_save_path("link/x.json", ctx)


def test_symlinked_results_folder_is_refused(ctx_no_scratch, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    os.symlink(outside, ctx_no_scratch.root / ".ayder")
    with pytest.raises(zf.SaveRefused, match="outside"):
        zf.resolve_save_path("r.json", ctx_no_scratch)


def test_existing_file_is_refused_and_unchanged(ctx):
    f = ctx.scratch_dir / "r.json"
    f.write_text("old")
    with pytest.raises(zf.SaveRefused, match="already exists"):
        zf.resolve_save_path("r.json", ctx)
    assert f.read_text() == "old"


def test_existing_file_names_overwrite(ctx):
    (ctx.scratch_dir / "r.json").write_text("old")
    with pytest.raises(zf.SaveRefused, match="overwrite=true"):
        zf.resolve_save_path("r.json", ctx)


def test_existing_file_with_overwrite_is_accepted(ctx):
    f = ctx.scratch_dir / "r.json"
    f.write_text("old")
    p = zf.resolve_save_path("r.json", ctx, overwrite=True)
    assert p == f.resolve()
    assert f.read_text() == "old"            # resolving writes nothing


def test_folder_is_refused_even_with_overwrite(ctx):
    (ctx.scratch_dir / "dir").mkdir()
    with pytest.raises(zf.SaveRefused, match="folder"):
        zf.resolve_save_path("dir", ctx, overwrite=True)


def test_overwrite_still_refuses_a_path_outside(ctx, tmp_path):
    outside = tmp_path / "outside.json"
    outside.write_text("keep")
    os.symlink(outside, ctx.scratch_dir / "r.json")
    with pytest.raises(zf.SaveRefused, match="outside"):
        zf.resolve_save_path("r.json", ctx, overwrite=True)
    assert outside.read_text() == "keep"


def test_dangling_symlink_counts_as_existing(ctx, tmp_path):
    os.symlink(ctx.scratch_dir / "nowhere", ctx.scratch_dir / "r.json")
    with pytest.raises(zf.SaveRefused):
        zf.resolve_save_path("r.json", ctx)


@pytest.mark.parametrize("bad", ["", "   ", None, 5])
def test_empty_or_non_string_is_refused(ctx, bad):
    with pytest.raises(zf.SaveRefused, match="save_to"):
        zf.resolve_save_path(bad, ctx)


def test_folder_is_refused(ctx):
    (ctx.scratch_dir / "dir").mkdir()
    with pytest.raises(zf.SaveRefused, match="folder"):
        zf.resolve_save_path("dir", ctx)
    with pytest.raises(zf.SaveRefused, match="folder"):
        zf.resolve_save_path("newdir/", ctx)
    with pytest.raises(zf.SaveRefused, match="folder"):
        zf.resolve_save_path(".", ctx)


@pytest.mark.parametrize("path", ["afile/x.json", "afile/deeper/x.json"])
@pytest.mark.parametrize("overwrite", [False, True])
def test_a_path_through_a_file_is_refused(ctx, path, overwrite):
    """Review M6: found before any browser work, not at write time."""
    (ctx.scratch_dir / "afile").write_text("keep")
    with pytest.raises(zf.SaveRefused, match="afile.*not a folder"):
        zf.resolve_save_path(path, ctx, overwrite=overwrite)
    assert (ctx.scratch_dir / "afile").read_text() == "keep"


@pytest.mark.parametrize("bad", ["~/x.json", "~", "~other/x.json"])
def test_tilde_is_refused(ctx, bad):
    with pytest.raises(zf.SaveRefused, match="~"):
        zf.resolve_save_path(bad, ctx)


def test_no_project_context_is_refused():
    with pytest.raises(zf.SaveRefused, match="ayder"):
        zf.resolve_save_path("r.json", None)


# --- writing ----------------------------------------------------------------

def test_write_new_creates_parents_and_reports_sizes(ctx):
    p = zf.resolve_save_path("deep/er/r.json", ctx)
    chars, nbytes = zf.write_new(p, '{"name":"şeker"}')
    assert p.read_text(encoding="utf-8") == '{"name":"şeker"}'
    assert (chars, nbytes) == (16, 17)


def test_write_new_is_exclusive(ctx):
    p = zf.resolve_save_path("r.json", ctx)
    p.write_text("raced")
    with pytest.raises(FileExistsError):
        zf.write_new(p, "new")
    assert p.read_text() == "raced"


def test_write_new_does_not_follow_a_final_symlink(ctx, tmp_path):
    victim = tmp_path / "victim"
    victim.write_text("keep")
    p = zf.resolve_save_path("r.json", ctx)
    os.symlink(victim, p)                     # swapped in after the check
    with pytest.raises(OSError):
        zf.write_new(p, "new")
    assert victim.read_text() == "keep"


def test_write_replace_replaces_and_leaves_no_temporary_file(ctx):
    f = ctx.scratch_dir / "r.json"
    f.write_text("old and longer")
    p = zf.resolve_save_path("r.json", ctx, overwrite=True)
    assert zf.write_replace(p, '{"a":"ş"}') == (9, 10)
    assert f.read_text(encoding="utf-8") == '{"a":"ş"}'
    assert sorted(x.name for x in ctx.scratch_dir.iterdir()) == ["r.json"]


def test_write_replace_creates_a_missing_file_and_parents(ctx):
    p = zf.resolve_save_path("a/b/r.json", ctx, overwrite=True)
    zf.write_replace(p, "x")
    assert p.read_text() == "x"


def test_write_replace_failure_keeps_the_old_file(ctx):
    f = ctx.scratch_dir / "r.json"
    f.write_text("old")
    p = zf.resolve_save_path("r.json", ctx, overwrite=True)
    f.unlink()
    f.mkdir()                                 # a folder appeared at the path
    with pytest.raises(OSError):
        zf.write_replace(p, "new")
    assert f.is_dir()
    assert sorted(x.name for x in ctx.scratch_dir.iterdir()) == ["r.json"]


# --- spill names ------------------------------------------------------------

def test_spill_goes_to_scratch_browser(ctx):
    p = zf.write_spill(ctx, "browser_eval", "json", "x" * 10, NOW)
    assert p == ctx.scratch_dir / "browser" / "20261204-130509-browser_eval.json"
    assert p.read_text() == "x" * 10


def test_spill_without_scratch_goes_to_ayder_results(ctx_no_scratch):
    p = zf.write_spill(ctx_no_scratch, "browser_read", "txt", "t", NOW)
    assert p == (ctx_no_scratch.root / ".ayder" / "browser" / "results"
                 / "20261204-130509-browser_read.txt")


def test_spill_names_count_up(ctx):
    names = [zf.write_spill(ctx, "browser_eval", "json", str(i), NOW).name
             for i in range(3)]
    assert names == ["20261204-130509-browser_eval.json",
                     "20261204-130509-browser_eval-2.json",
                     "20261204-130509-browser_eval-3.json"]


def test_spill_refuses_a_symlinked_folder(ctx, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    os.symlink(outside, ctx.scratch_dir / "browser")
    with pytest.raises(zf.SaveRefused, match="outside"):
        zf.write_spill(ctx, "browser_eval", "json", "x", NOW)
    assert list(outside.iterdir()) == []


def test_spill_folder_that_cannot_be_made_raises(ctx):
    (ctx.scratch_dir / "browser").write_text("a file, not a folder")
    with pytest.raises(OSError):
        zf.write_spill(ctx, "browser_eval", "json", "x", NOW)


def test_publish_complete_bytes_without_clobbering_a_late_file(tmp_path):
    path = tmp_path / "shots" / "test.png"
    zf.write_new_atomic(path, b"first")
    with pytest.raises(FileExistsError):
        zf.write_new_atomic(path, b"second")
    assert path.read_bytes() == b"first"
    assert list(path.parent.iterdir()) == [path]
