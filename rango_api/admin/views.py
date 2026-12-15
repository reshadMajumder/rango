"""The admin's pages. They use no JavaScript."""
import functools
import logging
import secrets
from datetime import datetime
from types import SimpleNamespace
from urllib.parse import quote, urlencode

from pydantic import TypeAdapter
from pydantic import ValidationError as PydanticValidationError
from starlette.exceptions import HTTPException
from starlette.responses import HTMLResponse, RedirectResponse
from tortoise.exceptions import IntegrityError
from tortoise.exceptions import ValidationError as ORMValidationError
from tortoise.expressions import Q

from ..auth.authentication import CookieAuthentication, check_same_origin
from ..auth.models import AuthToken, authenticate
from ..auth.views import cookie_is_secure, password_attempts, set_session_cookie
from ..conf import settings
from ..exceptions import ValidationError
from ..filters import apply_filters, find_column, limit_to, value_adapter
from ..generics import MAX_PAGE
from ..middleware import LOCAL_HOSTS
from ..permissions import AllowAny, BasePermission
from ..serializers import python_type
from .forms import FormField, build_fields, read_form, read_values, to_text
from .options import deleted_with, label_of, registry, words
from .templates import render

logger = logging.getLogger("rango.admin")

CONFLICT = (
    "This conflicts with existing data: a value that must be unique is already used, "
    "or other data still needs this."
)
MESSAGES = {
    "added": "Added.", "saved": "Saved.", "deleted": "Deleted.",
    "password": "Password changed. The user was logged out everywhere else.",
}


def base_url(request, depth: int) -> str:
    """The admin's own address, for a page ``depth`` segments below it."""
    path = request.url.path.rstrip("/")
    return path.rsplit("/", depth)[0] if depth else path


class AdminAccess(BasePermission):
    """Admins only. Sends everyone else to the login page."""

    async def has_permission(self, request, view):
        if request.user.is_authenticated and request.user.is_staff:
            return True
        base = base_url(request, view.depth)
        target = request.url.path
        if request.method in ("GET", "HEAD") and request.url.query:
            target += f"?{request.url.query}"
        if request.method not in ("GET", "HEAD"):
            target = f"{base}/"
        raise HTTPException(303, headers={
            "Location": f"{base}/login?next={quote(target, safe='')}",
            "Cache-Control": "no-store",
        })


def page(request, template: str, base: str, status=200, **values):
    nonce = secrets.token_urlsafe(16)
    admins = sorted(registry.values(), key=lambda a: (app_of(a), a.title))
    html = render(
        template, base=base, nonce=nonce, user=request.user, admins=admins,
        site=settings.API_TITLE, message=MESSAGES.get(request.query_params.get("done")),
        **values,
    )
    return HTMLResponse(html, status_code=status, headers={
        "Cache-Control": "no-store",
        "Content-Security-Policy": (
            f"default-src 'none'; style-src 'nonce-{nonce}'; form-action 'self'; "
            "base-uri 'none'; frame-ancestors 'none'"
        ),
    })


def app_of(admin) -> str:
    parts = admin.model.__module__.split(".")
    return words(parts[-2] if len(parts) > 1 else parts[0])


def html_errors(method):
    """Show expected errors as a page instead of JSON."""
    @functools.wraps(method)
    async def wrapper(self, request, **kwargs):
        try:
            return await method(self, request, **kwargs)
        except HTTPException as exc:
            if exc.status_code not in (400, 403, 404, 429):
                raise
            response = page(
                request, "error.html", base_url(request, self.depth),
                status=exc.status_code, detail=exc.detail,
            )
            response.headers.update(exc.headers or {})
            return response

    return wrapper


class _AdminView:
    permission_classes = [AdminAccess]
    authentication_classes = [CookieAuthentication]
    depth = 0

    async def allowed(self, request, admin, action, obj=None):
        if not await admin.has_permission(request, action, obj):
            raise HTTPException(403, detail="You do not have permission to do this")

    async def admin(self, request, action):
        admin = registry.get(request.path_params["model"])
        if admin is None:
            raise HTTPException(404, detail="There is no such page")
        await self.allowed(request, admin, action)
        return admin

    async def object(self, request, admin, action, related=()):
        raw = request.query_params.get("id", "")
        try:
            pk = TypeAdapter(python_type(admin.model._meta.pk)).validate_python(raw)
        except PydanticValidationError:
            raise HTTPException(404, detail="There is no such object")
        if "\0" in raw:
            raise HTTPException(404, detail="There is no such object")
        query = admin.get_queryset(request).filter(pk=pk)
        if related:
            query = query.select_related(*related)
        obj = await query.first()
        if obj is None:
            raise HTTPException(404, detail="There is no such object")
        await self.allowed(request, admin, action, obj)
        return obj


