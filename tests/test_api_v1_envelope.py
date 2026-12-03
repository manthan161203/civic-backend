"""`/api/v1` answers in one envelope, success and failure alike; legacy paths do not change.

{"success", "data", "message", "errors", "request_id"}
"""

import pytest
from fastapi import Depends

from app.api.v1.router import API_V1_PREFIX
from app.core.exceptions import ValidationError
from app.core.pagination import PageParams, build_page, get_page_params
from app.main import app

ENVELOPE_KEYS = {"success", "data", "message", "errors", "request_id"}


@pytest.fixture
def probe_routes():
    """Two throwaway /api/v1 routes: one that pages, one that raises a CivicException."""

    def paged(params: PageParams = Depends(get_page_params)):
        return {"page": params.page, "size": params.size}

    def raises():
        raise ValidationError("ward_id", "is not in your jurisdiction")

    app.add_api_route(f"{API_V1_PREFIX}/_probe/paged", paged)
    app.add_api_route(f"{API_V1_PREFIX}/_probe/raises", raises)
    yield
    app.router.routes[:] = [
        route for route in app.router.routes if "/_probe/" not in getattr(route, "path", "")
    ]


def test_meta_answers_in_the_success_envelope(client):
    response = client.get(f"{API_V1_PREFIX}/meta", headers={"X-Request-ID": "trace-123"})

    body = response.json()
    assert response.status_code == 200
    assert set(body) == ENVELOPE_KEYS
    assert body["success"] is True
    assert body["data"] == {"version": "1"}
    assert body["request_id"] == "trace-123"


def test_unknown_v1_path_answers_404_in_the_error_envelope(client):
    response = client.get(f"{API_V1_PREFIX}/no-such-thing")

    body = response.json()
    assert response.status_code == 404
    assert body["success"] is False
    assert body["data"] is None


def test_v1_validation_error_lists_each_field(client, probe_routes):
    response = client.get(f"{API_V1_PREFIX}/_probe/paged", params={"page": 0, "size": 500})

    body = response.json()
    assert response.status_code == 422
    assert body["success"] is False
    assert {error["field"] for error in body["errors"]} == {"page", "size"}


def test_v1_civic_exception_names_the_field(client, probe_routes):
    response = client.get(f"{API_V1_PREFIX}/_probe/raises")

    body = response.json()
    assert response.status_code == 422
    assert body["errors"][0]["field"] == "ward_id"


def test_legacy_paths_keep_their_old_error_shape(client):
    response = client.get("/no-such-legacy-path")

    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found"}


def test_build_page_carries_the_page_parameters():
    page = build_page(["a", "b"], total=12, params=PageParams(page=2, size=2))

    assert page.model_dump() == {"items": ["a", "b"], "total": 12, "page": 2, "size": 2}
