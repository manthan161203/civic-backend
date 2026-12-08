"""Signed links to locally stored photos (``STORAGE_BACKEND=local``).

Photos of problems, homes and faces were served at ``/uploads/...`` to anyone with the path,
forever. A link is now valid only with ``expires`` and ``signature`` query parameters, an
HMAC of the path and the expiry under ``SECRET_KEY``. Stored URLs stay plain; links are
signed as responses are written (``SignedUploadUrl``). Links to anywhere else (Cloudinary)
are left as they are.

A signed link is a path (``/uploads/...?expires=...&signature=...``) with no address in
front: each client adds the address it reaches the API at. Rows written before 2026-12-09
hold ``http://<address>/uploads/...``; the address is dropped from those too.
"""

import hashlib
import hmac
from datetime import UTC, datetime, time, timedelta
from typing import Annotated, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import PlainSerializer

from app.constants.uploads import (
    UPLOAD_EXPIRES_PARAM,
    UPLOAD_LINK_EXTRA_DAYS,
    UPLOAD_SIGNATURE_PARAM,
    UPLOAD_SIGNATURE_PURPOSE,
)
from app.core.config import settings
from app.core.time import now_utc

UPLOADS_PREFIX = "/uploads/"


def _signature(path: str, expires: int) -> str:
    key = hmac.new(settings.SECRET_KEY.encode(), UPLOAD_SIGNATURE_PURPOSE, hashlib.sha256)
    return hmac.new(key.digest(), f"{path}:{expires}".encode(), hashlib.sha256).hexdigest()


def _link_expiry(now: datetime) -> int:
    end_of_day = datetime.combine(now.date() + timedelta(days=1), time.min, tzinfo=UTC)
    return int((end_of_day + timedelta(days=UPLOAD_LINK_EXTRA_DAYS)).timestamp())


def sign_upload_url(url: Optional[str]) -> Optional[str]:
    """A signed path when ``url`` points at a local upload; else ``url`` unchanged."""
    if not url:
        return url
    path = urlsplit(url).path
    if not path.startswith(UPLOADS_PREFIX):
        return url
    expires = _link_expiry(now_utc())
    query = urlencode(
        {
            UPLOAD_EXPIRES_PARAM: expires,
            UPLOAD_SIGNATURE_PARAM: _signature(path, expires),
        }
    )
    return urlunsplit(("", "", path, query, ""))


def is_same_photo(stored_url: str, given_url: str) -> bool:
    """Whether a link a client sent back names this stored photo.

    A local upload is named by its path alone, so the signed link the API handed out, with
    or without the client's address in front, matches the stored path or legacy URL.
    """
    stored_path = urlsplit(stored_url).path
    if not stored_path.startswith(UPLOADS_PREFIX):
        return stored_url == given_url
    return stored_path == urlsplit(given_url).path


def is_valid_upload_link(path: str, query_string: str) -> bool:
    """Whether a request for ``path`` carries a signature for it that has not expired."""
    params = dict(parse_qsl(query_string))
    expires_text = params.get(UPLOAD_EXPIRES_PARAM, "")
    signature = params.get(UPLOAD_SIGNATURE_PARAM, "")
    if not expires_text.isdigit() or not signature:
        return False
    expires = int(expires_text)
    if expires < now_utc().timestamp():
        return False
    return hmac.compare_digest(signature, _signature(path, expires))


def _sign_all(urls: list[str]) -> list[str]:
    return [sign_upload_url(url) or url for url in urls]


# Response fields holding photo URLs: the stored value is kept, the JSON carries a signed link.
SignedUploadUrl = Annotated[str, PlainSerializer(sign_upload_url, return_type=str)]
OptionalSignedUploadUrl = Annotated[
    Optional[str], PlainSerializer(sign_upload_url, return_type=Optional[str])
]
SignedUploadUrls = Annotated[list[str], PlainSerializer(_sign_all, return_type=list[str])]
