"""The Rango application."""
from contextlib import asynccontextmanager

from starlette.applications import Starlette

from .conf import settings
from .db import close_db, init_db
from .exceptions import default_exception_handlers
from .middleware import security_middleware
from .router import Router


class RangoApp(Starlette):
    """A Starlette app with a database lifecycle, JSON errors and secure defaults.

    Host checking, CORS, security headers and the body size limit come from the
    project settings.

    :param debug: show tracebacks in responses. Defaults to the DEBUG setting.
    :param db_config: Tortoise config. Defaults to ``TORTOISE_ORM`` in the settings.
    :param use_db: set to False for an app without a database.

    Other options are passed to Starlette.
    """

    def __init__(
        self, debug=None, *, db_config=None, use_db=True, lifespan=None,
        exception_handlers=None, middleware=None, **options,
    ):
        @asynccontextmanager
        async def rango_lifespan(app):
            try:
                if use_db:
                    await init_db(db_config)  # a failure here must stop the server
                if lifespan is None:
                    yield
                else:
                    async with lifespan(app) as state:
                        yield state
            finally:
                if use_db:
                    await close_db()

        options.setdefault("max_body_size", settings.MAX_BODY_SIZE)
        super().__init__(
            debug=settings.DEBUG if debug is None else debug,
            middleware=[*security_middleware(), *(middleware or [])],
            lifespan=rango_lifespan,
            exception_handlers={
                **default_exception_handlers, **(exception_handlers or {})
            },
            **options,
        )

    def add_view(self, path: str, view_class, methods=None, name=None):
        router = Router()
        router.add(path, view_class, methods, name)
        self.include_router(router)

    def include_router(self, router, prefix: str = ""):
        """Add every route of a Router (or list of Starlette routes) to the app."""
        collected = Router()
        collected.include(router, prefix)
        self.router.routes.extend(collected.routes)

    def run(self, host="127.0.0.1", port=8000):
        import uvicorn

        uvicorn.run(self, host=host, port=port)
