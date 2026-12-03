"""A play's script and knowledge base, the Dograh prompts generated from them, and pushing them to Dograh."""
from __future__ import annotations

import json
import re

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .. import dograh_api, scriptkit
from ..config import get_settings
from ..db import get_db
from ..models import Play, PlayScript, User, utcnow
from ..security import current_user

router = APIRouter(prefix="/api/plays/{play_id}/script", tags=["scripts"])

UUID_RE = re.compile(r"^[0-9a-fA-F-]{8,64}$")


class ScriptIn(BaseModel):
    persona_name: str = Field(default="", max_length=200)
    greeting: str = Field(default="", max_length=2000)
    closing: str = Field(default="", max_length=2000)
    languages: str = Field(default="both", pattern="^(en|hi|both)$")
    script_text: str = Field(default="", max_length=200_000)
    faq_text: str = Field(default="", max_length=200_000)
    kb_mode: str = Field(default="prompt", pattern="^(prompt|documents)$")
    document_uuids: str = Field(default="", max_length=5000)


def _play(db: Session, play_id: str) -> Play:
    play = db.get(Play, play_id)
    if play is None:
        raise HTTPException(status_code=404, detail="Play not found")
    return play


def _uuids(raw: str) -> list[str]:
    items = [x for x in re.split(r"[\s,]+", raw or "") if x]
    bad = [x for x in items if not UUID_RE.match(x)]
    if bad:
        raise HTTPException(status_code=400, detail=f"'{bad[0]}' doesn't look like a Dograh document ID")
    return items


def _config(s: PlayScript | ScriptIn) -> scriptkit.ScriptConfig:
    return scriptkit.ScriptConfig(
        persona_name=s.persona_name, greeting=s.greeting, closing=s.closing, languages=s.languages,
        script_text=s.script_text, faq_text=s.faq_text, kb_mode=s.kb_mode,
        document_uuids=_uuids(s.document_uuids),
    )


def webhook_url() -> str | None:
    s = get_settings()
    return f"{s.public_base_url}/api/webhooks/dograh?token={s.webhook_token}" if s.webhook_token else None


def _built(cfg: scriptkit.ScriptConfig) -> dict:
    result = scriptkit.build(cfg, webhook_url())
    if not webhook_url():
        result["issues"].append({"level": "warning", "where": "Server",
                                 "message": "DOGRAH_WEBHOOK_TOKEN isn't set, so the workflow has no webhook and "
                                            "results won't reach the dashboard."})
    return result


def _out(play: Play, script: PlayScript | None) -> dict:
    settings = get_settings()
    stored = {
        "persona_name": "", "greeting": "", "closing": "", "languages": "both", "script_text": "", "faq_text": "",
        "kb_mode": "prompt", "document_uuids": "",
    }
    if script is not None:
        stored = {k: getattr(script, k) for k in stored}
    wf_id = script.dograh_workflow_id if script else None
    return {
        "play_id": play.id,
        "play_name": play.name,
        "saved": script is not None,
        **stored,
        "default_greeting": scriptkit.DEFAULT_GREETING,
        "default_closing": scriptkit.DEFAULT_CLOSING,
        "updated_at": script.updated_at.isoformat() if script and script.updated_at else None,
        "dograh": {
            "api_configured": dograh_api.configured(),
            "api_url": settings.dograh_api_url,
            "workflow_id": wf_id,
            "dashboard_url": dograh_api.dashboard_url(wf_id) if wf_id else None,
            "synced_at": script.dograh_synced_at.isoformat() if script and script.dograh_synced_at else None,
            "changed_since_sync": bool(script and script.dograh_synced_at and script.updated_at
                                       and script.updated_at > script.dograh_synced_at),
        },
    }


@router.get("")
def get_script(play_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    play = _play(db, play_id)
    data = _out(play, play.script)
    data["build"] = _built(_config(play.script)) if play.script else None
    return data


@router.put("")
def save_script(play_id: str, body: ScriptIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    play = _play(db, play_id)
    _uuids(body.document_uuids)
    script = play.script or PlayScript(play_id=play.id)
    for key, value in body.model_dump().items():
        setattr(script, key, value.strip() if isinstance(value, str) and key not in {"script_text", "faq_text"} else value)
    script.updated_at = utcnow()
    if play.script is None:
        db.add(script)
    db.commit()
    db.refresh(play)
    data = _out(play, play.script)
    data["build"] = _built(_config(play.script))
    return data


@router.post("/preview")
def preview(play_id: str, body: ScriptIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Check and generate from unsaved text, for the live preview while editing."""
    _play(db, play_id)
    return _built(_config(body))


def _require_saved(play: Play) -> PlayScript:
    if play.script is None:
        raise HTTPException(status_code=400, detail="Save the script first")
    return play.script


@router.get("/faq.txt")
def download_faq(play_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    play = _play(db, play_id)
    script = _require_saved(play)
    text = scriptkit.faq_txt(scriptkit.parse_faq(script.faq_text))
    return Response(text, media_type="text/plain; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{play.slug}-faq.txt"'})


@router.get("/workflow.json")
def download_workflow(play_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    play = _play(db, play_id)
    built = _built(_config(_require_saved(play)))
    body = {"name": _agent_name(play), "workflow_definition": built["workflow_definition"]}
    return Response(json.dumps(body, ensure_ascii=False, indent=2), media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="{play.slug}-dograh-workflow.json"'})


def _agent_name(play: Play) -> str:
    ws = play.workspace.name if play.workspace else ""
    return f"{ws} · {play.name}" if ws else play.name


@router.post("/dograh")
def push_to_dograh(play_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Create the Dograh agent for this play, or update the one created before."""
    play = _play(db, play_id)
    script = _require_saved(play)
    if not dograh_api.configured():
        raise HTTPException(status_code=400, detail="Set DOGRAH_API_KEY on the server to send workflows to Dograh, "
                                                    "or download the workflow and paste the prompts by hand.")
    built = _built(_config(script))
    if not built["ready"]:
        first = next(i for i in built["issues"] if i["level"] == "error")
        raise HTTPException(status_code=400, detail=f"Fix the errors first ({first['where']}: {first['message']})")
    name = _agent_name(play)
    try:
        if script.dograh_workflow_id:
            result = dograh_api.update_workflow(script.dograh_workflow_id, name, built["workflow_definition"])
            action = "updated"
        else:
            result = dograh_api.create_workflow(name, built["workflow_definition"])
            action = "created"
    except dograh_api.DograhError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    workflow_id = result.get("id")
    if not isinstance(workflow_id, int):
        raise HTTPException(status_code=502, detail="Dograh didn't return an agent id")
    script.dograh_workflow_id = workflow_id
    script.dograh_synced_at = utcnow()
    script.updated_at = script.dograh_synced_at
    db.commit()

    validation: dict
    try:
        validation = dograh_api.validate_workflow(workflow_id)
    except dograh_api.DograhError as exc:
        validation = {"is_valid": False, "errors": [{"message": str(exc)}]}
    db.refresh(play)
    data = _out(play, play.script)
    data["action"] = action
    data["validation"] = {
        "is_valid": bool(validation.get("is_valid")),
        "errors": [e.get("message", "") for e in validation.get("errors", []) if isinstance(e, dict)],
    }
    return data


@router.delete("/dograh")
def unlink_dograh(play_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Forget the linked Dograh agent (it stays in Dograh); the next push creates a new one."""
    play = _play(db, play_id)
    script = _require_saved(play)
    script.dograh_workflow_id = None
    script.dograh_synced_at = None
    db.commit()
    db.refresh(play)
    return _out(play, play.script)
