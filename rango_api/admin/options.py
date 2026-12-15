"""What the admin shows for each model, and the rules for changing it."""
import re

from tortoise import Tortoise
from tortoise.fields import CASCADE, BinaryField, JSONField
from tortoise.fields.relational import (
    BackwardFKRelation,
    ForeignKeyFieldInstance,
    ManyToManyFieldInstance,
)
from tortoise.models import Model

from ..auth.passwords import hash_password, validate_password
from ..exceptions import ImproperlyConfigured, ValidationError
from ..filters import find_column, ordering_key
from ..generics import GenericView
from ..serializers import ModelSerializer
from .forms import FormField

registry = {}


def register(model, admin_class=None):
    """Show ``model`` in the admin."""
    admin = (admin_class or ModelAdmin)(model)
    if admin.slug in registry and registry[admin.slug].model is not model:
        raise ImproperlyConfigured(f"Two models named {model.__name__} are registered")
    registry[admin.slug] = admin


def words(name: str) -> str:
    """"created_at" and "ShopCategory" as "Created at" and "Shop category"."""
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])|_+", " ", name).strip().capitalize()


def label_of(obj) -> str:
    """A name for an object, even if its model has no ``__str__``."""
    if type(obj).__str__ is Model.__str__:
        return f"{words(type(obj).__name__)} {obj.pk}"
    return str(obj)


class ModelAdmin:
    """Options for one model. Every option is optional."""

    title = None  # defaults to the model's name
    # Columns of the list: fields, properties, or methods of this class taking (obj).
    list_display = None
    search_fields = []
    filter_fields = []
    ordering = []
    page_size = 50
    # Fields of the form. Defaults to every column that isn't private.
    fields = None
    readonly_fields = []

    def __init__(self, model):
        self.model = model
        self.slug = model.__name__.lower()
        self.title = self.title or words(model.__name__)
        self._view = None

    # ---- Hooks ----
    def get_queryset(self, request):
        """Override to limit which rows admins can see, change and delete."""
        return self.model.all()

    async def has_permission(self, request, action: str, obj=None) -> bool:
        """``action`` is "view", "add", "change" or "delete".

        Only users with ``is_staff`` get this far.
        """
        return True

    async def before_save(self, request, data: dict, obj=None) -> dict:
        """Change validated values, or raise ValidationError. ``obj`` is None for a new
        object, and otherwise ``data`` only has the fields that changed."""
        return data

    async def save(self, request, data: dict, obj=None):
        return await self.view._save(obj, data)

    async def delete(self, request, obj):
        await obj.delete()

    def extra_fields(self, obj=None) -> list:
        """Form fields that aren't columns. ``before_save`` gets their text."""
        return []

    # ---- Internals ----
    @property
    def view(self) -> GenericView:
        """Validates and saves with the same code as the API views."""
        if self._view is None:
            meta = type("Meta", (), {"model": self.model, "fields": self.form_names()})
            serializer = type(f"{self.model.__name__}Admin", (ModelSerializer,), {"Meta": meta})
            self._view = type("AdminView", (GenericView,), {
                "model": self.model, "serializer_class": serializer,
            })()
        return self._view

    @property
    def private(self) -> set:
        return set(getattr(self.model, "private_fields", ()))

    def _columns(self) -> list:
        """Every column and many-to-many relation that may be shown."""
        fields_map = self.model._meta.fields_map
        raw_keys = {
            f.source_field for f in fields_map.values()
            if isinstance(f, ForeignKeyFieldInstance)
        }
        return [
            name for name, field in fields_map.items()
            if name not in raw_keys and name not in self.private
            and not isinstance(field, (BackwardFKRelation, BinaryField))
            and not getattr(field, "_generated", False)
        ]

    def all_fields(self) -> list:
        return list(self.fields) if self.fields is not None else self._columns()

    def is_automatic(self, name: str) -> bool:
        field = self.model._meta.fields_map.get(name)
        return (
            field is None
            or getattr(field, "auto_now", False) or getattr(field, "auto_now_add", False)
            or (field.pk and not field.required)
        )

    def form_names(self) -> list:
        """The fields that can be edited."""
        names = [
            name for name in self.all_fields()
            if name not in self.readonly_fields and not self.is_automatic(name)
        ]
        return names or [self.model._meta.pk_attr]

    def display_names(self) -> list:
        if self.list_display is not None:
            return list(self.list_display)
        fields_map = self.model._meta.fields_map
        simple = [
            name for name in self._columns()
            if not isinstance(fields_map[name], (ManyToManyFieldInstance, JSONField))
        ]
        return simple[:6]

    def is_sortable(self, name: str) -> bool:
        field = self.model._meta.fields_map.get(name)
        return field is not None and not getattr(field, "related_model", None) and (
            not isinstance(field, (JSONField, BinaryField))
        )

    def value_of(self, obj, name: str):
        """The value of a list column or a read-only field."""
        if name not in self.model._meta.fields_map:
            method = getattr(type(self), name, None)
            if callable(method):
                return method(self, obj)
        value = getattr(obj, name)
        return label_of(value) if isinstance(value, Model) else value

    def foreign_keys(self, names) -> list:
        fields_map = self.model._meta.fields_map
        return [n for n in names if isinstance(fields_map.get(n), ForeignKeyFieldInstance)]

    def check(self):
        """Raise ImproperlyConfigured for a mistake in the options."""
        fields_map, name = self.model._meta.fields_map, type(self).__name__
        for option in ("list_display", "fields", "readonly_fields"):
            for field in getattr(self, option) or ():
                if field in self.private:
                    raise ImproperlyConfigured(f"{name}.{option}: {field!r} is private")
                known = field in fields_map or hasattr(self.model, field)
                if option == "list_display":
                    known = known or callable(getattr(type(self), field, None))
                    if isinstance(
                        fields_map.get(field), (ManyToManyFieldInstance, BackwardFKRelation)
                    ):
                        raise ImproperlyConfigured(
                            f"{name}.list_display: {field!r} has many values per row"
                        )
                if not known:
                    raise ImproperlyConfigured(
                        f"{name}.{option}: {self.model.__name__} has no {field!r}"
                    )
        for path in (*self.search_fields, *self.filter_fields):
            find_column(self.model, path)
        for path in self.ordering:
            ordering_key(self.model, path)
        self.view.serializer_class._schema(True, False)


