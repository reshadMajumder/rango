"""Password hashing with Argon2id."""
import asyncio
from concurrent.futures import ThreadPoolExecutor

from ..conf import settings
from ..exceptions import ImproperlyConfigured, ValidationError

try:
    from argon2 import PasswordHasher
    from argon2.exceptions import InvalidHashError, VerificationError
except ImportError as exc:
    raise ImproperlyConfigured(
        'Users need an extra package. Run: pip install "rango-api[users]"'
    ) from exc

MAX_LENGTH = 1024

_hasher = PasswordHasher()
# Each hash uses 64 MiB, so a burst of logins must not run them all at once.
_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="rango-password")
# Checked when a user doesn't exist, so that the response time doesn't reveal it.
_UNUSABLE = _hasher.hash("no such user")


def _in_pool(function, *args):
    return asyncio.get_running_loop().run_in_executor(_pool, function, *args)


async def hash_password(raw: str) -> str:
    return await _in_pool(_hasher.hash, raw)


def _verify(stored: str, raw: str) -> bool:
    try:
        return _hasher.verify(stored, raw)
    except (VerificationError, InvalidHashError):
        return False


async def verify_password(raw: str, stored: str | None) -> bool:
    """Check a password. ``stored`` is None when there is no such user."""
    if len(raw) > MAX_LENGTH:
        return False
    matches = await _in_pool(_verify, stored or _UNUSABLE, raw)
    return matches and stored is not None


def needs_rehash(stored: str) -> bool:
    return _hasher.check_needs_rehash(stored)


def validate_password(raw: str, *personal, field: str = "password"):
    """Raise ValidationError if a new password is too weak."""
    minimum = settings.PASSWORD_MIN_LENGTH
    if len(raw) < minimum:
        message = f"Use at least {minimum} characters."
    elif len(raw) > MAX_LENGTH:
        message = f"Use at most {MAX_LENGTH} characters."
    elif raw.lower() in {str(value).lower() for value in personal if value}:
        message = "The password must not be the same as the username or email."
    elif len(set(raw)) < 4:
        message = "Use a less repetitive password."
    else:
        return
    raise ValidationError({field: message})
