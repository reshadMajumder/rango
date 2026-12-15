"""?field=value filters and ?ordering= for list views.

Only what a view lists in ``filter_fields`` and ``ordering_fields`` is available.
"""
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from pydantic import TypeAdapter
from pydantic import ValidationError as PydanticValidationError
from tortoise.expressions import Q, Subquery
from tortoise.fields import JSONField
from tortoise.fields.relational import (
    BackwardFKRelation,
    ForeignKeyFieldInstance,
    ManyToManyFieldInstance,
)

from .exceptions import ImproperlyConfigured, ValidationError
from .serializers import error_messages, python_type

_TEXT = {
    "contains", "icontains", "startswith", "istartswith", "endswith", "iendswith",
    "iexact",
}
_COMPARE = {"gt", "gte", "lt", "lte", "not"}
_LOOKUPS = {*_TEXT, *_COMPARE, "in", "isnull"}
MAX_IN_VALUES = 100


@dataclass(frozen=True)
class Column:
    """Where a name such as ``category__name__icontains`` leads."""

    key: str  # the name for the ORM
    field: Any
    lookup: str
    to_many: bool  # joining it can repeat rows


@lru_cache(maxsize=1024)
def find_column(model, path: str) -> Column:
    """Resolve a configured name. Needs an initialised ORM."""
    parts, keys = path.split("__"), []
    field, to_many, current = None, False, model
    for position, part in enumerate(parts):
        last = position == len(parts) - 1
        following = current._meta.fields_map.get(part) if current else None
        if following is None and field is not None and last and part in _LOOKUPS:
            return _finish(path, keys, field, part, to_many)
        if following is None:
            raise ImproperlyConfigured(f"{model.__name__} has no field {path!r}")
        if part in getattr(current, "private_fields", ()):
            raise ImproperlyConfigured(
                f"{path!r} is private: searching or sorting by it would reveal it"
            )
        field, current = following, getattr(following, "related_model", None)
        to_many |= isinstance(field, (ManyToManyFieldInstance, BackwardFKRelation))
        keys.append(part)
    return _finish(path, keys, field, "", to_many)


def _finish(path, keys, field, lookup, to_many) -> Column:
    if isinstance(field, ForeignKeyFieldInstance):  # compare the key, without a join
        keys = [*keys[:-1], field.source_field]
        field = field.to_field_instance
    elif getattr(field, "related_model", None):
        field = field.related_model._meta.pk
        keys = [*keys, field.model_field_name]
    if isinstance(field, JSONField):
        raise ImproperlyConfigured(f"{path!r} is a JSON column, which is not supported")
    return Column("__".join([*keys, lookup] if lookup else keys), field, lookup, to_many)


@lru_cache(maxsize=1024)
def value_adapter(model, path: str) -> TypeAdapter:
    """Validates one value of a filter."""
    column = find_column(model, path)
    if column.lookup == "isnull":
        return TypeAdapter(bool)
    return TypeAdapter(str if column.lookup in _TEXT else python_type(column.field))


def limit_to(query, model, condition, to_many: bool):
    """Filter without repeating rows, whatever the condition joins."""
    if not to_many:
        return query.filter(condition)
    matches = model.filter(condition).values(model._meta.pk.model_field_name)
    return query.filter(pk__in=Subquery(matches))


def apply_filters(request, query, model, names):
    """Apply every configured filter that the request uses."""
    errors = {}
    for name in names:
        raw = request.query_params.get(name)
        if raw is None:
            continue
        column, adapter = find_column(model, name), value_adapter(model, name)
        try:
            if column.lookup == "in":
                items = raw.split(",")
                if len(items) > MAX_IN_VALUES:
                    errors[name] = f"At most {MAX_IN_VALUES} values are allowed."
                    continue
                value = [adapter.validate_python(item) for item in items]
            else:
                value = adapter.validate_python(raw)
        except PydanticValidationError as exc:
            errors[name] = next(iter(error_messages(exc).values()))
            continue
        query = limit_to(query, model, Q(**{column.key: value}), column.to_many)
    if errors:
        raise ValidationError(errors)
    return query


def ordering_key(model, name: str) -> str:
    """The ORM name for a sort such as ``-price``."""
    column = find_column(model, name.removeprefix("-"))
    if column.to_many or column.lookup:
        raise ImproperlyConfigured(f"Cannot sort by {name!r}")
    return ("-" if name.startswith("-") else "") + column.key


def apply_ordering(request, query, model, allowed, default):
    """Sort by ?ordering=, or the view's default, or the primary key.

    The primary key always settles ties: without it, rows could repeat or go
    missing between pages.
    """
    raw = request.query_params.get("ordering")
    if raw:
        names = raw.split(",")
        if any(name.removeprefix("-") not in allowed for name in names):
            raise ValidationError({
                "ordering": f"Choose from: {', '.join(allowed)}." if allowed
                else "Ordering is not available here."
            })
    elif default:
        names = [default] if isinstance(default, str) else default
    elif query._orderings or model._meta.ordering:
        return query  # the queryset or the model already decided
    else:
        names = []
    tie = model._meta.pk.model_field_name
    return query.order_by(*(ordering_key(model, name) for name in names), tie)
