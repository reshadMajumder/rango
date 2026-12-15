"""The scaffold and management commands, run in a temporary project."""
import os
import shutil
import subprocess
import sys

import pytest
from typer.testing import CliRunner

from rango_api import cli as cli_module
from rango_api.cli import _with_installed_app, cli


def rango(*args, cwd, **env):
    return subprocess.run(
        [sys.executable, "-m", "rango_api.cli", *args], cwd=cwd, text=True,
        capture_output=True, encoding="utf-8",
        env={**os.environ, "PYTHONPATH": os.getcwd(), "PYTHONIOENCODING": "utf-8",
             **env},
    )


def ok(*args, cwd, **env):
    result = rango(*args, cwd=cwd, **env)
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


@pytest.fixture
def project(tmp_path):
    ok("startproject", "my-site", cwd=tmp_path)
    return tmp_path / "my-site"


@pytest.fixture
def user_project(tmp_path):
    ok("startproject", "my-site", "--with-users", cwd=tmp_path)
    return tmp_path / "my-site"


def python(code, cwd, *path):
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=cwd, text=True, capture_output=True,
        env={**os.environ, "PYTHONPATH": os.pathsep.join([os.getcwd(), *map(str, path)])},
    )
    assert result.returncode == 0, result.stderr


NO_USERS = """
import sys
sys.modules["argon2"] = sys.modules["jinja2"] = None  # as if they aren't installed
from starlette.testclient import TestClient
from project.asgi import app
with TestClient(app) as c:
    assert c.get("/").status_code == 200
    assert c.get("/shop/categories").status_code == 200
    for method, url in (("POST", ""), ("PUT", "/1"), ("PATCH", "/1"), ("DELETE", "/1")):
        refused = c.request(method, "/shop/categories" + url, json={"name": "a"})
        assert refused.status_code == 403, refused.text
        assert "www-authenticate" not in refused.headers
    assert c.get("/", headers={"Authorization": "Bearer x"}).status_code == 200
    assert c.get("/auth/me").status_code == 404
    from apps.shop.views import ShopCategoryViewSet
    from rango_api import AllowAny, IsAuthenticated
    ShopCategoryViewSet.permission_classes = [AllowAny]
    assert c.post("/shop/categories", json={"name": "a"}).status_code == 201
    ShopCategoryViewSet.permission_classes = [IsAuthenticated]
    assert c.get("/shop/categories").status_code == 403
assert not any(
    name.startswith(("rango_api.auth", "rango_api.admin")) for name in sys.modules
)
"""


def test_project_without_users(project, monkeypatch, db_url):
    if not db_url.startswith("sqlite"):
        monkeypatch.setenv("DATABASE_URL", db_url)
    assert [p.name for p in (project / "apps").iterdir()] == []
    for file in project.rglob("*.py"):
        assert "auth" not in file.read_text().lower(), file
    ok("startapp", "shop", cwd=project)
    ok("initdb", cwd=project)
    python(NO_USERS, project, project)
    for command in (["createsuperuser"], ["changepassword", "x"]):
        result = rango(*command, cwd=project)
        assert result.returncode == 1 and "rango addusers" in result.stderr


ADDED = """
from starlette.testclient import TestClient
from project.asgi import app
with TestClient(app) as c:
    assert c.get("/shop/categories").status_code == 401
    login = c.post("/auth/token", json={"username": "admin", "password": "first-password"})
    c.headers["Authorization"] = "Bearer " + login.json()["token"]
    assert c.get("/shop/categories").json()["count"] == 0
"""


def test_users_can_be_added_and_removed_later(project, monkeypatch, db_url):
    if not db_url.startswith("sqlite"):
        monkeypatch.setenv("DATABASE_URL", db_url)
    ok("startapp", "shop", cwd=project)
    ok("initdb", cwd=project)
    settings, urls = project / "project/settings.py", project / "project/urls.py"
    before = settings.read_text(), urls.read_text()

    assert "now require login" in ok("addusers", cwd=project)
    ok("makemigrations", "users", cwd=project)
    ok("migrate", cwd=project)
    ok("createsuperuser", "--username", "admin", "--email", "", cwd=project,
       RANGO_PASSWORD="first-password")
    python(ADDED, project, project)
    assert rango("addusers", cwd=project).returncode == 1

    settings.write_text(before[0])
    urls.write_text(before[1])
    shutil.rmtree(project / "apps" / "users")
    ok("makemigrations", "no users", cwd=project)
    if rango("migrate", cwd=project).returncode:
        # Aerich drops tables in a random order, which Postgres may refuse. Nothing
        # has changed then, and this is the fix that the README describes.
        [migration] = (project / "migrations/models").glob("*no_users.py")
        source = migration.read_text()
        tokens = '        DROP TABLE IF EXISTS "auth_tokens";'
        users = '        DROP TABLE IF EXISTS "users";'
        assert tokens in source and users in source
        source = source.replace(tokens, "").replace(users, f"{tokens}\n{users}")
        migration.write_text(source)
        ok("migrate", cwd=project)
    python(NO_USERS, project, project)


