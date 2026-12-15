"""The ``rango`` command line tool."""
import ast
import asyncio
import importlib
import importlib.util
import keyword
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Optional

import typer
from tortoise.exceptions import IntegrityError, OperationalError
from tortoise.exceptions import ValidationError as ORMValidationError

from .conf import settings
from .db import close_db, init_db
from .exceptions import ImproperlyConfigured, ValidationError

cli = typer.Typer(help="Rango Framework management CLI", no_args_is_help=True)


def _fail(message: str):
    typer.echo(f"Error: {message}", err=True)
    raise typer.Exit(code=1)


def _run(*args: str):
    """Run a Python module as a command, passing on its failure if it has one."""
    code = subprocess.run([sys.executable, "-m", *args], check=False).returncode
    if code:
        raise typer.Exit(code=code)


def _require_project() -> Path:
    path = Path.cwd()
    if not (path / "project" / "settings.py").exists():
        _fail("not in a Rango project (project/settings.py not found)")
    return path


# ----------------------------
# PROJECT TEMPLATES
# ----------------------------
SETTINGS = '''\
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

# Shows tracebacks in responses. Enable only on your own machine: RANGO_DEBUG=1
DEBUG = os.environ.get("RANGO_DEBUG") == "1"

# The host names this site is served from, e.g. ALLOWED_HOSTS=example.com,www.example.com
# While empty, only requests from this machine are accepted.
ALLOWED_HOSTS = [h for h in os.environ.get("ALLOWED_HOSTS", "").split(",") if h]

# Websites whose JavaScript may call this API, e.g. ["https://app.example.com"]
CORS_ALLOWED_ORIGINS = []

DATABASE_URL = os.environ.get("DATABASE_URL", f"sqlite://{BASE_DIR / 'db.sqlite3'}")

INSTALLED_APPS = []

TORTOISE_ORM = {
    "connections": {"default": DATABASE_URL},
    "apps": {
        "models": {
            "models": ["aerich.models", *[f"{app}.models" for app in INSTALLED_APPS]],
            "default_connection": "default",
        }
    },
}
'''

PROJECT_URLS = '''\
from rango_api.router import Router
from .views import HomeView

router = Router()
router.add("/", HomeView, methods=["GET"])
'''

PROJECT_VIEWS = '''\
from rango_api.permissions import AllowAny
from starlette.responses import JSONResponse


class HomeView:
    permission_classes = [AllowAny]

    async def get(self, request):
        return JSONResponse({"message": "Welcome to Rango Framework!"})
'''

ASGI = '''\
from rango_api import RangoApp

from project.urls import router

app = RangoApp()  # configured by project/settings.py
app.include_router(router)
'''

MAIN = '''\
if __name__ == "__main__":
    import uvicorn

    uvicorn.run("project.asgi:app", host="127.0.0.1", port=8000, reload=True)
'''

MANAGE = '''\
#!/usr/bin/env python3
from rango_api.cli import cli

if __name__ == "__main__":
    cli()
'''

USERS_MODELS = '''\
from rango_api.auth.models import AbstractUser


class User(AbstractUser):
    """Your user model. Add columns here, then run makemigrations and migrate."""

    class Meta:
        table = "users"
'''

# ----------------------------
# APP TEMPLATES
# PREFIX is the app name in CamelCase and APP is the app name. Every app shares
# one set of model and table names, so the prefix keeps two apps from clashing.
# ----------------------------
MODELS = '''\
from tortoise import fields, models


class PREFIXCategory(models.Model):
    id = fields.IntField(primary_key=True)
    name = fields.CharField(max_length=100, unique=True)
    description = fields.TextField(null=True)
    created_at = fields.DatetimeField(auto_now_add=True)

    def __str__(self):
        return self.name

    class Meta:
        table = "APP_categories"


class PREFIXExample(models.Model):
    id = fields.IntField(primary_key=True)
    title = fields.CharField(max_length=255)
    description = fields.TextField(null=True)
    category = fields.ForeignKeyField("models.PREFIXCategory", related_name="examples")
    is_active = fields.BooleanField(default=True)
    created_at = fields.DatetimeField(auto_now_add=True)
    updated_at = fields.DatetimeField(auto_now=True)

    def __str__(self):
        return self.title

    class Meta:
        table = "APP_examples"
'''

