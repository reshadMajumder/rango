"""Generic CRUD views."""
import json
import re

from pydantic import TypeAdapter
from pydantic import ValidationError as PydanticValidationError
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from tortoise.expressions import Q
from tortoise.fields.relational import ForeignKeyFieldInstance, ManyToManyFieldInstance
from tortoise.transactions import in_transaction

from .exceptions import ValidationError
from .filters import apply_filters, apply_ordering, find_column, limit_to
from .permissions import check_object_access
from .serializers import python_type

# Keeps page * page_size inside what every database accepts as an offset.
MAX_PAGE = 1_000_000_000


# An escaped NUL character. Postgres cannot store one in text.
_NUL = re.compile(rb"(?<!\\)(?:\\\\)*\\u0000")


def _reject_constant(name):
    raise ValueError(f"{name} is not valid JSON")


async def read_json(request) -> dict:
    """Read a JSON object from the request body."""
    try:
        body = await request.body()
        data = json.loads(body, parse_constant=_reject_constant)
        if b"\\ud" in body.lower():  # half an emoji can't be stored or sent back
            json.dumps(data, ensure_ascii=False).encode()
        if _NUL.search(body):
            raise ValueError("NUL character")
    except (ValueError, RecursionError):
        raise HTTPException(status_code=400, detail="Invalid JSON payload")
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="Expected a JSON object")
    return data


class GenericView:
    """Shared behaviour. Every read and write goes through ``get_queryset``."""

    model = None
    serializer_class = None
    # permission_classes, authentication_classes and throttles can be set on any
    # view. Without them the project's defaults apply: login required,
    # or read-only in a project without users.
    # Relations in the serializer's fields are loaded automatically.
    # Use these for anything further.
    select_related = []
    prefetch_related = []

    # ---- Hooks ----
    def get_base_queryset(self):
        return self.model.all()

    def get_queryset(self, request):
        """Override to limit which rows this request may read, change or delete."""
        return self.get_base_queryset()

    async def filter_queryset(self, request, queryset):
        return queryset

    async def before_save(self, request, validated_data: dict, obj=None) -> dict:
        """Add server-controlled values, such as ``owner_id``, after validation.

        ``obj`` is None when creating.
        """
        return validated_data

    def serialize(self, objects, many: bool):
        return self.serializer_class(objects, many=many).data

    # ---- Internals ----
    def _with_relations(self, query):
        single, multiple = self.serializer_class.relations()
        select = dict.fromkeys([*single, *self.select_related])
        prefetch = dict.fromkeys([*multiple, *self.prefetch_related])
        if select:
            query = query.select_related(*select)
        if prefetch:
            query = query.prefetch_related(*prefetch)
        return query

    async def _serialize_saved(self, obj):
        fresh = await self._with_relations(self.model.filter(pk=obj.pk)).first()
        return self.serialize(fresh, many=False)

    async def _validate(self, data, obj=None, partial=False) -> dict:
        serializer = self.serializer_class(instance=obj, data=data, partial=partial)
        if not serializer.is_valid():
            raise ValidationError(serializer.errors)
        await self._check_relations(serializer.validated_data)
        return serializer.validated_data

    async def _check_relations(self, validated_data: dict):
        """Check that every referenced object exists."""
        errors = {}
        for name, field in self.model._meta.fields_map.items():
            if isinstance(field, ForeignKeyFieldInstance):
                value = validated_data.get(field.source_field)
                if value is None:
                    continue
                lookup = {field.to_field_instance.model_field_name: value}
                if not await field.related_model.filter(**lookup).exists():
                    errors[name] = f"Object with id {value} does not exist."
            elif isinstance(field, ManyToManyFieldInstance) and validated_data.get(name):
                wanted = set(validated_data[name])
                found = await field.related_model.filter(pk__in=wanted).count()
                if found != len(wanted):
                    errors[name] = "One or more related objects do not exist."
        if errors:
            raise ValidationError(errors)

    async def _save(self, obj, validated_data: dict):
        """Create (``obj`` is None) or update, with many-to-many links, atomically."""
        fields_map = self.model._meta.fields_map
        values, links = {}, {}
        for name, value in validated_data.items():
            is_link = isinstance(fields_map.get(name), ManyToManyFieldInstance)
            (links if is_link else values)[name] = value

        async with in_transaction(self.model._meta.default_connection):
            if obj is None:
                obj = await self.model.create(**values)
            elif values:
                await obj.update_from_dict(values).save()
            for name, ids in links.items():
                relation = getattr(obj, name)
                await relation.clear()
                if ids:
                    related = fields_map[name].related_model
                    await relation.add(*await related.filter(pk__in=ids))
        return obj


