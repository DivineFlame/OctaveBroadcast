from __future__ import annotations

from datetime import timedelta


def test_team_users(admin):
    users = admin.get("/api/users").json()
    assert len(users) == 1 and users[0]["is_me"]
    me_id = users[0]["id"]

    assert admin.post("/api/users", json={"email": "bad", "password": "long-enough-pass"}).status_code == 400
    assert admin.post("/api/users", json={"email": "a@b.co", "password": "short"}).status_code == 422
    new = admin.post("/api/users", json={"email": "Team@Octave.com", "password": "long-enough-pass"}).json()
    assert new["email"] == "team@octave.com"
    assert admin.post("/api/users", json={"email": "team@octave.com", "password": "long-enough-pass"}).status_code == 409

    assert admin.delete(f"/api/users/{me_id}").status_code == 400  # not yourself
    assert admin.delete(f"/api/users/{new['id']}").json() == {"ok": True}

    # The new account could sign in before removal; now it can't
    r = admin.post("/api/auth/login", json={"email": "team@octave.com", "password": "long-enough-pass"})
    assert r.status_code == 401


def test_retention_cleanup(admin, monkeypatch):
    from app import config
    from app.db import session_scope
    from app.maintenance import cleanup
    from app.models import Run, WebhookEvent, utcnow

    admin.post("/api/plays", json={"name": "P", "slug": "ret"})
    old = admin.post("/api/public/runs", json={"slug": "ret", "viewer_id": "old"}).json()
    new = admin.post("/api/public/runs", json={"slug": "ret", "viewer_id": "new"}).json()
    admin.post("/api/webhooks/dograh?token=hook-secret", json={"call_id": "never-matched"})
    with session_scope() as db:
        db.get(Run, old["run_id"]).opened_at = utcnow() - timedelta(days=100)
        db.query(WebhookEvent).update({"received_at": utcnow() - timedelta(days=40)})

    monkeypatch.setenv("RUN_RETENTION_DAYS", "0")
    config.reset_settings()
    assert cleanup() == {"runs": 0, "webhooks": 1}  # runs kept forever by default

    monkeypatch.setenv("RUN_RETENTION_DAYS", "90")
    config.reset_settings()
    assert cleanup()["runs"] == 1
    with session_scope() as db:
        assert db.get(Run, old["run_id"]) is None and db.get(Run, new["run_id"]) is not None


def test_source_video_deleted_when_configured(admin, synthetic_video, monkeypatch, app_env):
    from app import config

    monkeypatch.setenv("KEEP_SOURCE_VIDEO", "false")
    config.reset_settings()
    with synthetic_video.open("rb") as f:
        a = admin.post("/api/avatars", data={"name": "M", "consent_name": "M", "consent_confirmed": "true"},
                       files={"video": ("face.mp4", f, "video/mp4")}).json()
    assert a["status"] == "ready" and a["source_kept"] is False
    assert "original video deleted" in a["message"]
    assert not (app_env / "data" / "uploads" / a["id"]).exists()
    assert admin.post(f"/api/avatars/{a['id']}/reprocess").status_code == 409