SERIALIZERS = '''\
from rango_api.serializers import ModelSerializer
from .models import PREFIXCategory, PREFIXExample


class PREFIXCategorySerializer(ModelSerializer):
    class Meta:
        model = PREFIXCategory
        fields = ["id", "name", "description", "created_at"]


class PREFIXExampleSerializer(ModelSerializer):
    class Meta:
        model = PREFIXExample
        fields = [
            "id", "title", "description", "category",
            "is_active", "created_at", "updated_at",
        ]
        nested_serializers = {"PREFIXCategory": PREFIXCategorySerializer}
'''

VIEWS = '''\
from rango_api import ModelViewSet
from .models import PREFIXCategory, PREFIXExample
from .serializers import PREFIXCategorySerializer, PREFIXExampleSerializer

# Who may use these views? Set permission_classes on a view to decide. Until then:
# - in a project without users, anyone can read and nobody can make changes
# - in a project with users, any logged-in user can read and change every row
# To limit which rows a request can reach, override get_queryset.


class PREFIXCategoryViewSet(ModelViewSet):
    model = PREFIXCategory
    serializer_class = PREFIXCategorySerializer
    search_fields = ["name"]
    ordering_fields = ["name", "created_at"]


class PREFIXExampleViewSet(ModelViewSet):
    model = PREFIXExample
    serializer_class = PREFIXExampleSerializer
    search_fields = ["title"]
    filter_fields = ["category", "is_active"]
    ordering_fields = ["title", "created_at"]
'''

USERS_ADMIN = '''\
from rango_api.admin import UserAdmin, register
from .models import User

register(User, UserAdmin)
'''

URLS = '''\
from rango_api.router import Router
from . import views

router = Router()
router.register("/categories", views.PREFIXCategoryViewSet)
router.register("/examples", views.PREFIXExampleViewSet)
'''

TESTS = '''\
"""Run with: rango test"""
from apps.APPNAME.models import PREFIXCategory


def test_categories(client, run):
    """``client`` uses a new, empty database, and ``run`` calls async functions."""

    async def create():
        await PREFIXCategory.create(name="First")

    run(create)
    response = client.get("/APPNAME/categories")
    assert response.status_code in (200, 401)  # 401: the project requires login
    if response.status_code == 200:
        assert response.json()["count"] == 1
'''


# ----------------------------
# EDITING PROJECT FILES
# ----------------------------
def _with_installed_app(source: str, app: str) -> Optional[str]:
    """Return settings source with ``app`` installed, or None if that isn't possible."""
    for node in ast.parse(source).body:
        if (
            isinstance(node, ast.Assign)
            and any(getattr(t, "id", None) == "INSTALLED_APPS" for t in node.targets)
            and isinstance(node.value, ast.List)
        ):
            break
    else:
        return None
    items = node.value.elts
    if any(isinstance(i, ast.Constant) and i.value == app for i in items):
        return source

    # Insert after the last item, so existing entries and comments are untouched.
    lines = source.splitlines(keepends=True)
    if items:
        row, column = items[-1].end_lineno - 1, items[-1].end_col_offset
        entry = f',\n    "{app}"'
    else:
        row, column = node.value.lineno - 1, node.value.col_offset + 1
        entry = f'\n    "{app}",\n'
    line = lines[row].encode()  # ast columns count bytes
    lines[row] = (line[:column] + entry.encode() + line[column:]).decode()
    return "".join(lines)


def _with_include(source: str, module: str, name: str) -> str:
    """Return URLs source that serves ``module``'s router under /name."""
    imports = [n for n in ast.parse(source).body if isinstance(n, (ast.Import, ast.ImportFrom))]
    lines = source.splitlines()
    lines.insert(
        imports[-1].end_lineno if imports else 0,
        f"from {module} import router as {name}_router",
    )
    lines.append(f'router.include({name}_router, prefix="/{name}")')
    return "\n".join(lines) + "\n"


# ----------------------------
# PROJECT COMMANDS
# ----------------------------
@cli.command()
def startproject(
    name: str,
    with_users: bool = typer.Option(
        False, "--with-users", help="Include a user model and login"
    ),
):
    """Create a new project folder."""
    if with_users:
        _require_users_extra()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", name):
        _fail("project names may only contain letters, digits, '-' and '_'")
    root = Path.cwd() / name
    if root.exists():
        _fail(f"'{name}' already exists")
    (root / "apps").mkdir(parents=True)
    (root / "project").mkdir()
    for path, content in {
        "project/settings.py": SETTINGS,
        "project/urls.py": PROJECT_URLS,
        "project/views.py": PROJECT_VIEWS,
        "project/asgi.py": ASGI,
        "main.py": MAIN,
        "manage.py": MANAGE,
        ".gitignore": "__pycache__/\n.env\n.venv/\ndb.sqlite3*\n",
    }.items():
        (root / path).write_text(content, encoding="utf-8")
    if with_users:
        _add_users(root)
    typer.echo(f"Project '{name}' created!")


