"""Byte limits: an image or a call over its limit is refused with the sizes
and the setting to raise, and nothing is sent; raising a setting lets it
through."""
from conftest import png_bytes

# A file of 3,932,160 bytes is exactly 5,242,880 bytes as base64, the default
# max_image_bytes (Anthropic's per-image limit).
AT_LIMIT = 3_932_160


def _sent_base64_lengths(endpoint):
    [request] = endpoint.requests
    parts = request["json"]["messages"][0]["content"]
    return [len(p["image_url"]["url"].partition(",")[2])
            for p in parts if p["type"] == "image_url"]


def test_image_at_the_default_limit_is_sent(call, config, endpoint, workdir):
    image = workdir / "big.png"
    image.write_bytes(png_bytes(size=AT_LIMIT))

    result = call(paths=[str(image)], prompt="?")

    assert result.is_success, result
    assert _sent_base64_lengths(endpoint) == [5_242_880]


def test_image_one_byte_over_the_default_limit_is_refused(call, config, endpoint, workdir):
    image = workdir / "big.png"
    image.write_bytes(png_bytes(size=AT_LIMIT + 1))

    result = call(paths=[str(image)], prompt="?")

    assert result.is_error, result
    text = str(result)
    assert "max_image_bytes (5242880 bytes)" in text
    assert f"{image}: file {AT_LIMIT + 1} bytes" in text
    assert "base64 5242884 bytes" in text
    assert str(config.settings_path) in text
    assert endpoint.requests == []


def test_raised_image_limit_lets_a_larger_image_through(call, config, endpoint, workdir):
    config.settings(max_image_bytes=6_000_000)
    image = workdir / "big.png"
    image.write_bytes(png_bytes(size=AT_LIMIT + 1))

    result = call(paths=[str(image)], prompt="?")

    assert result.is_success, result
    assert _sent_base64_lengths(endpoint) == [5_242_884]


def test_images_over_the_request_limit_together_are_refused(call, config, endpoint, workdir):
    # Each is 40,000 bytes as base64: far under max_image_bytes.
    config.settings(max_request_bytes=100_000)
    images = []
    for name in ("a.png", "b.png", "c.png"):
        path = workdir / name
        path.write_bytes(png_bytes(size=30_000))
        images.append(path)

    two = call(paths=[str(p) for p in images[:2]], prompt="?")
    assert two.is_success, two
    assert _sent_base64_lengths(endpoint) == [40_000, 40_000]
    endpoint.requests.clear()

    three = call(paths=[str(p) for p in images], prompt="?")

    assert three.is_error, three
    text = str(three)
    assert "120000 bytes as base64" in text
    assert "max_request_bytes (100000 bytes)" in text
    for path in images:
        assert f"{path}: file 30000 bytes" in text
    assert endpoint.requests == []


def test_refused_batch_is_not_buffered(call, config, endpoint, workdir):
    import tracemalloc

    image = workdir / "big.png"
    image.write_bytes(png_bytes(size=AT_LIMIT))
    batch = [str(image)] * 6
    if tracemalloc.is_tracing():
        # Avoid resetting tracing started by the test runner.
        import pytest
        pytest.skip("needs an isolated allocation measurement")
    tracemalloc.start()
    try:
        result = call(paths=batch, prompt="?")
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert result.is_error and "max_request_bytes" in str(result)
    assert peak < AT_LIMIT
    assert endpoint.requests == []
