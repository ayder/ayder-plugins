"""image-tool settings and the vision endpoint they select.

Settings live in ``image-tool.toml`` beside ayder's ``config.toml``. ayder's
config module globals are read at call time, so ``ayder -c <file>`` applies.
"""
import tomllib
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from ayder_cli.core import config as ayder_config

SETTINGS_FILE = "image-tool.toml"
DEFAULTS = {
    "max_image_bytes": 5_242_880,
    "max_request_bytes": 20_000_000,
    "timeout_seconds": 120,
}


class SettingsError(Exception):
    """A setting or profile that stops the call before anything is sent."""


@dataclass(frozen=True)
class Settings:
    path: Path
    profile: str | None
    model: str | None
    max_image_bytes: int
    max_request_bytes: int
    timeout_seconds: float


@dataclass(frozen=True)
class Endpoint:
    profile: str
    driver: str
    url: str
    api_key: str
    model: str

    @property
    def host(self) -> str:
        return urlsplit(self.url).netloc or self.url


def settings_path() -> Path:
    return Path(ayder_config.CONFIG_DIR) / SETTINGS_FILE


def load_settings() -> Settings:
    path = settings_path()
    data: dict = {}
    if path.is_file():
        with open(path, "rb") as f:
            data = tomllib.load(f)
    values = {**DEFAULTS, **data}
    return Settings(
        path=path,
        profile=values.get("profile"),
        model=values.get("model"),
        max_image_bytes=values["max_image_bytes"],
        max_request_bytes=values["max_request_bytes"],
        timeout_seconds=values["timeout_seconds"],
    )


def resolve_endpoint(settings: Settings) -> Endpoint:
    """The profile and model the images go to."""
    name = settings.profile or ayder_config.load_config().provider
    cfg = ayder_config.load_config_for_provider(name)
    url = (cfg.base_url or "").rstrip("/")
    if cfg.driver == "ollama" and not url.endswith("/v1"):
        url += "/v1"   # Ollama's OpenAI-compatible API
    return Endpoint(
        profile=name,
        driver=cfg.driver,
        url=url,
        api_key=cfg.api_key or "",
        model=settings.model or cfg.model,
    )
