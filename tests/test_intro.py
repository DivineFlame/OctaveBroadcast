import io
import math
import struct
import wave


def _wav(seconds=2.0, rate=16000):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        n = int(seconds * rate)
        w.writeframes(b"".join(struct.pack("<h", int(8000 * math.sin(2 * math.pi * 220 * i / rate))) for i in range(n)))
    return buf.getvalue()


def _play(admin, slug="intro-play"):
    return admin.post("/api/plays", json={"name": "Intro", "slug": slug}).json()


def _upload(admin, play_id, data, name="hello.wav"):
    return admin.post(f"/api/plays/{play_id}/intro", files={"file": (name, data, "application/octet-stream")})


def test_upload_replace_public_and_remove(admin, client):
    play = _play(admin)
    assert admin.get(f"/api/plays/{play['id']}/intro").json() == {"url": None, "seconds": 0}

    r = _upload(admin, play["id"], _wav(2.0))
    assert r.status_code == 200, r.text
    first = r.json()
    assert first["url"].endswith(".m4a") and 1.8 < first["seconds"] < 2.3
    audio = client.get(first["url"])
    assert audio.status_code == 200 and b"ftyp" in audio.content[:16]

    info = client.get(f"/api/public/plays/{play['slug']}").json()
    assert info["intro"] == first

    # A new upload gets a new name (no stale browser cache) and the old file is removed
    second = _upload(admin, play["id"], _wav(3.0)).json()
    assert second["url"] != first["url"] and 2.8 < second["seconds"] < 3.3
    assert client.get(first["url"]).status_code == 404

    # Longer recordings are cut to 15 seconds
    long = _upload(admin, play["id"], _wav(20.0)).json()
    assert 14.5 < long["seconds"] <= 15.2

    gone = admin.delete(f"/api/plays/{play['id']}/intro").json()
    assert gone == {"url": None, "seconds": 0}
    assert client.get(long["url"]).status_code == 404
    assert client.get(f"/api/public/plays/{play['slug']}").json()["intro"] is None


def test_rejects_non_audio_and_needs_login(admin, client):
    play = _play(admin, "intro-bad")
    r = _upload(admin, play["id"], b"this is not audio at all", name="notes.txt")
    assert r.status_code == 400
    from fastapi.testclient import TestClient

    anonymous = TestClient(client.app)
    assert anonymous.post(f"/api/plays/{play['id']}/intro",
                          files={"file": ("a.wav", _wav(1.0), "audio/wav")}).status_code == 401


def test_deleting_play_removes_clip(admin, client):
    play = _play(admin, "intro-del")
    url = _upload(admin, play["id"], _wav(1.5)).json()["url"]
    assert client.get(url).status_code == 200
    assert admin.delete(f"/api/plays/{play['id']}").status_code in (200, 204)
    assert client.get(url).status_code == 404
