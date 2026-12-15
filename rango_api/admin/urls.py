import importlib
import importlib.util

from ..conf import settings
from ..router import Router
from . import views

# Load every app's admin.py, which registers its models.
for _app in settings.INSTALLED_APPS:
    if importlib.util.find_spec(f"{_app}.admin"):
        importlib.import_module(f"{_app}.admin")

router = Router()
router.add("/", views.IndexPage)
router.add("/login", views.LoginPage, methods=["GET", "POST"])
router.add("/logout", views.LogoutPage, methods=["POST"])
router.add("/data/{model}", views.ListPage)
router.add("/data/{model}/add", views.AddPage, methods=["GET", "POST"])
router.add("/data/{model}/edit", views.EditPage, methods=["GET", "POST"])
router.add("/data/{model}/delete", views.DeletePage, methods=["GET", "POST"])
router.add("/data/{model}/password", views.PasswordPage, methods=["GET", "POST"])
for _route in router.routes:
    _route.include_in_schema = False
