"""Builds an OpenAPI 3.1 description of an app. See ``rango_api.docs`` to serve it."""
import re
from typing import Any

from pydantic import BaseModel, TypeAdapter
from pydantic.errors import PydanticInvalidForJsonSchema
from pydantic_core import PydanticSerializationError
from starlette.routing import Route
from tortoise.fields.relational import (
    BackwardFKRelation,
    BackwardOneToOneRelation,
    ForeignKeyFieldInstance,
    ManyToManyFieldInstance,
)

from .conf import settings
from .filters import find_column, ordering_key, value_adapter
from .generics import GenericView, ListCreateView, RetrieveUpdateDeleteView
from .permissions import (
    SAFE_METHODS,
    AllowAny,
    IsAuthenticatedOrReadOnly,
    ReadOnly,
    _permissions,
    users_enabled,
)
from .serializers import ModelSerializer, python_type
from .viewsets import ModelViewSet

# The built-in methods, whose input and output are known.
_STANDARD = {
    ListCreateView.get: "list",
    ListCreateView.post: "create",
    RetrieveUpdateDeleteView.get: "retrieve",
    RetrieveUpdateDeleteView.put: "replace",
    RetrieveUpdateDeleteView.patch: "update",
    RetrieveUpdateDeleteView.delete: "delete",
}
_ERRORS = {
    400: "Invalid input", 401: "Login required", 403: "Not allowed", 404: "Not found",
    409: "Conflicts with existing data",
}
_REF = "#/components/schemas/"


def describe(request=None, response=None, status: int = 200, summary=None):
    """Document a view method that the docs cannot work out by themselves.

    ``request`` and ``response`` may be a ModelSerializer or a Pydantic model. This
    only affects the docs: it doesn't validate anything.
    """
    def mark(function):
        function.rango_docs = {
            "request": request, "response": response, "status": status,
            "summary": summary,
        }
        return function

    return mark


def action_of(view, function, path: str):
    """Which built-in action this is, or None for a method the project wrote."""
    function = getattr(function, "__func__", function)
    if function is ModelViewSet.get:
        return "retrieve" if path.endswith("{id}") else "list"
    return _STANDARD.get(function)


def view_routes(app):
    """Every (route, view, method, function) added with ``router.add`` or ``register``."""
    for route in app.routes:
        functions = getattr(getattr(route, "endpoint", None), "functions", None)
        if isinstance(route, Route) and route.include_in_schema and functions:
            for method, function in functions.items():
                yield route, route.endpoint.view, method, function