def test_addusers_refuses_a_second_user_model(project):
    ok("startapp", "people", cwd=project)
    models = project / "apps/people/models.py"
    models.write_text("from tortoise import models\n\nclass User(models.Model):\n    pass\n")
    before = (project / "project/settings.py").read_text()
    result = rango("addusers", cwd=project)
    assert result.returncode == 1 and "already has a User model" in result.stderr
    assert (project / "project/settings.py").read_text() == before
    assert not (project / "apps/users").exists()


def test_missing_password_package_is_explained(tmp_path):
    (tmp_path / "block").mkdir()
    (tmp_path / "block" / "sitecustomize.py").write_text(
        "import importlib.util as u\n"
        "real = u.find_spec\n"
        "u.find_spec = lambda n, *a: None if n == 'argon2' else real(n, *a)\n"
    )
    path = os.pathsep.join([str(tmp_path / "block"), os.getcwd()])
    result = rango("startproject", "x", "--with-users", cwd=tmp_path, PYTHONPATH=path)
    assert result.returncode == 1 and "rango-api[users]" in result.stderr
    assert not (tmp_path / "x").exists()
    python(
        "import sys; sys.modules['argon2'] = None\n"
        "from rango_api import ImproperlyConfigured\n"
        "try: import rango_api.auth.models\n"
        "except ImproperlyConfigured as e: assert 'rango-api[users]' in str(e)\n"
        "else: raise SystemExit('no error')", tmp_path,
    )


SMOKE = """
from starlette.testclient import TestClient
from project.asgi import app
from project.settings import INSTALLED_APPS
assert INSTALLED_APPS == ["rango_api.auth", "apps.users", "apps.blog", "apps.shop"]
assert app.debug is False
with TestClient(app) as c:
    assert c.get("/").status_code == 200
    assert c.get("/blog/categories").status_code == 401
    login = c.post("/auth/token", json={"username": "ADMIN", "password": "second-password"})
    assert login.status_code == 200, login.text
    c.headers["Authorization"] = "Bearer " + login.json()["token"]
    assert c.get("/auth/me").json()["is_staff"] is True
    for name in ("blog", "shop"):
        made = c.post(f"/{name}/categories", json={"name": "a"})
        assert made.status_code == 201, made.text
        made = c.post(f"/{name}/examples", json={"title": "t", "category": 1})
        assert made.json()["category"]["name"] == "a", made.text
        assert c.get(f"/{name}/categories").json()["count"] == 1
    assert "access-control-allow-origin" not in c.get("/", headers={"Origin": "x"}).headers
"""


def test_two_apps_full_workflow_from_another_folder(user_project, tmp_path, monkeypatch, db_url):
    project = user_project
    if not db_url.startswith("sqlite"):  # otherwise use the project's own default
        monkeypatch.setenv("DATABASE_URL", db_url)
    ok("startapp", "blog", cwd=project)
    ok("startapp", "shop", cwd=project)
    assert "native migrations" not in ok("initdb", cwd=project)
    admin = ["createsuperuser", "--username", "Admin", "--email", ""]
    assert "at least" in rango(*admin, cwd=project, RANGO_PASSWORD="short").stderr
    ok(*admin, cwd=project, RANGO_PASSWORD="first-password")
    again = rango(*admin, cwd=project, RANGO_PASSWORD="first-password")
    assert again.returncode == 1 and "already taken" in again.stderr
    ok("changepassword", "admin", cwd=project, RANGO_PASSWORD="second-password")
    missing = rango("changepassword", "bob", cwd=project, RANGO_PASSWORD="second-password")
    assert missing.returncode == 1 and "no user" in missing.stderr
    python(SMOKE, tmp_path, project)

    models = project / "apps" / "blog" / "models.py"
    models.write_text(models.read_text().replace(
        "    title =", "    subtitle = fields.CharField(max_length=9, null=True)\n    title ="
    ))
    ok("makemigrations", "add a subtitle", cwd=project)
    pending = ok("migrate_status", cwd=project).split("Not applied yet:")[1]
    assert "add_a_subtitle" in pending
    ok("migrate", cwd=project)
    pending = ok("migrate_status", cwd=project).split("Not applied yet:")[1]
    assert "add_a_subtitle" not in pending


