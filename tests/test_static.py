def test_app_scripts_are_rechecked_after_deploys(client):
    r = client.get("/static/shared/renderer.js")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"
    again = client.get("/static/shared/renderer.js", headers={"If-None-Match": r.headers["etag"]})
    assert again.status_code == 304
    assert client.get("/t/anything").headers["cache-control"] == "no-cache"
