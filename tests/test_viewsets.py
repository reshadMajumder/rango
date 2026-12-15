"""ModelViewSet, actions, filters and ordering."""
import pytest
from starlette.responses import JSONResponse
from starlette.testclient import TestClient
from tortoise import Tortoise

from rango_api import (
    AllowAny,
    BasePermission,
    ImproperlyConfigured,
    ModelViewSet,
    RangoApp,
    ReadOnly,
    Router,
    action,
)
from tests.conftest import NoteSerializer, UserSerializer
from tests.models import Note, Tag, User


class Nobody(BasePermission):
    async def has_permission(self, request, view):
        return False


class Pinnable(BasePermission):
    async def has_permission(self, request, view):
        return True

    async def has_object_permission(self, request, view, obj):
        return obj.text != "locked"


class NoteViewSet(ModelViewSet):
    model = Note
    serializer_class = NoteSerializer
    search_fields = ["text", "tags__label"]
    filter_fields = [
        "owner", "owner__name__icontains", "pinned", "color", "color__in", "price__gte",
        "price__isnull", "tags", "tags__in", "tags__label", "created_at__gte", "id__not",
    ]
    ordering_fields = ["text", "price", "owner__name"]
    page_size = 50

    def get_queryset(self, request):
        return Note.filter(text__not="hidden")

    @action(detail=False, methods=["GET"])
    async def popular(self, request):
        return JSONResponse({"popular": True})

    @action(detail=True, permission_classes=[Pinnable])
    async def pin(self, request, id):
        note = await self.get_object_or_404(request, id)
        note.pinned = True
        await note.save()
        return JSONResponse({"pinned": note.pinned})

    @action(detail=True, path="secret-report", permission_classes=[Nobody])
    async def report(self, request, id):
        raise AssertionError("must not run")


class UserReadOnly(ModelViewSet):
    model = User
    serializer_class = UserSerializer
    http_methods = ["GET"]
    ordering = ["-name"]


@pytest.fixture
def api(db_config):
    router = Router()
    router.register("/notes", NoteViewSet)
    router.register("/people", UserReadOnly)
    app = RangoApp(db_config=db_config)
    app.include_router(router, prefix="/v1")
    with TestClient(app, raise_server_exceptions=False) as client:
        client.portal.call(Tortoise.generate_schemas)

        async def fill():
            ann, bob = await User.create(name="ann"), await User.create(name="bob")
            red, big = await Tag.create(label="red"), await Tag.create(label="big")
            a = await Note.create(text="a", owner=bob, price="5.00")
            b = await Note.create(text="b", owner=ann, price="9.50", color="blue")
            await Note.create(text="c", owner=ann, pinned=True)
            await Note.create(text="hidden", owner=ann)
            await a.tags.add(red, big)
            await b.tags.add(big)

        client.portal.call(fill)
        yield client


def texts(api, query=""):
    response = api.get(f"/v1/notes?{query}")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["count"] == len(body["results"])
    return "".join(row["text"] for row in body["results"])


def test_crud(api):
    made = api.post("/v1/notes", json={"text": "new", "owner": 1})
    assert made.status_code == 201, made.text
    url = f"/v1/notes/{made.json()['id']}"
    assert api.get(url).json()["text"] == "new"
    assert api.get(url + "/").status_code == 200
    assert api.put(url, json={"text": "put", "owner": 2}).json()["owner"]["id"] == 2
    assert api.patch(url, json={"pinned": True}).json()["pinned"] is True
    assert api.delete(url).status_code == 200
    assert api.get(url).status_code == 404
    assert api.post(url).status_code == 405


def test_read_only(api):
    assert api.get("/v1/people").status_code == api.get("/v1/people/1").status_code == 200
    assert api.post("/v1/people", json={"name": "x"}).status_code == 405
    assert api.delete("/v1/people/1").status_code == 405


def test_actions(api):
    assert api.get("/v1/notes/popular").json() == {"popular": True}
    assert api.post("/v1/notes/1/pin").json() == {"pinned": True}
    assert api.get("/v1/notes/1/pin").status_code == 405
    assert api.post("/v1/notes/4/pin").status_code == 404  # outside get_queryset
    assert api.post("/v1/notes/1/secret-report").status_code in (401, 403)
    api.patch("/v1/notes/2", json={"text": "locked"})
    assert api.post("/v1/notes/2/pin").status_code in (401, 403)
    assert api.patch("/v1/notes/2", json={"text": "b"}).status_code == 200
    assert api.app.url_path_for("notes-pin", id=3) == "/v1/notes/3/pin"


