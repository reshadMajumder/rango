"""The admin panel, in the way a browser uses it."""
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from html.parser import HTMLParser

import pytest
from starlette.testclient import TestClient
from tortoise import Tortoise

from rango_api import ImproperlyConfigured, RangoApp, Router, ValidationError, settings
from rango_api.admin import ModelAdmin, UserAdmin, options, register
from rango_api.admin.urls import router as admin_router
from rango_api.auth import views as auth_views
from rango_api.auth.models import AuthToken
from tests.admin_models import Item, Label, Part, Receipt, Shelf, Size, User

PASSWORD = "correct horse battery"
SAME = {"Origin": "http://testserver"}
EVIL = '<script>alert(1)</script>"\'><img src=x>'


class ItemAdmin(ModelAdmin):
    list_display = ["name", "shelf", "price", "in_stock", "shout", "double"]
    search_fields = ["name", "labels__code"]
    filter_fields = ["size", "in_stock", "price__gte", "shelf"]
    readonly_fields = ["shout"]

    def double(self, item):
        return item.price * 2


class ShelfAdmin(ModelAdmin):
    async def has_permission(self, request, action, obj=None):
        return action != "delete" or obj is None or obj.name != "keep"


class Form(HTMLParser):
    """Collects what a browser would submit from the page's last POST form."""

    def __init__(self, html):
        super().__init__()
        self.values, self.select, self.area, self.on = {}, None, None, False
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form":
            self.on, self.values = a.get("method") == "post", {}
        elif not self.on:
            return
        elif tag == "input" and (a.get("type") != "checkbox" or "checked" in a):
            self.values[a["name"]] = a.get("value", "")
        elif tag == "select":
            self.select, self.many = a["name"], "multiple" in a
            self.values[self.select] = [] if self.many else ""
        elif tag == "option" and "selected" in a:
            if self.many:
                self.values[self.select].append(a["value"])
            else:
                self.values[self.select] = a["value"]
        elif tag == "textarea":
            self.area, self.values[a["name"]] = a["name"], ""

    def handle_data(self, data):
        if self.area:
            self.values[self.area] += data

    def handle_endtag(self, tag):
        if tag == "textarea" and self.area:
            # Browsers drop the first line break and submit \r\n.
            text = self.values[self.area].removeprefix("\n")
            self.values[self.area], self.area = text.replace("\n", "\r\n"), None


@pytest.fixture
def client(db_config, monkeypatch):
    db_config["apps"]["models"]["models"] = ["rango_api.auth.models", "tests.admin_models"]
    monkeypatch.setattr(auth_views.password_attempts, "limit", 1000)
    monkeypatch.setattr(options, "registry", options.registry)
    options.registry.clear()
    register(User, UserAdmin)
    register(Item, ItemAdmin)
    register(Shelf, ShelfAdmin)
    for model in (Label, Part, Receipt):
        register(model)
    app, router = RangoApp(db_config=db_config), Router()
    router.include(admin_router, prefix="/admin")
    app.include_router(router)
    with settings.override(SESSION_COOKIE_SECURE=False, INSTALLED_APPS=["rango_api.auth"]):
        with TestClient(app, headers=SAME) as c:
            c.portal.call(Tortoise.generate_schemas)

            async def fill():
                await User.create_user("root", PASSWORD, is_staff=True)
                await User.create_user("ann", PASSWORD)
                shelf = await Shelf.create(name="top")
                for code in ("new", "old"):
                    await Label.create(code=code)
                return await Item.create(name="lamp", shelf=shelf)

            c.item = c.portal.call(fill)
            yield c
    options.registry.clear()


@pytest.fixture
def admin(client):
    response = client.post("/admin/login", data={"username": "root", "password": PASSWORD})
    assert response.status_code == 200 and "Your data" in response.text
    return client


def edit_url(client):
    return f"/admin/data/item/edit?id={client.item.pk}"


def reload(client):
    return client.portal.call(lambda: Item.get(id=client.item.pk))


def submit(client, url, **changes):
    values = {**Form(client.get(url).text).values, **changes}
    values = {k: v for k, v in values.items() if v is not None}
    return client.post(url, data=values)


# ---- Access ----
PAGES = ["/admin/", "/admin/data/item", "/admin/data/item/add",
         "/admin/data/item/edit?id=1", "/admin/data/item/delete?id=1",
         "/admin/data/user/password?id=1", "/admin/data/nope"]


