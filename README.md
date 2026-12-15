# Rango API Framework

A modern Python web framework built on Starlette with Django-like features for rapid API development.

> **Alpha.** Rango has not had an independent security audit, and its API may change.

## Features

- **Starlette core**: async, ASGI, low overhead
- **Django-like structure**: projects, apps, `manage.py`
- **Tortoise ORM** with Aerich migrations
- **Viewsets**: one class for all of a model's endpoints, with filters, sorting and hooks
- **WebSockets** that check login and permissions
- **Serializers** validated by Pydantic
- **Permissions** that refuse changes unless a view allows them
- **Secure defaults**: host checks, CSRF protection, body size limit, security headers
- **JSON errors** in one format
- **Developer commands**: `test`, `shell` and `check`

Optional, added only when you ask for it:

- **Users and login**: bearer tokens, session cookies, Argon2 password hashing
- **Admin panel** to manage your data in the browser
- **API docs**, generated from your code
- **File uploads** and **Postgres** support

## Installation

```bash
pip install rango-api              # the core
pip install "rango-api[users]"     # with users and login
pip install "rango-api[postgres]"  # with Postgres support
```

The other extras are `admin`, `uploads`, `websockets` and `test`. Combine them with commas:

```bash
pip install "rango-api[users,postgres,test]"
```

Requires Python 3.11 or newer.

## Quick Start

```bash
rango startproject myproject
cd myproject
rango startapp blog
rango initdb
rango runserver
```

Then open http://127.0.0.1:8000/blog/categories.

Anyone can read this data, but nobody can change it yet. Decide who may by setting
`permission_classes` in `apps/blog/views.py`:

```python
from rango_api import AllowAny

class BlogCategoryViewSet(ModelViewSet):
    permission_classes = [AllowAny]  # anyone, even strangers
    ...
```

