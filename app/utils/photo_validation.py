"""The checks every uploaded photo passes before its bytes are read: name, type and size."""

from app.constants.uploads import (
    ALLOWED_PHOTO_EXTENSIONS,
    ALLOWED_PHOTO_MIME_TYPES,
    MAX_PHOTO_SIZE_BYTES,
)
from app.core.exceptions import ValidationError


def validate_photo_file(filename: str, file_size_bytes: int, mime_type: str) -> None:
    """Raise ``ValidationError`` unless the photo has an allowed extension and MIME type and is
    no larger than ``MAX_PHOTO_SIZE_BYTES``. The bytes themselves are checked on upload
    (``upload_image_or_raise``)."""
    file_ext = None
    if "." in filename:
        file_ext = "." + filename.rsplit(".", 1)[1].lower()

    if not file_ext or file_ext not in ALLOWED_PHOTO_EXTENSIONS:
        raise ValidationError(
            "photo",
            f"File type not allowed. Allowed: {', '.join(ALLOWED_PHOTO_EXTENSIONS)}",
            {"filename": filename, "extension": file_ext},
        )

    if mime_type not in ALLOWED_PHOTO_MIME_TYPES:
        raise ValidationError(
            "photo",
            f"MIME type not allowed. Allowed: {', '.join(ALLOWED_PHOTO_MIME_TYPES)}",
            {"mime_type": mime_type},
        )

    if file_size_bytes > MAX_PHOTO_SIZE_BYTES:
        max_mb = MAX_PHOTO_SIZE_BYTES // (1024 * 1024)
        actual_mb = file_size_bytes // (1024 * 1024)
        raise ValidationError(
            "photo",
            f"File size too large ({actual_mb}MB). Maximum: {max_mb}MB",
            {"file_size_bytes": file_size_bytes, "max_size_bytes": MAX_PHOTO_SIZE_BYTES},
        )
