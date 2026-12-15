"""Login, permissions, CSRF, rate limits and request hardening."""
from datetime import datetime, timedelta, timezone

import pytest
from starlette.responses import JSONResponse
from starlette.testclient import TestClient, WebSocketDenialResponse
from tortoise import Tortoise

from rango_api import (
    AllowAny, BasePermission, ImproperlyConfigured, IsAdminUser,
    IsAuthenticatedOrReadOnly, ListCreateView, ModelSerializer, RangoApp, RateLimit,
    RetrieveUpdateDeleteView, Router, ValidationError, settings,
)
from rango_api.auth import views as auth_views
from rango_api.auth.models import AuthToken
from rango_api.auth.urls import router as auth_router
from rango_api.docs import router as api_docs
from tests.auth_models import Document, User

PASSWORD = "correct horse battery"
SAME = {"Origin": "http://testserver"}


class Plain:
    """A view that says nothing about permissions."""

    async def get(self, request):
        return JSONResponse({"user": request.user.username})

    async def post(self, request):
        return JSONResponse({"user": request.user.username})


class Public(Plain):
    permission_classes = [AllowAny]


class AdminOnly(Plain):
    permission_classes = [IsAdminUser]


class ReadOnly(Plain):
    permission_classes = [IsAuthenticatedOrReadOnly]


class DocumentSerializer(ModelSerializer):
    class Meta:
        model = Document
        fields = ["id", "title", "owner"]
        read_only_fields = ["owner"]


class DocumentList(ListCreateView):
    model = Document
    serializer_class = DocumentSerializer

    async def before_save(self, request, validated_data, obj=None):
        return {**validated_data, "owner_id": request.user.pk}


class IsOwner(BasePermission):
    def has_object_permission(self, request, view, obj):  # deliberately not async
        return obj.owner_id == request.user.pk


class DocumentDetail(RetrieveUpdateDeleteView):
    model = Document
    serializer_class = DocumentSerializer
    permission_classes = [IsOwner]


class Whoami:
    async def handle(self, websocket):
        await websocket.accept()
        await websocket.send_text(websocket.user.username)


def build_app(db_config):
    router = Router()
    for path, view in {"/plain": Plain, "/public": Public, "/admin": AdminOnly,
                       "/readonly": ReadOnly}.items():
        router.add(path, view, ["GET", "POST"])
    router.add("/docs", DocumentList, ["GET", "POST"])
    router.add("/docs/{id}", DocumentDetail, ["GET", "PUT", "PATCH", "DELETE"])
    router.include(auth_router, prefix="/auth")
    router.include(api_docs, prefix="/api-docs")
    router.add_websocket("/ws", Whoami)
    app = RangoApp(db_config=db_config)
    app.include_router(router)
    return app


@pytest.fixture
def client(db_config, monkeypatch):
    db_config["apps"]["models"]["models"] = ["rango_api.auth.models", "tests.auth_models"]
    monkeypatch.setattr(auth_views.password_attempts, "limit", 1000)
    with settings.override(SESSION_COOKIE_SECURE=False):  # the test client uses http
        with TestClient(build_app(db_config), raise_server_exceptions=False) as c:
            c.portal.call(Tortoise.generate_schemas)
            c.portal.call(lambda: User.create_user("ann", PASSWORD, email="Ann@x.example"))
            c.portal.call(lambda: User.create_user("bob", PASSWORD))
            c.portal.call(lambda: User.create_user("root", PASSWORD, is_staff=True))
            yield c


@pytest.fixture
def run(client):
    return client.portal.call


def token(client, username="ann", password=PASSWORD):
    response = client.post("/auth/token", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['token']}"}


def log_in(client, username="ann"):
    response = client.post(
        "/auth/login", headers=SAME, json={"username": username, "password": PASSWORD}
    )
    assert response.status_code == 200, response.text
    return response


# ---- Deny by default ----
@pytest.mark.parametrize("path", ["/plain", "/docs", "/docs/1", "/auth/me"])
def test_views_require_login_by_default(client, path):
    response = client.get(path)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert client.head(path).status_code == 401


def test_permission_classes(client):
    ann, root = token(client), token(client, "root")
    assert client.get("/public").json() == {"user": ""}
    assert client.get("/plain", headers=ann).json() == {"user": "ann"}
    assert client.get("/admin").status_code == 401
    assert client.get("/admin", headers=ann).status_code == 403
    assert client.get("/admin", headers=root).status_code == 200
    assert client.get("/readonly").status_code == 200
    assert client.post("/readonly").status_code == 401
    assert client.post("/readonly", headers=ann).status_code == 200


