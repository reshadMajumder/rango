"""The prompt behind ``rango shell``."""
import ast
import asyncio
import code
import inspect
import types

from tortoise import Tortoise

from .conf import settings
from .db import close_db, init_db


class _Console(code.InteractiveConsole):
    """A Python prompt where ``await`` works at the top level."""

    def __init__(self, names, runner):
        super().__init__(names)
        self.runner = runner
        self.compile.compiler.flags |= ast.PyCF_ALLOW_TOP_LEVEL_AWAIT

    def runcode(self, compiled):
        try:
            result = types.FunctionType(compiled, self.locals)()
            if inspect.iscoroutine(result):
                self.runner.run(result)
        except SystemExit:
            raise
        except BaseException:
            self.showtraceback()


def run_shell():
    try:
        import readline  # noqa: F401  (arrow keys and history)
    except ImportError:
        pass
    with asyncio.Runner() as runner:
        names = {"settings": settings}
        try:
            if settings.TORTOISE_ORM:
                runner.run(init_db())
                for app in Tortoise.apps.values():
                    names.update(
                        (name, model) for name, model in app.items()
                        if not model.__module__.startswith("aerich")
                    )
            _Console(names, runner).interact(
                f"Loaded: {', '.join(sorted(names))}\n"
                "Use await: await SomeModel.all().count()", exitmsg="",
            )
        finally:
            runner.run(close_db())
