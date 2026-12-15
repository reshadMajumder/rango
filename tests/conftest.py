import asyncio
import os
import sys
from urllib.parse import urlsplit

import pytest
from starlette.testclient import TestClient
from tortoise import Tortoise

from rango_api import (
    AllowAny,
    ListCreateView,
    ModelSerializer,
    RangoApp,
    RetrieveUpdateDeleteView,
    Router,
    settings,
)
from tests.models import Note, Profile, Tag, User

DETAIL = ["GET", "PUT", "PATCH", "DELETE"]


class UserSerializer(ModelSerializer):
    class Meta:
        model = User
        fields = ["id", "name", "notes"]


class SignupSerializer(ModelSerializer):
    class Meta:
        model = User
        fields = ["id", "name", "password_hash", "is_admin"]
        read_only_fields = ["is_admin"]
        write_only_fields = ["password_hash"]


class TagSerializer(ModelSerializer):
    class Meta:
        model = Tag
        fields = ["id", "label"]


class NoteSerializer(ModelSerializer):
    class Meta:
        model = Note
        fields = [
            "id", "text", "pinned", "color", "external_id", "price",
            "created_at", "owner", "tags",
        ]
        nested_serializers = {"Tag": TagSerializer}


class OwnedNoteSerializer(ModelSerializer):
    class Meta:
        model = Note
        fields = ["id", "text", "owner"]
        read_only_fields = ["owner"]


class ProfileSerializer(ModelSerializer):
    class Meta:
        model = Profile
        fields = ["id", "user_id", "meta"]


class UserList(ListCreateView):
    model = User
    serializer_class = UserSerializer


class UserDetail(RetrieveUpdateDeleteView):
    model = User
    serializer_class = UserSerializer


class SignupList(ListCreateView):
    model = User
    serializer_class = SignupSerializer


class NoteList(ListCreateView):
    model = Note
    serializer_class = NoteSerializer
    search_fields = ["text"]
    page_size = 2
    max_page_size = 3


class NoteDetail(RetrieveUpdateDeleteView):
    model = Note
    serializer_class = NoteSerializer


def current_user(request):
    return int(request.headers["x-user"])


class OwnedNoteList(ListCreateView):
    model = Note
    serializer_class = OwnedNoteSerializer

    def get_queryset(self, request):
        return Note.filter(owner_id=current_user(request))

    async def before_save(self, request, validated_data, obj=None):
        validated_data["owner_id"] = current_user(request)
        return validated_data


class OwnedNoteDetail(RetrieveUpdateDeleteView):
    """Restricts access through get_queryset."""

    model = Note
    serializer_class = OwnedNoteSerializer

    def get_queryset(self, request):
        return Note.filter(owner_id=current_user(request))


class OwnedNoteDetailViaGetObject(RetrieveUpdateDeleteView):
    """Restricts access through get_object."""

    model = Note
    serializer_class = OwnedNoteSerializer

    async def get_object(self, request, id):
        return await Note.filter(id=id, owner_id=current_user(request)).first()


class ProfileList(ListCreateView):
    model = Profile
    serializer_class = ProfileSerializer


class ProfileDetail(RetrieveUpdateDeleteView):
    model = Profile
    serializer_class = ProfileSerializer


def build_router():
    router = Router()
    router.add("/users", UserList, ["GET", "POST"])
    router.add("/users/{id}", UserDetail, DETAIL)
    router.add("/signup", SignupList, ["GET", "POST"])
    router.add("/notes", NoteList, ["GET", "POST"])
    router.add("/notes/{id}", NoteDetail, DETAIL)
    router.add("/mine", OwnedNoteList, ["GET", "POST"])
    router.add("/mine/{id}", OwnedNoteDetail, DETAIL)
    router.add("/mine2/{id}", OwnedNoteDetailViaGetObject, DETAIL)
    router.add("/profiles", ProfileList, ["GET", "POST"])
    router.add("/profiles/{id}", ProfileDetail, DETAIL)
    return router


@pytest.fixture(autouse=True)
def public_by_default(request, monkeypatch):
    """Only the login and admin tests run with the real, login-required default."""
    if request.module.__name__.endswith(("test_auth", "test_admin")):
        yield
    else:
        # Those tests load the user models, which makes the defaults stricter.
        monkeypatch.delitem(sys.modules, "rango_api.auth.models", raising=False)
        with settings.override(DEFAULT_PERMISSION_CLASSES=[AllowAny]):
            yield


async def _empty_postgres(url):
    import asyncpg

    connection = await asyncpg.connect(url)
    try:
        await connection.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
    finally:
        await connection.close()


@pytest.fixture
def db_url(tmp_path):
    """An empty database: SQLite, or Postgres if RANGO_TEST_DATABASE_URL is set."""
    url = os.environ.get("RANGO_TEST_DATABASE_URL")
    if not url:
        return f"sqlite://{tmp_path / 'test.sqlite3'}"
    if not urlsplit(url).path.startswith("/test"):
        pytest.exit("RANGO_TEST_DATABASE_URL is erased by the tests, so the "
                    "database name must start with 'test'", returncode=2)
    asyncio.run(_empty_postgres(url))
    return url


@pytest.fixture
def db_config(db_url):
    return {
        "connections": {"default": db_url},
        "apps": {
            "models": {"models": ["tests.models"], "default_connection": "default"}
        },
    }


@pytest.fixture
def client(db_config):
    app = RangoApp(db_config=db_config)
    app.include_router(build_router())
    with TestClient(app, raise_server_exceptions=False) as test_client:
        test_client.portal.call(Tortoise.generate_schemas)
        yield test_client


@pytest.fixture
def run(client):
    """Run an async callable on the app's event loop."""
    return client.portal.call


@pytest.fixture
def alice(client):
    return client.post("/users", json={"name": "alice"}).json()["id"]


@pytest.fixture
def bob(client):
    return client.post("/users", json={"name": "bob"}).json()["id"]


@pytest.fixture
def note(client, alice):
    response = client.post("/notes", json={"text": "hello", "owner": alice})
    assert response.status_code == 201, response.text
    return response.json()["id"]