@pytest.mark.parametrize("empty", [[], ()])
def test_empty_permission_list_is_not_public(client, empty):
    view = type("Oops", (Plain,), {"permission_classes": empty})
    with pytest.raises(ImproperlyConfigured):
        Router().add("/x", view)
    with settings.override(DEFAULT_PERMISSION_CLASSES=empty):
        assert client.get("/plain", headers=token(client)).status_code == 500


def test_object_permissions_cover_every_method(client, run):
    ann, bob = token(client), token(client, "bob")
    made = client.post("/docs", headers=ann, json={"title": "t"}).json()
    url = f"/docs/{made['id']}"
    assert client.get(url).status_code == 401  # IsOwner alone still needs login
    for method in ("get", "put", "patch", "delete"):
        body = {} if method in ("get", "delete") else {"json": {"title": "pwned"}}
        assert getattr(client, method)(url, headers=bob, **body).status_code == 403
    assert run(lambda: Document.get(id=made["id"]).values("title")) == {"title": "t"}
    assert client.patch(url, headers=ann, json={"title": "u"}).json()["title"] == "u"


# ---- Passwords and tokens ----
def test_nothing_secret_is_stored_or_returned(client, run):
    headers = token(client)
    raw = headers["Authorization"].split()[1]
    stored = run(lambda: AuthToken.all().values_list("digest", flat=True))
    assert raw not in stored
    hashed = run(lambda: User.get(username="ann")).password_hash
    assert hashed.startswith("$argon2id$") and PASSWORD not in hashed
    me = client.get("/auth/me", headers=headers)
    assert set(me.json()) == {"id", "username", "email", "is_staff"}
    assert me.headers["cache-control"] == "no-store"


def test_serializers_refuse_password_hash(client):
    with pytest.raises(ImproperlyConfigured, match="password_hash"):
        class Leaky(ModelSerializer):
            class Meta:
                model = User
                fields = ["id", "password_hash"]

    class Everything(ModelSerializer):
        class Meta:
            model = User
            fields = "__all__"

    assert "username" in Everything.field_names()
    assert "password_hash" not in Everything.field_names()


@pytest.mark.parametrize("username, password", [
    ("ann", "wrong"), ("nobody", PASSWORD), ("ann", ""), ("ann", "x" * 5000),
    ("ann", PASSWORD.upper()), ("ann' OR '1'='1", PASSWORD),
])
def test_bad_logins_look_the_same(client, username, password):
    response = client.post("/auth/token", json={"username": username, "password": password})
    assert response.status_code == 401
    assert response.json() == {"detail": "Incorrect username or password"}


@pytest.mark.parametrize("body", [
    {}, {"username": "ann"}, {"username": ["ann"], "password": {}},
    {"username": "ann", "password": PASSWORD, "is_staff": True},
])
def test_malformed_logins(client, body):
    assert client.post("/auth/token", json=body).status_code == 400


def test_invalid_unicode_login_is_not_a_server_error(client):
    for body in ('{"username":"ann","password":"\\ud800"}', '{"username":"\\ud800","password":"a"}'):
        assert client.post("/auth/token", content=body).status_code in (400, 401)


def test_username_lookalikes_are_one_account(client, run):
    assert token(client, "ANN") and token(client, "ａｎｎ")
    with pytest.raises(Exception, match="(?i)unique"):
        run(lambda: User.create_user("Ann", PASSWORD))


@pytest.mark.parametrize("username, password", [
    ("new", "short"), ("longusername", "LongUsername"), ("new", "a" * 12), ("new", "ab" * 600),
])
def test_weak_passwords(client, run, username, password):
    with pytest.raises(ValidationError):
        run(lambda: User.create_user(username, password))


@pytest.mark.parametrize("value", ["Bearer nope", "Bearer ", "bearer é".encode("latin-1")])
def test_invalid_bearer_tokens(client, value):
    assert client.get("/public", headers={"Authorization": value}).status_code == 401


def test_expired_tokens_and_inactive_users(client, run):
    headers = token(client)
    past = datetime.now(timezone.utc) - timedelta(seconds=1)
    run(lambda: AuthToken.all().update(expires_at=past))
    assert client.get("/plain", headers=headers).status_code == 401

    headers = token(client)  # also removes the expired one
    assert run(AuthToken.all().count) == 1
    run(lambda: User.filter(username="ann").update(is_active=False))
    assert client.get("/plain", headers=headers).status_code == 401
    assert client.post(
        "/auth/token", json={"username": "ann", "password": PASSWORD}
    ).status_code == 401


def test_logout_ends_only_this_login(client):
    first, second = token(client), token(client)
    assert client.post("/auth/logout", headers=first).status_code == 200
    assert client.get("/plain", headers=first).status_code == 401
    assert client.get("/plain", headers=second).status_code == 200


