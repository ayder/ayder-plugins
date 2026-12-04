"""Argument validation. Every handler validates before anything else."""
import re

PROFILE_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")


class ValidationError(Exception):
    pass


def check_url(url):
    if not isinstance(url, str) or not (
        url.startswith("http://") or url.startswith("https://")
        or url == "about:blank"
    ):
        raise ValidationError(
            "url must be an http://, https:// or about:blank URL")


def check_profile(name):
    if name is None:
        return
    if not isinstance(name, str) or not PROFILE_RE.match(name) or name == "throwaway":
        raise ValidationError(
            "profile must match ^[a-z0-9][a-z0-9-]{0,31}$ and not be 'throwaway'")


def check_timeout(t):
    """Any number of 1 or more; no upper limit (spec §2.1, review L1)."""
    if (not isinstance(t, (int, float)) or isinstance(t, bool)
            or not 1 <= t < float("inf")):
        raise ValidationError(
            "timeout_seconds must be a number of 1 or more (default 30, "
            "no upper limit)")


def check_max_chars(m):
    if not isinstance(m, int) or isinstance(m, bool) or m < 1:
        raise ValidationError(
            "max_chars must be an integer of 1 or more (default 20000, no "
            "upper limit)")


def check_preview_chars(n):
    if not isinstance(n, int) or isinstance(n, bool) or n < 0:
        raise ValidationError(
            "preview_chars must be an integer of 0 or more")


def check_navigation_start(s):
    if (not isinstance(s, (int, float)) or isinstance(s, bool)
            or not s >= 0 or s != s or s == float("inf")):
        raise ValidationError(
            "navigation_start_seconds must be a number of 0 or more")


def check_console_max_entries(n):
    """Any integer of 1 or more; no upper limit (spec §8.2, D43)."""
    if not isinstance(n, int) or isinstance(n, bool) or n < 1:
        raise ValidationError(
            "console_max_entries must be an integer of 1 or more (default "
            "500, no upper limit)")


def check_bool(b, name):
    if not isinstance(b, bool):
        raise ValidationError(f"{name} must be a boolean")


DEVICES = ("desktop", "mobile")


def check_device(d):
    if d not in DEVICES:
        raise ValidationError('device must be "desktop" or "mobile"')


def require_str(value, name):
    if not isinstance(value, str) or not value:
        raise ValidationError(f"{name} is required and must be a non-empty string")


def require_browser(running: bool):
    if not running:
        raise ValidationError("No browser is running. Call browser_open first.")
