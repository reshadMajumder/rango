"""Database startup and shutdown."""
import logging

from tortoise import Tortoise, connections

from .conf import settings
from .exceptions import ImproperlyConfigured

logger = logging.getLogger(__name__)


def get_db_config() -> dict:
    """The ``TORTOISE_ORM`` setting."""
    if not settings.TORTOISE_ORM:
        raise ImproperlyConfigured(
            "No TORTOISE_ORM setting found. Run from the project folder, set "
            "RANGO_SETTINGS_MODULE, or pass db_config to RangoApp."
        )
    return settings.TORTOISE_ORM


async def init_db(config=None):
    """Initialise the ORM and check that every database answers.

    Tables are not created: use migrations for that.
    """
    # Requests run in different tasks from startup, so the ORM state must be shared.
    await Tortoise.init(config=config or get_db_config(), _enable_global_fallback=True)
    # Tortoise connects lazily, which would let the app start without a database.
    for connection in connections.all():
        await connection.execute_query("SELECT 1")
    logger.info("Database ready")


async def close_db():
    """Close all database connections."""
    await Tortoise.close_connections()
