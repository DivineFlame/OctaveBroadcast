from __future__ import annotations


def _play(admin):
    return admin.post("/api/plays", json={"name": "Pitch", "slug": "pitch"}).json()


def test_unmatched_webhook_is_kept_and_attached_later(admin):
    _play(admin)
    # Webhook arrives before the page reports the Dograh workflow run id
    r = admin.post("/api/webhooks/dograh?token=hook-secret",
                   json={"call_id": "wf-late", "disposition": "interested", "duration": "30"})
    assert r.json()["matched"] is False
    pending = admin.get("/api/runs/webhooks/unmatched").json()
    assert pending[0]["workflow_run_id"] == "wf-late"

    run = admin.post("/api/public/runs", json={"slug": "pitch", "viewer_id": "V7"}).json()
    admin.post(f"/api/public/runs/{run['run_id']}/events",
               json={"token": run["token"], "type": "connected", "workflow_run_id": "wf-late"})
    detail = admin.get(f"/api/runs/{run['run_id']}").json()
    assert detail["disposition"] == "interested" and detail["has_webhook"] is True
    assert admin.get("/api/runs/webhooks/unmatched").json() == []


def test_unfilled_template_values_are_ignored(admin):
    _play(admin)
    r = admin.post("/api/webhooks/dograh?token=hook-secret",
                   json={"ob_run": "{{initial_context.ob_run}}", "call_id": "{{workflow_run_id}}"})
    assert r.status_code == 200 and r.json()["matched"] is False
    pending = admin.get("/api/runs/webhooks/unmatched").json()
    assert pending[0]["ob_run"] == "" and pending[0]["workflow_run_id"] == ""
