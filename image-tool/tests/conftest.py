"""Shared fixtures: an isolated ayder home, this plugin installed in a temp
project, the real ayder registry built from it, a temp ayder config, a local
stand-in for the vision endpoint, and real image files."""
import atexit
import http.server
import itertools
import json
import os
import pathlib
import shutil
import struct
import tempfile
import threading
import zlib

import pytest

# ayder binds its global plugin folder and config path from Path.home() when
# these modules are imported, and ayder_cli.tools.definition loads every plugin
# found there. Import them under an empty home, before any test module imports
# ayder, so the suite never runs a copy installed in the real ~/.ayder/plugins
# or reads the real ~/.ayder/config.toml. HOME is restored at once.
_EMPTY_HOME = tempfile.mkdtemp(prefix="image-tool-test-home-")
atexit.register(shutil.rmtree, _EMPTY_HOME, True)
REAL_HOME = os.environ.get("HOME")
os.environ["HOME"] = _EMPTY_HOME
try:
    import ayder_cli.core.config as ayder_config
    import ayder_cli.tools.plugin_manager as _pm
    import ayder_cli.tools.definition  # noqa: F401  (global discovery runs here)
finally:
    if REAL_HOME is None:
        os.environ.pop("HOME", None)
    else:
        os.environ["HOME"] = REAL_HOME
assert str(_pm.GLOBAL_PLUGINS_DIR).startswith(_EMPTY_HOME), _pm.GLOBAL_PLUGINS_DIR

from ayder_cli.core.context import ProjectContext  # noqa: E402
from ayder_cli.tools.registry import create_default_registry  # noqa: E402

PLUGIN_ROOT = pathlib.Path(__file__).resolve().parents[1]
FIXTURES = PLUGIN_ROOT / "tests" / "fixtures"
_STAGE_IGNORE = shutil.ignore_patterns(
    "tests", "__pycache__", ".pytest_cache", "*.pyc")

API_KEY = "sk-test-key-0123456789"
MODEL = "vision-model"


def stage_plugin(project: pathlib.Path) -> pathlib.Path:
    """Copy this working tree's plugin into ``project``'s .ayder/plugins, as
    `ayder plugin install --project` lays it out."""
    target = project / ".ayder" / "plugins" / "image-tool"
    shutil.copytree(PLUGIN_ROOT, target, ignore=_STAGE_IGNORE)
    return target


@pytest.fixture
def staged_project(tmp_path):
    project = tmp_path / "project"
    stage_plugin(project)
    return project


# -- the real registry, built once from an installed copy ------------------

@pytest.fixture(scope="session")
def session_project(tmp_path_factory):
    project = tmp_path_factory.mktemp("project")
    stage_plugin(project)
    return project


@pytest.fixture(scope="session")
def registry(session_project):
    reg = create_default_registry(ProjectContext(root_dir=str(session_project)))
    assert "analyze_image" in reg.get_registered_tools()
    return reg


@pytest.fixture
def call(registry):
    """Call analyze_image the way the chat loop does: through the registry,
    with ayder's alias handling, normalisation and project_ctx injection."""
    def _call(**arguments):
        return registry.execute("analyze_image", arguments)
    return _call


_work_ids = itertools.count()


@pytest.fixture
def workdir(session_project):
    """A fresh folder inside the project (inside ayder's path sandbox)."""
    path = session_project / "work" / f"t{next(_work_ids)}"
    path.mkdir(parents=True)
    return path


# -- images --------------------------------------------------------------

def _chunk(kind: bytes, data: bytes) -> bytes:
    return (struct.pack(">I", len(data)) + kind + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))


