"""Endpoint failures come back as clear errors, and no error carries the
API key or the image's data."""
import base64
import socket

import pytest

from conftest import API_KEY, MODEL, png_bytes


@pytest.fixture
def image(workdir):
    path = workdir / "shot.png"
    path.write_bytes(png_bytes(12, 12, (10, 20, 30)))
    return path


def _assert_no_secrets(result, image):
    text = str(result)
    assert API_KEY not in text
    assert base64.b64encode(image.read_bytes()).decode()[:40] not in text
    assert ";base64," not in text


def test_bad_request_names_status_message_and_vision_hint(call, config, endpoint, image):
    endpoint.status = 400
    endpoint.error_body = {"error": {"message": "This model does not support image input.",
                                     "type": "invalid_request_error"}}

    result = call(paths=[str(image)], prompt="?")

    assert result.is_error, result
    text = str(result)
    assert f"127.0.0.1:{endpoint.port}" in text
    assert "HTTP 400: This model does not support image input." in text
    assert f"model {MODEL}, profile vision" in text
    assert f"set profile and model in {config.settings_path} to a vision model" in text
    _assert_no_secrets(result, image)


def test_server_error_message_is_cut_and_echoed_input_removed(call, config, endpoint, image):
    # An endpoint that echoes the request (data URL) and the key in its error.
    def echo(request):
        parts = request["json"]["messages"][0]["content"]
        url = next(p["image_url"]["url"] for p in parts if p["type"] == "image_url")
        return {"error": {"message": f"upstream failed for {url} with key {API_KEY} "
                                     + "x" * 2000}}
    endpoint.status = 500
    endpoint.error_body = echo

    result = call(paths=[str(image)], prompt="?")

    assert result.is_error, result
    text = str(result)
    assert "HTTP 500: upstream failed for data:<image> with key <api key>" in text
    assert "x" * 600 not in text
    assert "vision model" not in text   # the image hint is for 400 only
    _assert_no_secrets(result, image)


def test_timeout_names_host_and_setting(call, config, endpoint, image):
    config.settings(timeout_seconds=1)
    endpoint.hang.set()

    result = call(paths=[str(image)], prompt="?")

    assert result.is_error, result
    text = str(result)
    assert f"127.0.0.1:{endpoint.port} did not answer within 1 seconds" in text
    assert "timeout_seconds" in text
    _assert_no_secrets(result, image)


def test_closed_port_is_reported(call, ayder_home, image):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    ayder_home.write("vision", {"vision": {
        "driver": "openai", "base_url": f"http://127.0.0.1:{port}/v1",
        "api_key": API_KEY, "model": MODEL}})

    result = call(paths=[str(image)], prompt="?")

    assert result.is_error, result
    assert f"Cannot reach the vision endpoint at 127.0.0.1:{port}" in str(result)
    _assert_no_secrets(result, image)


@pytest.mark.parametrize("answer", ["", "   ", None])
def test_empty_answer(call, config, endpoint, image, answer):
    endpoint.answer = answer

    result = call(paths=[str(image)], prompt="?")

    assert result.is_error, result
    assert f"empty answer (model {MODEL}, profile vision)" in str(result)


@pytest.mark.parametrize("status", [200, 400])
def test_echoed_key_and_image_are_removed_even_for_short_values(
        call, ayder_home, endpoint, image, status):
    short_key = "key-123"
    ayder_home.write("test", {"test": {
        "driver": "openai", "base_url": endpoint.url,
        "api_key": short_key, "model": MODEL}})
    raw = base64.b64encode(image.read_bytes()).decode()
    message = f"Details\n\n{short_key} data:image/png;base64,{raw} or {raw}"
    endpoint.status = status
    endpoint.answer = message
    endpoint.error_body = {"error": {"message": message}}

    result = call(paths=[str(image)], prompt="?")

    assert result.is_success == (status == 200)
    assert "Details" in str(result)
    assert short_key not in str(result)
    _assert_no_secrets(result, image)
    if status == 200:
        assert "Details\n\n" in str(result)


def test_redirect_does_not_repost_image(call, config, endpoint, image):
    endpoint.status = 307
    endpoint.redirect = endpoint.base + "/other"

    result = call(paths=[str(image)], prompt="?")

    assert result.is_error and "307" in str(result)
    assert [r["path"] for r in endpoint.requests] == ["/v1/chat/completions"]
