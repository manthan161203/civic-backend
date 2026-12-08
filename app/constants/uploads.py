"""Locally stored photos: how long a signed link to one stays valid."""

# A link is valid until the end of the day after it was made (UTC), so the same photo keeps
# the same URL all day and image caches work, and no link lives longer than two days.
UPLOAD_LINK_EXTRA_DAYS = 1
UPLOAD_EXPIRES_PARAM = "expires"
UPLOAD_SIGNATURE_PARAM = "signature"
# Keeps these signatures apart from anything else signed with SECRET_KEY.
UPLOAD_SIGNATURE_PURPOSE = b"civic-upload-link"

# Uploaded photos: at most this large, with one of these extensions and MIME types. The bytes
# themselves are checked too (``upload_image_or_raise``).
MAX_PHOTO_SIZE_MB = 10
MAX_PHOTO_SIZE_BYTES = MAX_PHOTO_SIZE_MB * 1024 * 1024
ALLOWED_PHOTO_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
ALLOWED_PHOTO_MIME_TYPES = {"image/jpeg", "image/png", "image/webp"}