def test_password_change(client):
    here, elsewhere = token(client), token(client)
    url, new = "/auth/password", "another good one"
    body = {"current_password": "wrong", "new_password": new}
    assert client.post(url, headers=here, json=body).status_code == 400
    weak = client.post(
        url, headers=here, json={"current_password": PASSWORD, "new_password": "x"}
    )
    assert "new_password" in weak.json()["errors"]
    body["current_password"] = PASSWORD
    assert client.post(url, json=body).status_code == 401
    assert client.post(url, headers=here, json=body).status_code == 200
    assert client.get("/plain", headers=here).status_code == 200
    assert client.get("/plain", headers=elsewhere).status_code == 401
    assert token(client, password=new)


# ---- Cookies and CSRF ----
def test_cookie_login(client):
    response = log_in(client)
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie
    assert "token" not in response.json()
    assert client.get("/plain").json() == {"user": "ann"}
    assert client.post("/auth/logout", headers=SAME).status_code == 200
    assert client.get("/plain").status_code == 401


def test_cookie_is_https_only_by_default(client):
    with settings.override(SESSION_COOKIE_SECURE=None):
        assert "secure" in log_in(client).headers["set-cookie"].lower()


CROSS_SITE = [
    {},
    {"Origin": "https://evil.example"},
    {"Origin": "null"},
    {"Origin": "http://testserver.evil.example"},
    {"Origin": "http://testserver@evil.example"},
    {"Origin": "http://testserver", "Sec-Fetch-Site": "cross-site"},
    {"Origin": "http://testserver", "Sec-Fetch-Site": "same-site"},
]


@pytest.mark.parametrize("headers", CROSS_SITE)
def test_cross_site_requests_cannot_use_the_cookie(client, headers):
    log_in(client)
    assert client.post("/plain", headers=headers).status_code == 403
    assert client.post("/public", headers=headers).status_code == 403
    assert client.post("/auth/logout", headers=headers).status_code == 403
    assert client.post("/plain", headers=SAME).status_code == 200


def test_cross_site_login_is_refused(client):
    body = {"username": "ann", "password": PASSWORD}
    response = client.post("/auth/login", json=body, headers={"Origin": "https://evil.example"})
    assert response.status_code == 403 and "set-cookie" not in response.headers


def test_trusted_origin_and_bearer_are_not_blocked(client):
    log_in(client)
    headers = {"Origin": "https://app.example", "Sec-Fetch-Site": "cross-site"}
    with settings.override(CSRF_TRUSTED_ORIGINS=["https://app.example"]):
        assert client.post("/plain", headers=headers).status_code == 200
    client.cookies.clear()
    assert client.post("/plain", headers={**headers, **token(client)}).status_code == 200


def test_stale_cookie_does_not_block_public_pages(client):
    client.cookies.set("rango_session", "old")
    assert client.get("/public").status_code == 200
    assert client.get("/plain").status_code == 401


# ---- Rate limits ----
def test_password_guessing_is_limited_across_endpoints(client, monkeypatch):
    monkeypatch.setattr(auth_views, "password_attempts", None)
    limit = RateLimit("3/day")
    monkeypatch.setattr(auth_views._PasswordLogin, "throttles", [limit])
    body = {"username": "ann", "password": "wrong"}
    codes = [client.post(path, json=body, headers=SAME).status_code
             for path in ("/auth/token", "/auth/login") * 2]
    assert codes == [401, 401, 401, 429]
    response = client.post("/auth/token", json={"username": "ann", "password": PASSWORD})
    assert response.status_code == 429 and int(response.headers["retry-after"]) > 0


def test_default_rate_limit(client):
    with settings.override(DEFAULT_RATE_LIMIT="2/day"):
        assert [client.get("/public").status_code for _ in range(3)] == [200, 200, 429]


@pytest.mark.parametrize("rate", ["10", "x/minute", "1/fortnight"])
def test_invalid_rate(rate):
    with pytest.raises(ValueError):
        RateLimit(rate)


# ---- Request hardening ----
def test_host_header(client):
    assert client.get("/public", headers={"Host": "evil.example"}).status_code == 400
    with settings.override(ALLOWED_HOSTS=["ok.example"]):
        app = RangoApp(use_db=False)
        app.add_view("/public", Public)
    other = TestClient(app)
    assert other.get("/public", headers={"Host": "ok.example"}).status_code == 200
    assert other.get("/public").status_code == 400


def test_security_headers(client):
    for path in ("/public", "/nope", "/plain"):
        headers = client.get(path).headers
        assert headers["x-content-type-options"] == "nosniff"
        assert headers["x-frame-options"] == "DENY"
        assert "strict-transport-security" not in headers
    with settings.override(HSTS_SECONDS=60):
        app = RangoApp(use_db=False)
    assert "max-age=60" in TestClient(app).get("/").headers["strict-transport-security"]