@pytest.mark.parametrize("url", PAGES)
def test_every_page_needs_an_admin(client, url):
    for login in (False, True):
        if login:  # a normal user
            raw, _ = client.portal.call(lambda: _issue("ann"))
            client.cookies.set("rango_session", raw)
        for method in ("GET", "POST"):
            response = client.request(method, url, follow_redirects=False)
            if response.status_code == 405:
                continue
            assert response.status_code == 303
            assert response.headers["location"].startswith("/admin/login?next=")


async def _issue(name):
    return await AuthToken.issue(await User.get(username=name))


def test_login(client):
    for name, password in (("root", "wrong"), ("ann", PASSWORD), ("nobody", "x"), ("a\x01", "")):
        refused = client.post("/admin/login", data={"username": name, "password": password})
        assert refused.status_code == 401 and not client.cookies
    asked = client.get("/admin/data/item?search=lamp", follow_redirects=False)
    done = client.post(
        asked.headers["location"], data={"username": "root", "password": PASSWORD},
        follow_redirects=False,
    )
    assert done.headers["location"] == "/admin/data/item?search=lamp"
    assert "HttpOnly" in done.headers["set-cookie"]


@pytest.mark.parametrize("target", [
    "https://evil.example", "//evil.example", "/admin/..\\evil", "/adminevil", "/other",
    "javascript:alert(1)", "/admin/\r\nX: y", "\\\\evil.example",
])
def test_login_never_sends_people_elsewhere(client, target):
    done = client.post(
        "/admin/login", params={"next": target}, follow_redirects=False,
        data={"username": "root", "password": PASSWORD},
    )
    assert done.status_code == 303 and done.headers["location"] == "/admin/"


def test_login_is_rate_limited(client, monkeypatch):
    monkeypatch.setattr(auth_views.password_attempts, "limit", 2)
    auth_views.password_attempts._window = None
    codes = [
        client.post("/admin/login", data={"username": "root", "password": "x"}).status_code
        for _ in range(3)
    ]
    assert codes == [401, 401, 429]


def test_other_websites_cannot_submit_forms(admin):
    values = Form(admin.get(edit_url(admin)).text).values
    for headers in ({"Origin": "https://evil.example"}, {"Sec-Fetch-Site": "cross-site"}):
        for url in (edit_url(admin), edit_url(admin).replace("edit", "delete"),
                    "/admin/logout", "/admin/data/user/password?id=1", "/admin/login"):
            refused = admin.post(url, data={**values, "name": "x"}, headers=headers)
            assert refused.status_code == 403
    assert reload(admin).name == "lamp"


def test_logout(admin):
    old = admin.cookies["rango_session"]
    admin.post("/admin/logout")
    admin.cookies.set("rango_session", old)
    assert "/admin/login" in str(admin.get("/admin").url)


def test_losing_staff_takes_effect_at_once(admin):
    admin.portal.call(lambda: User.filter(username="root").update(is_staff=False))
    assert "/admin/login" in str(admin.get("/admin").url)


def test_headers(admin):
    response = admin.get("/admin")
    policy = response.headers["content-security-policy"]
    assert "default-src 'none'" in policy and "script" not in policy
    assert response.headers["cache-control"] == "no-store"
    nonce = re.search("nonce-([^']+)", policy).group(1)
    assert f'nonce="{nonce}"' in response.text


# ---- Escaping ----
def test_data_cannot_add_html(admin):
    async def fill():
        shelf = await Shelf.create(name=EVIL)
        await Item.filter(id=admin.item.pk).update(name=EVIL, shelf=shelf, notes="</textarea>" + EVIL)

    admin.portal.call(fill)
    for url in ("/admin/data/item", "/admin/data/shelf", edit_url(admin),
                "/admin/data/shelf/delete?id=2", "/admin/data/item/add",
                f"/admin/data/item?search={EVIL}&price__gte={EVIL}&sort={EVIL}"):
        text = admin.get(url).text
        assert "<script" not in text and "<img" not in text, url
        assert "&lt;script&gt;" in text, url
    failed = admin.post("/admin/login", data={"username": EVIL, "password": "x"})
    assert "<script" not in failed.text


