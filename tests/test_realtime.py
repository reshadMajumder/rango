"""WebSockets and uploads."""
import pytest
from starlette.responses import JSONResponse
from starlette.testclient import TestClient, WebSocketDenialResponse
from starlette.websockets import WebSocketDisconnect

from rango_api import (
    AllowAny,
    ImproperlyConfigured,
    IsAuthenticatedOrReadOnly,
    RangoApp,
    RateLimit,
    ReadOnly,
    Router,
)
from rango_api.uploads import save_upload


class Echo:
    permission_classes = [AllowAny]
    finished = []

    async def handle(self, websocket):
        await websocket.accept()
        while True:
            text = await websocket.receive_text()
            if text == "stop":
                return
            await websocket.send_text(f"{websocket.path_params['room']}: {text}")


def connect(view, **options):
    router = Router()
    router.add_websocket("/ws/{room}", view)
    app = RangoApp(use_db=False)
    app.include_router(router, prefix="/v1")
    return TestClient(app).websocket_connect("/v1/ws/a", **options)


def test_echo():
    with connect(Echo) as socket:
        socket.send_text("hi")
        assert socket.receive_text() == "a: hi"
        socket.send_text("stop")
        with pytest.raises(WebSocketDisconnect) as closed:
            socket.receive_text()
        assert closed.value.code == 1000


@pytest.mark.parametrize("permission", [ReadOnly, IsAuthenticatedOrReadOnly])
def test_read_only_permissions_refuse_websockets(permission):
    view = type("V", (Echo,), {"permission_classes": [permission]})
    with pytest.raises(WebSocketDenialResponse) as refused:
        with connect(view):
            pass
    assert refused.value.status_code == 403


def test_rate_limit_and_empty_permissions():
    view = type("V", (Echo,), {"throttles": [RateLimit("1/day")]})
    with connect(view):
        pass
    with pytest.raises(WebSocketDenialResponse) as refused:
        with connect(view):
            pass
    assert refused.value.status_code == 429
    with pytest.raises(ImproperlyConfigured):
        Router().add_websocket("/x", type("V", (Echo,), {"permission_classes": []}))


@pytest.fixture
def uploads(tmp_path):
    class Upload:
        permission_classes = [AllowAny]

        async def post(self, request):
            name = await save_upload(request, "photo", tmp_path / "media", {".png"})
            return JSONResponse({"name": name})

    app = RangoApp(use_db=False)
    app.add_view("/up", Upload, ["POST"])
    return TestClient(app), tmp_path / "media"


def test_upload(uploads):
    client, folder = uploads
    names = set()
    for sent in ("me.png", "../../evil.png", "/etc/x.PNG", "a\x00.png"):
        response = client.post("/up", files={"photo": (sent, b"data")})
        assert response.status_code == 200, response.text
        names.add(response.json()["name"])
    assert {p.name for p in folder.iterdir()} == names and len(names) == 4
    assert all((folder / name).read_bytes() == b"data" for name in names)


def test_bad_uploads_are_400(uploads):
    client, folder = uploads
    for options in (
        {"files": {"photo": ("a.html", b"x")}}, {"files": {"photo": ("a.png.svg", b"x")}},
        {"files": {"other": ("a.png", b"x")}}, {"data": {"photo": "text"}}, {},
        {"json": {"photo": 1}},
    ):
        assert client.post("/up", **options).status_code == 400
    broken = client.post("/up", content=b"junk", headers={"content-type": "multipart/form-data"})
    assert broken.status_code == 400
    assert client.post("/up", files={"photo": ("a.png", b"x" * 3_000_000)}).status_code == 413
    assert not folder.exists()
