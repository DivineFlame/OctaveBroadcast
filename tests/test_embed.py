import pytest

from app.embed import EmbedError, parse_embed_snippet

LOADER = """<!-- Dograh Widget -->
<script>
  (function(d, s, id) {
    var js, fjs = d.getElementsByTagName(s)[0];
    if (d.getElementById(id)) return;
    js = d.createElement(s); js.id = id;
    js.src = '%s/embed/dograh-widget.js?token=emb_TEST123&environment=production&apiEndpoint=https://voice.octaveaiautomation.com';
    js.setAttribute('data-dograh-context', JSON.stringify({
      page_url: window.location.href,
      today: new Date().toISOString().slice(0, 10)
    }));
    js.async = true;
    fjs.parentNode.insertBefore(js, fjs);
  }(document, 'script', 'dograh-widget'));
</script>"""


def test_dograh_loader_snippet(app_env):
    src, attrs = parse_embed_snippet(LOADER % "https://voice.octaveaiautomation.com")
    assert src == ("https://voice.octaveaiautomation.com/embed/dograh-widget.js?token=emb_TEST123"
                   "&environment=production&apiEndpoint=https://voice.octaveaiautomation.com")
    assert attrs == {}  # our own data-dograh-context replaces Dograh's sample one


def test_loader_without_script_wrapper(app_env):
    inner = (LOADER % "https://dograh.example.com").split("<script>")[1].split("</script>")[0]
    src, _ = parse_embed_snippet(inner)
    assert src.startswith("https://dograh.example.com/embed/dograh-widget.js?token=emb_TEST123")


def test_localhost_widget_switched_to_public_dograh_address(app_env):
    # Self-hosted Dograh without UI_APP_URL: the widget is served from the apiEndpoint host too
    src, _ = parse_embed_snippet(LOADER % "http://localhost:3010")
    assert src.startswith("https://voice.octaveaiautomation.com/embed/dograh-widget.js?token=emb_TEST123")


def test_localhost_widget_without_public_api_rejected(app_env):
    snippet = (LOADER % "http://localhost:3010").replace("apiEndpoint=https://voice.octaveaiautomation.com",
                                                         "apiEndpoint=http://localhost:8000")
    with pytest.raises(EmbedError) as err:
        parse_embed_snippet(snippet)
    assert "UI_APP_URL" in str(err.value)


def test_plain_script_tag_and_garbage(app_env):
    src, attrs = parse_embed_snippet('<script src="https://app.dograh.com/embed/dograh-widget.js?token=x" '
                                     'data-agent="7" onload="alert(1)" async></script>')
    assert src.endswith("token=x") and attrs == {"data-agent": "7"}
    with pytest.raises(EmbedError):
        parse_embed_snippet("<div>hello</div>")
    with pytest.raises(EmbedError):
        parse_embed_snippet("js.src = 'http://evil.test/w.js';")