def test_private_values_never_appear(admin):
    stored = admin.portal.call(lambda: User.get(username="root")).password_hash
    for url in ("/admin/data/item", edit_url(admin), "/admin/data/user",
                "/admin/data/user/edit?id=1", "/admin/data/item/add"):
        text = admin.get(url).text
        assert "hush-hush" not in text and "ecret" not in text and "argon2" not in text
        assert stored not in text
    submit(admin, edit_url(admin), secret="stolen", password_hash="x", name="new")
    assert reload(admin).secret == "hush-hush" and reload(admin).name == "new"
    for name in ("secret", "shelf__secret"):
        bad = type("Bad", (ModelAdmin,), {"list_display": [name]})
        with pytest.raises(ImproperlyConfigured):
            bad(Item).check()


# ---- Lists ----
def test_list(admin):
    async def fill():
        shelf = await Shelf.get(name="top")
        chair = await Item.create(name="chair", shelf=shelf, price=9, size=Size.LARGE, in_stock=False)
        await chair.labels.add(await Label.get(code="new"), await Label.get(code="old"))

    admin.portal.call(fill)

    def names(query=""):
        response = admin.get(f"/admin/data/item?{query}")
        assert response.status_code == 200, response.text
        return re.findall(r'edit\?id=[^"]+">([^<]+)<', response.text)

    assert set(names()) == {"lamp", "chair"}
    assert names("sort=name") == ["chair", "lamp"] and names("sort=-name") == ["lamp", "chair"]
    assert names("search=LAM") == ["lamp"] and names("search=e") == ["chair"]  # by label, once
    assert names("size=2") == names("in_stock=false") == names("price__gte=5") == ["chair"]
    assert names("size=&in_stock=&price__gte=&sort=name") == ["chair", "lamp"]
    assert len(names("price__gte=abc")) == 2
    assert "class=\"error\"" in admin.get("/admin/data/item?price__gte=abc").text
    assert len(names("page=999")) == len(names("page=-1")) == len(names("page=x")) == 2
    assert len(names("sort=secret")) == len(names("sort=double")) == 2
    text = admin.get("/admin/data/item?search=chair").text
    assert ">CHAIR<" in text and ">18.00<" in text and ">top<" in text and ">No<" in text
    assert admin.get("/admin/data/item?search=%00").status_code == 400


def test_pages(admin, monkeypatch):
    monkeypatch.setattr(ShelfAdmin, "page_size", 2)
    for i in range(4):
        admin.portal.call(lambda i=i: Shelf.create(name=f"s{i}"))
    seen = []
    for number in (1, 2, 3):
        text = admin.get(f"/admin/data/shelf?page={number}").text
        assert f"Page {number} of 3" in text
        seen += re.findall(r"edit\?id=(\d+)", text)
    assert len(seen) == len(set(seen)) == 5


# ---- Forms ----
def test_saving_without_changes_changes_nothing(admin):
    async def fill():
        item = await Item.get(id=admin.item.pk)
        item.released = datetime(2026, 1, 2, 3, 4, 0, 123456, tzinfo=timezone.utc)
        item.notes, item.details = "\nline 1\r\nline 2 ", {"a": [1, "é"]}
        item.wait, item.name = timedelta(days=1, seconds=5), "two\nlines"
        await item.save()
        await item.labels.add(await Label.get(code="new"))

    admin.portal.call(fill)
    before = admin.portal.call(lambda: Item.filter(id=admin.item.pk).values())
    response = submit(admin, edit_url(admin))
    assert response.status_code == 200 and "Saved." in response.text
    # Chrome leaves out zero seconds and fractions.
    assert admin.portal.call(lambda: Item.filter(id=admin.item.pk).values()) == before
    assert admin.portal.call(lambda: _labels(admin.item.pk)) == ["new"]


async def _labels(pk):
    return sorted(label.code for label in await (await Item.get(id=pk)).labels.all())


