"""Pytest fixtures for projects. ``rango test`` loads them automatically."""
import pytest
from starlette.testclient import TestClient
from tortoise import Tortoise, connections

from .conf import settings
from .throttling import reset_limits


@pytest.fixture
def client(tmp_path):
    """An HTTP client for the project, with a new, empty SQLite database.

    Your real database is never used.
    """
    from project.asgi import app

    config, overrides = settings.TORTOISE_ORM, {}
    if config:
        overrides["TORTOISE_ORM"] = {**config, "connections": {
            name: f"sqlite://{tmp_path / name}.sqlite3" for name in config["connections"]
        }}

    async def create_tables():
        for connection in connections.all():
            if not str(getattr(connection, "filename", "")).startswith(str(tmp_path)):
                pytest.exit(
                    "The app isn't using the test database. Remove db_config from "
                    "RangoApp() and use the TORTOISE_ORM setting.", returncode=2,
                )
        await Tortoise.generate_schemas()

    reset_limits()
    with settings.override(**overrides), TestClient(app) as test_client:
        if config:
            test_client.portal.call(create_tables)
        yield test_client


@pytest.fixture
def run(client):
    """Call an async function: ``run(Post.all().count)``."""
    return client.portal.call
