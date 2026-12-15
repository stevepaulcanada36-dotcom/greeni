"""Photo uploads: re-encoded as JPEG, which drops EXIF data such as GPS
location, so a seller's home position never leaks through a photo.
Stored through services/storage.py (local disk or an S3/R2 bucket)."""
import io
import re
import uuid

from flask import current_app
from PIL import Image, ImageOps, UnidentifiedImageError

from . import storage

NAME_RE = re.compile(r'^[0-9a-f]{32}\.jpg$')


def save(file_storage):
    """Returns the stored file name, or None if nothing usable was sent."""
    if not file_storage or not file_storage.filename:
        return None
    from flask_login import current_user
    if current_user and current_user.is_authenticated:
        from .ratelimit import hit
        hit('upload', current_user.id)
    try:
        img = Image.open(file_storage.stream)
        w, h = img.size              # read from the header, before decoding any pixels
        if w * h > current_app.config['MAX_PHOTO_PIXELS']:
            raise ValueError('That photo is too large. Use your phone camera\'s normal size.')
        img = ImageOps.exif_transpose(img).convert('RGB')
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        raise ValueError('That file is not a photo.')
    img.thumbnail((1280, 1280))
    out = io.BytesIO()
    img.save(out, 'JPEG', quality=82)  # no exif passed: stripped
    name = uuid.uuid4().hex + '.jpg'
    storage.put(name, out.getvalue())
    return name


def is_valid_name(name):
    return bool(NAME_RE.match(name or ''))
