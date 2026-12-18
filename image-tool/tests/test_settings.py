"""Settings and profile refusals: each stops the call with its message, and
nothing reaches the endpoint."""
import pytest

from conftest import API_KEY


def _refused(result, endpoint, *expected):
    assert result.is_error, result
    for text in expected:
        assert text in str(result), (text, str(result))
    assert endpoint.requests == []


def test_settings_file_that_is_not_toml(call, config, endpoint, png_file):
    config.settings_text("profile = \n")

    result = call(paths=[str(png_file)], prompt="?")

    _refused(result, endpoint, str(config.settings_path), "not valid TOML")


def test_unknown_setting_is_named(call, config, endpoint, png_file):
    config.settings_text('profile = "vision"\nmax_edge = 1568\n')

    result = call(paths=[str(png_file)], prompt="?")

    _refused(result, endpoint, str(config.settings_path), "unknown setting max_edge")


@pytest.mark.parametrize("key, value", [
    ("max_image_bytes", 0),
    ("max_image_bytes", -5),
    ("max_image_bytes", "5MB"),
    ("max_image_bytes", True),
    ("max_image_bytes", 1.5),
    ("max_request_bytes", 0),
    ("timeout_seconds", 0),
    ("timeout_seconds", float("inf")),
    ("timeout_seconds", "slow"),
    ("timeout_seconds", False),
    ("profile", ""),
    ("profile", 3),
    ("model", " "),
])
def test_bad_setting_value_is_named(call, config, endpoint, png_file, key, value):
    config.settings(**{key: value})

    result = call(paths=[str(png_file)], prompt="?")

    _refused(result, endpoint, str(config.settings_path), key)


def test_settings_profile_that_does_not_exist(call, config, endpoint, png_file):
    config.settings(profile="nope")

    result = call(paths=[str(png_file)], prompt="?")

    _refused(result, endpoint, "Profile 'nope'", "Available profiles: vision")


def test_session_provider_without_a_profile_does_not_fall_back(
        call, ayder_home, endpoint, png_file):
    # ayder itself would fall back to [llm.openai] for an unknown provider;
    # that profile points at the endpoint, so a fallback would send the image.
    ayder_home.write("ghost", {"openai": {
        "driver": "openai", "base_url": endpoint.url,
        "api_key": API_KEY, "model": "m"}})

    result = call(paths=[str(png_file)], prompt="?")

    _refused(result, endpoint, "Profile 'ghost'", "[app] provider",
             "Available profiles: openai")


@pytest.mark.parametrize("driver", ["anthropic", "google", "qwen", "glm"])
def test_native_driver_profile_is_refused(call, ayder_home, endpoint, png_file, driver):
    ayder_home.write("native", {"native": {
        "driver": driver, "base_url": endpoint.url,
        "api_key": API_KEY, "model": "m"}})

    result = call(paths=[str(png_file)], prompt="?")

    _refused(result, endpoint, "Profile 'native'", f"native '{driver}' driver",
             "OpenAI-compatible")


@pytest.mark.parametrize("chosen_by", ["session provider", "settings"])
def test_profile_ayder_cannot_read(call, ayder_home, endpoint, png_file, chosen_by):
    ayder_home.write("broken", {
        "broken": {"driver": "vllm", "base_url": endpoint.url,
                   "api_key": API_KEY, "model": "m"},
        "openai": {"driver": "openai", "base_url": endpoint.url,
                   "api_key": API_KEY, "model": "m"},
    })
    if chosen_by == "settings":
        ayder_home.settings(profile="broken")

    result = call(paths=[str(png_file)], prompt="?")

    _refused(result, endpoint, "Profile 'broken'", "cannot be used", "driver")
    assert API_KEY not in str(result)


def test_profile_without_a_model(call, ayder_home, endpoint, png_file):
    ayder_home.write("vision", {"vision": {
        "driver": "openai", "base_url": endpoint.url,
        "api_key": API_KEY, "model": ""}})

    result = call(paths=[str(png_file)], prompt="?")

    _refused(result, endpoint, "Profile 'vision' names no model")


@pytest.mark.parametrize("profiles, reason", [
    ({}, "no .*llm.missing"),
    ({"missing": {"driver": "openai", "model": "vision"}}, "base_url"),
])
def test_missing_destination_never_defaults_to_localhost(
        ayder_home, registry, profiles, reason):
    # Check routing before transport. A fallback would hit a real localhost service.
    from image_tool_settings import SettingsError, load_settings, resolve_endpoint

    ayder_home.write("missing", profiles)
    with pytest.raises(SettingsError, match=reason):
        resolve_endpoint(load_settings())


def test_unreadable_config_is_not_regenerated(call, config, endpoint, png_file):
    config.config_path.write_text('invalid = [')
    result = call(paths=[str(png_file)], prompt="?")
    _refused(result, endpoint, str(config.config_path))
    assert config.config_path.read_text() == 'invalid = ['


def test_settings_directory_does_not_fall_back_to_chat(call, config, endpoint, png_file):
    config.settings_path.mkdir()
    result = call(paths=[str(png_file)], prompt="?")
    _refused(result, endpoint, str(config.settings_path))


def test_url_password_is_not_disclosed(call, ayder_home, endpoint, png_file):
    ayder_home.write("vision", {"vision": {
        "driver": "openai", "base_url": endpoint.url.replace("://", "://u:private@"),
        "api_key": API_KEY, "model": "m"}})
    result = call(paths=[str(png_file)], prompt="?")
    _refused(result, endpoint, "base_url")
    assert "private" not in str(result)