class UserAdmin(ModelAdmin):
    """For the project's ``User`` model. Passwords are set, but never shown."""

    has_passwords = True
    list_display = ["username", "email", "is_staff", "is_active", "date_joined"]
    search_fields = ["username", "email"]
    filter_fields = ["is_staff", "is_active"]
    ordering = ["username"]

    def extra_fields(self, obj=None):
        if obj is not None:
            return []
        return [FormField("password", "Password", "password", required=True)]

    async def before_save(self, request, data, obj=None):
        if obj is None:
            password = data.pop("password")
            validate_password(password, data.get("username"), data.get("email"))
            return {**data, "password_hash": await hash_password(password)}
        if obj.pk == request.user.pk:
            for name in ("is_staff", "is_active"):
                if data.get(name) is False:
                    raise ValidationError({name: "You can't remove your own access."})
        return data

    async def delete(self, request, obj):
        if obj.pk == request.user.pk:
            raise ValidationError({"detail": "You can't delete your own account."})
        await super().delete(request, obj)


async def deleted_with(obj) -> list:
    """What the database deletes along with ``obj``, as (name, count, more) tuples.

    ``more`` means that the count is a minimum, because rows can refer to each other.
    """
    found, seen = [], set()

    async def walk(model, path):
        for app in Tortoise.apps.values():
            for child in app.values():
                for name in sorted(child._meta.fk_fields | child._meta.o2o_fields):
                    field = child._meta.fields_map[name]
                    if field.related_model is not model or field.on_delete != CASCADE:
                        continue
                    if (child, name) in seen:
                        continue
                    seen.add((child, name))
                    key = f"{name}__{path}"
                    count = await child.filter(**{key: obj.pk}).count()
                    if count:
                        loops = child is model or child is type(obj)
                        found.append((words(child.__name__), count, loops))
                        await walk(child, key)

    await walk(type(obj), type(obj)._meta.pk_attr)
    return found
