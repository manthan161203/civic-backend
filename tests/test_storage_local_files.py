"""Photos stored on the local backend: their names, their place, and how /uploads serves them."""

import mimetypes

import pytest

from app.core.config import settings
from app.integrations.storage import storage_client as storage

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
WEBP = b"RIFF\x00\x00\x00\x00WEBP" + b"\x00" * 64
GIF = b"GIF89a" + b"\x00" * 64


@pytest.fixture
def uploads_dir(tmp_path, monkeypatch):
    """A throwaway uploads folder, and URLs built from a known origin."""
    monkeypatch.setattr(storage, "UPLOADS_DIR", tmp_path)
    monkeypatch.setattr(settings, "PUBLIC_BASE_URL", "http://api.test")
    return tmp_path


@pytest.mark.parametrize(
    ("file_bytes", "filename", "extension"),
    [
        (PNG, "photo", ".png"),
        (PNG, "photo.jpg", ".png"),
        (JPEG, "photo.png", ".jpg"),
        (WEBP, "before_1a2b3c", ".webp"),
        (GIF, "anim.gif", ".gif"),
    ],
)
def test_local_photo_extension_follows_the_bytes_not_the_name(
    uploads_dir, file_bytes, filename, extension
):
    url = storage._save_locally(file_bytes, filename, "user-1", "issue-1")

    assert url is not None
    assert url.endswith(extension)
    assert url.count(".") == url.count(".test") + 1  # one extension, no ".gif.jpg"
    [stored] = list((uploads_dir / "user-1" / "issue-1").iterdir())
    assert stored.suffix == extension
    assert stored.read_bytes() == file_bytes


@pytest.mark.parametrize(
    "client_filename",
    [
        "../../../../tmp/evil.png",
        "x/../../../../tmp/evil.png",
        "/etc/passwd",
        "..\\..\\windows\\evil.png",
        "photo with spaces & <tags>.png",
    ],
)
def test_local_photo_name_from_a_client_stays_inside_the_uploads_folder(
    uploads_dir, client_filename
):
    url = storage._save_locally(PNG, client_filename, "user-1", "unknown")

    assert url is not None
    folder = uploads_dir / "user-1" / "unknown"
    [stored] = list(folder.iterdir())
    assert stored.parent == folder
    assert "/" not in stored.name and "\\" not in stored.name and " " not in stored.name
    assert url == f"http://api.test/uploads/user-1/unknown/{stored.name}"
    assert [path for path in uploads_dir.rglob("*") if path.is_file()] == [stored]


def test_local_photo_name_falls_back_when_nothing_safe_is_left(uploads_dir):
    url = storage._save_locally(JPEG, "../..", "user-1", "issue-1")

    assert url is not None
    assert url.endswith("_photo.jpg")


def test_local_photo_name_is_unique_for_the_same_upload_twice(uploads_dir):
    first = storage._save_locally(JPEG, "before_1", "user-1", "issue-1")
    second = storage._save_locally(JPEG, "before_1", "user-1", "issue-1")

    assert first != second
    assert len(list((uploads_dir / "user-1" / "issue-1").iterdir())) == 2


@pytest.mark.parametrize(
    ("file_bytes", "content_type"),
    [(PNG, "image/png"), (JPEG, "image/jpeg"), (WEBP, "image/webp"), (GIF, "image/gif")],
)
def test_local_photo_is_served_with_its_real_content_type(uploads_dir, file_bytes, content_type):
    """/uploads is Starlette's StaticFiles, which sets Content-Type from the file suffix."""
    storage._save_locally(file_bytes, "photo", "user-1", "issue-1")

    [stored] = list((uploads_dir / "user-1" / "issue-1").iterdir())
    assert mimetypes.guess_type(stored.name)[0] == content_type
