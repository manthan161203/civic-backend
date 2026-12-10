"""
Storage Service — Image Upload and Deletion
============================================
Supports two backends, controlled by the ``STORAGE_BACKEND`` env variable:

- ``"local"``      — saves files to ``uploads/`` on disk and serves them at
                     ``/uploads``. This is the default and is used in production
                     too; the directory is a persistent Docker volume.
- ``"cloudinary"`` — uploads to Cloudinary with auto quality/format optimization.

The public interface (``upload_image``, ``delete_image``) is identical for both
backends — routes and workers never need to know which is active.

To switch backends, just change ``STORAGE_BACKEND`` in your ``.env`` file and
restart the server.
"""

import re
import uuid
from pathlib import Path, PurePosixPath
from typing import Optional
from urllib.parse import urlparse

import cloudinary
import cloudinary.uploader
import httpx

from app.core.config import settings
from app.constants.uploads import MAX_PHOTO_SIZE_BYTES
from app.core.exceptions import ExternalServiceError, ValidationError
from app.core.logger import get_logger
from app.utils.signed_uploads import UPLOADS_PREFIX

logger = get_logger("storage")

# Local uploads directory (used when STORAGE_BACKEND=local). Same path the
# ``/uploads`` static mount serves from — see app/main.py.
UPLOADS_DIR = settings.uploads_path

# The stored file's extension follows its real type, so /uploads serves the right Content-Type.
_EXTENSION_BY_MIME_TYPE = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
}
# Anything outside these is replaced in the part of a stored name that comes from the caller.
_UNSAFE_FILE_NAME_CHARACTERS = re.compile(r"[^A-Za-z0-9_-]+")
MAX_FILE_STEM_LENGTH = 40
STORED_IMAGE_TIMEOUT_SECONDS = 10.0
CLOUDINARY_HOST = "res.cloudinary.com"

# Configure Cloudinary at module load (only used when STORAGE_BACKEND=cloudinary)
cloudinary.config(
    cloud_name=settings.CLOUDINARY_CLOUD_NAME,
    api_key=settings.CLOUDINARY_API_KEY,
    api_secret=settings.CLOUDINARY_API_SECRET,
)


# ── Public interface ──────────────────────────────────────────────────────────


def upload_image(
    file_bytes: bytes,
    filename: str,
    user_id: str = "unknown",
    issue_id: str = "unknown",
) -> Optional[str]:
    """Upload an image and return its public URL.

    Backend is selected by ``settings.STORAGE_BACKEND``:
    - ``"local"``      → saves to ``uploads/{user_id}/{issue_id}/``
    - ``"cloudinary"`` → uploads to Cloudinary under ``civic/{user_id}/{issue_id}/``

    Args:
        file_bytes: Raw bytes of the image file.
        filename:   Base filename (extension may be added if missing).
        user_id:    Uploader's user UUID (used for folder organisation).
        issue_id:   Related issue UUID (used for folder organisation).

    Returns:
        Public URL of the uploaded image, or None on failure.
    """
    backend = settings.STORAGE_BACKEND.lower()

    if backend == "cloudinary":
        return _upload_to_cloudinary(file_bytes, filename, folder=f"civic/{user_id}/{issue_id}")

    # Default: local
    return _save_locally(file_bytes, filename, user_id, issue_id)


# Leading bytes of every image format the app accepts. The declared
# Content-Type and the file extension come from the client and prove nothing;
# these do.
_IMAGE_SIGNATURES = (
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
)


def detect_image_type(file_bytes: bytes) -> Optional[str]:
    """Return the image MIME type the bytes really are, or None for anything else."""
    for signature, mime_type in _IMAGE_SIGNATURES:
        if file_bytes.startswith(signature):
            return mime_type
    if file_bytes[:4] == b"RIFF" and file_bytes[8:12] == b"WEBP":
        return "image/webp"
    return None