def _admin_source(models: str) -> str:
    """An admin.py that registers every model in a models.py."""
    names = [
        node.name for node in ast.parse(models).body
        if isinstance(node, ast.ClassDef) and any(
            getattr(base, "attr", getattr(base, "id", "")) == "Model" for base in node.bases
        ) and "abstract = True" not in (ast.get_source_segment(models, node) or "")
    ]
    lines = ["from rango_api.admin import register"]
    if names:
        lines.append(f"from .models import {', '.join(names)}")
    lines += [
        "",
        "# To choose columns, search and filters, pass your own ModelAdmin as well:",
        "# https://github.com/reshadMajumder/rango#admin-panel-optional",
        *(f"register({name})" for name in names),
    ]
    return "\n".join(lines) + "\n"


def _has_admin(root: Path) -> bool:
    urls = root / "project" / "urls.py"
    return urls.exists() and "rango_api.admin" in urls.read_text(encoding="utf-8")


def _require_users_extra():
    if importlib.util.find_spec("argon2") is None:
        _fail('users need an extra package. Run: pip install "rango-api[users]"')


def _add_users(root: Path):
    """Add the user model, login URLs and settings to a project."""
    folder = root / "apps" / "users"
    if folder.exists():
        _fail("apps/users already exists; nothing was changed")
    for models in sorted((root / "apps").glob("*/models.py")):
        if re.search(r"^class User\b", models.read_text(encoding="utf-8"), re.MULTILINE):
            _fail(f"{models.relative_to(root)} already has a User model; nothing was changed")
    _edit_project(
        root, ["rango_api.auth", "apps.users"], "rango_api.auth.urls", "auth",
        folder, {"__init__.py": "", "models.py": USERS_MODELS},
    )


def _edit_project(root, apps, urls_module, url_name, folder, files):
    """Create an app folder and register it. Changes nothing if any part can't work."""
    settings_file, urls_file = root / "project/settings.py", root / "project/urls.py"
    old_settings = new_settings = settings_file.read_text(encoding="utf-8")
    try:
        for app in apps:
            new_settings = _with_installed_app(new_settings, app)
            if new_settings is None:
                _fail("project/settings.py has no INSTALLED_APPS list")
        new_urls = _with_include(
            urls_file.read_text(encoding="utf-8"), urls_module, url_name
        )
    except (SyntaxError, OSError) as exc:
        _fail(f"cannot read the project files: {exc}")

    folder.mkdir(parents=True)
    for filename, content in files.items():
        (folder / filename).write_text(content, encoding="utf-8")
    settings_file.write_text(new_settings, encoding="utf-8")
    urls_file.write_text(new_urls, encoding="utf-8")

    if "in INSTALLED_APPS" not in old_settings:  # project from an older version
        models = ", ".join(f'"{app}.models"' for app in apps)
        typer.echo(
            f"Note: also add {models} to the models list in TORTOISE_ORM "
            "(project/settings.py)."
        )


@cli.command()
def addusers():
    """Add a user model and login to this project."""
    root = _require_project()
    _require_users_extra()
    _add_users(root)
    typer.echo(
        "Users added. Views without permission_classes now require login.\n"
        "Next: run makemigrations and migrate (or initdb in a new project), "
        "then createsuperuser."
    )