class ListCreateView(GenericView):
    page_size = 100
    max_page_size = 100
    # Columns that ?search= looks in. Empty means search is off.
    search_fields = []
    # Filters to allow, such as "category", "price__gte" or "category__name__icontains".
    filter_fields = []
    # Columns that ?ordering= may use, and the order without it, such as ["-price"].
    ordering_fields = []
    ordering = []

    async def before_create(self, request, data: dict) -> dict:
        """Change the client's raw data before it is validated."""
        return data

    async def perform_create(self, validated_data: dict):
        return await self._save(None, validated_data)

    async def after_create(self, request, obj):
        return obj

    async def get(self, request):
        page = self._positive_int(request, "page", 1, MAX_PAGE)
        page_size = min(
            self._positive_int(request, "page_size", self.page_size), self.max_page_size
        )
        if any("\0" in value for value in request.query_params.values()):
            raise HTTPException(status_code=400, detail="Invalid query parameter")
        query = self.get_queryset(request)
        search = request.query_params.get("search")
        if search:
            query = await self._apply_search(query, search)
        query = apply_filters(request, query, self.model, self.filter_fields)
        query = await self.filter_queryset(request, query)

        count = await query.count()
        query = apply_ordering(
            request, query, self.model, self.ordering_fields, self.ordering
        )
        rows = self._with_relations(query).offset((page - 1) * page_size).limit(page_size)
        return JSONResponse({
            "results": self.serialize(await rows, many=True),
            "page": page,
            "page_size": page_size,
            "count": count,
        })

    async def post(self, request):
        data = await self.before_create(request, await read_json(request))
        validated = await self.before_save(request, await self._validate(data))
        obj = await self.perform_create(validated)
        obj = await self.after_create(request, obj)
        return JSONResponse(await self._serialize_saved(obj), status_code=201)

    async def _apply_search(self, query, search_term: str):
        if not self.search_fields:
            raise HTTPException(status_code=400, detail="Search is not available here")
        columns = [find_column(self.model, name) for name in self.search_fields]
        condition = Q(
            *(Q(**{f"{column.key}__icontains": search_term}) for column in columns),
            join_type=Q.OR,
        )
        return limit_to(
            query, self.model, condition, any(column.to_many for column in columns)
        )

    @staticmethod
    def _positive_int(request, name: str, default: int, maximum=None) -> int:
        raw = request.query_params.get(name)
        if raw is None:
            return default
        try:
            value = int(raw)
        except ValueError:
            value = 0
        if value < 1 or (maximum and value > maximum):
            raise ValidationError({name: "Must be a positive whole number in range."})
        return value


class RetrieveUpdateDeleteView(GenericView):
    async def get_object(self, request, id):
        """Return the object this request may act on, or None for a 404.

        GET, PUT, PATCH and DELETE all use this.
        """
        try:
            pk = TypeAdapter(python_type(self.model._meta.pk)).validate_python(id)
        except PydanticValidationError:
            return None
        if isinstance(pk, str) and "\0" in pk:
            return None
        query = await self.filter_queryset(request, self.get_queryset(request))
        return await self._with_relations(query.filter(pk=pk)).first()

    async def before_update(self, request, obj, data: dict) -> dict:
        """Change the client's raw data before it is validated."""
        return data

    async def perform_update(self, obj, validated_data: dict):
        return await self._save(obj, validated_data)

    async def after_update(self, request, obj):
        return obj

    async def before_delete(self, request, obj):
        return None

    async def perform_delete(self, obj):
        await obj.delete()

    async def after_delete(self, request, obj_id):
        return None

    async def get_object_or_404(self, request, id):
        """``get_object``, plus the object permissions. Use it in your own methods."""
        obj = await self.get_object(request, id)
        if obj is None:
            raise HTTPException(status_code=404, detail="Not found")
        await check_object_access(request, self, obj)
        return obj

    async def get(self, request, id):
        obj = await self.get_object_or_404(request, id)
        if type(self).get_object is RetrieveUpdateDeleteView.get_object:
            return JSONResponse(self.serialize(obj, many=False))
        # A custom get_object may not have loaded the relations.
        return JSONResponse(await self._serialize_saved(obj))

    async def put(self, request, id):
        return await self._update(request, id, partial=False)

    async def patch(self, request, id):
        return await self._update(request, id, partial=True)

    async def _update(self, request, id, partial: bool):
        obj = await self.get_object_or_404(request, id)
        data = await self.before_update(request, obj, await read_json(request))
        validated = await self._validate(data, obj, partial)
        validated = await self.before_save(request, validated, obj)
        obj = await self.perform_update(obj, validated)
        obj = await self.after_update(request, obj)
        return JSONResponse(await self._serialize_saved(obj))

    async def delete(self, request, id):
        obj = await self.get_object_or_404(request, id)
        obj_id = obj.pk
        await self.before_delete(request, obj)
        await self.perform_delete(obj)
        await self.after_delete(request, obj_id)
        return JSONResponse({"detail": "Deleted"})