class LoginPage(_AdminView):
    permission_classes = [AllowAny]
    depth = 1

    def _next(self, request, base) -> str:
        """Where to go after logging in. Never to another website."""
        target = request.query_params.get("next", "")
        inside = target.startswith(f"{base}/")
        if not inside or target.startswith("//") or "\\" in target or not target.isprintable():
            return f"{base}/"
        return target

    def _form(self, request, base, error="", username="", status=200):
        # Some browsers drop a secure cookie on http, and the login then seems to fail.
        insecure = (
            cookie_is_secure() and request.url.scheme == "http"
            and request.url.hostname in LOCAL_HOSTS
        )
        return page(
            request, "login.html", base, status, error=error, username=username,
            insecure=insecure,
        )

    async def get(self, request):
        base = base_url(request, self.depth)
        if request.user.is_authenticated and request.user.is_staff:
            return RedirectResponse(self._next(request, base), 303)
        return self._form(request, base)

    @html_errors
    async def post(self, request):
        base = base_url(request, self.depth)
        check_same_origin(request)
        password_attempts.check(request)
        form = await read_form(request)
        username = form.get("username", [""])[-1]
        user = await authenticate(username, form.get("password", [""])[-1])
        if user is None or not user.is_staff:
            logger.warning("Refused an admin login")
            error = "The username or password is wrong, or this account is not an admin."
            return self._form(request, base, error, username[:200], 401)
        raw, _ = await AuthToken.issue(user)
        logger.info("User %s logged in", user.pk)
        response = RedirectResponse(self._next(request, base), 303)
        set_session_cookie(response, raw)
        return response


class LogoutPage(_AdminView):
    depth = 1

    async def post(self, request):
        await request.auth.delete()
        response = RedirectResponse(f"{base_url(request, self.depth)}/login", 303)
        response.delete_cookie(settings.SESSION_COOKIE_NAME, httponly=True, samesite="lax")
        return response


class IndexPage(_AdminView):
    async def get(self, request):
        groups = {}
        for admin in sorted(registry.values(), key=lambda a: a.title):
            if await admin.has_permission(request, "view"):
                groups.setdefault(app_of(admin), []).append(admin)
        return page(
            request, "index.html", base_url(request, self.depth),
            groups=sorted(groups.items()),
        )


def show(value) -> str:
    """A value as text for people."""
    if value is None or value == "":
        return "–"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, datetime):
        return to_text(value)[:16].replace("T", " ")
    text = to_text(value)
    return text if len(text) <= 80 else text[:79] + "…"


