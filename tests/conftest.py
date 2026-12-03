from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


@pytest.fixture(scope="session")
def synthetic_video(tmp_path_factory) -> Path:
    from tests.tools.synthetic import make_video

    return make_video(tmp_path_factory.mktemp("video") / "face.mp4")


@pytest.fixture()
def app_env(tmp_path, monkeypatch):
    """A fresh app with SQLite, a temp data folder, inline processing and the synthetic detector."""
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'test.db'}")
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("QUEUE_MODE", "sync")
    monkeypatch.setenv("ADMIN_EMAIL", "admin@example.com")
    monkeypatch.setenv("ADMIN_PASSWORD", "correct-horse-battery")
    monkeypatch.setenv("SECRET_KEY", "test-secret-test-secret-test-secret-0123")
    monkeypatch.setenv("COOKIE_SECURE", "false")
    monkeypatch.setenv("DOGRAH_WEBHOOK_TOKEN", "hook-secret")
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://avatar.example.com")

    from app import config, db, ratelimit
    from tests.tools.synthetic import SyntheticDetector
    from worker import landmarks

    ratelimit.login_limiter.hits.clear()
    ratelimit.public_limiter.hits.clear()
    config.reset_settings()
    db.reset_engine()
    landmarks.set_detector_factory(SyntheticDetector)
    yield tmp_path
    landmarks.set_detector_factory(None)
    db.reset_engine()
    config.reset_settings()


@pytest.fixture()
def client(app_env):
    from fastapi.testclient import TestClient

    from app.main import create_app

    with TestClient(create_app()) as c:
        yield c


@pytest.fixture()
def admin(client):
    r = client.post("/api/auth/login", json={"email": "admin@example.com", "password": "correct-horse-battery"})
    assert r.status_code == 200, r.text
    return client
