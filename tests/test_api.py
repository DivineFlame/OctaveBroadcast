from __future__ import annotations

SNIPPET = (
    '<script src="https://app.dograh.com/embed/dograh-widget.js" async '
    'data-agent-token="tok_123" data-widget-mode="headless" '
    "data-dograh-context='{\"name\":\"\"}' onload=\"alert(1)\"></script>"
)


def test_requires_login(client):
    assert client.get("/api/avatars").status_code == 401
    assert client.get("/api/plays").status_code == 401


def test_login_wrong_password(client):
    r = client.post("/api/auth/login", json={"email": "admin@example.com", "password": "nope"})
    assert r.status_code == 401


def test_pages_served(client):
    assert client.get("/admin/").status_code == 200
    assert client.get("/t/anything").status_code == 200
    assert client.get("/static/shared/renderer.js").status_code == 200
    assert client.get("/healthz").json() == {"ok": True}


def test_play_crud_embed_parsing_and_links(admin):
    r = admin.post("/api/plays", json={"name": "Octave One pitch", "slug": "octave-one", "embed_snippet": SNIPPET})
    assert r.status_code == 200, r.text
    play = r.json()
    assert play["widget_src"] == "https://app.dograh.com/embed/dograh-widget.js"
    # data-* kept, event handlers and our own context dropped
    assert play["widget_attrs"] == {"data-agent-token": "tok_123", "data-widget-mode": "headless"}
    assert play["url"] == "https://avatar.example.com/t/octave-one"

    dup = admin.post("/api/plays", json={"name": "x", "slug": "octave-one"})
    assert dup.status_code == 409
    bad = admin.post("/api/plays", json={"name": "x", "slug": "Bad Slug!"})
    assert bad.status_code == 400
    http_src = admin.post("/api/plays", json={"name": "x", "slug": "plain-http",
                                              "embed_snippet": '<script src="http://evil.test/w.js"></script>'})
    assert http_src.status_code == 400

    link = admin.post(f"/api/plays/{play['id']}/links", json={"viewer_id": "V1023", "name": "Rahul", "source": "whatsapp"})
    assert link.json()["url"] == "https://avatar.example.com/t/octave-one?v=V1023&name=Rahul&src=whatsapp"

    # Updating without a snippet keeps the widget
    r = admin.put(f"/api/plays/{play['id']}", json={"name": "Renamed", "slug": "octave-one", "embed_snippet": ""})
    assert r.json()["widget_src"] == play["widget_src"] and r.json()["name"] == "Renamed"


def test_public_run_lifecycle_and_webhook(admin):
    play = admin.post("/api/plays", json={"name": "Pitch", "slug": "pitch", "embed_snippet": SNIPPET}).json()
    info = admin.get("/api/public/plays/pitch").json()
    assert info["widget"]["attrs"]["data-agent-token"] == "tok_123"
    assert info["avatar_ready"] is False

    run = admin.post("/api/public/runs", json={"slug": "pitch", "viewer_id": "V1", "source": "qr"}).json()
    rid, tok = run["run_id"], run["token"]
    bad = admin.post(f"/api/public/runs/{rid}/events", json={"token": "wrong", "type": "started"})
    assert bad.status_code == 404
    for event in ({"type": "started"}, {"type": "connected", "workflow_run_id": "wf-99"},
                  {"type": "ended", "duration_seconds": 42.5}):
        r = admin.post(f"/api/public/runs/{rid}/events", json={"token": tok, **event})
        assert r.status_code == 200, r.text

    detail = admin.get(f"/api/runs/{rid}").json()
    assert detail["status"] == "ended" and detail["workflow_run_id"] == "wf-99" and detail["duration_seconds"] == 42.5

    # Webhook: wrong token rejected, then matched by workflow run id
    assert admin.post("/api/webhooks/dograh?token=nope", json={}).status_code == 401
    payload = {"call_id": "wf-99", "disposition": "interested", "duration": "61",
               "transcript_url": "https://x.test/t.txt", "recording_url": "https://x.test/r.wav"}
    r = admin.post("/api/webhooks/dograh?token=hook-secret", json=payload)
    assert r.json()["matched"] is True
    detail = admin.get(f"/api/runs/{rid}").json()
    assert detail["disposition"] == "interested" and detail["duration_seconds"] == 61.0
    assert detail["webhook_payload"]["recording_url"] == "https://x.test/r.wav"

    # Match by our own run id passed through Dograh's context
    run2 = admin.post("/api/public/runs", json={"slug": "pitch"}).json()
    r = admin.post("/api/webhooks/dograh?token=hook-secret", json={"ob_run": run2["run_id"], "disposition": "callback"})
    assert r.json()["run_id"] == run2["run_id"]

    listing = admin.get("/api/runs", params={"play_id": play["id"]}).json()
    assert listing["total"] == 2
    stats = admin.get("/api/runs/stats").json()
    assert stats["opened"] == 2 and stats["connected"] >= 1


def test_inactive_play_hidden(admin):
    admin.post("/api/plays", json={"name": "Off", "slug": "off", "active": False})
    assert admin.get("/api/public/plays/off").status_code == 404
    assert admin.post("/api/public/runs", json={"slug": "off"}).status_code == 404


def test_upload_requires_consent(admin, synthetic_video):
    with synthetic_video.open("rb") as f:
        r = admin.post("/api/avatars", data={"name": "Me", "consent_name": "Manoj", "consent_confirmed": "false"},
                       files={"video": ("face.mp4", f, "video/mp4")})
    assert r.status_code == 400


def test_upload_and_process_avatar(admin, synthetic_video):
    with synthetic_video.open("rb") as f:
        r = admin.post(
            "/api/avatars",
            data={"name": "Manoj", "consent_name": "Manoj", "consent_confirmed": "true"},
            files={"video": ("face.mp4", f, "video/mp4")},
        )
    assert r.status_code == 200, r.text
    avatar = r.json()
    assert avatar["status"] == "ready", avatar["message"]
    assert avatar["patch_count"] >= 20

    manifest = admin.get(avatar["manifest_url"])
    assert manifest.status_code == 200 and manifest.json()["version"] == 1
    assert admin.get(avatar["voice_sample_url"]).headers["content-type"] == "audio/wav"

    play = admin.post("/api/plays", json={"name": "P", "slug": "with-avatar", "avatar_id": avatar["id"]}).json()
    assert play["avatar_ready"] is True
    info = admin.get("/api/public/plays/with-avatar").json()
    assert info["manifest_url"] == avatar["manifest_url"]

    assert admin.delete(f"/api/avatars/{avatar['id']}").json() == {"ok": True}
    assert admin.get(avatar["manifest_url"]).status_code == 404
