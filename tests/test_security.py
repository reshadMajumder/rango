"""Access control and data exposure."""
import logging

import pytest

from rango_api import ImproperlyConfigured, ModelSerializer
from tests.models import Note, User


@pytest.mark.parametrize("base", ["/mine", "/mine2"])
@pytest.mark.parametrize("method", ["get", "put", "patch", "delete"])
def test_other_users_records_are_unreachable(client, run, note, bob, base, method):
    kwargs = {} if method in ("get", "delete") else {"json": {"text": "pwned"}}
    response = getattr(client, method)(
        f"{base}/{note}", headers={"x-user": str(bob)}, **kwargs
    )
    assert response.status_code == 404
    stored = run(lambda: Note.get(id=note).values("text", "owner_id"))
    assert stored["text"] == "hello" and stored["owner_id"] != bob


def test_owner_can_still_edit(client, note, alice):
    response = client.patch(
        f"/mine/{note}", headers={"x-user": str(alice)}, json={"text": "mine"}
    )
    assert response.status_code == 200 and response.json()["text"] == "mine"


def test_before_save_sets_owner_and_client_cannot(client, run, alice, bob):
    response = client.post(
        "/mine", headers={"x-user": str(alice)}, json={"text": "x", "owner": bob}
    )
    assert response.status_code == 201
    stored = run(lambda: Note.get(id=response.json()["id"]).values("owner_id"))
    assert stored["owner_id"] == alice


def test_unlisted_column_is_rejected(client, run):
    response = client.post("/users", json={"name": "eve", "is_admin": True})
    assert response.status_code == 400
    assert response.json()["errors"] == {"is_admin": "Unknown field."}
    assert run(User.all().count) == 0


def test_read_only_and_write_only(client, run):
    response = client.post(
        "/signup", json={"name": "eve", "password_hash": "h", "is_admin": True}
    )
    assert response.status_code == 201
    assert response.json() == {
        "id": response.json()["id"], "name": "eve", "is_admin": False,
    }
    stored = run(lambda: User.get(name="eve").values("password_hash", "is_admin"))
    assert stored == {"password_hash": "h", "is_admin": False}


def test_primary_key_cannot_be_set_or_changed(client, run, alice):
    created = client.post("/users", json={"name": "x", "id": 999}).json()
    assert created["id"] != 999
    assert client.put(
        f"/users/{alice}", json={"name": "alice", "id": 777}
    ).json()["id"] == alice


def test_search_only_uses_declared_fields(client, note):
    assert client.get("/notes?search=hell").json()["count"] == 1
    assert client.get("/notes?search=red").json()["count"] == 0
    assert client.get("/users?search=unset").status_code == 400


def test_fields_must_be_declared():
    with pytest.raises(ImproperlyConfigured, match="fields"):
        class Leaky(ModelSerializer):
            class Meta:
                model = User


def test_page_size_is_capped(client, alice):
    for i in range(5):
        client.post("/notes", json={"text": str(i), "owner": alice})
    page = client.get("/notes?page_size=100000000").json()
    assert (page["page_size"], len(page["results"]), page["count"]) == (3, 3, 5)


def test_server_errors_do_not_leak(client, note, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("secret detail")

    monkeypatch.setattr("tests.conftest.NoteDetail.get_queryset", boom)
    response = client.get(f"/notes/{note}", headers={"accept": "text/html"})
    assert response.status_code == 500
    assert response.json() == {"detail": "Internal server error"}


def test_database_settings_are_not_printed(client, capsys, caplog):
    assert "sqlite" not in capsys.readouterr().out + caplog.text
