"""Parse the Dograh website-widget embed code pasted by the admin.

Dograh's dashboard gives either a plain <script src=".../dograh-widget.js?token=..."> tag, or (current versions) a
small loader script that builds that tag in JavaScript:

    js.src = 'https://dograh.example.com/embed/dograh-widget.js?token=emb_...&apiEndpoint=...';
    js.setAttribute('data-dograh-context', ...);

We keep the widget URL (it carries the token and API address) and any static data-* attributes, and re-create the
tag on the talk page with our own data-dograh-context.
"""
from __future__ import annotations

import re
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlparse

from .config import get_settings

# Attributes we never copy over (we set them ourselves or they are unsafe)
_SKIP = {"src", "async", "defer", "type", "data-dograh-context"}
_ALLOWED_ATTR = re.compile(r"^(data-[a-z0-9_.:-]+|id|crossorigin|referrerpolicy)$")
# js.src = '...';  /  script.src = "...";
_LOADER_SRC = re.compile(r"""\.src\s*=\s*(['"`])(?P<url>[^'"`]+)\1""")
# js.setAttribute('data-foo', 'bar')  (static string values only)
_LOADER_ATTR = re.compile(r"""setAttribute\(\s*(['"])(?P<name>[\w.:-]+)\1\s*,\s*(['"])(?P<value>[^'"]*)\3\s*\)""")
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "0.0.0.0", "::1"}


class EmbedError(ValueError):
    pass


class _ScriptFinder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.scripts: list[dict[str, str]] = []
        self.inline: list[str] = []
        self._in_script = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "script":
            self.scripts.append({k.lower(): (v if v is not None else "") for k, v in attrs})
            self._in_script = True
            self.inline.append("")

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "script":
            self._in_script = False

    def handle_data(self, data: str) -> None:
        if self._in_script and self.inline:
            self.inline[-1] += data


def parse_embed_snippet(snippet: str) -> tuple[str, dict[str, str]]:
    """Return (script_src, attributes) from a Dograh embed snippet."""
    finder = _ScriptFinder()
    finder.feed(snippet or "")

    tagged = [s for s in finder.scripts if s.get("src")]
    if tagged:
        script = next((s for s in tagged if "dograh" in s["src"].lower()), tagged[0])
        src = script["src"].strip()
        attrs = {k: v for k, v in script.items() if k not in _SKIP and _ALLOWED_ATTR.match(k)}
    else:
        # Loader form: the URL is assigned in JavaScript. Look in inline scripts, or the raw text if the
        # <script> wrapper was left out when copying.
        code = "\n".join(finder.inline) or (snippet or "")
        urls = [m.group("url").strip() for m in _LOADER_SRC.finditer(code)]
        if not urls:
            raise EmbedError("Couldn't find the widget address in the embed code. Paste the whole code from "
                             "Dograh → Configure Widget, including the <script> lines.")
        src = next((u for u in urls if "dograh" in u.lower()), urls[0])
        attrs = {m.group("name").lower(): m.group("value") for m in _LOADER_ATTR.finditer(code)}
        attrs = {k: v for k, v in attrs.items() if k not in _SKIP and _ALLOWED_ATTR.match(k)}

    src = _fix_local_widget_host(src)
    validate_widget_src(src)
    return src, attrs


def _fix_local_widget_host(src: str) -> str:
    """Self-hosted Dograh with UI_APP_URL unset writes http://localhost:3010 into the embed code. On a single-host
    install the widget file is also served from the public API address in the same code (apiEndpoint), so use that."""
    parsed = urlparse(src)
    if (parsed.hostname or "").lower() not in _LOCAL_HOSTS:
        return src
    if (urlparse(get_settings().public_base_url).hostname or "").lower() in _LOCAL_HOSTS:
        return src  # local development: keep it
    api = (parse_qs(parsed.query).get("apiEndpoint") or [""])[0]
    api_parsed = urlparse(api)
    if api_parsed.scheme != "https" or not api_parsed.hostname or api_parsed.hostname.lower() in _LOCAL_HOSTS:
        return src  # nothing safe to switch to; validation explains the problem
    return parsed._replace(scheme="https", netloc=api_parsed.netloc).geturl()


def validate_widget_src(src: str) -> None:
    parsed = urlparse(src)
    if not parsed.netloc or parsed.scheme not in {"http", "https"}:
        raise EmbedError("The widget script URL is not valid.")
    host = (parsed.hostname or "").lower()
    if host in _LOCAL_HOSTS:
        app_host = (urlparse(get_settings().public_base_url).hostname or "").lower()
        if app_host not in _LOCAL_HOSTS:
            raise EmbedError(_localhost_message(src))
        return  # local development: both the app and Dograh run on this machine
    if parsed.scheme != "https":
        raise EmbedError("The widget script must load over https.")


def _localhost_message(src: str) -> str:
    parsed = urlparse(src)
    api = (parse_qs(parsed.query).get("apiEndpoint") or [""])[0]
    api_host = urlparse(api if "://" in api else f"https://{api}").netloc if api else ""
    hint = (f" If your Dograh dashboard is at https://{api_host}, replace "
            f"'{parsed.scheme}://{parsed.netloc}' with 'https://{api_host}' in the code.") if api_host else ""
    return ("The embed code loads the widget from " + parsed.netloc + ", which viewers' phones and PCs can't reach. "
            "Your self-hosted Dograh has UI_APP_URL set to a local address; set it to Dograh's public https address "
            "and copy the embed code again." + hint)