def test_startapp_never_overwrites(project):
    ok("startapp", "blog", cwd=project)
    models = project / "apps" / "blog" / "models.py"
    models.write_text("# my work")
    settings = (project / "project" / "settings.py").read_text()
    assert rango("startapp", "blog", cwd=project).returncode == 1
    assert models.read_text() == "# my work"
    assert (project / "project" / "settings.py").read_text() == settings


@pytest.mark.parametrize("name", ["../../escaped", "my-app", "class", "1a", "Blog", "", "auth", "admin", "docs"])
def test_bad_app_names(project, name):
    before = sorted(project.parent.rglob("*"))
    assert rango("startapp", name, cwd=project).returncode != 0
    assert sorted(project.parent.rglob("*")) == before


def test_bad_project_name(tmp_path):
    assert rango("startproject", "../x", cwd=tmp_path).returncode == 1


def test_failed_migrate_reports_failure(project):
    result = rango("migrate", cwd=project)
    assert result.returncode != 0
    assert "success" not in (result.stdout + result.stderr).lower()


@pytest.mark.parametrize("source", [
    "INSTALLED_APPS = []\n",
    'INSTALLED_APPS = ["apps.a"]\n',
    'INSTALLED_APPS = [\n    "apps.a",  # keep ]\n    "apps.b",\n]\n',
    'X = "é"; INSTALLED_APPS = ["é"]\nY = 1\n',
])
def test_installed_apps_edit(source):
    before, after = {}, {}
    exec(source, before)
    exec(_with_installed_app(source, "apps.new"), after)
    assert after["INSTALLED_APPS"] == [*before["INSTALLED_APPS"], "apps.new"]
    assert "# keep" not in source or "# keep" in _with_installed_app(source, "apps.new")


@pytest.mark.parametrize("args", [["0.0.0.0", "9000"], ["--host", "0.0.0.0", "--port", "9000"]])
def test_runserver_arguments(project, monkeypatch, args):
    calls = []
    monkeypatch.chdir(project)
    monkeypatch.setattr(cli_module, "_run", lambda *a: calls.append(a))
    assert CliRunner().invoke(cli, ["runserver", *args]).exit_code == 0
    assert calls[0][-4:] == ("--host", "0.0.0.0", "--port", "9000")


def test_generated_tests_pass_and_never_touch_the_real_database(project):
    ok("startapp", "shop", cwd=project)
    ok("startapp", "blog", cwd=project)
    assert "2 passed" in ok("test", "-q", "-p", "no:cacheprovider", cwd=project)
    assert not (project / "db.sqlite3").exists()
    (project / "apps/shop/tests.py").write_text("def test_no():\n    assert False\n")
    failed = rango("test", "-q", "-k", "test_no", "-p", "no:cacheprovider", cwd=project)
    assert failed.returncode == 1 and "1 failed" in failed.stdout


def test_generated_tests_pass_with_users(user_project):
    ok("startapp", "shop", cwd=user_project)
    assert "1 passed" in ok("test", "-q", "-p", "no:cacheprovider", cwd=user_project)


def test_check(project):
    ok("startapp", "shop", cwd=project)
    assert "No errors" in ok("check", cwd=project)
    assert not (project / "db.sqlite3").exists()  # it only looks at the code

    views = project / "apps/shop/views.py"
    good = views.read_text()
    views.write_text(good.replace('["name"]', '["nmae"]'))
    result = rango("check", cwd=project)
    assert result.returncode == 1 and "nmae" in result.stderr

    views.write_text(good.replace(
        "class ShopCategoryViewSet(ModelViewSet):",
        "from rango_api import AllowAny\n"
        "class ShopCategoryViewSet(ModelViewSet):\n    permission_classes = [AllowAny]",
    ))
    result = ok("check", cwd=project)
    assert "DELETE /shop/categories/{id} (ShopCategoryViewSet): anyone" in result
    assert "Example" not in result

    result = rango("check", "--deploy", cwd=project, RANGO_DEBUG="1")
    assert result.returncode == 1
    assert "DEBUG" in result.stderr and "ALLOWED_HOSTS" in result.stderr
    assert "HSTS" in ok("check", "--deploy", cwd=project, ALLOWED_HOSTS="example.com")


