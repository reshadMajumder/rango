"""Maps URL paths to class-based views."""
import copy
import inspect

from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route, WebSocketRoute, compile_path
from starlette.websockets import WebSocket, WebSocketDisconnect, WebSocketState

from .exceptions import ImproperlyConfigured
from .permissions import check_access


class _Socket(WebSocket):
    method = "WEBSOCKET"  # not a read, so read-only permissions refuse it


def _create_view(view_class):
    view = view_class()
    own_permissions = getattr(view, "permission_classes", None)
    if own_permissions is not None and not own_permissions:
        raise ImproperlyConfigured(
            f"{view_class.__name__}.permission_classes is empty. "
            "Use [AllowAny] to make the view public."
        )
    return view


def _build_endpoint(view_class, methods, action=None):
    """Create one endpoint for a view. Signatures are inspected here, only once.

    ``action`` names the method to call. By default, GET calls ``get()`` and so on.
    """
    view = _create_view(view_class)
    handlers = {}
    for method in methods:
        function = getattr(view, action or method.lower(), None)
        if function is None:
            raise TypeError(f"{view_class.__name__} has no {method.lower()}() method")
        params = inspect.signature(function).parameters
        # Plain "{id}" segments arrive as strings; convert where the view wants an int.
        integers = {name for name, p in params.items() if p.annotation in (int, "int")}
        handlers[method] = (
            function,
            inspect.iscoroutinefunction(function),
            "request" in params,
            [name for name in params if name != "request"],
            integers,
        )
    if "GET" in handlers:
        handlers.setdefault("HEAD", handlers["GET"])

    async def endpoint(request: Request):
        await check_access(request, view)
        function, is_async, wants_request, names, integers = handlers[request.method]
        kwargs = {n: request.path_params[n] for n in names if n in request.path_params}
        for name in integers & kwargs.keys():
            try:
                kwargs[name] = int(kwargs[name])
            except ValueError:
                raise HTTPException(status_code=404)
        args = (request,) if wants_request else ()
        if is_async:
            return await function(*args, **kwargs)
        return await run_in_threadpool(function, *args, **kwargs)

    # For the API docs and "rango check".
    endpoint.view = view
    endpoint.functions = {method: handlers[method][0] for method in methods}
    return endpoint


def _build_socket_endpoint(view_class):
    view = _create_view(view_class)

    async def endpoint(websocket):
        websocket = _Socket(websocket.scope, websocket.receive, websocket.send)
        try:
            await check_access(websocket, view)
            await view.handle(websocket)
        except WebSocketDisconnect:
            return
        except HTTPException as exc:
            if websocket.application_state != WebSocketState.CONNECTING:
                await websocket.close(1008)
            elif "websocket.http.response" in websocket.scope.get("extensions", {}):
                await websocket.send_denial_response(JSONResponse(
                    {"detail": exc.detail}, exc.status_code, exc.headers
                ))
            else:
                await websocket.close(1008)
            return
        if websocket.application_state != WebSocketState.DISCONNECTED:
            await websocket.close()

    endpoint.view = view
    return endpoint


def _with_prefix(route, prefix: str):
    if not prefix:
        return route
    route = copy.copy(route)  # the original may be included elsewhere too
    route.path = prefix + route.path
    pattern = route.path + "/{path:path}" if isinstance(route, Mount) else route.path
    route.path_regex, route.path_format, route.param_convertors = compile_path(pattern)
    return route


class Router:
    """An ordered list of routes that can be included in an app or another router."""

    def __init__(self):
        self.routes = []

    def add(self, path: str, view_class, methods=None, name=None):
        """Route ``path`` to ``view_class``, with and without a trailing slash.

        :param path: URL path. Typed segments such as ``{id:int}`` are supported.
        :param view_class: class with ``get``, ``post``, ``put``... methods
        :param methods: HTTP methods to expose. Defaults to GET only.
        :param name: name for ``url_path_for``. Defaults to the class name.
        """
        self._add(path, view_class, methods or ["GET"], name or view_class.__name__)

    def _add(self, path, view_class, methods, name, action=None):
        methods = [m.upper() for m in methods]
        endpoint = _build_endpoint(view_class, methods, action)
        self.routes.append(Route(path, endpoint, methods=methods, name=name))
        if not path.endswith("/"):
            self.routes.append(Route(
                path + "/", endpoint, methods=methods, name=name,
                include_in_schema=False,
            ))

    def register(self, path: str, viewset, name=None):
        """Add every URL of a ModelViewSet: the list, ``{id}`` and its actions.

        :param name: ``url_path_for`` uses ``<name>-list``, ``<name>-detail`` and
            ``<name>-<action>``. Defaults to the last part of ``path``.
        """
        name = name or path.rpartition("/")[2]
        # Actions go first, or "/products/{id}" would catch "/products/popular".
        for attribute, function in inspect.getmembers(viewset):
            options = getattr(function, "rango_action", None)
            if options is None:
                continue
            view_class = viewset
            if options["permission_classes"] is not None:
                view_class = type(viewset.__name__, (viewset,), {
                    "permission_classes": options["permission_classes"],
                    "__module__": viewset.__module__, "__doc__": viewset.__doc__,
                })
            base = path + "/{id}" if options["detail"] else path
            self._add(
                f"{base}/{options['path'].strip('/')}", view_class,
                options["methods"], f"{name}-{attribute}", attribute,
            )
        allowed = [m.upper() for m in viewset.http_methods]
        for suffix, available, kind in (
            ("", ("GET", "POST"), "list"),
            ("/{id}", ("GET", "PUT", "PATCH", "DELETE"), "detail"),
        ):
            methods = [m for m in available if m in allowed]
            if methods:
                self._add(path + suffix, viewset, methods, f"{name}-{kind}")

    def add_websocket(self, path: str, view_class, name=None):
        """Route a WebSocket to ``view_class``, which has ``handle(self, websocket)``.

        Login, permissions and rate limits are checked once, before ``handle`` runs.
        Call ``await websocket.accept()`` first in ``handle``.
        """
        self.routes.append(WebSocketRoute(
            path, _build_socket_endpoint(view_class), name=name or view_class.__name__
        ))

    def include(self, router, prefix: str = ""):
        """Add the routes of another Router, or of a list of Starlette routes.

        Views added with ``add`` check permissions. Plain Starlette routes don't.
        """
        if prefix and (not prefix.startswith("/") or prefix.endswith("/")):
            raise ValueError('prefix must start with "/" and not end with "/"')
        routes = getattr(router, "routes", router)
        self.routes.extend([_with_prefix(route, prefix) for route in routes])