class ListPage(_AdminView):
    depth = 2

    @html_errors
    async def get(self, request, model):
        admin = await self.admin(request, "view")
        params = {k: v for k, v in request.query_params.items() if v and k != "done"}
        if any("\0" in value for value in params.values()):
            raise HTTPException(400, detail="Invalid query parameter")
        names, errors = admin.display_names(), {}
        query = admin.get_queryset(request)

        search = params.get("search", "")
        if search and admin.search_fields:
            columns = [find_column(admin.model, name) for name in admin.search_fields]
            condition = Q(
                *(Q(**{f"{c.key}__icontains": search}) for c in columns), join_type=Q.OR
            )
            query = limit_to(query, admin.model, condition, any(c.to_many for c in columns))
        filters = [name for name in admin.filter_fields if name != "search"]
        try:
            query = apply_filters(
                SimpleNamespace(query_params=params), query, admin.model, filters
            )
        except ValidationError as exc:
            errors = exc.errors

        count = await query.count()
        pages = max(1, -(-count // admin.page_size))
        number = params.get("page", "1")
        number = int(number) if number.isascii() and number.isdigit() and len(number) < 10 else 1
        number = min(max(number, 1), pages, MAX_PAGE)

        sort = params.get("sort", "")
        tie = admin.model._meta.pk_attr
        if sort.removeprefix("-") in names and admin.is_sortable(sort.removeprefix("-")):
            query = query.order_by(sort, *([tie] if sort.removeprefix("-") != tie else []))
        elif admin.ordering:
            sort, query = "", query.order_by(*admin.ordering, tie)
        else:
            sort, query = "", query.order_by(f"-{tie}")
        related = admin.foreign_keys(names)
        if related:
            query = query.select_related(*related)
        rows = await query.offset((number - 1) * admin.page_size).limit(admin.page_size)

        def link(**changes):
            merged = {**params, **changes}
            return "?" + urlencode({k: v for k, v in merged.items() if v})

        headings = []
        for name in names:
            url = None
            if admin.is_sortable(name):
                url = link(sort=f"-{name}" if sort == name else name, page="")
            arrow = {name: "↑", f"-{name}": "↓"}.get(sort, "")
            headings.append((words(name), url, arrow))
        return page(
            request, "list.html", base_url(request, self.depth), admin=admin,
            headings=headings, count=count, number=number, pages=pages,
            rows=[
                (quote(to_text(row.pk), safe=""), [show(admin.value_of(row, n)) for n in names])
                for row in rows
            ],
            filters=[self._filter(admin, n, params.get(n, ""), errors.get(n, "")) for n in filters],
            search=search, sort=sort, can_add=await admin.has_permission(request, "add"),
            previous=link(page=number - 1) if number > 1 else None,
            following=link(page=number + 1) if number < pages else None,
            is_filtered=bool(search or any(params.get(n) for n in filters)),
        )

    @staticmethod
    def _filter(admin, name, value, error) -> FormField:
        entry = FormField(name, words(name), value=value, error=error)
        column = find_column(admin.model, name)
        if column.lookup in ("", "not") and getattr(column.field, "enum_type", None):
            entry.kind = "select"
            entry.options = [
                (to_text(m), words(m.name.lower())) for m in column.field.enum_type
            ]
        elif value_adapter(admin.model, name).core_schema.get("type") == "bool":
            entry.kind, entry.options = "select", [("true", "Yes"), ("false", "No")]
        return entry


class _FormPage(_AdminView):
    depth = 3

    async def show_form(self, request, admin, entries, obj=None, errors=None):
        errors = dict(errors or {})
        for entry in entries:
            entry.error = str(errors.pop(entry.name, ""))
        invalid = bool(errors) or any(entry.error for entry in entries)
        readonly = []
        if obj is not None:
            editable = set(admin.form_names())
            for name in dict.fromkeys([*admin.all_fields(), *admin.readonly_fields]):
                if name not in editable or admin.model._meta.fields_map[name].pk:
                    readonly.append((words(name), await self._readonly(admin, obj, name)))
        return page(
            request, "form.html", base_url(request, self.depth), 400 if invalid else 200,
            admin=admin, entries=entries, readonly=readonly,
            errors=[str(message) for message in errors.values()], invalid=invalid,
            label=label_of(obj) if obj is not None else None,
            key=quote(to_text(obj.pk), safe="") if obj is not None else None,
            can_delete=obj is not None and await admin.has_permission(request, "delete", obj),
            has_passwords=obj is not None and getattr(admin, "has_passwords", False),
        )

    @staticmethod
    async def _readonly(admin, obj, name) -> str:
        field = admin.model._meta.fields_map.get(name)
        if field is not None and hasattr(getattr(obj, name), "all"):  # many values
            rows = await getattr(obj, name).all().limit(20)
            return show(", ".join(label_of(row) for row in rows))
        return show(admin.value_of(obj, name))

    async def submit(self, request, admin, obj=None):
        """Save the form. Returns (saved object, None) or (None, the form with errors)."""
        before = label_of(obj) if obj is not None else None
        entries = await build_fields(admin, obj)
        form = await read_form(request)
        data, extra, errors = read_values(admin, entries, form, creating=obj is None)
        names = sorted([*data, *extra])
        try:
            if not errors and (data or extra or obj is None):
                data = await admin.view._validate(data, obj, partial=obj is not None)
                data = await admin.before_save(request, {**data, **extra}, obj)
                obj = await admin.save(request, data, obj)
        except ValidationError as exc:
            errors = exc.errors
        except ORMValidationError as exc:
            errors = {"detail": str(exc)}
        except IntegrityError:
            errors = {"detail": CONFLICT}
        else:
            if not errors:
                logger.info(
                    "User %s %s %s %s: %s", request.user.pk,
                    "added" if before is None else "changed",
                    admin.model.__name__, obj.pk, ", ".join(names) or "nothing",
                )
                return obj, None
        if obj is not None:  # it may hold the values that were refused
            obj = await self.object(request, admin, "change", self._related(admin))
        return None, await self.show_form(request, admin, entries, obj, errors)

    @staticmethod
    def _related(admin) -> list:
        return admin.foreign_keys([*admin.all_fields(), *admin.readonly_fields])


class AddPage(_FormPage):
    @html_errors
    async def get(self, request, model):
        admin = await self.admin(request, "add")
        return await self.show_form(request, admin, await build_fields(admin))

    @html_errors
    async def post(self, request, model):
        admin = await self.admin(request, "add")
        obj, response = await self.submit(request, admin)
        if response is not None:
            return response
        return RedirectResponse(request.url.path.rstrip("/").rsplit("/", 1)[0] + "?done=added", 303)


class EditPage(_FormPage):
    @html_errors
    async def get(self, request, model):
        admin = await self.admin(request, "change")
        obj = await self.object(request, admin, "change", self._related(admin))
        return await self.show_form(request, admin, await build_fields(admin, obj), obj)

    @html_errors
    async def post(self, request, model):
        admin = await self.admin(request, "change")
        obj = await self.object(request, admin, "change", self._related(admin))
        obj, response = await self.submit(request, admin, obj)
        if response is not None:
            return response
        key = quote(to_text(obj.pk), safe="")
        return RedirectResponse(f"{request.url.path}?id={key}&done=saved", 303)


class DeletePage(_AdminView):
    depth = 3

    async def _confirm(self, request, admin, obj, error="", status=200):
        return page(
            request, "delete.html", base_url(request, self.depth), status, admin=admin,
            label=label_of(obj), key=quote(to_text(obj.pk), safe=""), error=error,
            related=await deleted_with(obj),
        )

    @html_errors
    async def get(self, request, model):
        admin = await self.admin(request, "delete")
        return await self._confirm(request, admin, await self.object(request, admin, "delete"))

    @html_errors
    async def post(self, request, model):
        admin = await self.admin(request, "delete")
        obj = await self.object(request, admin, "delete")
        key = obj.pk
        try:
            await admin.delete(request, obj)
        except ValidationError as exc:
            message = " ".join(str(value) for value in exc.errors.values())
            return await self._confirm(request, admin, obj, message, 400)
        except IntegrityError:
            return await self._confirm(request, admin, obj, CONFLICT, 409)
        logger.info("User %s deleted %s %s", request.user.pk, admin.model.__name__, key)
        return RedirectResponse(
            request.url.path.rstrip("/").rsplit("/", 1)[0] + "?done=deleted", 303
        )


class PasswordPage(_AdminView):
    """Sets a user's password."""

    depth = 3

    async def _user(self, request):
        admin = await self.admin(request, "change")
        if not getattr(admin, "has_passwords", False):
            raise HTTPException(404, detail="There is no such page")
        return admin, await self.object(request, admin, "change")

    def _form(self, request, admin, user, error="", status=200):
        return page(
            request, "password.html", base_url(request, self.depth), status, admin=admin,
            label=label_of(user), key=quote(to_text(user.pk), safe=""), error=error,
        )

    @html_errors
    async def get(self, request, model):
        return self._form(request, *await self._user(request))

    @html_errors
    async def post(self, request, model):
        admin, user = await self._user(request)
        password = (await read_form(request)).get("password", [""])[-1]
        try:
            await user.set_password(password, keep_token=request.auth)
        except ValidationError as exc:
            return self._form(request, admin, user, exc.errors["password"], 400)
        logger.info("User %s set the password of user %s", request.user.pk, user.pk)
        key = quote(to_text(user.pk), safe="")
        path = request.url.path.rstrip("/").rsplit("/", 1)[0]
        return RedirectResponse(f"{path}/edit?id={key}&done=password", 303)
