from __future__ import annotations

import csv
import io


def test_embed_origins_and_frame_headers(admin):
    r = admin.post("/api/plays", json={"name": "P", "slug": "emb",
                                       "embed_origins": "https://www.octave-consultancy.com/\nhttps://octaveaiautomation.com"})
    assert r.status_code == 200, r.text
    play = r.json()
    assert play["embed_origins"] == ["https://www.octave-consultancy.com", "https://octaveaiautomation.com"]
    assert 'src="https://avatar.example.com/embed/emb?src=website"' in play["embed_code"]
    assert 'allow="microphone; autoplay"' in play["embed_code"]

    csp = admin.get("/embed/emb").headers["content-security-policy"]
    assert csp == "frame-ancestors 'self' https://www.octave-consultancy.com https://octaveaiautomation.com"
    assert admin.get("/t/emb").headers["content-security-policy"] == "frame-ancestors 'self'"

    bad = admin.put(f"/api/plays/{play['id']}", json={"name": "P", "slug": "emb", "embed_origins": "http://evil.test"})
    assert bad.status_code == 400
    bad = admin.put(f"/api/plays/{play['id']}", json={"name": "P", "slug": "emb", "embed_origins": "https://a.com/page"})
    assert bad.status_code == 400
    # Leaving embed_origins out keeps the current list
    kept = admin.put(f"/api/plays/{play['id']}", json={"name": "P2", "slug": "emb"}).json()
    assert len(kept["embed_origins"]) == 2


def test_qr_code_only_for_own_links(admin):
    play = admin.post("/api/plays", json={"name": "P", "slug": "qr"}).json()
    ok = admin.get(f"/api/plays/{play['id']}/qr.svg", params={"url": "https://avatar.example.com/t/qr?v=V1"})
    assert ok.status_code == 200 and ok.headers["content-type"].startswith("image/svg+xml")
    assert b"<svg" in ok.content
    dl = admin.get(f"/api/plays/{play['id']}/qr.svg", params={"url": play["url"], "download": "true"})
    assert "attachment" in dl.headers["content-disposition"]
    bad = admin.get(f"/api/plays/{play['id']}/qr.svg", params={"url": "https://phish.test/t/qr"})
    assert bad.status_code == 400


def test_csv_export_and_stats_by_play(admin):
    a = admin.post("/api/plays", json={"name": "Alpha", "slug": "alpha"}).json()
    admin.post("/api/plays", json={"name": "Beta", "slug": "beta"})
    for slug, viewer in (("alpha", "=cmd()"), ("alpha", "V2"), ("beta", "V3")):
        run = admin.post("/api/public/runs", json={"slug": slug, "viewer_id": viewer, "name": "राहुल"}).json()
        admin.post(f"/api/public/runs/{run['run_id']}/events", json={"token": run["token"], "type": "started"})
        if viewer == "V2":
            admin.post(f"/api/public/runs/{run['run_id']}/events",
                       json={"token": run["token"], "type": "connected", "workflow_run_id": "wf-2"})
            admin.post(f"/api/public/runs/{run['run_id']}/events",
                       json={"token": run["token"], "type": "ended", "duration_seconds": 120})

    r = admin.get("/api/runs/export.csv", params={"play_id": a["id"]})
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    rows = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
    assert rows[0][0] == "opened_at" and len(rows) == 3
    assert rows[0][1] == "workspace" and rows[1][1] == "My workspace"
    assert "'=cmd()" in [row[3] for row in rows[1:]]  # formula injection neutralised
    assert rows[1][4] == "राहुल"

    by_play = {p["play_name"]: p for p in admin.get("/api/runs/stats/by-play").json()["plays"]}
    assert by_play["Alpha"]["opened"] == 2 and by_play["Alpha"]["connected"] == 1
    assert by_play["Alpha"]["minutes"] == 2.0 and by_play["Alpha"]["start_rate"] == 100.0
    assert by_play["Beta"]["opened"] == 1
    totals = admin.get("/api/runs/stats").json()
    assert totals["opened"] == 3 and totals["started"] == 3 and totals["connected"] == 1
