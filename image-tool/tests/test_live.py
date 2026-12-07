"""One real image to a real vision endpoint. Skipped unless
IMAGE_TOOL_LIVE_PROFILE names a profile in the real ~/.ayder/config.toml;
IMAGE_TOOL_LIVE_MODEL optionally picks its model."""
import os
import pathlib

import pytest

import ayder_cli.core.config as ayder_config
from conftest import REAL_HOME, png_bytes, toml_table

PROFILE = os.environ.get("IMAGE_TOOL_LIVE_PROFILE")
MODEL = os.environ.get("IMAGE_TOOL_LIVE_MODEL")

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(not PROFILE, reason="set IMAGE_TOOL_LIVE_PROFILE to a vision profile"),
]


def test_vision_model_names_the_colour(call, workdir, tmp_path, monkeypatch):
    settings = {"profile": PROFILE, **({"model": MODEL} if MODEL else {})}
    folder = tmp_path / "settings"
    folder.mkdir()
    (folder / "image-tool.toml").write_text(toml_table(None, settings))
    # The real profiles; settings from a temp folder, so ~/.ayder is only read.
    monkeypatch.setattr(ayder_config, "CONFIG_PATH",
                        pathlib.Path(REAL_HOME) / ".ayder" / "config.toml")
    monkeypatch.setattr(ayder_config, "CONFIG_DIR", folder)
    image = workdir / "red.png"
    image.write_bytes(png_bytes(64, 64, (255, 0, 0)))

    result = call(paths=[str(image)],
                  prompt="What single colour fills this image? Answer with one lowercase word.")

    assert result.is_success, result
    assert "red" in str(result).split("\n\n", 1)[1].lower(), str(result)
