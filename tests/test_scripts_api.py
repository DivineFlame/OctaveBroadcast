import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from tests.test_scriptkit import FAQ, SCRIPT

BODY = {"persona_name": "Manoj", "script_text": SCRIPT, "faq_text": FAQ, "languages": "both", "kb_mode": "prompt"}


class FakeDograh(BaseHTTPRequestHandler):
    calls: list = []
    fail_with: int | None = None

    def _reply(self, status, body):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _handle(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"null")
        FakeDograh.calls.append((self.command, self.path, self.headers.get("X-API-Key"), body))
        if FakeDograh.fail_with:
            return self._reply(FakeDograh.fail_with, {"detail": [{"msg": "bad definition"}]})
        if self.path == "/api/v1/workflow/create/definition":
            return self._reply(200, {"id": 77, "name": body["name"], "workflow_definition": body["workflow_definition"]})
        if self.path == "/api/v1/workflow/77" and self.command == "PUT":
            return self._reply(200, {"id": 77, "name": body["name"]})
        if self.path == "/api/v1/workflow/77/validate":
            return self._reply(200, {"is_valid": True, "errors": []})
        return self._reply(404, {"detail": "Not Found"})

    do_POST = do_PUT = _handle

    def log_message(self, *args):
        pass


@pytest.fixture()
def dograh(monkeypatch):
    server = HTTPServer(("127.0.0.1", 0), FakeDograh)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    FakeDograh.calls = []
    FakeDograh.fail_with = None
    monkeypatch.setenv("DOGRAH_API_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("DOGRAH_API_KEY", "dg_test_key")
    from app import config
    config.reset_settings()
    yield FakeDograh
    server.shutdown()


def _play(admin, slug="script-play"):
    return admin.post("/api/plays", json={"name": "Broadcast", "slug": slug}).json()


def test_save_preview_and_downloads(admin):
    play = _play(admin)
    empty = admin.get(f"/api/plays/{play['id']}/script").json()
    assert empty["saved"] is False and empty["build"] is None
    assert admin.get(f"/api/plays/{play['id']}/script/faq.txt").status_code == 400

    preview = admin.post(f"/api/plays/{play['id']}/script/preview", json={**BODY, "persona_name": ""}).json()
    assert preview["ready"] is False and preview["segment_count"] == 5
    assert admin.get(f"/api/plays/{play['id']}/script").json()["saved"] is False  # preview doesn't save

    saved = admin.put(f"/api/plays/{play['id']}/script", json=BODY).json()
    assert saved["saved"] and saved["build"]["ready"], saved["build"]["issues"]
    assert saved["dograh"]["api_configured"] is False

    faq = admin.get(f"/api/plays/{play['id']}/script/faq.txt")
    assert "attachment" in faq.headers["content-disposition"] and "Q: How much does it cost?" in faq.text
    wf = admin.get(f"/api/plays/{play['id']}/script/workflow.json").json()
    assert wf["name"] == "My workspace · Broadcast"
    hook = next(n for n in wf["workflow_definition"]["nodes"] if n["type"] == "webhook")
    assert hook["data"]["endpoint_url"] == "https://avatar.example.com/api/webhooks/dograh?token=hook-secret"

    # Without an API key the push explains what to do
    assert "DOGRAH_API_KEY" in admin.post(f"/api/plays/{play['id']}/script/dograh").json()["detail"]


def test_bad_document_ids_rejected(admin):
    play = _play(admin)
    r = admin.put(f"/api/plays/{play['id']}/script", json={**BODY, "kb_mode": "documents", "document_uuids": "not a uuid!"})
    assert r.status_code == 400


def test_push_creates_then_updates(admin, dograh):
    play = _play(admin)
    admin.put(f"/api/plays/{play['id']}/script", json=BODY)

    first = admin.post(f"/api/plays/{play['id']}/script/dograh")
    assert first.status_code == 200, first.text
    data = first.json()
    assert data["action"] == "created" and data["dograh"]["workflow_id"] == 77
    assert data["validation"] == {"is_valid": True, "errors": []}
    assert data["dograh"]["dashboard_url"].endswith("/workflow/77")
    method, path, key, body = dograh.calls[0]
    assert (method, path, key) == ("POST", "/api/v1/workflow/create/definition", "dg_test_key")
    assert {n["type"] for n in body["workflow_definition"]["nodes"]} >= {"startCall", "globalNode", "endCall"}
    assert data["dograh"]["changed_since_sync"] is False

    edited = admin.put(f"/api/plays/{play['id']}/script", json={**BODY, "closing": "Thanks for watching, everyone."})
    assert edited.json()["dograh"]["changed_since_sync"] is True

    second = admin.post(f"/api/plays/{play['id']}/script/dograh").json()
    assert second["action"] == "updated"
    assert dograh.calls[-2][:2] == ("PUT", "/api/v1/workflow/77")
    closing = next(n for n in dograh.calls[-2][3]["workflow_definition"]["nodes"] if n["id"] == "closing")
    assert "Thanks for watching, everyone." in closing["data"]["prompt"]

    unlinked = admin.delete(f"/api/plays/{play['id']}/script/dograh").json()
    assert unlinked["dograh"]["workflow_id"] is None


def test_push_blocked_by_errors_and_reports_dograh_errors(admin, dograh):
    play = _play(admin)
    admin.put(f"/api/plays/{play['id']}/script", json={**BODY, "persona_name": ""})
    blocked = admin.post(f"/api/plays/{play['id']}/script/dograh")
    assert blocked.status_code == 400 and "Fix the errors first" in blocked.json()["detail"]
    assert dograh.calls == []

    admin.put(f"/api/plays/{play['id']}/script", json=BODY)
    dograh.fail_with = 422
    failed = admin.post(f"/api/plays/{play['id']}/script/dograh")
    assert failed.status_code == 502 and "bad definition" in failed.json()["detail"]
    dograh.fail_with = 401
    assert "API key" in admin.post(f"/api/plays/{play['id']}/script/dograh").json()["detail"]


def test_script_deleted_with_play(admin):
    play = _play(admin)
    admin.put(f"/api/plays/{play['id']}/script", json=BODY)
    assert admin.delete(f"/api/plays/{play['id']}").status_code == 200
    from app.db import session_scope
    from app.models import PlayScript
    with session_scope() as db:
        assert db.query(PlayScript).count() == 0
