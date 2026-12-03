"""Minimal client for the Dograh API: create, update and validate an agent (workflow).

Docs: https://docs.dograh.com/api-reference/agents/create-from-definition (auth header X-API-Key).
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request

from .config import get_settings


class DograhError(Exception):
    pass


def configured() -> bool:
    return bool(get_settings().dograh_api_key)


def dashboard_url(workflow_id: int) -> str:
    s = get_settings()
    return f"{s.dograh_app_url or s.dograh_api_url}/workflow/{workflow_id}"


def _request(method: str, path: str, body: dict | None = None) -> dict:
    s = get_settings()
    if not s.dograh_api_key:
        raise DograhError("DOGRAH_API_KEY is not set on the server")
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        f"{s.dograh_api_url}/api/v1{path}", data=data, method=method,
        headers={"X-API-Key": s.dograh_api_key, "Content-Type": "application/json", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as res:  # noqa: S310 (URL comes from server config)
            raw = res.read()
    except urllib.error.HTTPError as exc:
        raise DograhError(_describe(exc.code, exc.read())) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise DograhError(f"Could not reach Dograh at {s.dograh_api_url}: {exc}") from exc
    try:
        return json.loads(raw or b"{}")
    except ValueError as exc:
        raise DograhError("Dograh returned something that isn't JSON. Check DOGRAH_API_URL.") from exc


def _describe(status: int, raw: bytes) -> str:
    if status == 401:
        return "Dograh rejected the API key (401). Check DOGRAH_API_KEY."
    if status == 403:
        return "The Dograh API key can't access this agent (403)."
    if status == 404:
        return "Dograh couldn't find this agent (404). It may have been archived."
    try:
        detail = json.loads(raw).get("detail")
    except (ValueError, AttributeError):
        detail = raw[:300].decode("utf-8", "replace")
    if isinstance(detail, dict) and "errors" in detail:
        detail = "; ".join(e.get("message", "") for e in detail["errors"])
    elif isinstance(detail, list):
        detail = "; ".join(str(d.get("msg", d)) if isinstance(d, dict) else str(d) for d in detail)
    return f"Dograh error {status}: {detail}"


def create_workflow(name: str, definition: dict) -> dict:
    return _request("POST", "/workflow/create/definition", {"name": name, "workflow_definition": definition})


def update_workflow(workflow_id: int, name: str, definition: dict) -> dict:
    return _request("PUT", f"/workflow/{workflow_id}", {"name": name, "workflow_definition": definition})


def validate_workflow(workflow_id: int) -> dict:
    return _request("POST", f"/workflow/{workflow_id}/validate")
