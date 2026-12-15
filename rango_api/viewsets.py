"""One class for all of a model's endpoints."""
from .exceptions import ImproperlyConfigured
from .generics import ListCreateView, RetrieveUpdateDeleteView


class ModelViewSet(ListCreateView, RetrieveUpdateDeleteView):
    """List, create, retrieve, update and delete, with every hook of both views.

    Add it with ``router.register("/products", ProductViewSet)``.
    """

    # For a read-only API, use ["GET"].
    http_methods = ["GET", "POST", "PUT", "PATCH", "DELETE"]

    async def get(self, request, id=None):
        if "id" in request.path_params:
            return await RetrieveUpdateDeleteView.get(self, request, id)
        return await ListCreateView.get(self, request)


def action(detail: bool, methods=("POST",), path=None, permission_classes=None):
    """Give a ModelViewSet method its own URL.

    :param detail: True for ``/products/{id}/publish`` (the method receives ``id``),
        False for ``/products/publish``
    :param path: the last part of the URL. Defaults to the method's name.
    :param permission_classes: replaces the viewset's permissions for this action

    Call ``self.get_object_or_404(request, id)`` to load the object: it applies
    ``get_queryset`` and the object permissions.
    """
    if not isinstance(detail, bool):
        raise ImproperlyConfigured("Use @action(detail=True) or @action(detail=False)")

    def mark(function):
        function.rango_action = {
            "detail": detail, "methods": list(methods),
            "path": path or function.__name__,
            "permission_classes": permission_classes,
        }
        return function

    return mark
