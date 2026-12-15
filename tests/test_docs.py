"""The OpenAPI description, the docs page and "rango check"."""
import re

import pytest
from starlette.responses import JSONResponse
from starlette.testclient import TestClient
from tortoise import Tortoise

from rango_api import AllowAny, ModelSerializer, ModelViewSet, RangoApp, Router, settings
from rango_api.docs import router as docs_router
from rango_api.openapi import build_schema, describe
from tests.conftest import NoteSerializer, ProfileSerializer, build_router
from tests.models import Note, User
from tests.test_viewsets import NoteViewSet


class CircularUser(ModelSerializer):
    class Meta:
        model = User
        fields = ["id", "notes"]


class CircularNote(ModelSerializer):
    class Meta:
        model = Note
        fields = ["id", "owner"]
        nested_serializers = {"User": CircularUser}


CircularUser.Meta.nested_serializers = {"Note": CircularNote}


class Circle(ModelViewSet):
    model = User
    serializer_class = CircularUser


class Report:
    """Makes a report."""

    permission_classes = [AllowAny]

    @describe(request=ProfileSerializer, response=NoteSerializer, status=202, summary="Make it")
    async def post(self, request, number: int):
        return JSONResponse({}, 202)


@pytest.fixture
def docs(db_config):
    app, router = RangoApp(db_config=db_config), Router()
    router.include(build_router())
    router.register("/sets", NoteViewSet)
    router.register("/circle", Circle)
    router.add("/reports/{number}", Report, ["POST"])
    router.include(docs_router, prefix="/docs")
    app.include_router(router)
    with TestClient(app) as client:
        client.portal.call(Tortoise.generate_schemas)
        yield client


@pytest.fixture
def schema(docs):
    response = docs.get("/docs/openapi.json")
    assert response.status_code == 200
    return response.json()


def test_every_reference_exists_and_ids_are_unique(schema):
    used = set(re.findall(r"#/components/schemas/([^'\"]+)", str(schema)))
    assert used <= set(schema["components"]["schemas"])
    ids = [o["operationId"] for p in schema["paths"].values() for o in p.values()]
    assert len(ids) == len(set(ids)) > 30
    assert not any("docs" in path or path.endswith("/") for path in schema["paths"])


def test_input_and_output(schema):
    parts = schema["components"]["schemas"]
    create = parts["NoteCreate"]
    assert set(create["required"]) == {"text", "owner"}
    assert create["properties"]["text"]["maxLength"] == 50
    assert "id" not in create["properties"] and "created_at" not in create["properties"]
    assert "required" not in parts["NotePatch"]
    for name in ("NoteCreate", "NotePatch"):
        assert "default" not in parts[name]["properties"]["pinned"]
    note = parts["Note"]["properties"]
    assert note["id"]["type"] == "integer"
    assert note["tags"]["type"] == "array"
    assert {"type": "null"} in note["external_id"]["anyOf"]
    assert "password_hash" in parts["SignupCreate"]["properties"]
    assert "password_hash" not in parts["Signup"]["properties"]


def test_described_output_matches_real_output(docs, schema):
    """Check real responses against the published schema."""
    parts = schema["components"]["schemas"]

    def matches(value, wanted):
        if "$ref" in wanted:
            wanted = parts[wanted["$ref"].rpartition("/")[2]]
        if "anyOf" in wanted:
            return any(matches(value, option) for option in wanted["anyOf"])
        if "enum" in wanted and value not in wanted["enum"]:
            return False
        kind = {"integer": int, "string": str, "object": dict, "array": list,
                "boolean": bool, "null": type(None)}.get(wanted.get("type"), object)
        if not isinstance(value, kind):
            return False
        if isinstance(value, list):
            return all(matches(item, wanted["items"]) for item in value)
        if isinstance(value, dict) and "properties" in wanted:
            return set(wanted.get("required", ())) <= set(value) and all(
                matches(value[name], wanted["properties"][name]) for name in value
            )
        return True

    docs.post("/users", json={"name": "ann"})
    docs.portal.call(_tag)
    docs.post("/notes", json={"text": "a", "owner": 1, "price": "1.50", "tags": [1]})
    docs.post("/profiles", json={"user": 1, "meta": {"a": [1]}})
    docs.post("/notes", json={"text": "b", "owner": 1})
    for path in ("/notes", "/users", "/profiles", "/sets", "/circle", "/signup"):
        answer = docs.get(path).json()
        shape = schema["paths"][path]["get"]["responses"]["200"]["content"]
        assert answer["results"]
        assert matches(answer, shape["application/json"]["schema"]), path


async def _tag():
    from tests.models import Tag

    await Tag.create(label="x")


def test_parameters(schema):
    listing = {p["name"]: p for p in schema["paths"]["/sets"]["get"]["parameters"]}
    assert listing["pinned"]["schema"]["type"] == "boolean"
    assert listing["owner"]["schema"]["type"] == "integer"
    assert {"page", "page_size", "search", "ordering", "tags__in"} <= set(listing)
    assert "search" not in {p["name"] for p in schema["paths"]["/users"]["get"]["parameters"]}
    detail = schema["paths"]["/sets/{id}"]["get"]["parameters"]
    assert [p["name"] for p in detail] == ["id"]
    assert schema["paths"]["/profiles/{id}"]["get"]["parameters"][0]["schema"]["format"] == "uuid"


def test_custom_view(schema):
    report = schema["paths"]["/reports/{number}"]["post"]
    assert report["summary"] == "Make it" and report["description"] == "Makes a report."
    assert "202" in report["responses"]
    assert report["parameters"][0]["schema"] == {"type": "integer"}
    assert report["requestBody"]["content"]["application/json"]["schema"]["$ref"].endswith("ProfileCreate")


def test_page(docs):
    page = docs.get("/docs")
    assert page.status_code == 200
    policy = page.headers["content-security-policy"]
    nonce = re.search(r"'nonce-([^']+)'", policy).group(1)
    assert f'nonce="{nonce}"' in page.text and "unsafe-inline' " not in policy.split("style-src")[0]
    assert page.text.count("integrity=") == 2
    assert nonce not in docs.get("/docs").text


def test_docs_are_for_admins_when_the_project_has_users(docs):
    with settings.override(INSTALLED_APPS=["rango_api.auth"]):
        with settings.override(DEFAULT_AUTHENTICATION_CLASSES=[]):
            for path in ("/docs/", "/docs/openapi.json"):
                assert docs.get(path).status_code in (401, 403)
            with settings.override(DEBUG=True):
                assert docs.get("/docs/").status_code == 200


def test_same_name_in_two_apps(docs):
    def make(fields):
        meta = type("Meta", (), {"model": User, "fields": fields})
        return type("SameSerializer", (ModelSerializer,), {"Meta": meta})

    app, router = RangoApp(use_db=False), Router()
    for path, fields in (("/a", ["id"]), ("/b", ["id", "name"])):
        router.register(path, type("V", (ModelViewSet,), {
            "model": User, "serializer_class": make(fields), "http_methods": ["GET"],
        }))
    app.include_router(router)
    parts = build_schema(app)["components"]["schemas"]
    assert list(parts["Same"]["properties"]) == ["id"]
    assert list(parts["Same2"]["properties"]) == ["id", "name"]