def png_bytes(width=8, height=8, rgb=(255, 0, 0), size=None) -> bytes:
    """A real RGB PNG of one colour. With ``size``, a private ancillary chunk
    (ignored by decoders) pads the file to exactly ``size`` bytes."""
    row = b"\x00" + bytes(rgb) * width
    head = b"\x89PNG\r\n\x1a\n" + _chunk(
        b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
    body = _chunk(b"IDAT", zlib.compress(row * height, 9))
    end = _chunk(b"IEND", b"")
    if size is not None:
        pad = size - len(head) - len(body) - len(end) - 12
        assert pad >= 0, f"size {size} is below the smallest PNG"
        body += _chunk(b"paDd", b"\x00" * pad)
    data = head + body + end
    assert size is None or len(data) == size
    return data


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


# -- ayder config --------------------------------------------------------

def _toml_value(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    return json.dumps(value)


def toml_table(name, values: dict) -> str:
    lines = [f"[{name}]"] if name else []
    lines += [f"{k} = {_toml_value(v)}" for k, v in values.items()]
    return "\n".join(lines) + "\n"


class AyderConfig:
    """A temp ayder config folder that ayder and the plugin read for one test."""

    def __init__(self, folder: pathlib.Path):
        self.folder = folder
        self.config_path = folder / "config.toml"
        self.settings_path = folder / "image-tool.toml"

    def write(self, provider: str, profiles: dict, sections: dict | None = None) -> None:
        text = 'config_version = "2.0"\n\n' + toml_table("app", {"provider": provider})
        for name, values in (sections or {}).items():
            text += "\n" + toml_table(name, values)
        for name, values in profiles.items():
            text += "\n" + toml_table(f"llm.{name}", values)
        self.config_path.write_text(text)

    def settings(self, **values) -> None:
        self.settings_path.write_text(toml_table(None, values))

    def settings_text(self, text: str) -> None:
        self.settings_path.write_text(text)


@pytest.fixture
def ayder_home(tmp_path, monkeypatch):
    """Point ayder's config path (read at call time by ayder's loaders and by
    the plugin) at an empty temp folder for this test."""
    folder = tmp_path / "ayder-config"
    folder.mkdir()
    cfg = AyderConfig(folder)
    monkeypatch.setattr(ayder_config, "CONFIG_PATH", cfg.config_path)
    monkeypatch.setattr(ayder_config, "CONFIG_DIR", folder)
    return cfg


@pytest.fixture
def config(ayder_home, endpoint):
    """Default: the session provider is an openai-driver profile at the fake
    endpoint, and there is no image-tool.toml."""
    ayder_home.write("vision", {"vision": {
        "driver": "openai", "base_url": endpoint.url,
        "api_key": API_KEY, "model": MODEL}})
    return ayder_home


# -- the vision endpoint -------------------------------------------------

class FakeEndpoint:
    """Stands in for the vision endpoint: a local HTTP server that speaks
    OpenAI chat completions and records each request. A real endpoint is
    remote, paid and non-deterministic, so tests cannot use one."""

    def __init__(self):
        self.requests: list[dict] = []
        self.answer = "A red square."
        self.status = 200
        self.redirect = None
        self.error_body: dict | None = None
        self.hang = threading.Event()   # set: never answer while it is set
        self.release = threading.Event()
        endpoint = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):  # keep test output clean
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(length)
                endpoint.requests.append({
                    "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "json": json.loads(body),
                })
                if endpoint.hang.is_set():
                    endpoint.release.wait(30)
                    return
                if endpoint.status != 200:
                    payload = endpoint.error_body or {"error": {
                        "message": "error", "type": "invalid_request_error"}}
                    if callable(payload):   # an endpoint that echoes its input
                        payload = payload(endpoint.requests[-1])
                    self._send(endpoint.status, payload)
                    return
                self._send(200, {
                    "id": "chatcmpl-test", "object": "chat.completion",
                    "created": 0, "model": endpoint.requests[-1]["json"]["model"],
                    "choices": [{"index": 0, "finish_reason": "stop",
                                 "message": {"role": "assistant",
                                             "content": endpoint.answer}}],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1,
                              "total_tokens": 2},
                })

            def _send(self, status, payload):
                data = json.dumps(payload).encode()
                self.send_response(status)
                if endpoint.redirect:
                    self.send_header("Location", endpoint.redirect)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.url = f"{self.base}/v1"
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()

    def close(self):
        self.release.set()
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def endpoint():
    fake = FakeEndpoint()
    yield fake
    fake.close()


@pytest.fixture
def png_file(workdir):
    path = workdir / "image.png"
    path.write_bytes(png_bytes())
    return path