@cli.command()
def addadmin():
    """Add a web page at /admin to manage your data. Needs users."""
    root = _require_project()
    sys.path.insert(0, str(root))
    if "rango_api.auth" not in settings.INSTALLED_APPS:
        _fail("the admin needs users, so that people can log in. Run: rango addusers")
    if any(importlib.util.find_spec(name) is None for name in ("argon2", "jinja2")):
        _fail('the admin needs extra packages. Run: pip install "rango-api[admin]"')
    if _has_admin(root):
        _fail("project/urls.py already has the admin; nothing was changed")

    urls, files = root / "project" / "urls.py", {}
    try:
        source = _with_include(
            urls.read_text(encoding="utf-8"), "rango_api.admin.urls", "admin"
        )
        for models in sorted((root / "apps").glob("*/models.py")):
            target, text = models.parent / "admin.py", models.read_text(encoding="utf-8")
            if target.exists():
                continue
            is_users = re.search(r"^class User\(AbstractUser\)", text, re.MULTILINE)
            files[target] = USERS_ADMIN if is_users else _admin_source(text)
    except (SyntaxError, OSError) as exc:
        _fail(f"cannot read the project files: {exc}")
    for target, content in files.items():
        target.write_text(content, encoding="utf-8")
        typer.echo(f"Created {target.relative_to(root)}")
    urls.write_text(source, encoding="utf-8")
    typer.echo(
        "Admin added at /admin/. Every user with is_staff can change all data in it.\n"
        "Create an admin user with: rango createsuperuser"
    )


@cli.command()
def adddocs():
    """Add API docs at /docs to this project."""
    urls = _require_project() / "project" / "urls.py"
    source = urls.read_text(encoding="utf-8")
    if "rango_api.docs" in source:
        _fail("project/urls.py already has the API docs; nothing was changed")
    try:
        urls.write_text(_with_include(source, "rango_api.docs", "docs"), encoding="utf-8")
    except SyntaxError as exc:
        _fail(f"cannot read the project files: {exc}")
    typer.echo(
        "API docs added at /docs/. They are public, or admin-only if the project has "
        "users.\nWith RANGO_DEBUG=1, everyone can see them."
    )


@cli.command()
def startapp(name: str):
    """Create an app in apps/ and add it to the project."""
    root = _require_project()
    if not re.fullmatch(r"[a-z][a-z0-9_]*", name) or keyword.iskeyword(name):
        _fail("app names must be lowercase Python names, such as 'blog' or 'user_posts'")
    if name in ("admin", "auth", "docs"):
        _fail(f"'{name}' is reserved for built-in URLs; choose another name")
    folder = root / "apps" / name
    if folder.exists():
        _fail(f"apps/{name} already exists; nothing was changed")

    prefix = "".join(part.capitalize() for part in name.split("_"))
    files = {
        "__init__.py": "",
        "models.py": MODELS,
        "serializers.py": SERIALIZERS,
        "views.py": VIEWS,
        "urls.py": URLS,
        "tests.py": TESTS,
    }
    if _has_admin(root):
        files["admin.py"] = _admin_source(MODELS)
    _edit_project(root, [f"apps.{name}"], f"apps.{name}.urls", name, folder, {
        filename: template.replace("PREFIX", prefix).replace("APP_", f"{name}_")
        .replace("APPNAME", name)
        for filename, template in files.items()
    })
    typer.echo(f"App '{name}' created. Its URLs start with /{name}/")


# ----------------------------
# DB COMMANDS
# ----------------------------
@cli.command()
def initdb():
    """Set up migrations and create the database tables. Run once per project."""
    _require_project()
    # Aerich recommends Tortoise's own migrations here. Those can delete related rows
    # on SQLite (see DATABASE_GUIDE.md), so don't send people there.
    os.environ["AERICH_NO_TORTOISE_V1_WARNING"] = "1"
    _run("aerich", "init", "-t", "project.settings.TORTOISE_ORM")
    _run("aerich", "init-db")
    typer.echo("Database initialized.")


@cli.command()
def makemigrations(
    message: str = typer.Argument("auto", help="Short description of the change"),
    message_option: Optional[str] = typer.Option(None, "--message", "-m"),
):
    """Create a migration after changing models."""
    _require_project()
    name = re.sub(r"\W+", "_", message_option or message).strip("_") or "auto"
    _run("aerich", "migrate", "--name", name)


@cli.command()
def migrate():
    """Apply pending migrations."""
    _require_project()
    _run("aerich", "upgrade")


@cli.command("migrate_status")
@cli.command("migrate-status", hidden=True)
def migrate_status():
    """List all migrations, then the ones not applied yet."""
    _require_project()
    typer.echo("All migrations:")
    _run("aerich", "history")
    typer.echo("\nNot applied yet:")
    _run("aerich", "heads")


