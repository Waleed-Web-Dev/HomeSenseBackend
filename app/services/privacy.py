"""Phase 3 privacy helpers: GPS truncation and image metadata stripping."""
#Run pip install pillow-heif for photos taken from iphone for their pasring and stripping
import io
from typing import Optional

from PIL import Image, ImageOps

try:  # iPhone photos are HEIC/HEIF; Pillow needs this plugin to read them.
    from pillow_heif import register_heif_opener

    register_heif_opener()
except ImportError:  # optional: without it HEIC uploads are rejected (400)
    pass

# 2 decimal places of latitude ~= 1.1 km, which is the project's privacy target.
GPS_DECIMALS = 2


def truncate_coord(value: Optional[float]) -> Optional[float]:
    """Round a lat/lon to ~1 km precision. None passes through unchanged."""
    if value is None:
        return None
    return round(float(value), GPS_DECIMALS)


def strip_exif(image_bytes: bytes) -> bytes:
    """Re-encode an image so no EXIF/GPS/XMP/ICC metadata survives.

    Orientation is applied first so ML inference still sees an upright photo.
    Raises ValueError if the bytes are not a decodable image.
    """
    try:
        img = Image.open(io.BytesIO(image_bytes))
        img = ImageOps.exif_transpose(img)  # bake rotation in, then metadata is dropped
        img = img.convert("RGB")
        clean = Image.new("RGB", img.size)
        clean.paste(img)  # pixels only; nothing from img.info / img.getexif() is copied
        out = io.BytesIO()
        clean.save(out, format="JPEG", quality=92)  # no exif=/icc_profile= passed
        return out.getvalue()
    except Exception as exc:
        raise ValueError("Uploaded file is not a valid image.") from exc
