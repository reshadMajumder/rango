"""The base user model and login tokens."""
import hashlib
import re
import secrets
import unicodedata
from datetime import datetime, timezone

from tortoise import fields, models
from tortoise.exceptions import ValidationError as ORMValidationError
from tortoise.transactions import in_transaction
from tortoise.validators import RegexValidator

from ..conf import settings
from ..exceptions import ImproperlyConfigured
from .passwords import hash_password, needs_rehash, validate_password, verify_password


def normalize(value: str) -> str:
    """Make look-alike spellings ("Admin", "ａdmin") the same account."""
    return unicodedata.normalize("NFKC", value).strip().lower()


class AbstractUser(models.Model):
    """Extend this in your project, in a model named ``User``."""

    # Serializers refuse to expose these.
    private_fields = ("password_hash",)
    is_authenticated = True

    id = fields.IntField(primary_key=True)
    username = fields.CharField(
        max_length=150, unique=True, validators=[RegexValidator(r"[\w.@+-]+\Z", re.UNICODE)]
    )
    email = fields.CharField(max_length=254, unique=True, null=True)
    password_hash = fields.CharField(max_length=255)
    is_active = fields.BooleanField(default=True)
    is_staff = fields.BooleanField(default=False)
    date_joined = fields.DatetimeField(auto_now_add=True)

    class Meta:
        abstract = True

    def __str__(self):
        return self.username

    async def save(self, *args, **kwargs):
        self.username = normalize(self.username)
        self.email = normalize(self.email) if self.email else None
        await super().save(*args, **kwargs)

    @classmethod
    async def create_user(cls, username: str, password: str, email=None, **extra):
        """Create a user with a checked and hashed password.

        ``extra`` can set any column, including ``is_staff``, so never pass
        unfiltered client data in it.
        """
        validate_password(password, username, email)
        return await cls.create(
            username=username, email=email,
            password_hash=await hash_password(password), **extra,
        )

    async def check_password(self, raw: str) -> bool:
        return await verify_password(raw, self.password_hash)

    async def set_password(self, raw: str, keep_token=None, field: str = "password"):
        """Change the password and log out everywhere except ``keep_token``."""
        validate_password(raw, self.username, self.email, field=field)
        self.password_hash = await hash_password(raw)
        async with in_transaction(self._meta.default_connection):
            await self.save(update_fields=["password_hash"])
            tokens = AuthToken.filter(user_id=self.pk)
            if keep_token is not None:
                tokens = tokens.exclude(id=keep_token.id)
            await tokens.delete()


class AuthToken(models.Model):
    """A login. The token itself is never stored, only its SHA-256 digest."""

    private_fields = ("digest",)

    id = fields.IntField(primary_key=True)
    user = fields.ForeignKeyField("models.User", related_name="auth_tokens")
    digest = fields.CharField(max_length=64, unique=True)
    created_at = fields.DatetimeField(auto_now_add=True)
    expires_at = fields.DatetimeField()

    class Meta:
        table = "auth_tokens"

    @staticmethod
    def _digest(raw: str) -> str:
        # Tokens are 256 random bits, so a fast hash is enough.
        return hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest()

    @classmethod
    async def issue(cls, user) -> tuple:
        """Log a user in. Returns (raw token, AuthToken)."""
        now = datetime.now(timezone.utc)
        await cls.filter(user_id=user.pk, expires_at__lte=now).delete()
        raw = secrets.token_urlsafe(32)
        token = await cls.create(
            user_id=user.pk, digest=cls._digest(raw),
            expires_at=now + settings.AUTH_TOKEN_LIFETIME,
        )
        return raw, token

    @classmethod
    async def find(cls, raw: str):
        """Return the valid token for an active user, with ``.user`` loaded, or None."""
        if cls._meta.app is None:  # rango_api.auth is not installed
            return None
        return await cls.filter(
            digest=cls._digest(raw),
            expires_at__gt=datetime.now(timezone.utc),
            user__is_active=True,
        ).select_related("user").first()


def get_user_model():
    """The project's ``User`` model. Only available once the database is set up."""
    model = AuthToken._meta.fields_map["user"].related_model
    if not isinstance(model, type) or not issubclass(model, AbstractUser):
        raise ImproperlyConfigured(
            'Add "rango_api.auth" to INSTALLED_APPS and define a User model that '
            "extends rango_api.auth.models.AbstractUser"
        )
    return model


async def authenticate(username: str, password: str):
    """Return the active user with these credentials, or None."""
    try:
        user = await get_user_model().filter(username=normalize(username)).first()
    except ORMValidationError:  # not a possible username
        user = None
    if not await verify_password(password, user and user.password_hash):
        return None
    if not user.is_active:
        return None
    if needs_rehash(user.password_hash):
        user.password_hash = await hash_password(password)
        await user.save(update_fields=["password_hash"])
    return user
