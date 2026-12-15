"""Who may call a view. The router runs ``check_access`` before every view."""
import inspect
import logging
import sys

from starlette.exceptions import HTTPException

from .conf import import_string, settings
from .exceptions import ImproperlyConfigured
from .throttling import default_limit

logger = logging.getLogger(__name__)

SAFE_METHODS = ("GET", "HEAD", "OPTIONS")


class AnonymousUser:
    """``request.user`` when nobody is logged in."""

    pk = id = None
    username = ""
    is_authenticated = is_active = is_staff = False


class BasePermission:
    """Override either method. Both may be async or not."""

    async def has_permission(self, request, view) -> bool:
        """May this request use the view at all? Requires login unless overridden."""
        return request.user.is_authenticated

    async def has_object_permission(self, request, view, obj) -> bool:
        """May this request act on this object? Checked by the generic detail view."""
        return True


class AllowAny(BasePermission):
    """No login needed."""

    async def has_permission(self, request, view):
        return True


class IsAuthenticated(BasePermission):
    """Any logged-in user."""


class IsAdminUser(BasePermission):
    """Only users with ``is_staff``."""

    async def has_permission(self, request, view):
        return request.user.is_authenticated and request.user.is_staff


class ReadOnly(BasePermission):
    """Anyone can read and nobody can make changes."""

    async def has_permission(self, request, view):
        return request.method in SAFE_METHODS


class IsAuthenticatedOrReadOnly(BasePermission):
    async def has_permission(self, request, view):
        return request.method in SAFE_METHODS or request.user.is_authenticated


def users_enabled() -> bool:
    """Does this project use the optional rango_api.auth app?

    The second check catches projects that load it without listing it, so that
    they get the stricter defaults.
    """
    return (
        "rango_api.auth" in settings.INSTALLED_APPS
        or "rango_api.auth.models" in sys.modules
    )


def _authentication(view) -> list:
    default = settings.DEFAULT_AUTHENTICATION_CLASSES
    if default is None:
        default = [
            "rango_api.auth.authentication.BearerAuthentication",
            "rango_api.auth.authentication.CookieAuthentication",
        ] if users_enabled() else []
    return _instances(view, "authentication_classes", default)


def _instances(view, attribute: str, default) -> list:
    """Instances of a view's own classes, or of the project's default ones."""
    classes = getattr(view, attribute, None)
    if classes is None:
        classes = default
    classes = [import_string(c) if isinstance(c, str) else c for c in classes]
    return [c() if inspect.isclass(c) else c for c in classes]


def _permissions(view) -> list:
    default = settings.DEFAULT_PERMISSION_CLASSES
    if default is None:
        default = [IsAuthenticated] if users_enabled() else [ReadOnly]
    permissions = _instances(view, "permission_classes", default)
    if not permissions:
        # An empty list must not silently make a view public.
        raise ImproperlyConfigured(
            f"{type(view).__name__} has no permission classes. "
            "Use [AllowAny] to make it public."
        )
    return permissions


async def _require(request, view, answer):
    if inspect.isawaitable(answer):
        answer = await answer
    if answer:
        return
    if request.user.is_authenticated:
        raise HTTPException(403, detail="You do not have permission to do this")
    if not _authentication(view):  # there is no way to log in, so don't suggest it
        logger.warning(
            "%s %s refused: set permission_classes on %s to allow it",
            request.method, request.url.path, type(view).__name__,
        )
        raise HTTPException(403, detail="You do not have permission to do this")
    raise HTTPException(
        401, detail="Login required", headers={"WWW-Authenticate": "Bearer"}
    )


async def check_access(request, view):
    """Set ``request.user`` and ``request.auth``, then enforce limits and permissions."""
    request.scope["user"], request.scope["auth"] = AnonymousUser(), None
    for method in _authentication(view):
        result = await method.authenticate(request)
        if result is not None:
            request.scope["user"], request.scope["auth"] = result
            break

    limits = getattr(view, "throttles", None)
    if limits is None:
        rate = settings.DEFAULT_RATE_LIMIT
        limits = [default_limit(rate)] if rate else []
    for limit in limits:
        limit.check(request)

    for permission in _permissions(view):
        await _require(request, view, permission.has_permission(request, view))


async def check_object_access(request, view, obj):
    for permission in _permissions(view):
        await _require(
            request, view, permission.has_object_permission(request, view, obj)
        )
