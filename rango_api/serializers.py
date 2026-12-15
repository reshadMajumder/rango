"""Model serializers: Pydantic validation for input, plain dicts for output."""
from datetime import datetime, timezone
from enum import Enum
from typing import Annotated, Any, Optional

from pydantic import AfterValidator, BeforeValidator, ConfigDict, Field, create_model
from pydantic import ValidationError as PydanticValidationError
from tortoise import timezone as orm_timezone
from tortoise.fields import DatetimeField, DecimalField, JSONField
from tortoise.fields.relational import (
    BackwardFKRelation,
    ForeignKeyFieldInstance,
    ManyToManyFieldInstance,
)
from tortoise.models import Model

from .exceptions import ImproperlyConfigured

# Field constraints Tortoise and Pydantic both understand.
_CONSTRAINTS = {"ge", "le", "max_length"}
_MESSAGES = {"missing": "This field is required.", "extra_forbidden": "Unknown field."}


def _storable(value: datetime) -> datetime:
    if value.tzinfo is None:
        if not orm_timezone.get_use_tz():
            return value
        value = orm_timezone.make_aware(value)
    try:
        value.astimezone(timezone.utc)  # Postgres converts it to UTC
    except OverflowError:
        raise ValueError("Date is out of range")
    return value


def python_type(field) -> Any:
    """The Pydantic type that validates values for a Tortoise column."""
    if isinstance(field, JSONField):
        return Any
    kind = getattr(field, "enum_type", None)
    if kind:
        return kind
    if isinstance(field, DatetimeField):
        return Annotated[datetime, AfterValidator(_storable)]
    constraints = {k: v for k, v in field.constraints.items() if k in _CONSTRAINTS}
    if isinstance(field, DecimalField):  # Tortoise would silently round these
        constraints.update(
            max_digits=field.max_digits, decimal_places=field.decimal_places
        )
    return Annotated[field.field_type, Field(**constraints)] if constraints else field.field_type


def _unwrap_id(value):
    """Accept a related object such as {"id": 1} in place of its id."""
    return value["id"] if isinstance(value, dict) and "id" in value else value


def error_messages(exc: PydanticValidationError) -> dict:
    """Turn a Pydantic error into {field: message}."""
    messages = {}
    for error in exc.errors(include_url=False, include_context=False):
        name = str(error["loc"][0]) if error["loc"] else "detail"
        messages.setdefault(name, _MESSAGES.get(error["type"], error["msg"]))
    return messages