# ----------------------------
# USER COMMANDS
# ----------------------------
def _with_database(action):
    """Run ``action(User)`` with the project's database, reporting expected errors."""
    from .auth.models import get_user_model

    async def run():
        try:
            await init_db()
            return await action(get_user_model())
        finally:
            await close_db()

    try:
        return asyncio.run(run())
    except ValidationError as exc:
        _fail(" ".join(str(message) for message in exc.errors.values()))
    except IntegrityError:
        _fail("that username or email is already taken")
    except (ImproperlyConfigured, ORMValidationError) as exc:
        _fail(str(exc))
    except OperationalError as exc:
        _fail(f"{exc}. Have you run initdb and migrate?")


def _require_users():
    root = _require_project()
    sys.path.insert(0, str(root))  # the installed "rango" script doesn't have it
    if "rango_api.auth" not in settings.INSTALLED_APPS:
        _fail("this project has no users. Run: rango addusers")
    _require_users_extra()


def _new_password() -> str:
    return os.environ.get("RANGO_PASSWORD") or typer.prompt(
        "Password", hide_input=True, confirmation_prompt=True
    )


@cli.command()
def createsuperuser(
    username: Optional[str] = typer.Option(None),
    email: Optional[str] = typer.Option(None),
):
    """Create an admin user. Set RANGO_PASSWORD to skip the password prompt."""
    _require_users()
    if username is None:
        username = typer.prompt("Username")
    if email is None:
        email = typer.prompt("Email (optional)", default="", show_default=False)
    password = _new_password()
    _with_database(lambda User: User.create_user(
        username, password, email=email or None, is_staff=True
    ))
    typer.echo("Admin user created.")


@cli.command()
def changepassword(username: str):
    """Set a user's password and log them out everywhere."""
    _require_users()
    from .auth.models import normalize

    password = _new_password()

    async def change(User):
        user = await User.filter(username=normalize(username)).first()
        if user is None:
            raise ValidationError({"username": f"There is no user {username!r}."})
        await user.set_password(password)

    _with_database(change)
    typer.echo("Password changed.")


# ----------------------------
# DEVELOPER COMMANDS
# ----------------------------
@cli.command()
def shell():
    """Open a Python prompt with your models loaded. ``await`` works directly."""
    root = _require_project()
    sys.path.insert(0, str(root))
    from .shell import run_shell

    try:
        run_shell()
    except (ImproperlyConfigured, OperationalError) as exc:
        _fail(str(exc))


@cli.command(context_settings={
    "allow_extra_args": True, "ignore_unknown_options": True, "help_option_names": [],
})
def test(context: typer.Context):
    """Run the project's tests, with a temporary database. Takes pytest's options."""
    _require_project()
    for package in ("pytest", "httpx2"):
        if importlib.util.find_spec(package) is None:
            _fail('tests need extra packages. Run: pip install "rango-api[test]"')
    _run(
        "pytest", "-p", "rango_api.testing", "--import-mode=importlib",
        "-o", "python_files=test_*.py *_test.py tests.py",
        "-o", "consider_namespace_packages=true", *context.args,
    )


@cli.command()
def check(
    deploy: bool = typer.Option(False, "--deploy", help="Also check the settings for a public server"),
):
    """Look for mistakes in views and settings. Doesn't use the database."""
    root = _require_project()
    sys.path.insert(0, str(root))
    from .checks import check_deployment, check_views

    try:
        app = importlib.import_module("project.asgi").app
        errors, public = asyncio.run(check_views(app))
    except ImproperlyConfigured as exc:
        _fail(str(exc))
    warnings = []
    if deploy:
        more, warnings = check_deployment()
        errors += more
    for label in public:
        typer.echo(f"Public:  {label}: anyone can make changes")
    for message in warnings:
        typer.echo(f"Warning: {message}")
    for message in errors:
        typer.echo(f"Error:   {message}", err=True)
    if errors:
        raise typer.Exit(code=1)
    typer.echo("No errors found.")


# ----------------------------
# RUN SERVER
# ----------------------------
@cli.command()
def runserver(
    host: str = typer.Argument("127.0.0.1"),
    port: int = typer.Argument(8000),
    host_option: Optional[str] = typer.Option(None, "--host"),
    port_option: Optional[int] = typer.Option(None, "--port"),
):
    """Start the development server, which reloads when code changes."""
    _require_project()
    if os.environ.get("RANGO_DEBUG") != "1":
        typer.echo("Tip: set RANGO_DEBUG=1 to see tracebacks in responses.")
    _run(
        "uvicorn", "project.asgi:app", "--reload",
        "--host", host_option or host, "--port", str(port_option or port),
    )


def main():
    """Entry point for the ``rango`` command."""
    cli()


if __name__ == "__main__":
    main()
