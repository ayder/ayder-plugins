"""The session's live profile and model: the real ayder TUI (AyderApp under
Textual's run_test(), headless; no turn reaches a model) in a project with
this plugin installed. /model and /provider switch what the tool uses unless
image-tool.toml names a profile."""
import asyncio

import pytest

from conftest import png_bytes, stage_plugin

FIRST_KEY = "first-key-0123456789"
SECOND_KEY = "second-key-0123456789"


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def session(tmp_path, monkeypatch, ayder_home, endpoint):
    project = tmp_path / "project"
    stage_plugin(project)
    (project / "shot.png").write_bytes(png_bytes(20, 20, (0, 0, 255)))
    ayder_home.write(
        "first",
        {"first": {"driver": "openai", "base_url": endpoint.url,
                   "api_key": FIRST_KEY, "model": "first-model"},
         "second": {"driver": "openai", "base_url": endpoint.url,
                    "api_key": SECOND_KEY, "model": "second-model"}},
        sections={"messaging": {"enabled": False},
                  "logging": {"file_enabled": False}},
    )
    monkeypatch.chdir(project)
    from ayder_cli.tui.app import AyderApp
    return AyderApp(provider="first")


async def _until(pilot, done, what):
    for _ in range(300):
        if done():
            return
        await pilot.pause(0.01)
    raise AssertionError(f"timed out waiting for {what}")


async def _analyze(app, endpoint):
    """One call the way the chat loop makes it: through the app's registry,
    in a worker thread. Returns the result and the request the endpoint got."""
    endpoint.requests.clear()
    result = await asyncio.to_thread(
        app.registry.execute, "analyze_image",
        {"paths": ["shot.png"], "prompt": "What colour is it?"})
    assert result.is_success, result
    [request] = endpoint.requests
    return result, request["json"]["model"], request["headers"]["authorization"]


@pytest.mark.anyio
async def test_follows_model_and_provider_switches(session, endpoint):
    app = session
    async with app.run_test() as pilot:
        result, model, auth = await _analyze(app, endpoint)
        assert (model, auth) == ("first-model", f"Bearer {FIRST_KEY}")
        assert str(result).startswith("analyze_image: first-model via profile first\n")

        app._handle_command("/model first-vl")
        await _until(pilot, lambda: app.model == "first-vl", "/model")
        _, model, auth = await _analyze(app, endpoint)
        assert (model, auth) == ("first-vl", f"Bearer {FIRST_KEY}")

        app._handle_command("/provider second")
        await _until(pilot, lambda: app.config.provider == "second", "/provider")
        result, model, auth = await _analyze(app, endpoint)
        assert (model, auth) == ("second-model", f"Bearer {SECOND_KEY}")
        assert "via profile second\n" in str(result)


@pytest.mark.anyio
async def test_settings_model_applies_to_the_live_profile(session, endpoint, ayder_home):
    app = session
    ayder_home.settings(model="vision-only")
    async with app.run_test() as pilot:
        app._handle_command("/provider second")
        await _until(pilot, lambda: app.config.provider == "second", "/provider")

        _, model, auth = await _analyze(app, endpoint)

    assert (model, auth) == ("vision-only", f"Bearer {SECOND_KEY}")


@pytest.mark.anyio
async def test_settings_profile_ignores_the_live_choice(session, endpoint, ayder_home):
    app = session
    ayder_home.settings(profile="first")
    async with app.run_test() as pilot:
        app._handle_command("/provider second")
        await _until(pilot, lambda: app.config.provider == "second", "/provider")
        app._handle_command("/model second-vl")
        await _until(pilot, lambda: app.model == "second-vl", "/model")

        _, model, auth = await _analyze(app, endpoint)

    assert (model, auth) == ("first-model", f"Bearer {FIRST_KEY}")