def test_edit_every_kind_of_field(admin):
    shelf = admin.portal.call(lambda: Shelf.create(name="low"))
    response = submit(
        admin, edit_url(admin), name="desk", nickname="d", notes="a\r\nb", price="12.34",
        size="2", in_stock=None, checked="false", details='{"b": null}',
        released="2026-05-06T07:08", day="2026-01-31", wait="3 days, 00:01:30", shelf=str(shelf.id),
        labels=["new", "old"],
    )
    assert "Saved." in response.text, response.text
    item = reload(admin)
    assert (item.name, item.nickname, item.notes) == ("desk", "d", "a\nb")
    assert item.price == Decimal("12.34") and item.size is Size.LARGE
    assert item.in_stock is False and item.checked is False and item.details == {"b": None}
    assert item.released == datetime(2026, 5, 6, 7, 8, tzinfo=timezone.utc)
    assert str(item.day) == "2026-01-31" and item.wait == timedelta(days=3, seconds=90)
    assert item.shelf_id == shelf.id
    assert admin.portal.call(lambda: _labels(item.pk)) == ["new", "old"]

    submit(admin, edit_url(admin), nickname="", notes="", checked="", details="",
           released="", day="", wait="", labels=[])
    item = reload(admin)
    assert (item.nickname, item.notes, item.checked, item.details) == (None, "", None, None)
    assert item.released is item.day is item.wait is None
    assert admin.portal.call(lambda: _labels(item.pk)) == []


@pytest.mark.parametrize("name, value", [
    ("name", ""), ("name", "x" * 51), ("price", "abc"), ("price", "12345.678"), ("price", ""),
    ("size", "9"), ("size", ""), ("details", "{bad"), ("details", "NaN"), ("released", "soon"),
    ("released", "9999-12-31T23:59:59-05:00"), ("day", "x"), ("wait", "x"), ("shelf", "99"),
    ("shelf", "x"), ("shelf", ""), ("labels", ["nope"]), ("checked", "maybe"),
])
def test_bad_values_are_explained(admin, name, value):
    before = admin.portal.call(lambda: Item.filter(id=admin.item.pk).values())
    response = submit(admin, edit_url(admin), **{name: value})
    assert response.status_code == 400
    assert f'id="e-{name}"' in response.text
    assert admin.portal.call(lambda: Item.filter(id=admin.item.pk).values()) == before


def test_add(admin):
    url = "/admin/data/item/add"
    shelf = admin.item.shelf_id
    response = submit(admin, url, name="new one", shelf=str(shelf), labels=["old"])
    assert "Added." in response.text, response.text
    item = admin.portal.call(lambda: Item.get(name="new one"))
    assert item.price == Decimal("1.50") and item.size is Size.SMALL and item.in_stock is True
    assert item.nickname is None and admin.portal.call(lambda: _labels(item.pk)) == ["old"]
    assert submit(admin, url, name="", shelf="").status_code == 400
    assert "Added." in submit(admin, "/admin/data/label/add", code="a/b?c&d").text
    assert admin.get("/admin/data/label/edit?id=a%2Fb%3Fc%26d").status_code == 200
    assert "a%2Fb%3Fc%26d" in admin.get("/admin/data/label").text


def test_conflicts_are_explained(admin):
    admin.portal.call(lambda: Shelf.create(name="low"))
    response = submit(admin, "/admin/data/shelf/edit?id=2", name="top")
    assert response.status_code == 400 and "conflicts with existing data" in response.text
    assert "UNIQUE" not in response.text and "<h1>low</h1>" in response.text


def test_many_choices_become_an_id_field(admin, monkeypatch):
    monkeypatch.setattr("rango_api.admin.forms.MAX_OPTIONS", 1)
    admin.portal.call(lambda: Shelf.create(name="low"))
    text = admin.get(edit_url(admin)).text
    assert '<select id="f-shelf"' not in text and "Ids, separated by commas" in text
    assert "Saved." in submit(admin, edit_url(admin), shelf="2", labels="new, old").text
    assert reload(admin).shelf_id == 2
    assert admin.portal.call(lambda: _labels(admin.item.pk)) == ["new", "old"]


def test_strange_requests(admin):
    url = edit_url(admin)
    for bad in ("x", "", "%00", "1" * 400):
        assert admin.get(f"/admin/data/item/edit?id={bad}").status_code == 404
        assert admin.get(f"/admin/data/label/edit?id={bad}").status_code == 404
    assert admin.get("/admin/data/nope").status_code == 404
    assert admin.post(url, json={"name": "x"}).status_code == 400
    form = {"content-type": "application/x-www-form-urlencoded"}
    for body in (b"\xff", b"name=%ff", b"name=a%00b", b"a=1&" * 6000):
        assert admin.post(url, content=body, headers=form).status_code == 400
    assert admin.post(url, content=b"", headers=form).status_code == 400
    assert reload(admin).name == "lamp"


