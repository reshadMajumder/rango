"""Settings: the project's settings module on top of secure defaults."""
import importlib
import os
from contextlib import contextmanager
from datetime import timedelta
from functools import lru_cache

from .exceptions import ImproperlyConfigured

DEFAULTS = {
    # Shows tracebacks in responses. Never enable in production.
    "DEBUG": False,
    # Host names this site is served from. Empty means this machine only.
    "ALLOWED_HOSTS": [],
    "INSTALLED_APPS": [],
    "API_TITLE": "API",  # shown in the API docs
    # Tortoise ORM config. Required unless RangoApp gets db_config or use_db=False.
    "TORTOISE_ORM": None,
    # Largest accepted request body, in bytes. None means no limit.
    "MAX_BODY_SIZE": 2_500_000,
    # For views that don't set their own classes. None chooses by whether the project
    # has users: if so, login is required; if not, views are read-only.
    "DEFAULT_AUTHENTICATION_CLASSES": None,
    "DEFAULT_PERMISSION_CLASSES": None,
    # For example "1000/hour" per client, for views without their own throttles.
    "DEFAULT_RATE_LIMIT": None,
    "AUTH_TOKEN_LIFETIME": timedelta(days=14),
    "PASSWORD_MIN_LENGTH": 10,
    "SESSION_COOKIE_NAME": "rango_session",
    # None means: only over HTTPS, except when DEBUG is on.
    "SESSION_COOKIE_SECURE": None,
    # Origins whose JavaScript may read responses, e.g. "https://app.example.com".
    "CORS_ALLOWED_ORIGINS": [],
    "CORS_ALLOW_CREDENTIALS": False,
    # Other origins that may send requests using the session cookie.
    "CSRF_TRUSTED_ORIGINS": [],
    # Send Strict-Transport-Security. Only enable once the whole site uses HTTPS.
    "HSTS_SECONDS": 0,
}


@lru_cache
def _load(name: str, required: bool):
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as exc:
        # Only handle "settings not found", not a broken import inside them.
        if not exc.name or not (name == exc.name or name.startswith(exc.name + ".")):
            raise
        if required:
            raise ImproperlyConfigured(
                f"Cannot import settings module {name!r} (RANGO_SETTINGS_MODULE)"
            ) from exc
        return None


class Settings:
    """Read a setting with ``settings.NAME``.

    Values come from the module named by RANGO_SETTINGS_MODULE, or
    ``project.settings`` if that is unset, and then from ``DEFAULTS``.
    """

    def __init__(self):
        self._overrides = {}

    def __getattr__(self, name: str):
        if not name.isupper():
            raise AttributeError(name)
        if name in self._overrides:
            return self._overrides[name]
        chosen = os.environ.get("RANGO_SETTINGS_MODULE")
        module = _load(chosen or "project.settings", required=bool(chosen))
        if hasattr(module, name):
            return getattr(module, name)
        if name in DEFAULTS:
            return DEFAULTS[name]
        raise AttributeError(f"Unknown setting {name}")

    @contextmanager
    def override(self, **values):
        """Temporarily change settings, for tests."""
        previous = self._overrides
        self._overrides = {**previous, **values}
        try:
            yield self
        finally:
            self._overrides = previous


settings = Settings()


@lru_cache
def import_string(path: str):
    """Import ``package.module.Name``."""
    module, _, name = path.rpartition(".")
    try:
        return getattr(importlib.import_module(module), name)
    except (ImportError, AttributeError, ValueError) as exc:
        raise ImproperlyConfigured(f"Cannot import {path!r}: {exc}") from exc
