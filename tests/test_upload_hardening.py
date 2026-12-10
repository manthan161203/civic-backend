"""Uploads: the bytes must be an image, and the body cap holds while it streams.

The photo routes trusted the client's Content-Type and file extension, so any
file named `.jpg` was stored and served from `/uploads`. `upload_image_or_raise`,
which every upload goes through, now checks the file's own signature.

The request-size middleware only read the Content-Length header, so a chunked
upload without one was read into memory whatever its size.
"""

import pytest

from app.core.exceptions import ValidationError
from app.main import RequestSizeLimitMiddleware
from app.integrations.storage.storage_client import detect_image_type, upload_image_or_raise

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


@pytest.mark.parametrize(
    ("file_bytes", "expected"),
    [
        (b"\xff\xd8\xff\xe0" + b"\x00" * 16, "image/jpeg"),
        (PNG_BYTES, "image/png"),
        (b"GIF89a" + b"\x00" * 16, "image/gif"),
        (b"RIFF\x00\x00\x00\x00WEBPVP8 " + b"\x00" * 16, "image/webp"),
        (b"MZ\x90\x00 not an image", None),
        (b"<html><script>alert(1)</script>", None),
    ],
)
def test_detect_image_type_reads_the_file_signature(file_bytes, expected):
    assert detect_image_type(file_bytes) == expected


def test_upload_rejects_bytes_that_are_not_an_image():
    with pytest.raises(ValidationError):
        upload_image_or_raise(b"<html>not a photo</html>", "photo.jpg")


@pytest.mark.asyncio
async def test_size_limit_refuses_a_chunked_body_with_no_length_header():
    reached_app = False

    async def app(scope, receive, send):
        nonlocal reached_app
        while True:
            message = await receive()
            if not message.get("more_body"):
                break
        reached_app = True

    middleware = RequestSizeLimitMiddleware(app, max_body_size=10)
    chunks = [
        {"type": "http.request", "body": b"x" * 8, "more_body": True},
        {"type": "http.request", "body": b"x" * 8, "more_body": False},
    ]
    sent = []

    async def receive():
        return chunks.pop(0)

    async def send(message):
        sent.append(message)

    await middleware({"type": "http", "method": "POST", "headers": []}, receive, send)

    assert reached_app is False
    assert sent[0]["status"] == 413
