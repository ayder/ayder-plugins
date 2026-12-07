"""Images go to the chosen profile's endpoint and the answer comes back."""
import base64

import pytest

from conftest import API_KEY, MODEL, fixture_bytes, png_bytes


def _parts(request):
    """The single user message's content parts."""
    messages = request["json"]["messages"]
    assert len(messages) == 1 and messages[0]["role"] == "user"
    return messages[0]["content"]


def _image_parts(request):
    return [p["image_url"]["url"] for p in _parts(request) if p["type"] == "image_url"]


def _decode(data_url):
    head, _, payload = data_url.partition(",")
    assert head.endswith(";base64"), head
    return head[len("data:"):-len(";base64")], base64.b64decode(payload, validate=True)


def test_one_png_is_sent_as_is_and_the_answer_returned(call, config, endpoint, workdir):
    image = workdir / "shot.png"
    image.write_bytes(png_bytes(40, 30))
    endpoint.answer = "A red rectangle on a plain background."

    result = call(paths=[str(image)], prompt="What shape and colour is shown?")

    assert result.is_success, result
    [request] = endpoint.requests
    assert request["path"] == "/v1/chat/completions"
    parts = _parts(request)
    assert parts[0] == {"type": "text", "text": "What shape and colour is shown?"}
    assert parts[1] == {"type": "text", "text": f"Image 1: {image}"}
    [url] = _image_parts(request)
    assert _decode(url) == ("image/png", image.read_bytes())
    assert str(result).splitlines() == [
        f"analyze_image: {MODEL} via profile vision",
        f"1. {image}  PNG  {len(image.read_bytes())} B",
        "",
        "A red rectangle on a plain background.",
    ]


@pytest.mark.parametrize("name, media_type, label", [
    ("sample.jpg", "image/jpeg", "JPEG"),
    ("sample.webp", "image/webp", "WebP"),
    ("sample.gif", "image/gif", "GIF"),
])
def test_each_accepted_format_keeps_its_media_type(
        call, config, endpoint, workdir, name, media_type, label):
    image = workdir / f"picture{name[name.index('.'):]}"
    image.write_bytes(fixture_bytes(name))

    result = call(paths=[str(image)], prompt="Describe it.")

    assert result.is_success, result
    [url] = _image_parts(endpoint.requests[0])
    assert _decode(url) == (media_type, image.read_bytes())
    assert f"1. {image}  {label}  " in str(result)


def test_two_images_arrive_in_order_with_labels(call, config, endpoint, workdir):
    before = workdir / "before.png"
    after = workdir / "after.jpg"
    before.write_bytes(png_bytes(10, 10, (0, 255, 0)))
    after.write_bytes(fixture_bytes("sample.jpg"))

    result = call(paths=["work/" + workdir.name + "/before.png", str(after)],
                  prompt="What changed between the two screenshots?")

    assert result.is_success, result
    parts = _parts(endpoint.requests[0])
    labels = [p["text"] for p in parts if p["type"] == "text"][1:]
    assert labels == [f"Image 1: work/{workdir.name}/before.png", f"Image 2: {after}"]
    urls = _image_parts(endpoint.requests[0])
    assert [_decode(u) for u in urls] == [
        ("image/png", before.read_bytes()), ("image/jpeg", after.read_bytes())]
    assert f"1. work/{workdir.name}/before.png  PNG" in str(result)
    assert f"2. {after}  JPEG" in str(result)


def test_session_provider_profile_supplies_model_and_key(call, config, endpoint, workdir):
    image = workdir / "a.png"
    image.write_bytes(png_bytes())

    assert call(paths=[str(image)], prompt="?").is_success

    request = endpoint.requests[0]
    assert request["json"]["model"] == MODEL
    assert request["headers"]["authorization"] == f"Bearer {API_KEY}"


def test_settings_choose_another_profile_and_model(call, ayder_home, endpoint, workdir):
    ayder_home.write("chat", {
        "chat": {"driver": "openai", "base_url": "http://127.0.0.1:9/v1",
                 "api_key": "chat-key", "model": "chat-model"},
        "router": {"driver": "openai", "base_url": endpoint.url,
                   "api_key": "router-key", "model": "text-only"},
    })
    ayder_home.settings(profile="router", model="router-vl")
    image = workdir / "a.png"
    image.write_bytes(png_bytes())

    result = call(paths=[str(image)], prompt="?")

    assert result.is_success, result
    request = endpoint.requests[0]
    assert request["json"]["model"] == "router-vl"
    assert request["headers"]["authorization"] == "Bearer router-key"
    assert str(result).startswith("analyze_image: router-vl via profile router\n")


def test_ollama_profile_uses_its_openai_compatible_path(call, ayder_home, endpoint, workdir):
    ayder_home.write("local", {"local": {
        "driver": "ollama", "base_url": endpoint.base, "model": "llava"}})
    image = workdir / "a.png"
    image.write_bytes(png_bytes())

    result = call(paths=[str(image)], prompt="?")

    assert result.is_success, result
    request = endpoint.requests[0]
    assert request["path"] == "/v1/chat/completions"
    assert request["json"]["model"] == "llava"


def test_a_single_path_under_an_alias_is_sent(call, config, endpoint, workdir):
    image = workdir / "one.png"
    image.write_bytes(png_bytes())

    result = call(path=str(image), question="What is this?")

    assert result.is_success, result
    assert _parts(endpoint.requests[0])[0]["text"] == "What is this?"
    [url] = _image_parts(endpoint.requests[0])
    assert _decode(url) == ("image/png", image.read_bytes())