# ---- Deleting ----
def test_delete_says_what_else_goes(admin):
    async def fill():
        top = await Shelf.get(name="top")
        await Shelf.create(name="child", parent=top)
        await Part.create(item=admin.item)
        await Part.create(item=admin.item)

    admin.portal.call(fill)
    page = admin.get("/admin/data/shelf/delete?id=1").text
    assert "Item: 1" in page and "Part: 2" in page and "Shelf: at least 1" in page
    assert admin.portal.call(Shelf.all().count) == 2
    assert "Deleted." in admin.post("/admin/data/shelf/delete?id=1", data={}).text
    for model in (Shelf, Item, Part):
        assert admin.portal.call(model.all().count) == 0


def test_protected_rows_and_permissions(admin):
    admin.portal.call(lambda: Receipt.create(shelf_id=1))
    refused = admin.post("/admin/data/shelf/delete?id=1", data={})
    assert refused.status_code == 409 and "other data still needs this" in refused.text
    admin.portal.call(lambda: Shelf.create(name="keep"))
    assert admin.get("/admin/data/shelf/edit?id=2").status_code == 200
    assert "Delete…" not in admin.get("/admin/data/shelf/edit?id=2").text
    for method in ("GET", "POST"):
        assert admin.request(method, "/admin/data/shelf/delete?id=2").status_code == 403


def test_get_queryset_limits_every_page(admin, monkeypatch):
    monkeypatch.setattr(ItemAdmin, "get_queryset", lambda self, request: Item.filter(name="x"))
    assert "lamp" not in admin.get("/admin/data/item").text
    for page in ("edit", "delete"):
        for method in ("GET", "POST"):
            url = f"/admin/data/item/{page}?id={admin.item.pk}"
            assert admin.request(method, url).status_code == 404


# ---- Users ----
def test_manage_users(admin):
    url = "/admin/data/user/add"
    weak = submit(admin, url, username="cleo", password="short")
    assert weak.status_code == 400 and 'id="e-password"' in weak.text
    assert "short" not in weak.text
    assert submit(admin, url, username="bad name", password=PASSWORD).status_code == 400
    assert "Added." in submit(admin, url, username="Cleo", password=PASSWORD).text
    cleo = admin.portal.call(lambda: User.get(username="cleo"))
    assert admin.portal.call(lambda: cleo.check_password(PASSWORD))
    assert cleo.is_staff is False and cleo.is_active is True

    raw, _ = admin.portal.call(lambda: _issue("cleo"))
    page = f"/admin/data/user/password?id={cleo.id}"
    assert admin.post(page, data={"password": "short"}).status_code == 400
    assert "Password changed" in admin.post(page, data={"password": "another long one"}).text
    assert admin.portal.call(lambda: AuthToken.find(raw)) is None
    assert admin.get(f"/admin/data/item/password?id={admin.item.pk}").status_code == 404


def test_admins_cannot_lock_themselves_out(admin):
    url = "/admin/data/user/edit?id=1"
    for name in ("is_staff", "is_active"):
        assert submit(admin, url, **{name: None}).status_code == 400
    assert admin.post("/admin/data/user/delete?id=1", data={}).status_code == 400
    assert "Saved." in submit(admin, url, email="root@x.example").text
    changed = admin.post("/admin/data/user/password?id=1", data={"password": "another long one"})
    assert "Password changed" in changed.text  # still logged in
    assert "Deleted." in admin.post("/admin/data/user/delete?id=2", data={}).text


# ---- Configuration ----
@pytest.mark.parametrize("option", [
    {"list_display": ["nope"]}, {"list_display": ["labels"]}, {"fields": ["nope"]},
    {"fields": ["secret"]}, {"search_fields": ["secret"]}, {"filter_fields": ["nope"]},
    {"ordering": ["-nope"]}, {"readonly_fields": ["secret"]},
])
def test_mistakes_in_options(client, option):
    with pytest.raises(ImproperlyConfigured):
        type("Bad", (ModelAdmin,), option)(Item).check()


def test_good_options_and_hooks(admin, monkeypatch):
    for entry in options.registry.values():
        entry.check()

    async def before_save(self, request, data, obj=None):
        if data.get("name") == "no":
            raise ValidationError({"name": "Not that name."})
        return {**data, "notes": f"by {request.user.username}"}

    monkeypatch.setattr(ItemAdmin, "before_save", before_save)
    assert "Not that name." in submit(admin, edit_url(admin), name="no").text
    submit(admin, edit_url(admin), name="yes")
    assert reload(admin).notes == "by root"
