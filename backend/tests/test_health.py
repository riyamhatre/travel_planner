"""Smoke-test endpoint. CI checks /health after each deploy: Cloud Run answers /healthz itself with a 404."""

import pytest

pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402


@pytest.mark.parametrize("path", ["/health", "/healthz"])
def test_health(path):
    r = TestClient(app).get(path)
    assert r.status_code == 200 and r.json()["status"] == "ok"
