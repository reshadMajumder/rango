"""Application, routing, middleware and startup."""
from contextlib import asynccontextmanager

import pytest
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.testclient import TestClient

from rango_api import RangoApp, Router, SimpleCORSMiddleware
from rango_api.db import init_db


class Echo:
    async def get(self, request):
        return JSONResponse({"path": request.url.path})


class Typed:
    async def get(self, request, id: int, slug=None):
        return JSONResponse({"id": id, "slug": slug})


class Sync:
    def get(self):
        return JSONResponse({"sync": True})


def make(*paths):
    router = Router()
    for path in paths:
        router.add(path, Echo)
    return router


def app_client(app, **kwargs):
    return TestClient(app, raise_server_exceptions=False, **kwargs)


def test_every_router_and_add_view_work():
    app = RangoApp(use_db=False)
    app.include_router(make("/a"))
    app.include_router(make("/b"))
    app.include_router(make("/c"), prefix="/api/v1")
    app.add_view("/d", Echo)
    client = app_client(app)
    for path in ("/a", "/a/", "/b", "/api/v1/c", "/d"):
        assert client.get(path).status_code == 200, path
    assert client.get("/c").status_code == 404


def test_prefix_supports_every_route_kind_and_leaves_source_untouched():
    async def plain(request):
        return JSONResponse({"id": request.path_params["id"]})

    async def socket(websocket):
        await websocket.accept()
        await websocket.send_text("hi")
        await websocket.close()

    source = [
        Route("/plain/{id:int}", plain, name="plain"),
        WebSocketRoute("/ws", socket),
        Mount("/sub", routes=[Route("/x", lambda r: JSONResponse({}))]),
    ]
    app = RangoApp(use_db=False)
    app.include_router(source, prefix="/one")
    app.include_router(source, prefix="/two")
    client = app_client(app)
    assert client.get("/one/plain/5").json() == {"id": 5}
    assert client.get("/two/plain/5").status_code == 200
    assert client.get("/one/sub/x").status_code == 200
    with client.websocket_connect("/two/ws") as ws:
        assert ws.receive_text() == "hi"
    assert source[0].path == "/plain/{id:int}"
    assert app.url_path_for("plain", id=5) == "/one/plain/5"


@pytest.mark.parametrize("prefix", ["api", "/api/"])
def test_bad_prefix(prefix):
    with pytest.raises(ValueError):
        RangoApp(use_db=False).include_router(make("/a"), prefix=prefix)


def test_path_parameters():
    router = Router()
    router.add("/plain/{id}", Typed)
    router.add("/typed/{id:int}/{slug}", Typed)
    router.add("/sync", Sync)
    app = RangoApp(use_db=False)
    app.include_router(router)
    client = app_client(app)
    assert client.get("/plain/7").json() == {"id": 7, "slug": None}
    assert client.get("/plain/x").status_code == 404
    assert client.get("/typed/7/a").json() == {"id": 7, "slug": "a"}
    assert client.get("/sync").json() == {"sync": True}


def test_missing_view_method_fails_at_registration():
    with pytest.raises(TypeError, match="Echo.*post"):
        Router().add("/a", Echo, ["GET", "POST"])


def test_errors_are_json():
    app = RangoApp(use_db=False)
    app.include_router(make("/a"))
    client = app_client(app)
    assert client.get("/nope").json() == {"detail": "Not Found"}
    response = client.post("/a")
    assert response.status_code == 405 and "GET" in response.headers["allow"]
    assert response.json() == {"detail": "Method Not Allowed"}


def test_starlette_options_are_available():
    events = []

    @asynccontextmanager
    async def lifespan(app):
        events.append("up")
        yield
        events.append("down")

    async def handler(request, exc):
        return JSONResponse({"custom": True}, status_code=404)

    app = RangoApp(
        debug=True, use_db=False, lifespan=lifespan,
        exception_handlers={404: handler}, routes=[Route("/r", lambda r: JSONResponse({}))],
    )
    assert app.debug is True
    assert RangoApp(use_db=False).debug is False
    with app_client(app) as client:
        assert client.get("/nope").json() == {"custom": True}
        assert client.get("/r").status_code == 200
    assert events == ["up", "down"]


def cors_app(**options):
    app = RangoApp(use_db=False)
    app.add_middleware(SimpleCORSMiddleware, **options)
    app.include_router(make("/a"))
    return app_client(app)


PREFLIGHT = {"Origin": "https://a.example", "Access-Control-Request-Method": "POST",
             "Access-Control-Request-Headers": "content-type"}


def test_cors_preflight():
    response = cors_app().options("/a", headers=PREFLIGHT)
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "*"


def test_cors_can_be_restricted():
    client = cors_app(allow_origins=["https://ok.example"])
    assert client.options("/a", headers=PREFLIGHT).status_code == 400
    response = client.get("/a", headers={"Origin": "https://a.example"})
    assert "access-control-allow-origin" not in response.headers


def test_unreachable_database_stops_startup(db_config, tmp_path):
    db_config["connections"]["default"] = f"sqlite://{tmp_path}/missing/dir/x.sqlite3"
    with pytest.raises(Exception):
        with TestClient(RangoApp(db_config=db_config)):
            pass


def test_app_can_start_again_after_failure_and_shutdown(db_config, tmp_path):
    broken = {**db_config, "connections": {"default": f"sqlite://{tmp_path}/no/x.db"}}
    with pytest.raises(Exception):
        with TestClient(RangoApp(db_config=broken)):
            pass
    for _ in range(2):
        with TestClient(RangoApp(db_config=db_config)) as client:
            assert client.get("/nope").status_code == 404


def test_missing_settings_is_a_clear_error(monkeypatch):
    import asyncio

    monkeypatch.setenv("RANGO_SETTINGS_MODULE", "no_such.settings")
    with pytest.raises(Exception, match="no_such.settings"):
        asyncio.run(init_db())
