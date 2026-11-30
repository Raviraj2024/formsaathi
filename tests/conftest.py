from __future__ import annotations

import os
import tempfile
from pathlib import Path


TEST_ROOT = Path(tempfile.mkdtemp(prefix="formsaathi-tests-"))
os.environ["DATA_DIR"] = str(TEST_ROOT / "data")
os.environ["DATABASE_PATH"] = str(TEST_ROOT / "data" / "test.db")
os.environ["UPLOAD_DIR"] = str(TEST_ROOT / "uploads")
os.environ["AUDIO_CACHE_DIR"] = str(TEST_ROOT / "audio")
os.environ["DEMO_MODE"] = "true"
os.environ.pop("LLM_API_KEY", None)
os.environ.pop("LLM_BASE_URL", None)
os.environ.pop("LLM_MODEL", None)

import pytest
from fastapi.testclient import TestClient

from app.db import initialize
from app.main import app


@pytest.fixture(scope="session", autouse=True)
def database() -> None:
    initialize()


@pytest.fixture()
def client() -> TestClient:
    with TestClient(app) as value:
        yield value


def employee_login(client: TestClient) -> str:
    response = client.post("/api/employee/login", json={"demo": True})
    assert response.status_code == 200, response.text
    return response.json()["csrf"]


def citizen_start(client: TestClient, name: str = "Test Citizen") -> str:
    response = client.post("/api/citizen/start", json={"name": name, "language": "hi"})
    assert response.status_code == 200, response.text
    return response.json()["csrf"]
