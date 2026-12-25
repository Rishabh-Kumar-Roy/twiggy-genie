"""Shared test fixtures: isolated temp DB, TestClient, user factory."""

import os
import tempfile
import uuid

# Must be set before app.main is imported (it seeds the DB at import).
_TMP = tempfile.mkdtemp(prefix="twiggy-tests-")
os.environ["TWIGGY_DB_PATH"] = os.path.join(_TMP, "test.db")

import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture(scope="session")
def client():
    return TestClient(app)


@pytest.fixture()
def make_user(client):
    """Create a fresh user via the eval-token contract; return (headers, token)."""

    def _make(profile=None):
        profile = profile or {"diet": "nonveg", "allergens": [], "city": "Bengaluru"}
        response = client.post("/api/eval/token", json=profile)
        assert response.status_code == 200
        token = response.json()["token"]
        return {"Authorization": f"Bearer {token}"}, token

    return _make


@pytest.fixture()
def signup_user(client):
    def _signup(**overrides):
        payload = {
            "name": "Test User",
            "email": f"user-{uuid.uuid4().hex[:10]}@example.com",
            "password": "secret123",
            "city": "Pune",
            "diet": "veg",
            "allergens": ["peanut"],
            "budget": 600,
            "address": "Baner, Pune",
        }
        payload.update(overrides)
        response = client.post("/api/auth/signup", json=payload)
        assert response.status_code == 200, response.text
        return payload, response.json()

    return _signup


def chat(client, headers, message):
    response = client.post("/api/genie/chat", headers=headers, json={"message": message})
    assert response.status_code == 200, response.text
    return response.json()
