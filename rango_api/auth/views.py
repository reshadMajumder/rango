"""Login, logout, current user and password change."""
from pydantic import BaseModel, ConfigDict
from pydantic import ValidationError as PydanticValidationError
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse

from ..conf import settings
from ..exceptions import ValidationError
from ..generics import read_json
from ..openapi import describe
from ..permissions import AllowAny, IsAuthenticated
from ..serializers import error_messages
from ..throttling import RateLimit
from .authentication import check_same_origin
from .models import AuthToken, authenticate

# Every endpoint that checks a password shares this, so switching doesn't help.
password_attempts = RateLimit("10/minute")


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str
    password: str


class PasswordChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    current_password: str
    new_password: str


async def _read(request, schema):
    try:
        return schema.model_validate(await read_json(request))
    except PydanticValidationError as exc:
        raise ValidationError(error_messages(exc))


def _private(content, **options) -> JSONResponse:
    return JSONResponse(content, headers={"Cache-Control": "no-store"}, **options)


def user_info(user) -> dict:
    return {
        "id": user.pk, "username": user.username,
        "email": user.email, "is_staff": user.is_staff,
    }


def cookie_is_secure() -> bool:
    secure = settings.SESSION_COOKIE_SECURE
    return not settings.DEBUG if secure is None else secure


def set_session_cookie(response, raw: str):
    response.set_cookie(
        settings.SESSION_COOKIE_NAME, raw,
        max_age=int(settings.AUTH_TOKEN_LIFETIME.total_seconds()),
        httponly=True, samesite="lax", secure=cookie_is_secure(),
    )


class _PasswordLogin:
    permission_classes = [AllowAny]
    authentication_classes = []  # an expired token must not block logging in again
    throttles = [password_attempts]

    async def login(self, request):
        data = await _read(request, Credentials)
        user = await authenticate(data.username, data.password)
        if user is None:
            # One message for every cause, so it doesn't reveal which accounts exist.
            raise HTTPException(401, detail="Incorrect username or password")
        return user


class TokenView(_PasswordLogin):
    """Returns a bearer token, for clients that aren't browsers."""

    @describe(request=Credentials)
    async def post(self, request):
        raw, token = await AuthToken.issue(await self.login(request))
        return _private({
            "token": raw,
            "token_type": "Bearer",
            "expires_at": token.expires_at.isoformat(),
        })


class LoginView(_PasswordLogin):
    """Sets a session cookie that scripts cannot read, for browsers."""

    @describe(request=Credentials)
    async def post(self, request):
        check_same_origin(request)
        user = await self.login(request)
        raw, _ = await AuthToken.issue(user)
        response = _private(user_info(user))
        set_session_cookie(response, raw)
        return response


class LogoutView:
    """Ends the login that this request used."""

    permission_classes = [AllowAny]

    async def post(self, request):
        if request.auth is not None:
            await request.auth.delete()
        response = _private({"detail": "Logged out"})
        response.delete_cookie(settings.SESSION_COOKIE_NAME, httponly=True, samesite="lax")
        return response


class CurrentUserView:
    permission_classes = [IsAuthenticated]

    async def get(self, request):
        return _private(user_info(request.user))


class PasswordView:
    """Changes the password and logs out every other device."""

    permission_classes = [IsAuthenticated]
    throttles = [password_attempts]

    @describe(request=PasswordChange)
    async def post(self, request):
        data = await _read(request, PasswordChange)
        if not await request.user.check_password(data.current_password):
            raise ValidationError({"current_password": "Incorrect password."})
        await request.user.set_password(
            data.new_password, keep_token=request.auth, field="new_password"
        )
        return _private({"detail": "Password changed"})
