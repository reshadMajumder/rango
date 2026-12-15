"""Saving uploaded files. Needs ``pip install "rango-api[uploads]"``."""
import importlib.util
import secrets
import shutil
from pathlib import Path

from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from .exceptions import ImproperlyConfigured, ValidationError


async def save_upload(request, field: str, folder, extensions) -> str:
    """Save one file from a multipart form and return its new, random name.

    The client's own file name is never used, so it can't overwrite anything or
    leave ``folder``. Only list ``extensions`` that are safe for you to serve:
    ``.html`` and ``.svg`` files can run scripts in your visitors' browsers.
    The extension says nothing certain about the content.

    The MAX_BODY_SIZE setting limits the size.
    """
    if importlib.util.find_spec("python_multipart") is None:
        raise ImproperlyConfigured(
            'Uploads need an extra package. Run: pip install "rango-api[uploads]"'
        )
    file = (await request.form()).get(field)
    if not isinstance(file, UploadFile) or not file.filename:
        raise ValidationError({field: "A file is required."})
    extension = Path(file.filename).suffix.lower()
    if extension not in extensions:
        raise ValidationError({field: f"Allowed types: {', '.join(sorted(extensions))}."})

    name = secrets.token_hex(16) + extension

    def write():
        Path(folder).mkdir(parents=True, exist_ok=True)
        with open(Path(folder) / name, "xb") as target:
            shutil.copyfileobj(file.file, target)

    await run_in_threadpool(write)
    return name