`AllowAny` is fine on your own machine. For a real site, [add users](#users-and-login-optional)
or [write your own check](#permissions).

Inside a project, `python manage.py <command>` does the same as `rango <command>`.
Set `RANGO_DEBUG=1` to see tracebacks in responses while developing. Never set it
in production.

## Database Management

```bash
python manage.py makemigrations "description of changes"
python manage.py migrate
python manage.py migrate_status
```

The server never changes your tables. It does check the database on startup, and
stops if it can't connect. See [DATABASE_GUIDE.md](DATABASE_GUIDE.md).

Projects start on SQLite. Some schema changes only work on Postgres, so
[use it for anything you plan to deploy](DATABASE_GUIDE.md#7-sqlite-and-postgres).

## Tutorial

### Create models with ForeignKey

```python
from tortoise import fields, models

class Category(models.Model):
    id = fields.IntField(primary_key=True)
    name = fields.CharField(max_length=100)

class Product(models.Model):
    id = fields.IntField(primary_key=True)
    title = fields.CharField(max_length=255)
    category = fields.ForeignKeyField('models.Category', related_name='products')
```

### Serializers (nested FK supported)

```python
from rango_api.serializers import ModelSerializer
from .models import Category, Product

class CategorySerializer(ModelSerializer):
    class Meta:
        model = Category
        fields = ["id", "name"]

class ProductSerializer(ModelSerializer):
    class Meta:
        model = Product
        fields = ["id", "title", "category"]  # can send category or category_id
        nested_serializers = {
            'Category': CategorySerializer
        }
```

### Views

```python
from rango_api import ModelViewSet
from .models import Product
from .serializers import ProductSerializer

class ProductViewSet(ModelViewSet):
    model = Product
    serializer_class = ProductSerializer
    search_fields = ["title"]
    filter_fields = ["category"]
    ordering_fields = ["title"]
```

Relations listed in the serializer are loaded automatically. Use `select_related`
and `prefetch_related` for anything deeper.

### URLs

```python
from rango_api import Router
from .views import ProductViewSet

router = Router()
router.register("/products", ProductViewSet)
```

This adds `GET` and `POST /products`, and `GET`, `PUT`, `PATCH` and
`DELETE /products/{id}`.

### Test the API

These need `permission_classes = [AllowAny]`, or a login token if the project has users.

- Create category:
```bash
curl -X POST http://127.0.0.1:8000/categories \
  -H "Content-Type: application/json" \
  -d '{"name":"Electronics"}'
```

- Create product (supports category or category_id):
```bash
curl -X POST http://127.0.0.1:8000/products \
  -H "Content-Type: application/json" \
  -d '{"title":"Phone","category":1}'
```

## Validation

`Meta.fields` is required, and it is the full list of what a client can see or send.
Anything else in the request is an error.

```python
class UserSerializer(ModelSerializer):
    class Meta:
        model = User
        fields = ["id", "name", "signup_code", "is_admin"]
        read_only_fields = ["is_admin"]        # returned, ignored in input
        write_only_fields = ["signup_code"]    # accepted, never returned
```

Generated primary keys, `auto_now` and `auto_now_add` fields are always read-only.
`fields = "__all__"` exposes every column, including sensitive ones.

### Errors

| Status | When | Body |
|---|---|---|
| 400 | Invalid fields or query parameters | `{"detail": "Validation failed", "errors": {"title": "This field is required."}}` |
| 400 | Invalid JSON | `{"detail": "Invalid JSON payload"}` |
| 401 | Not logged in, or the token is invalid | `{"detail": "Login required"}` |
| 403 | Logged in but not allowed, or a cross-site request | `{"detail": "You do not have permission to do this"}` |
| 404 | No such object, or not visible to this request | `{"detail": "Not found"}` |
| 409 | Duplicate value or protected delete | `{"detail": "Conflicts with existing data"}` |
| 413 | Request body over `MAX_BODY_SIZE` | |
| 429 | Over a rate limit; see the `Retry-After` header | `{"detail": "Too many requests"}` |

## Views

### Viewsets

`ModelViewSet` has every endpoint for a model. For a read-only API, set
`http_methods = ["GET"]`. Add your own URLs with `@action`:

```python
from rango_api import ModelViewSet, action

class ProductViewSet(ModelViewSet):
    ...

    @action(detail=True, permission_classes=[IsAdminUser])
    async def publish(self, request, id):           # POST /products/{id}/publish
        product = await self.get_object_or_404(request, id)
        ...

    @action(detail=False, methods=["GET"])
    async def popular(self, request):               # GET /products/popular
        ...
```

An action uses the viewset's permissions unless it sets its own. Load objects with
`get_object_or_404`: it applies your `get_queryset` and object permissions.

For separate classes, use `ListCreateView` and `RetrieveUpdateDeleteView` with
`router.add("/products", ProductList, methods=["GET", "POST"])`. Any class with
`get`, `post` and similar methods also works as a view.

### Lists

`?page=2&page_size=20` paginates. `count` is the total number of matches. Set
`page_size` and `max_page_size` (both 100 by default) on the view.

Searching, filtering and sorting only work on the fields you list:

```python
search_fields = ["title", "category__name"]        # ?search=phone
filter_fields = ["category", "price__gte", "tags__in"]
                                                   # ?category=3&price__gte=10&tags__in=1,2
ordering_fields = ["price", "title"]               # ?ordering=-price,title
ordering = ["-created_at"]                         # the order without ?ordering=
```

Filters can follow relations (`category__name`) and end in `not`, `in`, `gt`, `gte`,
`lt`, `lte`, `isnull`, `contains`, `icontains`, `startswith`, `istartswith`,
`endswith`, `iendswith` or `iexact`. Invalid values are a 400 error. Query parameters
that you didn't list are ignored. Dates without a time zone are in the project's time
zone, UTC by default.

### Uploads

```bash
pip install "rango-api[uploads]"
```

```python
from rango_api.uploads import save_upload

class PhotoView:
    permission_classes = [IsAuthenticated]

    async def post(self, request):
        name = await save_upload(request, "photo", "media", {".jpg", ".png"})
        return JSONResponse({"name": name}, status_code=201)
```

Files get a random name. Only allow types that are safe to serve: `.html` and `.svg`
files can run scripts in your visitors' browsers. `MAX_BODY_SIZE` (2.5 MB) limits the
size.

### WebSockets

```bash
pip install "rango-api[websockets]"
```

```python
class ChatView:
    permission_classes = [IsAuthenticated]

    async def handle(self, websocket):
        await websocket.accept()
        while True:
            text = await websocket.receive_text()
            await websocket.send_text(f"{websocket.user.username}: {text}")

router.add_websocket("/chat", ChatView)
```

Login, permissions and rate limits are checked once, when the socket opens. A socket
that is already open survives a logout. Read-only permissions refuse WebSockets.

### Background work

Starlette's background tasks run after the response is sent:

```python
from starlette.background import BackgroundTask

return JSONResponse({"detail": "Order placed"}, background=BackgroundTask(send_email, order.id))
```

They are lost if the server stops, so don't rely on them for payments or other
important work.

## Admin Panel (optional)

The admin panel needs [users](#users-and-login-optional), so that people can log in.

```bash
pip install "rango-api[admin]"
rango addadmin
rango createsuperuser
```

Run the server with `RANGO_DEBUG=1` on your own machine and open
http://127.0.0.1:8000/admin/. `addadmin` creates an `admin.py` in every app, and
`startapp` does the same from then on. To choose what a page shows:

```python
from rango_api.admin import ModelAdmin, register
from .models import Product

class ProductAdmin(ModelAdmin):
    list_display = ["name", "category", "price", "margin"]
    search_fields = ["name", "category__name"]
    filter_fields = ["category", "in_stock"]
    ordering = ["name"]
    readonly_fields = ["sku"]

    def margin(self, product):           # a calculated column
        return product.price - product.cost

register(Product, ProductAdmin)
```

| Option | Meaning |
|---|---|
| `list_display` | Columns: fields, properties, or methods of the class |
| `search_fields`, `filter_fields`, `ordering` | As on [list views](#lists) |
| `fields` | Fields on the form. Defaults to every column that isn't private |
| `readonly_fields` | Shown, but not editable |
| `title`, `page_size` | The page's name, and rows per page (50) |

**Every user with `is_staff` can see and change everything registered here**, including
other users. To limit that, override these:

```python
class ProductAdmin(ModelAdmin):
    def get_queryset(self, request):
        return Product.filter(archived=False)

    async def has_permission(self, request, action, obj=None):
        return action != "delete"        # "view", "add", "change" or "delete"

    async def before_save(self, request, data, obj=None):
        return {**data, "editor_id": request.user.pk}
```

- A model's `private_fields`, such as password hashes, never appear.
- Before deleting, the page lists what the database will delete along with the row.
- Every change is logged to the `rango.admin` logger with the user's id, the row and the
  names of the changed fields. Configure Python logging at `INFO` level to keep that log.
- The admin saves through the ORM, not through your API views, so hooks in your views
  don't run. Put shared rules in the model's `save` method.
- Login cookies need HTTPS unless `RANGO_DEBUG=1` is set.

To remove it, delete the two `admin` lines from `project/urls.py`. The `admin.py` files do
nothing without them.

## API Docs (optional)

```bash
rango adddocs
```

This adds Swagger UI at `/docs/` and the OpenAPI file at `/docs/openapi.json`. Viewsets
and generic views describe themselves. For your own methods:

```python
from rango_api.openapi import describe

@describe(request=OrderSerializer, response=ReceiptSerializer, status=201)
async def post(self, request):
```

The docs are public in a project without users, and admin-only in a project with users.
`RANGO_DEBUG=1` shows them to everyone. The page loads Swagger UI from
cdn.jsdelivr.net, so it needs internet access.

## Testing your project

```bash
pip install "rango-api[test]"
rango test
```

`startapp` creates a `tests.py` to start from. Each test that uses `client` gets a new,
empty SQLite database, and never your real one. `run` calls async functions:

```python
def test_products(client, run):
    async def create():
        await Category.create(name="Phones")

    run(create)
    assert client.get("/shop/categories").json()["count"] == 1
```

## Users and Login (optional)

A project starts without users, and nothing in the core depends on them.

```bash
pip install "rango-api[users]"
rango startproject mysite --with-users   # from the start
rango addusers                           # or in an existing project
```

After `addusers`, run `makemigrations` and `migrate` (or `initdb` in a new project),
then `createsuperuser`. Views without `permission_classes` now require login.

This adds your own `User` model in `apps/users/models.py`. Add columns to it like any
other model. It also adds these URLs:

| Endpoint | Purpose |
|---|---|
| `POST /auth/token` | Log in and get a bearer token (scripts, mobile apps, servers) |
| `POST /auth/login` | Log in with a session cookie (browsers) |
| `POST /auth/logout` | End this login |
| `GET /auth/me` | The current user |
| `POST /auth/password` | Change password (`current_password`, `new_password`) and log out other devices |

Tokens are random and stored only as hashes in your database. Logging out, changing
the password or setting `is_active = False` takes effect on the next request.

```bash
curl -X POST http://127.0.0.1:8000/auth/token \
  -d '{"username":"admin","password":"your password"}'

curl http://127.0.0.1:8000/blog/categories -H "Authorization: Bearer <token>"
```

There is no public sign-up by default. To add one:

```python
class SignupView:
    permission_classes = [AllowAny]
    throttles = [RateLimit("5/hour")]

    async def post(self, request):
        data = await read_json(request)  # from rango_api.generics
        if not all(isinstance(data.get(k), str) for k in ("username", "password")):
            raise ValidationError({"detail": "username and password are required"})
        user = await get_user_model().create_user(data["username"], data["password"])
        return JSONResponse({"id": user.id}, status_code=201)
```

Always create users with `create_user`, which checks and hashes the password.
`get_user_model` is in `rango_api.auth.models`.

To remove users again, delete `"rango_api.auth"` and `"apps.users"` from
`INSTALLED_APPS`, the two `auth` lines from `project/urls.py`, any foreign keys to
`User`, and the `apps/users` folder. Then run `makemigrations` and `migrate`, which
**permanently deletes all users**. On Postgres, `migrate` may say that other objects
depend on table users. Nothing has changed in that case: in the new migration file, move
the `DROP TABLE` line for `auth_tokens` above the one for `users`, and run it again.

## Permissions

Every view added with `router.add` checks permissions. Without `permission_classes`:

| Project | Reading | Making changes |
|---|---|---|
| Without users | Anyone | Nobody |
| With users | Login required | Login required |

All listed permissions must pass:

- `AllowAny` - public
- `ReadOnly` - anyone can read, nobody can make changes
- `IsAuthenticated` - any logged-in user
- `IsAdminUser` - users with `is_staff`
- `IsAuthenticatedOrReadOnly` - anyone can read

```python
from rango_api import BasePermission

class IsOwner(BasePermission):
    async def has_object_permission(self, request, view, obj):
        return obj.owner_id == request.user.pk

class NoteDetailView(RetrieveUpdateDeleteView):
    model = Note
    serializer_class = NoteSerializer
    permission_classes = [IsOwner]
```

Permissions don't need users. This one checks a secret key that only your own systems
know:

```python
import hmac, os

class HasApiKey(BasePermission):
    async def has_permission(self, request, view):
        sent = request.headers.get("x-api-key", "")
        return hmac.compare_digest(sent.encode(), os.environ["API_KEY"].encode())
```

Object permissions apply to detail views, not to lists. To hide other people's rows
everywhere, limit the queryset. GET, PUT, PATCH, DELETE and lists all use it:

```python
class OwnNotes:
    def get_queryset(self, request):
        return Note.filter(owner_id=request.user.pk)

class NoteListView(OwnNotes, ListCreateView):
    model = Note
    serializer_class = NoteSerializer  # with "owner" in read_only_fields

    async def before_save(self, request, validated_data, obj=None):
        return {**validated_data, "owner_id": request.user.pk}

class NoteDetailView(OwnNotes, RetrieveUpdateDeleteView):
    model = Note
    serializer_class = NoteSerializer
```

Plain Starlette routes and mounts do **not** go through these checks. Neither do
WebSockets, unless you add them with `router.add_websocket`.

### Rate limits

```python
class ReportView:
    throttles = [RateLimit("10/minute")]
```

Endpoints that check passwords allow 10 attempts per minute per client. Counts are
kept in each process's memory, so with several workers the real limit is higher. For
strict limits, also limit requests in your proxy. Behind a proxy, set uvicorn's
`--forwarded-allow-ips`, or all visitors will count as one client.

## Hooks

A `ModelViewSet` has all of these.

- **Both views:** `get_queryset`, `filter_queryset`, `before_save`
- **`ListCreateView`:** `before_create`, `perform_create`, `after_create`
- **`RetrieveUpdateDeleteView`:** `get_object`, `before_update`, `perform_update`,
  `after_update`, `before_delete`, `perform_delete`, `after_delete`

`before_create` and `before_update` receive the client's raw data before validation.
`before_save` receives validated data, so it is the place for values the client must
not control.

## Project Structure

```
myproject/
├── apps/
│   └── blog/
│       ├── models.py
│       ├── serializers.py
│       ├── views.py
│       ├── urls.py
│       └── tests.py
├── project/
│   ├── settings.py
│   ├── urls.py
│   ├── views.py
│   └── asgi.py
├── main.py
└── manage.py
```

## CLI Commands

Use `rango` or `python manage.py`:

- `startproject <name> [--with-users]` - Create a new project
- `addusers` - Add a user model and login to a project
- `addadmin` - Add the admin panel to a project (needs users)
- `adddocs` - Add API docs to a project
- `startapp <name>` - Create an app. Never overwrites an existing one
- `initdb` - Set up migrations and create the tables (once per project)
- `makemigrations [message]` - Create a migration
- `migrate` - Apply migrations
- `migrate_status` - List migrations and show which are pending
- `createsuperuser` - Create an admin user (needs users)
- `changepassword <username>` - Set a password and log that user out everywhere
- `runserver [host] [port]` - Start the development server
- `test [pytest options]` - Run the project's tests
- `shell` - Open a Python prompt with your models loaded, where `await` works
- `check [--deploy]` - Find mistakes in views and settings, and list public views

Commands exit with a non-zero status when they fail. Set `RANGO_PASSWORD` to skip the
password prompt in scripts.

## Settings

Settings come from `project/settings.py`, or from the module named by the
`RANGO_SETTINGS_MODULE` environment variable.

| Setting | Default | Meaning |
|---|---|---|
| `DEBUG` | `False` | Show tracebacks in responses |
| `ALLOWED_HOSTS` | `[]` | Host names to serve. Empty means this machine only |
| `API_TITLE` | `"API"` | Shown in the API docs and the admin |
| `DEFAULT_PERMISSION_CLASSES` | see [Permissions](#permissions) | For views without `permission_classes` |
| `DEFAULT_RATE_LIMIT` | `None` | For example `"1000/hour"` per client |
| `MAX_BODY_SIZE` | `2_500_000` | Largest request body in bytes |
| `AUTH_TOKEN_LIFETIME` | 14 days | A `timedelta` |
| `PASSWORD_MIN_LENGTH` | `10` | |
| `SESSION_COOKIE_SECURE` | `None` | `None` means HTTPS only unless `DEBUG` is on |
| `CORS_ALLOWED_ORIGINS` | `[]` | Websites whose JavaScript may call the API |
| `CORS_ALLOW_CREDENTIALS` | `False` | Let those websites send the session cookie |
| `CSRF_TRUSTED_ORIGINS` | `[]` | Other origins that may make changes using the cookie |
| `HSTS_SECONDS` | `0` | Tell browsers to only use HTTPS |

### Before you deploy

1. Leave `RANGO_DEBUG` unset.
2. Set `ALLOWED_HOSTS` to your domain.
3. Serve over HTTPS, then set `HSTS_SECONDS`.
4. Run `uvicorn project.asgi:app` rather than `runserver`.
5. Run `rango check --deploy` with your server's environment variables. It finds unsafe
   settings and lists every view that lets strangers make changes.

## Upgrading an existing project

Views are now read-only until you set `permission_classes` or run `rango addusers`.
Also set `ALLOWED_HOSTS`.

## Development

```bash
pip install -e ".[dev]"
pytest
```

To test on Postgres, install `.[dev,postgres]` and set `RANGO_TEST_DATABASE_URL`. That
database is **erased**, and its name must start with `test`.

## License

This project is licensed under the MIT License - see the [LICENSE](LICENSE) file for details.

## Contributing

Contributions are welcome! Please feel free to submit a Pull Request.

## Support

If you have any questions or need help, please open an issue on GitHub.
