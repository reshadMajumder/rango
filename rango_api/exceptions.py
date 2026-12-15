"""Framework exceptions and the JSON responses they produce.

Every error body has a ``detail`` message. Validation errors add an ``errors``
object that maps field names to messages.
"""
import logging

from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse, Response
from tortoise.exceptions import IntegrityError
from tortoise.exceptions import ValidationError as ORMValidationError

logger = logging.getLogger(__name__)


class ImproperlyConfigured(Exception):
    """The project's own code or settings are wrong."""


class ValidationError(Exception):
    """The client sent invalid data."""

    def __init__(self, errors: dict):
        super().__init__(errors)
        self.errors = errors


async def _http_error(request, exc):
    if exc.status_code in (204, 304):
        return Response(status_code=exc.status_code, headers=exc.headers)
    return JSONResponse(
        {"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers
    )


async def _validation_error(request, exc):
    return JSONResponse(
        {"detail": "Validation failed", "errors": exc.errors}, status_code=400
    )


async def _orm_validation_error(request, exc):
    return JSONResponse({"detail": str(exc)}, status_code=400)


async def _integrity_error(request, exc):
    # The database message names tables and columns, so it is only logged.
    logger.info("Integrity error on %s: %s", request.url.path, exc)
    return JSONResponse({"detail": "Conflicts with existing data"}, status_code=409)


async def _server_error(request, exc):
    return JSONResponse({"detail": "Internal server error"}, status_code=500)


default_exception_handlers = {
    HTTPException: _http_error,
    ValidationError: _validation_error,
    ORMValidationError: _orm_validation_error,
    IntegrityError: _integrity_error,
    Exception: _server_error,
}
