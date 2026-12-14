import io

from PIL import Image


def _png(w, h, color=(200, 30, 30)):
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, "PNG")
    return buf.getvalue()


def _gif(w, h, frames=4):
    buf = io.BytesIO()
    imgs = [Image.new("RGB", (w, h), (i * 60, 255 - i * 60, 90)) for i in range(frames)]
    imgs[0].save(buf, "GIF", save_all=True, append_images=imgs[1:], duration=120, loop=0)
    return buf.getvalue()


def _play(admin, slug="ads-play"):
    return admin.post("/api/plays", json={"name": "Ads", "slug": slug}).json()


def _upload(admin, play_id, side, data, name="ad.png", link=""):
    return admin.post(f"/api/plays/{play_id}/ads", data={"side": side, "link_url": link},
                      files={"file": (name, data, "application/octet-stream")})


def test_fit_keeps_whole_image_and_slot_size():
    from app.adimages import fit_ad_image

    wide = fit_ad_image(_png(300, 300), "top")
    assert (wide.width, wide.height) == (1600, 200) and not wide.animated
    out = Image.open(io.BytesIO(wide.data))
    assert out.format == "WEBP" and out.size == (1600, 200)
    # The square red image sits in the middle at full height; the sides are a darker blurred fill
    r, g, b = out.convert("RGB").getpixel((800, 100))
    assert r > 150 and g < 80
    edge = out.convert("RGB").getpixel((5, 100))
    assert edge[0] < r

    tall = fit_ad_image(_gif(240, 120), "left")
    assert (tall.width, tall.height) == (400, 1200) and tall.animated and tall.frames == 4
    assert getattr(Image.open(io.BytesIO(tall.data)), "n_frames", 1) == 4


def test_upload_list_rotate_and_public(admin, client):
    play = _play(admin)
    r = _upload(admin, play["id"], "top", _png(728, 90), link="example.com/offer")
    assert r.status_code == 200, r.text
    _upload(admin, play["id"], "top", _gif(300, 250), name="spin.gif")
    _upload(admin, play["id"], "right", _png(160, 600))
    data = admin.get(f"/api/plays/{play['id']}/ads").json()
    tops = [a for a in data["ads"] if a["side"] == "top"]
    assert [a["sort_order"] for a in tops] == [0, 1] and tops[0]["link_url"] == "https://example.com/offer"
    assert tops[1]["animated"] is True

    img = client.get(tops[0]["src"])
    assert img.status_code == 200 and img.content[:4] == b"RIFF"

    # Reorder, deactivate, change rotation
    admin.post(f"/api/plays/{play['id']}/ads/{tops[1]['id']}/move", json={"direction": "up"})
    admin.patch(f"/api/plays/{play['id']}/ads/{tops[0]['id']}", json={"active": False})
    admin.put(f"/api/plays/{play['id']}/ads/settings", json={"rotate_seconds": 5})

    pub = client.get(f"/api/public/plays/{play['slug']}").json()["ads"]
    assert pub["rotate_seconds"] == 5
    right = next(a for a in data["ads"] if a["side"] == "right")
    assert [(a["side"], a["id"]) for a in pub["items"]] == [("right", right["id"]), ("top", tops[1]["id"])]
    assert all("link_url" not in a for a in pub["items"])  # links stay on the server


def test_click_counts_and_redirects(admin, client):
    play = _play(admin, "click-play")
    ad = _upload(admin, play["id"], "bottom", _png(970, 90), link="https://shop.example.com/sale").json()["ads"][0]
    r = client.get(f"/go/ad/{ad['id']}", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "https://shop.example.com/sale"
    assert admin.get(f"/api/plays/{play['id']}/ads").json()["ads"][0]["clicks"] == 1
    no_link = _upload(admin, play["id"], "bottom", _png(970, 90)).json()["ads"][1]
    assert client.get(f"/go/ad/{no_link['id']}", follow_redirects=False).status_code == 404


def test_rejects_bad_input_and_cleans_up(admin, client, app_env):
    from app.config import get_settings

    play = _play(admin, "bad-ads")
    assert _upload(admin, play["id"], "middle", _png(10, 10)).status_code == 400
    assert _upload(admin, play["id"], "top", b"<svg onload=alert(1)>", name="x.svg").status_code == 400
    assert _upload(admin, play["id"], "top", _png(10, 10), link="javascript:alert(1)").status_code == 400
    assert _upload(admin, play["id"], "top", _png(10, 10), link="data:text/html,hi").status_code == 400
    ok = _upload(admin, play["id"], "left", _png(100, 300)).json()["ads"][0]
    folder = get_settings().ads_dir / play["id"]
    assert (folder / f"{ok['id']}.webp").exists()
    admin.delete(f"/api/plays/{play['id']}/ads/{ok['id']}")
    assert not (folder / f"{ok['id']}.webp").exists()
    _upload(admin, play["id"], "left", _png(100, 300))
    admin.delete(f"/api/plays/{play['id']}")
    assert not folder.exists()


def test_ads_switch_off_and_on(admin, client):
    play = _play(admin, "switch-play")
    _upload(admin, play["id"], "top", _png(728, 90))
    assert len(client.get("/api/public/plays/switch-play").json()["ads"]["items"]) == 1
    off = admin.put(f"/api/plays/{play['id']}/ads/settings", json={"enabled": False}).json()
    assert off["enabled"] is False and off["rotate_seconds"] == 8 and len(off["ads"]) == 1  # ads are kept
    pub = client.get("/api/public/plays/switch-play").json()["ads"]
    assert pub == {"enabled": False, "rotate_seconds": 8, "items": []}
    admin.put(f"/api/plays/{play['id']}/ads/settings", json={"enabled": True})
    assert len(client.get("/api/public/plays/switch-play").json()["ads"]["items"]) == 1
