"""Path and format refusals: one bad file stops the whole call, and nothing
reaches the endpoint."""
import pytest

from conftest import fixture_bytes, png_bytes


def _refused(result, endpoint, *expected):
    assert result.is_error, result
    for text in expected:
        assert text in str(result), (text, str(result))
    assert endpoint.requests == []


def test_file_outside_the_project_never_leaves(call, config, endpoint, tmp_path):
    outside = tmp_path / "private.png"
    outside.write_bytes(png_bytes())

    result = call(paths=[str(outside)], prompt="?")

    _refused(result, endpoint, "Security Error", "outside project root")
    assert result.category == "security"


def test_relative_path_climbing_out_of_the_project(call, config, endpoint, session_project):
    (session_project.parent / "escape.png").write_bytes(png_bytes())

    result = call(paths=["../escape.png"], prompt="?")

    _refused(result, endpoint, "Security Error")
    assert result.category == "security"


def test_missing_file(call, config, endpoint, workdir):
    missing = workdir / "nope.png"

    result = call(paths=[str(missing)], prompt="?")

    _refused(result, endpoint, f"Image not found: {missing}")


def test_directory(call, config, endpoint, workdir):
    result = call(paths=[str(workdir)], prompt="?")

    _refused(result, endpoint, f"{workdir} is a directory")


@pytest.mark.parametrize("fixture, detected", [
    ("sample.bmp", "BMP"),
    ("sample.tiff", "TIFF"),
    ("sample.heic", "HEIC"),
    ("sample.pdf", "PDF"),
    ("sample.svg", "SVG"),
    ("notes.txt", "unknown"),
])
def test_unsupported_format_is_refused_not_converted(
        call, config, endpoint, workdir, fixture, detected):
    # Named .png: the type comes from the file's bytes, not its name.
    image = workdir / "renamed.png"
    image.write_bytes(fixture_bytes(fixture))

    result = call(paths=[str(image)], prompt="?")

    _refused(result, endpoint, str(image), f"detected: {detected}",
             "Accepted formats: PNG, JPEG, WebP, GIF")


def test_one_bad_file_stops_the_whole_call(call, config, endpoint, workdir):
    good = workdir / "good.png"
    good.write_bytes(png_bytes())
    bad = workdir / "bad.bmp"
    bad.write_bytes(fixture_bytes("sample.bmp"))

    result = call(paths=[str(good), str(bad)], prompt="Compare them.")

    _refused(result, endpoint, str(bad), "detected: BMP")


@pytest.mark.parametrize("arguments, expected", [
    ({"paths": [], "prompt": "?"}, "paths must name at least one image"),
    ({"paths": ["  "], "prompt": "?"}, "paths must name at least one image"),
    ({"paths": ["x.png"], "prompt": "  "}, "prompt must say"),
])
def test_empty_paths_or_prompt(call, config, endpoint, arguments, expected):
    result = call(**arguments)

    _refused(result, endpoint, expected)


def test_special_file_is_refused(call, config, endpoint, workdir, monkeypatch):
    import socket

    if not hasattr(socket, "AF_UNIX"):
        pytest.skip("requires a Unix socket")
    monkeypatch.chdir(workdir)  # keep the socket address short
    with socket.socket(socket.AF_UNIX) as local:
        local.bind("sock")
        result = call(paths=[str(workdir / "sock")], prompt="?")
    _refused(result, endpoint, "regular file")
