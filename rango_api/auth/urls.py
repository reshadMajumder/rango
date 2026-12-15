from ..router import Router
from . import views

router = Router()
router.add("/token", views.TokenView, methods=["POST"])
router.add("/login", views.LoginView, methods=["POST"])
router.add("/logout", views.LogoutView, methods=["POST"])
router.add("/me", views.CurrentUserView, methods=["GET"])
router.add("/password", views.PasswordView, methods=["POST"])
