"""Photo uploads: re-encoded as JPEG, which drops EXIF data such as GPS
location, so a seller's home position never leaks through a photo."""
import os
import uuid

from flask import current_app
from PIL import Image, ImageOps, UnidentifiedImageError


def save(file_storage):
    """Returns the stored file name, or None if nothing usable was sent."""
    if not file_storage or not file_storage.filename:
        return None
    try:
        img = Image.open(file_storage.stream)
        img = ImageOps.exif_transpose(img).convert('RGB')
    except (UnidentifiedImageError, OSError):
        raise ValueError('That file is not a photo.')
    img.thumbnail((1280, 1280))
    name = uuid.uuid4().hex + '.jpg'
    folder = current_app.config['UPLOAD_FOLDER']
    os.makedirs(folder, exist_ok=True)
    img.save(os.path.join(folder, name), 'JPEG', quality=82)  # no exif passed: stripped
    return name