def test_adddocs(project):
    ok("startapp", "shop", cwd=project)
    assert "rango_api.docs" not in (project / "project/urls.py").read_text()
    ok("adddocs", cwd=project)
    assert rango("adddocs", cwd=project).returncode == 1
    assert rango("startapp", "docs", cwd=project).returncode == 1
    ok("initdb", cwd=project)
    python("""
import sys
from starlette.testclient import TestClient
from project.asgi import app
with TestClient(app) as c:
    assert c.get("/docs").status_code == 200
    assert "/shop/categories/{id}" in c.get("/docs/openapi.json").json()["paths"]
""", project, project)


def test_shell(project, monkeypatch, db_url):
    if not db_url.startswith("sqlite"):
        monkeypatch.setenv("DATABASE_URL", db_url)
    ok("startapp", "shop", cwd=project)
    ok("initdb", cwd=project)
    result = subprocess.run(
        [sys.executable, "-m", "rango_api.cli", "shell"], cwd=project, text=True,
        capture_output=True, env={**os.environ, "PYTHONPATH": os.getcwd()},
        input="await ShopCategory.create(name='x')\n"
              "print('count', await ShopCategory.all().count())\n"
              "1 / 0\nfor c in await ShopCategory.all():\n    print('name', c.name)\n\n",
    )
    assert result.returncode == 0, result.stderr
    assert "count 1" in result.stdout and "name x" in result.stdout
    assert "ZeroDivisionError" in result.stderr


ADMIN = """
from starlette.testclient import TestClient
from project.asgi import app
from rango_api import settings
with settings.override(SESSION_COOKIE_SECURE=False), TestClient(
    app, headers={"Origin": "http://testserver"}
) as c:
    assert "/admin/login" in str(c.get("/admin/").url)
    home = c.post("/admin/login", data={"username": "admin", "password": "first-password"})
    for name in ("User", "Shop category", "Shop example", "Blog category"):
        assert f">{name}</a>" in home.text, name
    made = c.post("/admin/data/shopcategory/add", data={"name": "Books"})
    assert "Added." in made.text and "Books" in made.text
    assert c.get("/shop/categories").json()["count"] == 1
"""


def test_addadmin(user_project, monkeypatch, db_url):
    project = user_project
    if not db_url.startswith("sqlite"):
        monkeypatch.setenv("DATABASE_URL", db_url)
    ok("startapp", "shop", cwd=project)
    assert not list((project / "apps").glob("*/admin.py"))
    ok("addadmin", cwd=project)
    assert rango("addadmin", cwd=project).returncode == 1
    assert rango("startapp", "admin", cwd=project).returncode == 1
    ok("startapp", "blog", cwd=project)  # apps made later are registered too
    ok("initdb", cwd=project)
    ok("createsuperuser", "--username", "admin", "--email", "", cwd=project,
       RANGO_PASSWORD="first-password")
    python(ADMIN, project, project)
    assert "No errors" in ok("check", cwd=project)
    assert "2 passed" in ok("test", "-q", "-p", "no:cacheprovider", cwd=project)

    file = project / "apps/shop/admin.py"
    file.write_text(
        "from rango_api.admin import ModelAdmin, register\n"
        "from .models import ShopCategory\n"
        "class A(ModelAdmin):\n    list_display = ['nmae']\n"
        "register(ShopCategory, A)\n"
    )
    result = rango("check", cwd=project)
    assert result.returncode == 1 and "nmae" in result.stderr


def test_addadmin_needs_users_and_keeps_existing_files(project):
    result = rango("addadmin", cwd=project)
    assert result.returncode == 1 and "rango addusers" in result.stderr
    ok("startapp", "shop", cwd=project)
    (project / "apps/shop/admin.py").write_text("# mine\n")
    ok("addusers", cwd=project)
    ok("addadmin", cwd=project)
    assert (project / "apps/shop/admin.py").read_text() == "# mine\n"
    assert "UserAdmin" in (project / "apps/users/admin.py").read_text()