def upload_image_or_raise(
    file_bytes: bytes,
    filename: str,
    user_id: str = "unknown",
    issue_id: str = "unknown",
) -> str:
    """Upload an image, raising if it could not be stored.

    Prefer this over :func:`upload_image` in request handlers. Storage failures
    used to be handled inconsistently — one route failed the request, four
    dropped the photo and returned 200, and one wrote ``None`` over the user's
    existing photo. Silently discarding a photo is the worst of those: the
    caller gets a success response and no reason to retry, and the image is
    gone for good.

    Args:
        file_bytes: Raw bytes of the image file.
        filename:   Base filename (extension may be added if missing).
        user_id:    Uploader's user UUID (used for folder organisation).
        issue_id:   Related issue UUID (used for folder organisation).

    Returns:
        Public URL of the uploaded image.

    Raises:
        ValidationError: 422, when the bytes are not a JPEG, PNG, WebP or GIF
            image or exceed ``MAX_PHOTO_SIZE_BYTES``. Every upload path goes
            through here, so this is the one place that check lives.
        ExternalServiceError: 503, when the storage backend returned no URL.
    """
    if len(file_bytes) > MAX_PHOTO_SIZE_BYTES:
        raise ValidationError(
            "photo", f"must be at most {MAX_PHOTO_SIZE_BYTES // (1024 * 1024)} MB"
        )
    if detect_image_type(file_bytes) is None:
        raise ValidationError("photo", "is not a JPEG, PNG, WebP or GIF image")
    url = upload_image(file_bytes, filename, user_id=user_id, issue_id=issue_id)
    if not url:
        raise ExternalServiceError(
            "Storage",
            "Image upload failed — the file was not stored",
            transient=True,
        )
    return url


def delete_image(public_id: str) -> bool:
    """Delete an image by its public_id or URL.

    Backend is selected by ``settings.STORAGE_BACKEND``:
    - ``"local"``      → deletes the file at the given local URL path.
    - ``"cloudinary"`` → deletes from Cloudinary using the public_id.

    Args:
        public_id: Cloudinary public_id or local URL.

    Returns:
        True on success, False on failure.
    """
    backend = settings.STORAGE_BACKEND.lower()

    if backend == "cloudinary":
        return _delete_from_cloudinary(public_id)

    return _delete_locally(public_id)


# ── Local backend ─────────────────────────────────────────────────────────────


def build_local_file_name(file_bytes: bytes, filename: str) -> str:
    """The name a photo is stored under: a random prefix, the caller's name cut down to safe
    characters, and the extension of what the bytes really are.

    The profile photo routes pass the client's own filename here. It used to go into the path
    unchanged, so a name with ``/`` in it failed the write, and the extension came from the
    name too: a PNG named ``photo`` was stored and served as ``.jpg`` / ``image/jpeg``, and a
    GIF as ``.gif.jpg``.
    """
    mime_type = detect_image_type(file_bytes)
    extension = _EXTENSION_BY_MIME_TYPE.get(mime_type or "", ".jpg")
    stem = PurePosixPath(filename.replace("\\", "/")).name.rsplit(".", 1)[0]
    safe_stem = _UNSAFE_FILE_NAME_CHARACTERS.sub("_", stem).strip("._")[:MAX_FILE_STEM_LENGTH]
    return f"{uuid.uuid4().hex[:8]}_{safe_stem or 'photo'}{extension}"


def _save_locally(file_bytes: bytes, filename: str, user_id: str, issue_id: str) -> Optional[str]:
    try:
        folder = UPLOADS_DIR / user_id / issue_id
        safe_name = build_local_file_name(file_bytes, filename)
        path = folder / safe_name
        # The name is already reduced to safe characters; this is the guard that does not
        # depend on that staying true.
        if not path.resolve().is_relative_to(UPLOADS_DIR.resolve()):
            logger.error("[local] Refused a photo path outside the uploads folder: %r", safe_name)
            return None
        folder.mkdir(parents=True, exist_ok=True)
        path.write_bytes(file_bytes)
        # A path, not a URL: each client puts the address it reaches the API at in front
        # (getImageUrl in @civic/domain). A stored address broke every client that reached
        # the API some other way, such as a phone on the network address while the admin
        # console used localhost.
        url = f"{UPLOADS_PREFIX}{user_id}/{issue_id}/{safe_name}"
        logger.info("[local] Image saved: %s", url)
        return url
    except PermissionError:
        logger.error("[local] Permission denied saving a photo in %s", UPLOADS_DIR, exc_info=True)
        return None
    except OSError:
        logger.error("[local] Could not save a photo in %s", UPLOADS_DIR, exc_info=True)
        return None
    except Exception:
        logger.error("[local] Unexpected error saving a photo", exc_info=True)
        return None


