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
_TEXT_KEYS = ("profile", "model")
_BYTE_KEYS = ("max_image_bytes", "max_request_bytes")
_ALL_KEYS = (*_TEXT_KEYS, *DEFAULTS)
# Drivers that talk to a vendor's own API; their profiles hold no OpenAI-
# compatible chat completions endpoint for this tool to call.
NATIVE_DRIVERS = ("anthropic", "google", "qwen", "dashscope", "glm", "zhipu")
_COMPATIBLE = "openai, deepseek, horizon or ollama"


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


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def load_settings() -> Settings:
    path = settings_path()
    data: dict = {}
    if path.is_file():
        try:
            with open(path, "rb") as f:
                data = tomllib.load(f)
        except tomllib.TOMLDecodeError as e:
            raise SettingsError(f"{path} is not valid TOML: {e}") from None
        except OSError as e:
            raise SettingsError(f"Cannot read {path}: {e.strerror}") from None

    unknown = sorted(set(data) - set(_ALL_KEYS))
    if unknown:
        raise SettingsError(
            f"{path}: unknown setting {', '.join(unknown)}. "
            f"Settings: {', '.join(_ALL_KEYS)}.")
    for key in _TEXT_KEYS:
        if key in data and not (isinstance(data[key], str) and data[key].strip()):
            raise SettingsError(f"{path}: {key} must be a non-empty string.")
    values = {**DEFAULTS, **data}
    for key in _BYTE_KEYS:
        if not (isinstance(values[key], int) and not isinstance(values[key], bool)
                and values[key] > 0):
            raise SettingsError(f"{path}: {key} must be a positive whole number of bytes.")
    if not (_is_number(values["timeout_seconds"]) and values["timeout_seconds"] > 0):
        raise SettingsError(f"{path}: timeout_seconds must be a positive number.")

    return Settings(
        path=path,
        profile=values.get("profile"),
        model=values.get("model"),
        max_image_bytes=values["max_image_bytes"],
        max_request_bytes=values["max_request_bytes"],
        timeout_seconds=values["timeout_seconds"],
    )


def _reason(error: Exception) -> str:
    """Why ayder could not read a profile, without echoing its values."""
    errors = getattr(error, "errors", None)
    if callable(errors):
        try:
            return "; ".join(
                f"{'.'.join(str(p) for p in e.get('loc', ()))}: {e.get('msg', '')}"
                for e in errors())
        except Exception:  # noqa: BLE001 - fall through to the type name
            pass
    return type(error).__name__


def _session_provider(config_path: Path) -> str:
    """``[app] provider`` as written. ayder's load_config() would answer its
    default provider for a config it cannot validate."""
    try:
        with open(config_path, "rb") as f:
            app = tomllib.load(f).get("app")
        if isinstance(app, dict) and isinstance(app.get("provider"), str):
            return app["provider"]
    except (OSError, tomllib.TOMLDecodeError):
        pass
    return ayder_config.load_config().provider


_LIVE_FIELDS = ("provider", "driver", "base_url", "api_key", "model")


def _live_session(app) -> tuple | None:
    """The running TUI session's profile (ayder's Config, replaced by
    /provider) and model (replaced by /model), or None without one."""
    cfg = getattr(app, "config", None) if app is not None else None
    if cfg is None or not all(hasattr(cfg, f) for f in _LIVE_FIELDS):
        return None
    model = getattr(app, "model", None)
    if not (isinstance(model, str) and model.strip()):
        model = cfg.model
    return cfg, model


def _profile_from_file(settings: Settings):
    """The profile named in settings, else [app] provider, read by ayder."""
    config_path = ayder_config.CONFIG_PATH
    if settings.profile:
        name, source = settings.profile, f"profile in {settings.path}"
    else:
        name, source = _session_provider(config_path), f"[app] provider in {config_path}"

    # ayder falls back to its default profile for an unknown name; that would
    # send the images somewhere the user did not choose.
    profiles = ayder_config.list_provider_profiles()
    if name not in profiles:
        raise SettingsError(
            f"Profile '{name}' ({source}) has no [llm.{name}] section in "
            f"{config_path}. Available profiles: {', '.join(profiles)}.")
    try:
        return ayder_config.load_config_for_provider(name)
    except Exception as e:  # noqa: BLE001 - any profile ayder rejects stops the call
        raise SettingsError(
            f"Profile '{name}' in {config_path} cannot be used: {_reason(e)}") from None


def resolve_endpoint(settings: Settings, app=None) -> Endpoint:
    """The profile and model the images go to: a profile named in settings,
    else the running session's profile and model, else [app] provider."""
    live = None if settings.profile else _live_session(app)
    if live is not None:
        cfg, session_model = live
    else:
        cfg = _profile_from_file(settings)
        session_model = cfg.model
    name = cfg.provider

    if cfg.driver in NATIVE_DRIVERS:
        raise SettingsError(
            f"Profile '{name}' uses the native '{cfg.driver}' driver, which "
            f"image-tool cannot call. Set profile in {settings.path} to a profile "
            f"with an OpenAI-compatible endpoint (driver {_COMPATIBLE}, with base_url).")
    url = (cfg.base_url or "").rstrip("/")
    if not url:
        raise SettingsError(
            f"Profile '{name}' has no base_url. Set one in its [llm.{name}] section, "
            f"or set profile in {settings.path} to another profile.")
    if cfg.driver == "ollama" and not url.endswith("/v1"):
        url += "/v1"   # Ollama's OpenAI-compatible API

    model = settings.model or session_model
    if not (model or "").strip():
        raise SettingsError(
            f"Profile '{name}' names no model. Set model in its [llm.{name}] "
            f"section or in {settings.path}.")
    return Endpoint(profile=name, driver=cfg.driver, url=url,
                    api_key=cfg.api_key or "", model=model)