class _Builder:
    def __init__(self, title: str):
        self.title = title
        self.schemas = {"Error": {
            "type": "object", "required": ["detail"],
            "properties": {
                "detail": {"type": "string"},
                "errors": {
                    "type": "object", "additionalProperties": {"type": "string"},
                    "description": "Messages by field name",
                },
            },
        }}
        self.names = {}

    # ---- Components ----
    def _name(self, key, wanted: str):
        """A unique component name, and whether it still needs to be built."""
        if key in self.names:
            return self.names[key], False
        name, number = wanted, 2
        while name in self.schemas:
            name, number = f"{wanted}{number}", number + 1
        self.names[key], self.schemas[name] = name, {}
        return name, True

    def _pydantic(self, source, name=None) -> dict:
        """Turn a Pydantic type into a schema, moving its definitions to components."""
        adapter = source if isinstance(source, TypeAdapter) else TypeAdapter(source)
        try:
            schema = adapter.json_schema(ref_template=_REF + "{model}")
        except (PydanticInvalidForJsonSchema, PydanticSerializationError):
            return {}
        for key, definition in schema.pop("$defs", {}).items():
            self.schemas.setdefault(key, definition)
        if name:
            schema["title"] = name
        return schema

    def body(self, source, partial=False, creating=True) -> dict:
        """The schema of what a client may send."""
        if not (isinstance(source, type) and issubclass(source, ModelSerializer)):
            return self.output(source)
        label = source.__name__.removesuffix("Serializer")
        label += "Create" if creating else "Patch" if partial else "Update"
        name, new = self._name((source, partial, creating), label)
        if new:
            schema = self._pydantic(source._schema(partial, creating)[0], name)
            for value in schema.get("properties", {}).values():
                value.pop("default", None)  # "not sent" isn't the same as null
            self.schemas[name] = schema
        return {"$ref": _REF + name}

    def output(self, source) -> dict:
        """The schema of what a client receives."""
        if isinstance(source, type) and issubclass(source, ModelSerializer):
            return self._serializer(source)
        if isinstance(source, type) and issubclass(source, BaseModel):
            name, new = self._name(source, source.__name__)
            if new:
                self.schemas[name] = self._pydantic(source)
            return {"$ref": _REF + name}
        return self._pydantic(source)

    def _serializer(self, serializer, inner=False) -> dict:
        """``inner`` is for a serializer inside another one, which can differ: foreign
        keys in there are usually not loaded, and then only have an id."""
        single = serializer.relations()[0]
        inner = inner and bool(single) and bool(getattr(serializer.Meta, "nested_serializers", {}))
        label = serializer.__name__.removesuffix("Serializer") + ("Inner" if inner else "")
        name, new = self._name((serializer, inner), label)
        if new:  # registered before it is built, so serializers may nest in a circle
            fields_map = serializer.Meta.model._meta.fields_map
            names = serializer.output_names()
            self.schemas[name].update({
                "title": name, "type": "object", "required": names,
                "properties": {
                    field: self._value(serializer, fields_map.get(field), inner)
                    for field in names
                },
            })
        return {"$ref": _REF + name}

    def _value(self, serializer, field, inner) -> dict:
        if field is None:
            return {}  # a property of the model
        if not getattr(field, "related_model", None):
            kind = python_type(field)
            schema = {} if kind is Any else TypeAdapter(kind).json_schema(
                mode="serialization", ref_template=_REF + "{model}"
            )
            for key, definition in schema.pop("$defs", {}).items():
                self.schemas.setdefault(key, definition)
            nullable = field.null and kind is not Any
        else:
            schema = self._related(serializer, field.related_model)
            if isinstance(field, (ManyToManyFieldInstance, BackwardFKRelation)) and (
                not isinstance(field, BackwardOneToOneRelation)
            ):
                return {"type": "array", "items": schema}
            is_key = isinstance(field, ForeignKeyFieldInstance)
            if inner and is_key and "$ref" in schema:
                schema = {"anyOf": [schema, self._plain_related(field.related_model)]}
            nullable = field.null or not is_key
        return {"anyOf": [schema, {"type": "null"}]} if nullable else schema

    def _related(self, serializer, model) -> dict:
        nested = getattr(serializer.Meta, "nested_serializers", {}).get(model.__name__)
        if nested:
            return self._serializer(nested, inner=True)
        return self._plain_related(model)

    def _plain_related(self, model) -> dict:
        return {
            "type": "object", "required": ["id"],
            "properties": {
                "id": self._pydantic(python_type(model._meta.pk)),
                "str": {"type": "string"},
            },
        }

    # ---- Operations ----
    def _list_parameters(self, view) -> list:
        def query(name, schema, description=None):
            entry = {"name": name, "in": "query", "schema": schema}
            return {**entry, "description": description} if description else entry

        size = min(view.page_size, view.max_page_size)
        found = [
            query("page", {"type": "integer", "minimum": 1, "default": 1}),
            query("page_size", {
                "type": "integer", "minimum": 1, "maximum": view.max_page_size,
                "default": size,
            }),
        ]
        if view.search_fields:
            for name in view.search_fields:
                find_column(view.model, name)
            found.append(query(
                "search", {"type": "string"}, f"Looks in {', '.join(view.search_fields)}"
            ))
        default = view.ordering
        for name in [default] if isinstance(default, str) else default:
            ordering_key(view.model, name)
        if view.ordering_fields:
            for name in view.ordering_fields:
                ordering_key(view.model, name)
            found.append(query(
                "ordering", {"type": "string"},
                f"Comma-separated, with - for descending: {', '.join(view.ordering_fields)}",
            ))
        for name in view.filter_fields:
            schema = self._pydantic(value_adapter(view.model, name))
            if find_column(view.model, name).lookup == "in":
                found.append(query(name, {"type": "string"}, "Comma-separated values"))
            else:
                found.append(query(name, schema))
        return found

    def _path_parameters(self, route, view, function) -> list:
        types = {"IntegerConvertor": "integer", "FloatConvertor": "number"}
        annotations = getattr(function, "__annotations__", {})
        found = []
        for name, convertor in route.param_convertors.items():
            kind = types.get(type(convertor).__name__, "string")
            schema = {"type": kind}
            if annotations.get(name) in (int, "int"):
                schema = {"type": "integer"}
            elif name == "id" and isinstance(view, GenericView) and view.model:
                schema = self._pydantic(python_type(view.model._meta.pk))
            found.append({"name": name, "in": "path", "required": True, "schema": schema})
        return found

    def operation(self, route, view, method, function) -> dict:
        action = action_of(view, function, route.path)
        docs = getattr(function, "rango_docs", None) or {}
        serializer = getattr(view, "serializer_class", None)
        parameters = self._path_parameters(route, view, function)
        request, response, status = docs.get("request"), docs.get("response"), 200
        errors = {404} if parameters else set()
        content = self.output(response) if response else None
        body = self.body(request) if request else None

        if action:
            model = view.model.__name__
            summary = f"{action.capitalize()} {model}"
            if action == "list":
                parameters += self._list_parameters(view)
                content = {
                    "type": "object",
                    "required": ["results", "page", "page_size", "count"],
                    "properties": {
                        "results": {"type": "array", "items": self.output(serializer)},
                        "page": {"type": "integer"},
                        "page_size": {"type": "integer"},
                        "count": {"type": "integer", "description": "All matches"},
                    },
                }
                errors.add(400)
            elif action == "delete":
                content = {"type": "object", "properties": {"detail": {"type": "string"}}}
                errors.add(409)
            else:
                content = self.output(serializer)
            if action in ("create", "replace", "update"):
                body = self.body(
                    serializer, partial=action == "update", creating=action == "create"
                )
                errors |= {400, 409}
                status = 201 if action == "create" else 200
        else:
            name = getattr(function, "__name__", "")
            owner = type(view).__name__
            summary = owner if name == method.lower() else name.replace("_", " ").capitalize()
            status = docs.get("status", 200)
            if body:
                errors.add(400)

        permissions = _permissions(view)
        public = all(
            type(p) is AllowAny
            or (type(p) in (ReadOnly, IsAuthenticatedOrReadOnly) and method in SAFE_METHODS)
            for p in permissions
        )
        if not public:
            errors |= {401, 403} if users_enabled() else {403}

        success = {"description": "Success"}
        if content is not None:
            success["content"] = {"application/json": {"schema": content}}
        result = {
            "operationId": re.sub(r"\W+", "_", f"{method.lower()}{route.path}").strip("_"),
            "summary": docs.get("summary") or summary,
            "tags": [_tag(view)],
            "responses": {str(status): success, **{
                str(code): {
                    "description": _ERRORS[code],
                    "content": {"application/json": {"schema": {"$ref": _REF + "Error"}}},
                } for code in sorted(errors)
            }},
        }
        text = getattr(function, "__doc__", None) if not action else None
        text = text or (type(view).__dict__.get("__doc__") if not action else None)
        if text:
            result["description"] = " ".join(text.split())
        if parameters:
            result["parameters"] = parameters
        if body is not None:
            result["requestBody"] = {
                "required": True, "content": {"application/json": {"schema": body}},
            }
        if users_enabled() and not public:
            result["security"] = [{"bearer": []}, {"cookie": []}]
        return result


def _tag(view) -> str:
    """The app that a view belongs to: "blog" for apps.blog.views."""
    parts = type(view).__module__.split(".")
    return parts[-2] if len(parts) > 1 else parts[0]


def build_schema(app, title="API", version="1.0.0") -> dict:
    """The OpenAPI document for every view in the app. Needs an initialised ORM."""
    builder = _Builder(title)
    paths = {}
    for route, view, method, function in view_routes(app):
        operations = paths.setdefault(route.path_format, {})
        # Like the router, the first match wins.
        if method.lower() not in operations:
            operations[method.lower()] = builder.operation(route, view, method, function)
    components = {"schemas": builder.schemas}
    if users_enabled():
        components["securitySchemes"] = {
            "bearer": {"type": "http", "scheme": "bearer"},
            "cookie": {
                "type": "apiKey", "in": "cookie", "name": settings.SESSION_COOKIE_NAME
            },
        }
    return {
        "openapi": "3.1.0",
        "info": {"title": title, "version": version},
        "paths": paths,
        "components": components,
    }