def _local_path(url: str) -> Optional[Path]:
    """The file under the uploads folder a local photo URL names, or None outside it.

    The URL is read back out of the database, so anything able to write a photo URL could
    otherwise walk out of the uploads directory.
    """
    path_part = urlparse(url).path.lstrip("/")
    if path_part.startswith("uploads/"):
        path_part = path_part[len("uploads/") :]
    if not path_part:
        return None
    root = UPLOADS_DIR.resolve()
    path = (root / path_part).resolve()
    return path if path.is_relative_to(root) else None


def read_stored_image(url: str) -> Optional[bytes]:
    """The bytes of a photo this app stored, or None when it cannot be read.

    Blocking (disk or network): call it through ``asyncio.to_thread``. Only our own uploads
    folder and our own Cloudinary account are read, so a stored URL cannot make the server
    fetch anything else; and nothing larger than a photo may be is read.
    """
    parsed = urlparse(url)
    try:
        if parsed.hostname == CLOUDINARY_HOST:
            cloud_name = settings.CLOUDINARY_CLOUD_NAME
            if not cloud_name or not parsed.path.startswith(f"/{cloud_name}/"):
                return None
            response = httpx.get(url, timeout=STORED_IMAGE_TIMEOUT_SECONDS)
            response.raise_for_status()
            content = response.content
        else:
            path = _local_path(url)
            if path is None or not path.is_file():
                return None
            if path.stat().st_size > MAX_PHOTO_SIZE_BYTES:
                return None
            content = path.read_bytes()
    except (httpx.HTTPError, OSError) as error:
        logger.warning("Could not read a stored photo: %s", type(error).__name__)
        return None
    if len(content) > MAX_PHOTO_SIZE_BYTES or detect_image_type(content) is None:
        return None
    return content


def _delete_locally(url: str) -> bool:
    """Delete a locally stored image given its URL.

    Accepts both the paths written today and the absolute URLs written before
    2026-12-09. ``urlparse`` is what makes that
    work: stripping leading slashes off ``http://host/uploads/a/b.jpg`` leaves
    the scheme in place, so the old code built ``<uploads>/http:/host/uploads/...``,
    found nothing there, and logged "file not found" while returning True — every
    deletion silently no-opped and the files leaked.
    """
    try:
        path = _local_path(url)
        if path is None:
            logger.error(f"[local] Refusing to delete, no file under the uploads dir: {url}")
            return False

        if path.exists():
            path.unlink()
            logger.info(f"[local] Deleted: {path}")
        else:
            logger.warning(f"[local] File not found for deletion: {path}")
        return True
    except Exception as e:
        logger.error(f"[local] Error deleting {url}: {e}", exc_info=True)
        return False


# ── Cloudinary backend ────────────────────────────────────────────────────────


def _upload_to_cloudinary(file_bytes: bytes, filename: str, folder: str) -> Optional[str]:
    if not settings.CLOUDINARY_API_KEY:
        logger.warning("[cloudinary] CLOUDINARY_API_KEY not set — skipping upload")
        return None
    try:
        result = cloudinary.uploader.upload(
            file_bytes,
            folder=folder,
            public_id=filename,
            resource_type="image",
            transformation=[
                {"quality": "auto"},
                {"fetch_format": "auto"},
            ],
        )
        url = result.get("secure_url")
        logger.info(f"[cloudinary] Uploaded: {url}")
        return url
    except cloudinary.exceptions.Error as e:
        logger.error(f"[cloudinary] Upload error for {filename}: {e}")
        return None
    except Exception as e:
        logger.error(f"[cloudinary] Unexpected error uploading {filename}: {e}", exc_info=True)
        return None


def _delete_from_cloudinary(public_id: str) -> bool:
    try:
        result = cloudinary.uploader.destroy(public_id)
        if result.get("result") == "ok":
            logger.info(f"[cloudinary] Deleted: {public_id}")
            return True
        logger.warning(f"[cloudinary] Unexpected delete result for {public_id}: {result}")
        return False
    except Exception as e:
        logger.error(f"[cloudinary] Delete failed for {public_id}: {e}", exc_info=True)
        return False