@pytest.mark.parametrize("query, expected", [
    ("", "abc"),
    ("owner=1", "bc"),
    ("owner__name__icontains=BO", "a"),
    ("pinned=true", "c"),
    ("color=blue", "b"),
    ("color__in=blue,red", "abc"),
    ("price__gte=9.5", "b"),
    ("price__isnull=true", "c"),
    ("tags=2", "ab"),
    ("tags__in=1,2", "ab"),  # not "aab"
    ("tags__label=red", "a"),
    ("search=big", "ab"),
    ("search=B", "ab"),
    ("id__not=1", "bc"),
    ("owner=1&pinned=false", "b"),
    ("created_at__gte=2020-01-01", "abc"),
    ("created_at__gte=2020-01-01T00:00:00%2B05:00", "abc"),
    ("ordering=-text", "cba"),
    ("ordering=owner__name,-text", "cba"),
    ("ordering=price&price__isnull=false", "ab"),
    ("search=" + "' OR 1=1 --", ""),
    ("something=else", "abc"),
])
def test_filters_and_ordering(api, query, expected):
    assert texts(api, query) == expected


@pytest.mark.parametrize("query", [
    "owner=x", "owner=", f"owner={10**30}", "pinned=maybe", "color=green",
    "color__in=blue,nope", "price__gte=NaN", "price__gte=x", "ordering=id",
    "ordering=text,", "ordering=--text", "ordering=owner__password_hash",
    "tags__in=" + ",".join("1" * 101), "search=%00", "tags__label=%00",
    "owner__name__icontains=%00", "created_at__gte=9999-12-31T23:59:59-05:00",
    "created_at__gte=soon",
])
def test_bad_queries_are_400(api, query):
    response = api.get(f"/v1/notes?{query}")
    assert response.status_code == 400, response.text


def test_default_ordering_and_stable_pages(api):
    assert [u["name"] for u in api.get("/v1/people").json()["results"]] == ["bob", "ann"]
    assert api.get("/v1/people?ordering=name").status_code == 400
    seen = [
        api.get(f"/v1/notes?ordering=-owner__name&page_size=1&page={n}").json()["results"][0]["text"]
        for n in (1, 2, 3)
    ]
    assert seen == ["a", "b", "c"]


def test_nul_characters_are_400(api):
    for body in ('{"text": "a\\u0000b", "owner": 1}', '{"text": "\\\\\\u0000", "owner": 1}'):
        assert api.post("/v1/notes", content=body).status_code == 400
    fine = api.post("/v1/notes", content='{"text": "\\\\u0000", "owner": 1}')
    assert fine.status_code == 201 and fine.json()["text"] == "\\u0000"
    assert api.get("/v1/notes/%00").status_code == 404


def test_private_and_wrong_names_are_refused(api):
    from rango_api.filters import find_column, ordering_key

    User.private_fields = ("password_hash",)
    try:
        for path in ("password_hash", "password_hash__startswith"):
            with pytest.raises(ImproperlyConfigured, match="private"):
                find_column(User, path)
        with pytest.raises(ImproperlyConfigured, match="private"):
            find_column(Note, "owner__password_hash__startswith")
    finally:
        del User.private_fields
    for path in ("nope", "text__nope", "owner__nope", "text__icontains__gte"):
        with pytest.raises(ImproperlyConfigured):
            find_column(Note, path)
    with pytest.raises(ImproperlyConfigured):
        ordering_key(Note, "tags")


def test_empty_permissions_on_an_action_are_refused():
    class Bad(ModelViewSet):
        model = User
        serializer_class = UserSerializer

        @action(detail=False, permission_classes=[])
        async def oops(self, request):
            pass

    with pytest.raises(ImproperlyConfigured):
        Router().register("/bad", Bad)
    with pytest.raises(ImproperlyConfigured):
        action(lambda self: None)


def test_viewset_permissions_apply_to_every_url(db_config):
    class Locked(NoteViewSet):
        permission_classes = [ReadOnly]

    app, router = RangoApp(db_config=db_config), Router()
    router.register("/notes", Locked)
    app.include_router(router)
    with TestClient(app) as client:
        client.portal.call(Tortoise.generate_schemas)
        assert client.get("/notes").status_code == 200
        assert client.get("/notes/popular").status_code == 200
        for method, url in (("POST", "/notes"), ("PUT", "/notes/1"), ("DELETE", "/notes/1")):
            assert client.request(method, url, json={}).status_code == 403
    assert Locked.permission_classes != [AllowAny]
