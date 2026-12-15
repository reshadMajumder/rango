"""HTML forms for model instances."""
import json
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import Enum
from urllib.parse import parse_qs

from starlette.exceptions import HTTPException
from tortoise import fields as orm
from tortoise import timezone as orm_timezone
from tortoise.fields.relational import ForeignKeyFieldInstance, ManyToManyFieldInstance

# With more related rows than this, a form asks for the id instead of showing a list.
MAX_OPTIONS = 200


@dataclass
class FormField:
    name: str
    label: str
    kind: str = "text"  # an input type, or "textarea", "select", "many", "ids"
    value: str = ""
    selected: set = field(default_factory=set)
    options: list = field(default_factory=list)
    required: bool = False
    max_length: int | None = None
    help: str = ""
    error: str = ""


async def read_form(request) -> dict:
    """The submitted values, as {name: [text, ...]}."""
    if request.headers.get("content-type", "").partition(";")[0].strip() != (
        "application/x-www-form-urlencoded"
    ):
        raise HTTPException(400, detail="Expected a form")
    try:
        values = parse_qs(
            (await request.body()).decode("ascii"), keep_blank_values=True,
            errors="strict", max_num_fields=5000,
        )
    except ValueError:
        raise HTTPException(400, detail="Invalid form")
    if any("\0" in text for texts in values.values() for text in texts):
        raise HTTPException(400, detail="Invalid character")
    # Browsers send every line break as \r\n.
    return {k: [t.replace("\r\n", "\n") for t in v] for k, v in values.items()}


def to_text(value) -> str:
    """A column's value as an input shows it."""
    if value is None:
        return ""
    if isinstance(value, Enum):
        return str(value.value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, datetime):
        if orm_timezone.get_use_tz() and value.tzinfo:
            value = orm_timezone.localtime(value)
        return value.replace(tzinfo=None).isoformat(timespec="milliseconds")
    if isinstance(value, date):
        return value.isoformat()
    return str(value).replace("\r\n", "\n")


def column_text(column, value) -> str:
    if isinstance(column, orm.JSONField) and value is not None:
        return json.dumps(value, indent=2, ensure_ascii=False)
    return to_text(value)


def _kind(column, text: str) -> str:
    if isinstance(column, orm.BooleanField):
        return "select" if column.null else "checkbox"
    if isinstance(column, orm.DatetimeField):
        return "datetime-local"
    if isinstance(column, orm.DateField):
        return "date"
    if isinstance(column, (orm.TextField, orm.JSONField)) or "\n" in text:
        return "textarea"  # a one-line input would drop the line breaks
    return "text"


async def _options(related, key: str, label_of) -> list | None:
    """Every choice as (value, label), or None if there are too many."""
    rows = await related.all().limit(MAX_OPTIONS + 1)
    if len(rows) > MAX_OPTIONS:
        return None
    return sorted(
        ((to_text(getattr(row, key)), label_of(row)) for row in rows), key=lambda o: o[1]
    )


async def build_fields(admin, obj=None) -> list:
    """The form for a new object, or for ``obj`` with its current values."""
    from .options import label_of, words

    result = []
    for name in admin.form_names():
        column = admin.model._meta.fields_map[name]
        if column.pk and obj is not None:
            continue
        entry = FormField(name, words(name), help=column.description or "")

        if isinstance(column, ManyToManyFieldInstance):
            related = column.related_model
            key = related._meta.pk_attr
            if obj is not None:
                entry.selected = {to_text(k) for k in await getattr(obj, name).all()
                                  .values_list(key, flat=True)}
            options = await _options(related, key, label_of)
            entry.kind, entry.options = ("ids", []) if options is None else ("many", options)
            if options is None:
                entry.value = ", ".join(sorted(entry.selected))
                entry.help = entry.help or "Ids, separated by commas"
            result.append(entry)
            continue

        entry.required = column.required
        if isinstance(column, ForeignKeyFieldInstance):
            if obj is not None:
                entry.value = to_text(getattr(obj, column.source_field))
            options = await _options(
                column.related_model, column.to_field_instance.model_field_name, label_of
            )
            if options is None:
                entry.help = entry.help or f"The id of a {words(column.related_model.__name__)}"
            else:
                entry.kind, entry.options = "select", options
        else:
            if obj is not None:
                value = getattr(obj, name)
            else:
                value = None if callable(column.default) else column.default
            entry.value = column_text(column, value)
            entry.kind = _kind(column, entry.value)
            if isinstance(column, orm.TimeDeltaField):
                entry.help = entry.help or "For example 02:30:00 or 3 days, 02:30:00"
            entry.max_length = getattr(column, "max_length", None)
            if getattr(column, "enum_type", None):
                entry.kind, entry.help = "select", ""  # the ORM describes enums itself
                entry.options = [
                    (to_text(m), words(m.name.lower())) for m in column.enum_type
                ]
            elif entry.kind == "select":
                entry.options = [("true", "Yes"), ("false", "No")]
        result.append(entry)
    return result + admin.extra_fields(obj)


def _same(entry: FormField, text: str) -> bool:
    if text == entry.value:
        return True
    if entry.kind == "datetime-local" and text and entry.value:
        try:  # browsers leave out zero seconds
            return datetime.fromisoformat(text) == datetime.fromisoformat(entry.value)
        except ValueError:
            return False
    return False


def read_values(admin, entries: list, form: dict, creating: bool) -> tuple:
    """Return (data to validate, extra values, errors), and show the input again.

    When editing, only changed fields are included. That keeps what a form can't show
    exactly, such as microseconds, and doesn't undo someone else's other changes.
    """
    data, extra, errors = {}, {}, {}
    fields_map = admin.model._meta.fields_map
    for entry in entries:
        texts = form.get(entry.name, [])
        text = texts[-1] if texts else ""
        column = fields_map.get(entry.name)

        if column is None:  # an extra field
            if entry.required and not text:
                errors[entry.name] = "This field is required."
            extra[entry.name] = text
            if entry.kind != "password":
                entry.value = text
            continue
        if entry.kind in ("many", "ids"):
            wanted = (
                set(texts) if entry.kind == "many"
                else {part.strip() for part in text.split(",") if part.strip()}
            )
            changed, entry.selected, entry.value = wanted != entry.selected, wanted, text
            if changed:
                data[entry.name] = sorted(wanted)
            continue
        if entry.kind == "checkbox":
            text = "true" if texts else "false"
        unchanged = _same(entry, text)
        entry.value = text
        if unchanged and not creating:
            continue

        if text == "" and not (isinstance(column, (orm.CharField, orm.TextField)) and (
            not column.null and not column.required and not entry.options
        )):
            if entry.required:
                errors[entry.name] = "This field is required."
            elif column.null:
                data[entry.name] = None
            elif not creating:
                errors[entry.name] = "This field can't be empty."
            continue  # a new object gets the default
        if isinstance(column, orm.JSONField):
            try:
                data[entry.name] = json.loads(text, parse_constant=_reject)
            except (ValueError, RecursionError):
                errors[entry.name] = "This is not valid JSON."
        elif getattr(column, "enum_type", None):
            members = {to_text(m): m for m in column.enum_type}
            data[entry.name] = members.get(text, text)
        else:
            data[entry.name] = text
    return data, extra, errors


def _reject(name):
    raise ValueError(name)
