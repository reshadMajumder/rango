"""Middleware."""
from starlette.datastructures import MutableHeaders
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .conf import settings
from .exceptions import ImproperlyConfigured

# Used when ALLOWED_HOSTS is empty. "testserver" is Starlette's TestClient.
LOCAL_HOSTS = ["localhost", "127.0.0.1", "::1", "[::1]", "testserver"]


class SimpleCORSMiddleware(CORSMiddleware):
    """Starlette's CORS middleware, open to every origin unless told otherwise.

    Projects normally use the CORS_ALLOWED_ORIGINS setting instead.
    """

    def __init__(self, app, allow_origins=("*",), allow_methods=("*",),
                 allow_headers=("*",), **options):
        super().__init__(
            app, allow_origins=allow_origins, allow_methods=allow_methods,
            allow_headers=allow_headers, **options,
        )


class SecurityHeadersMiddleware:
    """Adds protective headers, unless the response already sets them."""

    def __init__(self, app, hsts_seconds: int = 0):
        self.app = app
        self.headers = {
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "same-origin",
            "Cross-Origin-Opener-Policy": "same-origin",
        }
        if hsts_seconds:
            self.headers["Strict-Transport-Security"] = f"max-age={hsts_seconds}"

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in self.headers.items():
                    headers.setdefault(name, value)
            await send(message)

        await self.app(scope, receive, send_with_headers)


def security_middleware() -> list:
    """The middleware every app starts with, from the project settings."""
    stack = [Middleware(SecurityHeadersMiddleware, hsts_seconds=settings.HSTS_SECONDS)]
    if settings.CORS_ALLOWED_ORIGINS:
        if settings.CORS_ALLOW_CREDENTIALS and "*" in settings.CORS_ALLOWED_ORIGINS:
            raise ImproperlyConfigured(
                'CORS_ALLOW_CREDENTIALS cannot be used with "*" in CORS_ALLOWED_ORIGINS: '
                "every website could act as your logged-in users"
            )
        stack.append(Middleware(
            SimpleCORSMiddleware, allow_origins=settings.CORS_ALLOWED_ORIGINS,
            allow_credentials=settings.CORS_ALLOW_CREDENTIALS,
        ))
    stack.append(Middleware(
        TrustedHostMiddleware, allowed_hosts=settings.ALLOWED_HOSTS or LOCAL_HOSTS,
        www_redirect=False,
    ))
    return stack
