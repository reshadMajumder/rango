"""Rango: a Django-like async API framework built on Starlette."""

__version__ = "0.1.0"
__author__ = "Jahidul Hassan Reshad"
__email__ = "hassanjahidul365@gmail.com"

from .conf import settings
from .core import RangoApp
from .db import init_db
from .exceptions import ImproperlyConfigured, ValidationError
from .generics import GenericView, ListCreateView, RetrieveUpdateDeleteView
from .middleware import SimpleCORSMiddleware
from .permissions import (
    AllowAny,
    BasePermission,
    IsAdminUser,
    IsAuthenticated,
    IsAuthenticatedOrReadOnly,
    ReadOnly,
)
from .router import Router
from .serializers import ModelSerializer
from .throttling import RateLimit
from .viewsets import ModelViewSet, action

__all__ = [
    "AllowAny",
    "BasePermission",
    "GenericView",
    "ImproperlyConfigured",
    "IsAdminUser",
    "IsAuthenticated",
    "IsAuthenticatedOrReadOnly",
    "ListCreateView",
    "ModelSerializer",
    "ModelViewSet",
    "RangoApp",
    "RateLimit",
    "ReadOnly",
    "RetrieveUpdateDeleteView",
    "Router",
    "SimpleCORSMiddleware",
    "ValidationError",
    "action",
    "init_db",
    "settings",
]
