"""The problems that ``rango check`` looks for."""
import importlib.util
import sys

from starlette.routing import WebSocketRoute
from tortoise import Tortoise

from .conf import settings
from .exceptions import ImproperlyConfigured
from .openapi import _Builder, view_routes
from .permissions import SAFE_METHODS, AllowAny, _permissions


async def check_views(app) -> tuple:
    """Return (errors, public), without connecting to the database.

    ``public`` lists every view that lets strangers make changes.
    """
    errors, public = [], []
    if settings.TORTOISE_ORM:
        await Tortoise.init(config=settings.TORTOISE_ORM, _enable_global_fallback=True)
    try:
        builder = _Builder("check")
        for route, view, method, function in view_routes(app):
            label = f"{method} {route.path} ({type(view).__name__})"
            try:
                builder.operation(route, view, method, function)
                everyone = all(type(p) is AllowAny for p in _permissions(view))
            except (ImproperlyConfigured, AttributeError, TypeError) as exc:
                errors.append(f"{label}: {exc}")
                continue
            built_in = type(view).__module__.startswith("rango_api.")
            if everyone and method not in SAFE_METHODS and not built_in:
                public.append(label)
        if "rango_api.admin.options" in sys.modules:
            if "rango_api.auth" not in settings.INSTALLED_APPS:
                errors.append('The admin needs users: add "rango_api.auth" to INSTALLED_APPS')
            for admin in sys.modules["rango_api.admin.options"].registry.values():
                try:
                    admin.check()
                except (ImproperlyConfigured, AttributeError, TypeError) as exc:
                    errors.append(f"Admin of {admin.model.__name__}: {exc}")
    finally:
        if settings.TORTOISE_ORM:
            await Tortoise.close_connections()

    has_sockets = any(isinstance(route, WebSocketRoute) for route in app.routes)
    if has_sockets and not any(map(importlib.util.find_spec, ("websockets", "wsproto"))):
        errors.append('WebSockets need an extra package: pip install "rango-api[websockets]"')
    return errors, public


def check_deployment() -> tuple:
    """Return (errors, warnings) about the settings for a public server."""
    errors, warnings = [], []
    if settings.DEBUG:
        errors.append("DEBUG is on, so errors show your code to visitors")
    if not settings.ALLOWED_HOSTS:
        errors.append("ALLOWED_HOSTS is empty, so only this machine can use the site")
    elif "*" in settings.ALLOWED_HOSTS:
        errors.append('ALLOWED_HOSTS contains "*", which turns the host check off')
    if settings.SESSION_COOKIE_SECURE is False:
        errors.append("SESSION_COOKIE_SECURE is False, so logins can travel unencrypted")
    if "*" in settings.CORS_ALLOWED_ORIGINS:
        warnings.append("CORS_ALLOWED_ORIGINS lets every website read your API")
    if settings.MAX_BODY_SIZE is None:
        warnings.append("MAX_BODY_SIZE is None, so one huge request can fill the memory")
    if not settings.HSTS_SECONDS:
        warnings.append("HSTS_SECONDS is 0. Set it once the whole site uses HTTPS")
    if not settings.DEFAULT_RATE_LIMIT:
        warnings.append("DEFAULT_RATE_LIMIT is not set, so most views have no rate limit")
    connections = (settings.TORTOISE_ORM or {}).get("connections", {})
    if any(str(value).startswith("sqlite") for value in connections.values()):
        warnings.append("SQLite handles one write at a time. Postgres suits most sites better")
    return errors, warnings
