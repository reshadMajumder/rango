"""API docs at /docs. Optional: ``rango adddocs`` adds them to a project."""
import secrets

from starlette.responses import HTMLResponse, JSONResponse

from .conf import settings
from .openapi import build_schema
from .permissions import BasePermission, users_enabled
from .router import Router

# The integrity hashes make the browser refuse a file that isn't exactly this one.
_CDN = "https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.36.0/"
_SCRIPT = "sha256-sWTFoiU15A2uCMACcWdKZ+Q37BlQmMVfzt+P+sesPIg="
_STYLE = "sha256-frn1oSXkvJs/C3GGm2bRo9fFAfly9T1E75HCrmxb2l4="

_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>API docs</title>
<link rel="stylesheet" href="{cdn}swagger-ui.css" integrity="{style}" crossorigin="anonymous">
</head>
<body>
<div id="docs"></div>
<noscript>These docs need JavaScript. The plain description is in openapi.json.</noscript>
<script src="{cdn}swagger-ui-bundle.js" integrity="{script}" crossorigin="anonymous"></script>
<script nonce="{nonce}">
SwaggerUIBundle({{url: "openapi.json", dom_id: "#docs", deepLinking: true}});
</script>
</body>
</html>
"""


class CanSeeDocs(BasePermission):
    """Everyone while DEBUG is on. Otherwise only admins, if the project has users."""

    async def has_permission(self, request, view):
        if settings.DEBUG or not users_enabled():
            return True
        return request.user.is_authenticated and request.user.is_staff


class DocsView:
    permission_classes = [CanSeeDocs]

    async def get(self, request):
        nonce = secrets.token_urlsafe(16)
        page = _PAGE.format(cdn=_CDN, script=_SCRIPT, style=_STYLE, nonce=nonce)
        return HTMLResponse(page, headers={"Content-Security-Policy": (
            f"default-src 'none'; script-src {_CDN} 'nonce-{nonce}'; "
            f"style-src {_CDN} 'unsafe-inline'; img-src 'self' data:; "
            "connect-src 'self'; base-uri 'none'; form-action 'none'"
        )})


class SchemaView:
    permission_classes = [CanSeeDocs]

    async def get(self, request):
        state = request.app.state
        if not hasattr(state, "rango_openapi"):  # routes don't change once serving
            state.rango_openapi = build_schema(request.app, title=settings.API_TITLE)
        schema, root = state.rango_openapi, request.scope.get("root_path")
        return JSONResponse({**schema, "servers": [{"url": root}]} if root else schema)


router = Router()
router.add("/", DocsView)
router.add("/openapi.json", SchemaView)
for _route in router.routes:
    _route.include_in_schema = False
