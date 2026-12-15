"""CRUD behaviour and input validation."""
import uuid

import pytest

from tests.models import Note, Profile, Tag


def test_crud(client, alice):
    made = client.post("/notes", json={"text": "a", "owner_id": alice})
    assert made.status_code == 201
    url = f"/notes/{made.json()['id']}"
    assert made.json()["owner"]["id"] == alice
    assert client.put(url, json={"text": "b", "owner": {"id": alice}}).json()["text"] == "b"
    patched = client.patch(url, json={"pinned": True}).json()
    assert patched["text"] == "b" and patched["pinned"] is True
    assert client.delete(url).status_code == 200
    assert client.get(url).status_code == 404


def test_response_can_be_sent_back(client, note):
    body = client.get(f"/notes/{note}").json()
    body["text"] = "edited"
    response = client.put(f"/notes/{note}", json=body)
    assert response.status_code == 200, response.text
    assert response.json()["text"] == "edited"


@pytest.mark.parametrize(
    "body, field",
    [
        ({}, "text"),
        ({"text": "x" * 51}, "text"),
        ({"text": {"a": 1}}, "text"),
        ({"text": None}, "text"),
        ({"text": "a", "pinned": "banana"}, "pinned"),
        ({"text": "a", "color": "green"}, "color"),
        ({"text": "a", "price": "12345.678"}, "price"),
        ({"text": "a", "owner": 4040}, "owner"),
        ({"text": "a", "owner": "abc"}, "owner"),
        ({"text": "a", "owner": 10**30}, "owner"),
        ({"text": "a", "owner": None}, "owner"),
        ({"text": "a", "tags": [4040]}, "tags"),
        ({"text": "a", "tags": "nope"}, "tags"),
        ({"text": "a", "nope": 1}, "nope"),
    ],
)
def test_bad_fields_are_400(client, run, alice, body, field):
    response = client.post("/notes", json={"owner": alice, **body})
    assert response.status_code == 400, response.text
    assert field in response.json()["errors"]
    assert run(Note.all().count) == 0


def test_both_foreign_key_spellings_is_an_error(client, alice, bob):
    response = client.post("/notes", json={"text": "a", "owner": alice, "owner_id": bob})
    assert response.status_code == 400 and "owner" in response.json()["errors"]


@pytest.mark.parametrize(
    "content", ["{bad", "[1]", "3", "null", "", b"\xff", "[" * 200_000, '{"text": "\\ud800"}', '{"price": NaN}']
)
def test_bad_bodies_are_400(client, content):
    response = client.post("/notes", content=content)
    assert response.status_code == 400
    assert "detail" in response.json()


def test_duplicate_is_409(client, alice, bob):
    assert client.post("/users", json={"name": "alice"}).status_code == 409
    response = client.patch(f"/users/{bob}", json={"name": "alice"})
    assert response.status_code == 409
    assert "UNIQUE" not in response.text


def test_protected_delete_is_409(client, alice):
    assert client.post("/profiles", json={"user": alice}).status_code == 201
    assert client.delete(f"/users/{alice}").status_code == 409


@pytest.mark.parametrize("query", ["page=abc", "page=0", "page=-1", "page_size=-1",
                                   "page_size=x", f"page={10**30}"])
def test_bad_pagination_is_400(client, query):
    assert client.get(f"/notes?{query}").status_code == 400


def test_count_is_the_total(client, alice):
    for i in range(3):
        client.post("/notes", json={"text": str(i), "owner": alice})
    first, second = (client.get(f"/notes?page={p}").json() for p in (1, 2))
    assert (first["count"], len(first["results"])) == (3, 2)
    assert (second["count"], len(second["results"])) == (3, 1)


@pytest.mark.parametrize("bad_id", ["abc", "0", "-1", str(10**30), "²"])
def test_bad_id_is_404(client, bad_id):
    assert client.get(f"/users/{bad_id}").status_code == 404


def test_relations_load_without_select_related(client, run, note):
    item = client.get("/notes").json()["results"][0]
    assert item["owner"]["id"] and item["tags"] == []
    assert len(client.get("/users").json()["results"][0]["notes"]) == 1


def test_many_to_many(client, run, note):
    async def make():
        return [(await Tag.create(label=label)).id for label in ("a", "b")]

    tags = run(make)
    url = f"/notes/{note}"
    body = client.patch(url, json={"tags": tags}).json()
    assert [t["label"] for t in body["tags"]] == ["a", "b"]
    assert client.patch(url, json={"tags": [tags[0], 4040]}).status_code == 400
    assert len(client.patch(url, json={"text": "z"}).json()["tags"]) == 2
    assert client.patch(url, json={"tags": []}).json()["tags"] == []


def test_failed_many_to_many_write_rolls_back(client, run, alice, monkeypatch):
    from tortoise.fields.relational import ManyToManyRelation

    tag = run(lambda: Tag.create(label="a")).id

    async def boom(self, *a, **k):
        raise RuntimeError

    monkeypatch.setattr(ManyToManyRelation, "add", boom)
    response = client.post("/notes", json={"text": "a", "owner": alice, "tags": [tag]})
    assert response.status_code == 500
    assert run(Note.all().count) == 0


def test_uuid_key_one_to_one_and_json(client, run, alice):
    made = client.post("/profiles", json={"user_id": alice, "meta": {"a": [1]}})
    assert made.status_code == 201, made.text
    body = made.json()
    assert uuid.UUID(body["id"]) and body["user_id"] == alice and body["meta"] == {"a": [1]}
    assert client.get(f"/profiles/{body['id']}").json() == body
    assert client.get("/profiles/not-a-uuid").status_code == 404
    assert client.post("/profiles", json={"user": 4040}).status_code == 400


def test_field_merely_ending_in_id(client, note):
    body = client.patch(f"/notes/{note}", json={"external_id": "x-1", "price": "1.50"}).json()
    assert body["external_id"] == "x-1" and body["price"] == "1.50" and body["color"] == "red"


def test_emoji_escapes_still_work(client, note):
    response = client.patch(f"/notes/{note}", content='{"text": "\\ud83d\\ude00"}')
    assert response.json()["text"] == "\U0001f600"


def test_long_search_is_not_an_error(client, note):
    assert client.get("/notes", params={"search": "x" * 500}).json()["count"] == 0