def test_body_size_limit(db_config):
    with settings.override(MAX_BODY_SIZE=100):
        app = RangoApp(use_db=False)

    class Body:
        permission_classes = [AllowAny]

        async def post(self, request):
            return JSONResponse(len(await request.body()))

    app.add_view("/b", Body, ["POST"])
    c = TestClient(app)
    assert c.post("/b", content=b"x" * 100).status_code == 200
    assert c.post("/b", content=b"x" * 101).status_code == 413
    chunked = c.post("/b", content=(b"x" * 60 for _ in range(3)))  # no Content-Length
    assert chunked.status_code == 413


def test_cors_settings():
    with settings.override(CORS_ALLOWED_ORIGINS=["*"], CORS_ALLOW_CREDENTIALS=True):
        with pytest.raises(ImproperlyConfigured):
            RangoApp(use_db=False)
    with settings.override(CORS_ALLOWED_ORIGINS=["https://a.example"]):
        app = RangoApp(use_db=False)
    app.add_view("/public", Public)
    for origin, allowed in (("https://a.example", True), ("https://b.example", False)):
        headers = TestClient(app).get("/public", headers={"Origin": origin}).headers
        assert ("access-control-allow-origin" in headers) is allowed


def test_signup_recipe_from_the_readme(client):
    class SignupView:
        permission_classes = [AllowAny]
        throttles = [RateLimit("5/hour")]

        async def post(self, request):
            from rango_api.auth.models import get_user_model
            from rango_api.generics import read_json

            data = await read_json(request)
            if not all(isinstance(data.get(k), str) for k in ("username", "password")):
                raise ValidationError({"detail": "username and password are required"})
            user = await get_user_model().create_user(data["username"], data["password"])
            return JSONResponse({"id": user.id}, status_code=201)

    client.app.add_view("/signup", SignupView, ["POST"])
    body = {"username": "New", "password": PASSWORD, "is_staff": True}
    assert client.post("/signup", json=body).status_code == 201
    assert client.get("/admin", headers=token(client, "new")).status_code == 403
    assert client.post("/signup", json=body).status_code == 409
    assert client.post("/signup", json={"username": "a b", "password": PASSWORD}).status_code == 400
    assert client.post("/signup", json={"username": "x", "password": "short"}).status_code == 400


def test_api_key_recipe_from_the_readme(monkeypatch):
    import hmac
    import os

    class HasApiKey(BasePermission):
        async def has_permission(self, request, view):
            sent = request.headers.get("x-api-key", "")
            return hmac.compare_digest(sent.encode(), os.environ["API_KEY"].encode())

    monkeypatch.setenv("API_KEY", "sécret")
    app = RangoApp(use_db=False)
    app.add_view("/k", type("Keyed", (Plain,), {"permission_classes": [HasApiKey]}), ["POST"])
    c = TestClient(app)
    assert c.post("/k").status_code == 401
    assert c.post("/k", headers={"X-Api-Key": "é".encode("latin-1")}).status_code == 401
    monkeypatch.setenv("API_KEY", "secret")
    assert c.post("/k", headers={"X-Api-Key": "secret"}).status_code == 200


def test_websocket_login(client):
    def whoami(headers):
        with client.websocket_connect("/ws", headers=headers) as socket:
            return socket.receive_text()

    def refused(headers):
        with pytest.raises(WebSocketDenialResponse) as denied:
            whoami(headers)
        return denied.value.status_code

    assert refused({}) == refused({"Authorization": "Bearer nope"}) == 401
    assert whoami(token(client)) == "ann"
    log_in(client)
    assert whoami(SAME) == "ann"
    # Another website must not open a socket with the visitor's cookie.
    assert refused({"Origin": "https://evil.example"}) == 403
    assert refused({}) == 403


def test_docs_are_admin_only_and_describe_login(client):
    for path in ("/api-docs/", "/api-docs/openapi.json"):
        assert client.get(path).status_code == 401
        assert client.get(path, headers=token(client)).status_code == 403
    admin = token(client, "root")
    assert client.get("/api-docs/", headers=admin).status_code == 200
    schema = client.get("/api-docs/openapi.json", headers=admin).json()
    assert "Credentials" in str(schema["paths"]["/auth/token"]["post"]["requestBody"])
    assert "security" not in schema["paths"]["/auth/token"]["post"]
    assert schema["paths"]["/docs"]["get"]["security"] == [{"bearer": []}, {"cookie": []}]
    assert "401" in schema["paths"]["/docs"]["get"]["responses"]
    assert "security" not in schema["paths"]["/readonly"]["get"]
    assert "security" in schema["paths"]["/readonly"]["post"]
