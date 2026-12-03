from datetime import datetime, timedelta, timezone


def _ws(admin, name, **limits):
    r = admin.post("/api/workspaces", json={"name": name, **limits})
    assert r.status_code == 200, r.text
    return r.json()


def _finished_call(admin, slug, seconds):
    run = admin.post("/api/public/runs", json={"slug": slug}).json()
    for event in ({"type": "started"}, {"type": "connected", "workflow_run_id": f"wf-{run['run_id']}"},
                  {"type": "ended", "duration_seconds": seconds}):
        r = admin.post(f"/api/public/runs/{run['run_id']}/events", json={"token": run["token"], **event})
        assert r.status_code == 200, r.text
    return run


def test_first_workspace_is_created_and_used_by_default(admin):
    spaces = admin.get("/api/workspaces").json()
    assert [w["name"] for w in spaces] == ["My workspace"]
    play = admin.post("/api/plays", json={"name": "P", "slug": "p-default"}).json()
    assert play["workspace_id"] == spaces[0]["id"] and play["workspace_name"] == "My workspace"


def test_workspaces_keep_plays_and_results_separate(admin):
    a = _ws(admin, "Dr Sharma Clinic")
    b = _ws(admin, "Gupta Realty")
    assert admin.post("/api/workspaces", json={"name": "gupta realty"}).status_code == 409

    admin.post("/api/plays", json={"name": "Clinic intro", "slug": "clinic", "workspace_id": a["id"]})
    admin.post("/api/plays", json={"name": "Flats tour", "slug": "flats", "workspace_id": b["id"]})
    _finished_call(admin, "clinic", 90)
    _finished_call(admin, "flats", 30)
    _finished_call(admin, "flats", 30)

    only_a = admin.get("/api/plays", params={"workspace_id": a["id"]}).json()
    assert [p["slug"] for p in only_a] == ["clinic"]
    runs_b = admin.get("/api/runs", params={"workspace_id": b["id"]}).json()
    assert runs_b["total"] == 2 and {r["workspace_name"] for r in runs_b["items"]} == {"Gupta Realty"}
    assert admin.get("/api/runs/stats", params={"workspace_id": a["id"]}).json()["minutes"] == 1.5
    by_play = admin.get("/api/runs/stats/by-play", params={"workspace_id": b["id"]}).json()["plays"]
    assert [p["play_name"] for p in by_play] == ["Flats tour"]
    csv_a = admin.get("/api/runs/export.csv", params={"workspace_id": a["id"]}).content.decode("utf-8-sig")
    assert "Dr Sharma Clinic" in csv_a and "Gupta Realty" not in csv_a

    usage = admin.get(f"/api/workspaces/{b['id']}").json()["usage"]
    assert usage["plays"] == 1 and usage["minutes_this_month"] == 1.0


def test_play_avatar_must_be_in_same_workspace(admin):
    from app.db import session_scope
    from app.models import Avatar

    a = _ws(admin, "A")
    b = _ws(admin, "B")
    with session_scope() as db:
        av = Avatar(name="Face", workspace_id=a["id"], status="ready")
        db.add(av)
        db.flush()
        avatar_id = av.id
    bad = admin.post("/api/plays", json={"name": "X", "slug": "x-play", "workspace_id": b["id"], "avatar_id": avatar_id})
    assert bad.status_code == 400
    ok = admin.post("/api/plays", json={"name": "X", "slug": "x-play", "workspace_id": a["id"], "avatar_id": avatar_id})
    assert ok.status_code == 200
    assert [x["id"] for x in admin.get("/api/avatars", params={"workspace_id": b["id"]}).json()] == []


def test_limits_on_avatars_and_plays(admin, synthetic_video):
    ws = _ws(admin, "Small", max_avatars=0, max_plays=1)
    assert admin.post("/api/plays", json={"name": "One", "slug": "one", "workspace_id": ws["id"]}).status_code == 200
    second = admin.post("/api/plays", json={"name": "Two", "slug": "two", "workspace_id": ws["id"]})
    assert second.status_code == 403 and "limit of 1 plays" in second.json()["detail"]

    with synthetic_video.open("rb") as f:
        r = admin.post("/api/avatars", data={"name": "Me", "consent_name": "Me", "consent_confirmed": "true",
                                             "workspace_id": ws["id"]},
                       files={"video": ("face.mp4", f, "video/mp4")})
    assert r.status_code == 403

    # Raising the limit lets the play through
    body = {k: ws[k] for k in ("name", "contact_name", "contact_email", "contact_phone", "notes", "active",
                               "max_avatars", "monthly_minutes")}
    admin.put(f"/api/workspaces/{ws['id']}", json={**body, "max_plays": None})
    assert admin.post("/api/plays", json={"name": "Two", "slug": "two", "workspace_id": ws["id"]}).status_code == 200


def test_monthly_minutes_take_links_offline(admin):
    ws = _ws(admin, "Metered", monthly_minutes=2)
    admin.post("/api/plays", json={"name": "M", "slug": "metered", "workspace_id": ws["id"]})
    _finished_call(admin, "metered", 60)
    assert admin.get("/api/public/plays/metered").json()["available"] is True
    _finished_call(admin, "metered", 61)

    info = admin.get("/api/public/plays/metered").json()
    assert info["available"] is False and "limit" in info["message"] and info["widget"] is None
    assert admin.post("/api/public/runs", json={"slug": "metered"}).status_code == 403
    assert admin.get(f"/api/workspaces/{ws['id']}").json()["usage"]["minutes_exhausted"] is True


def test_last_month_does_not_count(admin):
    from app.db import session_scope
    from app.models import Run

    ws = _ws(admin, "Rolling", monthly_minutes=1)
    admin.post("/api/plays", json={"name": "R", "slug": "rolling", "workspace_id": ws["id"]})
    run = _finished_call(admin, "rolling", 120)
    with session_scope() as db:
        db.get(Run, run["run_id"]).opened_at = datetime.now(timezone.utc) - timedelta(days=40)
    assert admin.get("/api/public/plays/rolling").json()["available"] is True


def test_inactive_workspace_and_delete_rules(admin):
    ws = _ws(admin, "Paused")
    admin.post("/api/plays", json={"name": "Q", "slug": "paused", "workspace_id": ws["id"]})
    body = {k: ws[k] for k in ("name", "contact_name", "contact_email", "contact_phone", "notes",
                               "max_avatars", "max_plays", "monthly_minutes")}
    admin.put(f"/api/workspaces/{ws['id']}", json={**body, "active": False})
    assert admin.get("/api/public/plays/paused").json()["available"] is False
    assert admin.post("/api/public/runs", json={"slug": "paused"}).status_code == 403

    assert admin.delete(f"/api/workspaces/{ws['id']}").status_code == 409
    play_id = admin.get("/api/plays", params={"workspace_id": ws["id"]}).json()[0]["id"]
    admin.delete(f"/api/plays/{play_id}")
    assert admin.delete(f"/api/workspaces/{ws['id']}").json() == {"ok": True}

    only = admin.get("/api/workspaces").json()
    assert admin.delete(f"/api/workspaces/{only[0]['id']}").status_code == 400
