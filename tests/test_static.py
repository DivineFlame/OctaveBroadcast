def test_app_scripts_are_rechecked_after_deploys(client):
    r = client.get("/static/shared/renderer.js")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"
    again = client.get("/static/shared/renderer.js", headers={"If-None-Match": r.headers["etag"]})
    assert again.status_code == 304
    assert client.get("/t/anything").headers["cache-control"] == "no-cache"


def test_pages_load_scripts_with_a_version_tag(client):
    page = client.get("/t/anything").text
    assert '/static/shared/renderer.js?v=' in page and '/static/talk/talk.js?v=' in page
    assert '/static/talk/talk.css?v=' in page
    admin = client.get("/admin/").text
    assert '/static/admin/admin.js?v=' in admin
    tag = page.split("renderer.js?v=")[1].split('"')[0]
    assert client.get(f"/static/shared/renderer.js?v={tag}").status_code == 200
