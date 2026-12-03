"""Parse the Dograh website-widget embed snippet pasted by the admin.

Dograh's dashboard gives a single <script> tag that loads dograh-widget.js and carries
data-* attributes (agent/token settings, data-dograh-context, ...). We keep its src and
attributes, and re-create the tag on the talk page with our own data-dograh-context.
"""
from __future__ import annotations

import re
from html.parser import HTMLParser
from urllib.parse import urlparse

# Attributes we never copy over (we set them ourselves or they are unsafe)
_SKIP = {"src", "async", "defer", "type", "data-dograh-context"}
_ALLOWED_ATTR = re.compile(r"^(data-[a-z0-9_.:-]+|id|crossorigin|referrerpolicy)$")


class EmbedError(ValueError):
    pass


class _ScriptFinder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.scripts: list[dict[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "script":
            self.scripts.append({k.lower(): (v if v is not None else "") for k, v in attrs})


def parse_embed_snippet(snippet: str) -> tuple[str, dict[str, str]]:
    """Return (script_src, attributes) from a Dograh embed snippet."""
    finder = _ScriptFinder()
    finder.feed(snippet or "")
    candidates = [s for s in finder.scripts if s.get("src")]
    if not candidates:
        raise EmbedError("No <script src=...> tag found in the embed code.")
    # Prefer the script that looks like the Dograh widget
    script = next((s for s in candidates if "dograh" in s["src"].lower()), candidates[0])
    src = script["src"].strip()
    validate_widget_src(src)
    attrs = {k: v for k, v in script.items() if k not in _SKIP and _ALLOWED_ATTR.match(k)}
    return src, attrs


def validate_widget_src(src: str) -> None:
    parsed = urlparse(src)
    if parsed.scheme != "https" and parsed.hostname not in {"localhost", "127.0.0.1"}:
        raise EmbedError("The widget script must load over https.")
    if not parsed.netloc:
        raise EmbedError("The widget script URL is not valid.")
