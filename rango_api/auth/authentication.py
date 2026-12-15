"""Ways a request can prove who sent it.

``authenticate`` returns ``(user, token)``, or None if its credentials are absent.
"""
from urllib.parse import urlsplit

from starlette.exceptions import HTTPException

from ..conf import settings
from ..permissions import SAFE_METHODS
from .models import AuthToken


def check_same_origin(request):
    """Block other websites from using a visitor's cookie (CSRF).

    Browsers always say where such a request comes from, and scripts cannot fake
    it. A request that doesn't say is refused: non-browser clients should send
    a bearer token instead.
    """
    origin = request.headers.get("origin")
    if origin and origin in settings.CSRF_TRUSTED_ORIGINS:
        return
    site = request.headers.get("sec-fetch-site")
    if site is not None:
        allowed = site == "same-origin"
    else:
        allowed = bool(origin) and urlsplit(origin).netloc == request.headers.get("host")
    if not allowed:
        raise HTTPException(403, detail="Cross-site request refused")


class BearerAuthentication:
    """``Authorization: Bearer <token>``, for scripts, mobile apps and servers."""

    async def authenticate(self, request):
        scheme, _, raw = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer":
            return None
        token = await AuthToken.find(raw.strip())
        if token is None:
            raise HTTPException(
                401, detail="Invalid or expired token",
                headers={"WWW-Authenticate": 'Bearer error="invalid_token"'},
            )
        return token.user, token


class CookieAuthentication:
    """The session cookie, for browsers."""

    async def authenticate(self, request):
        raw = request.cookies.get(settings.SESSION_COOKIE_NAME)
        token = await AuthToken.find(raw) if raw else None
        if token is None:
            return None  # an old cookie must not block public pages
        if request.method not in SAFE_METHODS:
            check_same_origin(request)
        return token.user, token
