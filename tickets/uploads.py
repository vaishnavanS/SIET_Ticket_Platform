"""
Secure file upload validation, EXIF metadata stripping, and UUID filename generation.
"""

import io
import os
import uuid
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import UploadedFile
from django.utils import timezone
from PIL import Image, ImageOps, UnidentifiedImageError

ALLOWED_IMAGE_EXTENSIONS = {'jpg', 'jpeg', 'png', 'gif'}
ALLOWED_PILLOW_FORMATS = {
    'JPEG': ('jpg', 'image/jpeg'),
    'PNG': ('png', 'image/png'),
    'GIF': ('gif', 'image/gif'),
}
# Protect against decompression bombs (25 megapixels max)
MAX_IMAGE_PIXELS = 25_000_000


def _uuid_upload_path(prefix: str, filename: str) -> str:
    ext = os.path.splitext(filename or '')[1].lstrip('.').lower()
    if ext not in ALLOWED_IMAGE_EXTENSIONS:
        ext = 'bin'
    today = timezone.localdate()
    return f"{prefix}/{today:%Y/%m/%d}/{uuid.uuid4().hex}.{ext}"


def ticket_attachment_upload_to(instance, filename):
    return _uuid_upload_path('ticket_attachments', filename)


def comment_attachment_upload_to(instance, filename):
    return _uuid_upload_path('comment_attachments', filename)


def is_fresh_upload(field_file) -> bool:
    """Return True only when field_file wraps a newly uploaded file (not an already-stored FieldFile)."""
    if not field_file:
        return False
    try:
        underlying = getattr(field_file, '_file', None)
        return isinstance(underlying, UploadedFile) or isinstance(field_file, UploadedFile)
    except Exception:
        return False


def validate_image_upload(uploaded_file, max_size_bytes: int, strip_exif: bool = False):
    """
    Validate extension, byte size, magic bytes via Pillow `Image.verify()`, and pixel limits.
    When `strip_exif=True`, returns a clean re-encoded ContentFile with all EXIF/GPS metadata removed.
    """
    if not uploaded_file:
        return None

    max_mb = max(1, int(max_size_bytes / (1024 * 1024)))
    if hasattr(uploaded_file, 'size') and uploaded_file.size is not None and uploaded_file.size > max_size_bytes:
        raise ValidationError(
            f"File size ({uploaded_file.size / (1024 * 1024):.1f} MB) exceeds maximum allowed limit of {max_mb} MB."
        )

    ext = os.path.splitext(getattr(uploaded_file, 'name', '') or '')[1].lstrip('.').lower()
    if ext not in ALLOWED_IMAGE_EXTENSIONS:
        raise ValidationError(
            f"File type '.{ext}' is not allowed. Allowed image formats: {', '.join(sorted(ALLOWED_IMAGE_EXTENSIONS))}."
        )

    old_limit = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    try:
        if hasattr(uploaded_file, 'seek'):
            uploaded_file.seek(0)
        with Image.open(uploaded_file) as img:
            fmt = (img.format or '').upper()
            if fmt not in ALLOWED_PILLOW_FORMATS:
                raise ValidationError(
                    "Uploaded file content does not match a valid JPG, PNG, or GIF image."
                )
            img.verify()

        if hasattr(uploaded_file, 'seek'):
            uploaded_file.seek(0)

        if not strip_exif:
            return uploaded_file

        # Re-encode image cleanly to strip EXIF/GPS/device metadata and neutralize polyglots
        with Image.open(uploaded_file) as img2:
            fmt = (img2.format or 'PNG').upper()
            out_ext, _ = ALLOWED_PILLOW_FORMATS[fmt]
            buf = io.BytesIO()
            if fmt == 'GIF':
                img2.load()
                img2.save(buf, format='GIF')
            elif fmt == 'JPEG':
                clean_img = ImageOps.exif_transpose(img2)
                if clean_img.mode not in ('RGB', 'L'):
                    clean_img = clean_img.convert('RGB')
                clean_img.save(buf, format='JPEG', quality=88, optimize=True)
            else:
                clean_img = ImageOps.exif_transpose(img2)
                clean_img.save(buf, format='PNG', optimize=True)
            buf.seek(0)
            return ContentFile(buf.read(), name=f"{uuid.uuid4().hex}.{out_ext}")
    except ValidationError:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError):
        raise ValidationError("Uploaded file is not a valid or safe image (corrupted, spoofed, or oversized dimensions).")
    finally:
        Image.MAX_IMAGE_PIXELS = old_limit
        try:
            if hasattr(uploaded_file, 'seek'):
                uploaded_file.seek(0)
        except Exception:
            pass