class ModelSerializer:
    """Converts between model instances and JSON-safe dicts.

    ``class Meta`` options:

    * ``model`` and ``fields`` are required. ``fields`` lists what the API exposes;
      ``"__all__"`` exposes every column, including sensitive ones.
    * ``read_only_fields`` are returned but ignored in input. Generated primary
      keys and automatic timestamps are always read-only.
    * ``write_only_fields`` are accepted but never returned.
    * a model's ``private_fields``, such as a password hash, can never be exposed.
    * ``nested_serializers`` maps a related model's name to its serializer.

    A foreign key may be sent as ``category``, ``category_id`` or ``{"id": 1}``.
    Input that is not listed in ``fields`` is an error.
    """

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        cls._schemas = {}
        meta = getattr(cls, "Meta", None)
        if meta is None:
            return  # an abstract base
        for option in ("model", "fields"):
            if not getattr(meta, option, None):
                raise ImproperlyConfigured(
                    f'{cls.__name__}.Meta must define "{option}"'
                )
        if isinstance(meta.fields, str) and meta.fields != "__all__":
            raise ImproperlyConfigured(
                f'{cls.__name__}.Meta.fields must be a list or "__all__"'
            )
        private = set(getattr(meta.model, "private_fields", ()))
        if meta.fields != "__all__" and private & set(meta.fields):
            raise ImproperlyConfigured(
                f"{cls.__name__}.Meta.fields must not include "
                f"{', '.join(sorted(private & set(meta.fields)))}"
            )

    def __init__(self, instance=None, data=None, many=False, context=None, partial=False):
        self.instance = instance
        self.initial_data = data
        self.many = many
        self.context = context or {}
        self.partial = partial
        self.validated_data = {}
        self.errors = {}

    # ---- Meta ----
    @classmethod
    def field_names(cls) -> list:
        if cls.Meta.fields != "__all__":
            return list(cls.Meta.fields)
        fields_map = cls.Meta.model._meta.fields_map
        private = getattr(cls.Meta.model, "private_fields", ())
        raw_keys = {
            f.source_field for f in fields_map.values()
            if isinstance(f, ForeignKeyFieldInstance)
        }
        return [
            name for name, field in fields_map.items()
            if name not in raw_keys and name not in private
            and not isinstance(field, BackwardFKRelation)
        ]

    @classmethod
    def output_names(cls) -> list:
        hidden = set(getattr(cls.Meta, "write_only_fields", ()))
        return [name for name in cls.field_names() if name not in hidden]

    @classmethod
    def relations(cls) -> tuple:
        """Returned relations, as (foreign keys, to-many and reverse relations)."""
        single, multiple = [], []
        for name in cls.output_names():
            field = cls.Meta.model._meta.fields_map.get(name)
            if isinstance(field, ForeignKeyFieldInstance):
                single.append(name)
            elif isinstance(field, (ManyToManyFieldInstance, BackwardFKRelation)):
                multiple.append(name)
        return single, multiple

    @classmethod
    def _foreign_keys(cls) -> dict:
        """Map each raw key column, such as category_id, to its relation name."""
        return {
            field.source_field: name
            for name, field in cls.Meta.model._meta.fields_map.items()
            if isinstance(field, ForeignKeyFieldInstance)
        }

    # ---- Input ----
    @classmethod
    def _schema(cls, partial: bool, creating: bool) -> tuple:
        """Build (Pydantic model, read-only names). Needs an initialised ORM."""
        key = (partial, creating)
        if key in cls._schemas:
            return cls._schemas[key]

        fields_map = cls.Meta.model._meta.fields_map
        foreign_keys = cls._foreign_keys()
        names = cls.field_names()
        for option in ("read_only_fields", "write_only_fields"):
            unknown = set(getattr(cls.Meta, option, ())) - set(names)
            if unknown:
                raise ImproperlyConfigured(
                    f"{cls.__name__}.Meta.{option} has names missing from fields: "
                    f"{', '.join(sorted(unknown))}"
                )
        read_only = {
            foreign_keys.get(n, n) for n in getattr(cls.Meta, "read_only_fields", ())
        }

        definitions = {}
        for name in dict.fromkeys(foreign_keys.get(n, n) for n in names):
            field = fields_map.get(name)
            if field is None:
                attribute = getattr(cls.Meta.model, name, None)
                if attribute is None or callable(attribute):
                    raise ImproperlyConfigured(
                        f"{cls.__name__}.Meta.fields: {cls.Meta.model.__name__} "
                        f"has no field or property {name!r}"
                    )
                read_only.add(name)  # a property
                continue
            if (
                isinstance(field, BackwardFKRelation)
                or getattr(field, "auto_now", False)
                or getattr(field, "auto_now_add", False)
                or (field.pk and (not creating or not field.required))
            ):
                read_only.add(name)
            if name in read_only:
                continue

            if isinstance(field, ManyToManyFieldInstance):
                item = python_type(field.related_model._meta.pk)
                kind = list[Annotated[item, BeforeValidator(_unwrap_id)]]
                required = False
            elif isinstance(field, ForeignKeyFieldInstance):
                kind = Annotated[
                    python_type(field.to_field_instance), BeforeValidator(_unwrap_id)
                ]
                required = field.required
            else:
                kind, required = python_type(field), field.required
            if field.null:
                kind = Optional[kind]
            # Aliases keep column names from clashing with BaseModel attributes.
            default = ... if required and not partial else None
            definitions[f"field_{len(definitions)}"] = (kind, Field(default, alias=name))

        schema = create_model(
            f"{cls.__name__}Input",
            __config__=ConfigDict(extra="forbid", allow_inf_nan=False),
            **definitions,
        )
        cls._schemas[key] = schema, read_only
        return cls._schemas[key]

    def is_valid(self) -> bool:
        self.validated_data = {}
        self.errors = {}
        if not isinstance(self.initial_data, dict):
            self.errors = {"detail": "Expected a JSON object."}
            return False

        schema, read_only = self._schema(self.partial, creating=self.instance is None)
        foreign_keys = self._foreign_keys()
        data = {}
        for key, value in self.initial_data.items():
            name = foreign_keys.get(key, key)
            if name in read_only:
                continue
            if name in data:
                self.errors[name] = f"Send either {name} or {key}, not both."
            data[name] = value

        try:
            validated = schema.model_validate(data)
        except PydanticValidationError as exc:
            self.errors = {**error_messages(exc), **self.errors}
        if self.errors:
            return False

        columns = {name: column for column, name in foreign_keys.items()}
        self.validated_data = {
            columns.get(info.alias, info.alias): getattr(validated, attribute)
            for attribute, info in schema.model_fields.items()
            if attribute in validated.model_fields_set
        }
        return True

    # ---- Output ----
    @property
    def data(self):
        if self.instance is None:
            return None
        if self.many:
            return [self._serialize(obj) for obj in self.instance]
        return self._serialize(self.instance)

    def _serialize(self, obj) -> dict:
        fields_map = obj._meta.fields_map
        result = {}
        for name in self.output_names():
            field = fields_map.get(name)
            value = getattr(obj, name)
            if isinstance(field, ForeignKeyFieldInstance):
                if isinstance(value, Model):
                    result[name] = self._serialize_related_object(value)
                else:  # not loaded, for example inside a nested serializer
                    key = getattr(obj, field.source_field)
                    result[name] = None if key is None else {"id": self._serialize_value(key)}
            elif isinstance(field, (ManyToManyFieldInstance, BackwardFKRelation)):
                if value is None or isinstance(value, Model):  # reverse one-to-one
                    result[name] = self._serialize_related_object(value)
                else:
                    result[name] = [self._serialize_related_object(item) for item in value]
            else:
                result[name] = self._serialize_value(value)
        return result

    def _serialize_related_object(self, obj):
        if obj is None:
            return None
        nested = getattr(self.Meta, "nested_serializers", {}).get(type(obj).__name__)
        if nested:
            return nested(instance=obj, context=self.context).data
        return {"id": self._serialize_value(obj.pk), "str": str(obj)}

    def _serialize_value(self, value):
        if isinstance(value, Enum):
            return value.value
        if value is None or isinstance(value, (str, int, float, bool, list, dict)):
            return value
        if hasattr(value, "isoformat"):
            return value.isoformat()
        return str(value)
