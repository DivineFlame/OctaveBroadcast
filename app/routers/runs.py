"""Run tracking: admin listing, public events from the talk page, and the Dograh webhook."""
from __future__ import annotations

import csv
import hmac
import io
import json
import secrets
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..models import Play, Run, User, WebhookEvent, utcnow
from ..usage import play_availability
from .ads import public_ads
from .avatars import pack_url
from .intro import public_intro
from ..ratelimit import client_ip, public_limiter
from ..security import current_user

admin_router = APIRouter(prefix="/api/runs", tags=["runs"])
public_router = APIRouter(prefix="/api/public", tags=["public"])
webhook_router = APIRouter(prefix="/api/webhooks", tags=["webhooks"])


def run_out(r: Run, include_payload: bool = False) -> dict:
    data = {
        "id": r.id,
        "play_id": r.play_id,
        "play_name": r.play.name if r.play else None,
        "workspace_id": r.workspace_id,
        "workspace_name": r.workspace.name if r.workspace else None,
        "viewer_id": r.viewer_id,
        "viewer_name": r.viewer_name,
        "source": r.source,
        "status": r.status,
        "workflow_run_id": r.workflow_run_id,
        "opened_at": r.opened_at.isoformat() if r.opened_at else None,
        "started_at": r.started_at.isoformat() if r.started_at else None,
        "connected_at": r.connected_at.isoformat() if r.connected_at else None,
        "ended_at": r.ended_at.isoformat() if r.ended_at else None,
        "duration_seconds": r.duration_seconds,
        "disposition": r.disposition,
        "transcript_url": r.transcript_url,
        "recording_url": r.recording_url,
        "has_webhook": bool(r.webhook_payload),
    }
    if include_payload:
        try:
            data["webhook_payload"] = json.loads(r.webhook_payload) if r.webhook_payload else None
        except ValueError:
            data["webhook_payload"] = r.webhook_payload
        data["user_agent"] = r.user_agent
    return data


# ---------------------------------------------------------------- admin


@admin_router.get("")
def list_runs(
    workspace_id: str | None = None,
    play_id: str | None = None,
    status: str | None = None,
    q: str | None = Query(default=None, max_length=120),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    query = _filtered(db, workspace_id, play_id, status, q)
    total = query.count()
    rows = query.order_by(Run.opened_at.desc()).offset(offset).limit(limit).all()
    return {"total": total, "items": [run_out(r) for r in rows]}


def _filtered(db: Session, workspace_id: str | None, play_id: str | None, status: str | None, q: str | None):
    query = db.query(Run)
    if workspace_id:
        query = query.filter(Run.workspace_id == workspace_id)
    if play_id:
        query = query.filter(Run.play_id == play_id)
    if status:
        query = query.filter(Run.status == status)
    if q:
        like = f"%{q}%"
        query = query.filter((Run.viewer_id.ilike(like)) | (Run.viewer_name.ilike(like)) | (Run.source.ilike(like)))
    return query


def _summary_columns():
    return (
        func.count(Run.id),
        func.count(Run.started_at),
        func.count(Run.connected_at),
        func.coalesce(func.sum(Run.duration_seconds), 0.0),
    )


@admin_router.get("/stats")
def stats(days: int = Query(default=30, ge=1, le=365), workspace_id: str | None = None,
          user: User = Depends(current_user), db: Session = Depends(get_db)):
    since = utcnow() - timedelta(days=days)
    query = db.query(*_summary_columns()).filter(Run.opened_at >= since)
    if workspace_id:
        query = query.filter(Run.workspace_id == workspace_id)
    opened, started, connected, seconds = query.one()
    return {"window_days": days, "opened": opened, "started": started, "connected": connected,
            "minutes": round((seconds or 0.0) / 60.0, 1)}


@admin_router.get("/stats/by-play")
def stats_by_play(days: int = Query(default=30, ge=1, le=365), workspace_id: str | None = None,
                  user: User = Depends(current_user), db: Session = Depends(get_db)):
    since = utcnow() - timedelta(days=days)
    query = (
        db.query(Play.id, Play.name, *_summary_columns())
        .join(Run, Run.play_id == Play.id)
        .filter(Run.opened_at >= since)
    )
    if workspace_id:
        query = query.filter(Run.workspace_id == workspace_id)
    rows = query.group_by(Play.id, Play.name).all()
    out = []
    for pid, name, opened, started, connected, seconds in rows:
        out.append({
            "play_id": pid, "play_name": name, "opened": opened, "started": started, "connected": connected,
            "minutes": round((seconds or 0.0) / 60.0, 1),
            "start_rate": round(100.0 * started / opened, 1) if opened else 0.0,
            "avg_minutes": round((seconds or 0.0) / 60.0 / connected, 1) if connected else 0.0,
        })
    out.sort(key=lambda r: -r["opened"])
    return {"window_days": days, "plays": out}


_CSV_COLUMNS = ["opened_at", "workspace", "play", "viewer_id", "viewer_name", "source", "status", "workflow_run_id",
                "started_at", "connected_at", "ended_at", "duration_seconds", "disposition",
                "transcript_url", "recording_url"]


def _csv_safe(value) -> str:
    text = "" if value is None else str(value)
    # Stop spreadsheet apps from treating cell text as a formula
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


@admin_router.get("/export.csv")
def export_csv(workspace_id: str | None = None, play_id: str | None = None, status: str | None = None,
               q: str | None = Query(default=None, max_length=120),
               user: User = Depends(current_user), db: Session = Depends(get_db)):
    query = _filtered(db, workspace_id, play_id, status, q).order_by(Run.opened_at.desc())
    # Read everything while the database session is open, then stream the text
    records = [
        (r.opened_at.isoformat() if r.opened_at else "", r.workspace.name if r.workspace else "",
         r.play.name if r.play else "", r.viewer_id,
         r.viewer_name, r.source, r.status, r.workflow_run_id,
         r.started_at.isoformat() if r.started_at else "", r.connected_at.isoformat() if r.connected_at else "",
         r.ended_at.isoformat() if r.ended_at else "", r.duration_seconds, r.disposition,
         r.transcript_url, r.recording_url)
        for r in query.limit(100_000)
    ]

    def rows():
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(_CSV_COLUMNS)
        yield "﻿" + buf.getvalue()  # BOM so Excel opens UTF-8 (Hindi names) correctly
        for record in records:
            buf.seek(0)
            buf.truncate(0)
            writer.writerow([_csv_safe(v) for v in record])
            yield buf.getvalue()

    stamp = utcnow().strftime("%Y%m%d-%H%M")
    return StreamingResponse(rows(), media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": f'attachment; filename="octavebroadcast-runs-{stamp}.csv"'})


@admin_router.get("/webhooks/unmatched")
def unmatched_webhooks(limit: int = Query(default=50, ge=1, le=200), user: User = Depends(current_user),
                       db: Session = Depends(get_db)):
    rows = (db.query(WebhookEvent).filter(WebhookEvent.run_id.is_(None))
            .order_by(WebhookEvent.received_at.desc()).limit(limit).all())
    out = []
    for e in rows:
        try:
            payload = json.loads(e.payload)
        except ValueError:
            payload = e.payload
        out.append({"id": e.id, "received_at": e.received_at.isoformat(), "ob_run": e.ob_run,
                    "workflow_run_id": e.workflow_run_id, "payload": payload})
    return out


@admin_router.get("/{run_id}")
def get_run(run_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    run = db.get(Run, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")
    return run_out(run, include_payload=True)


# ---------------------------------------------------------------- public (talk page)


class RunOpenIn(BaseModel):
    slug: str = Field(max_length=80)
    viewer_id: str = Field(default="", max_length=120)
    name: str = Field(default="", max_length=120)
    source: str = Field(default="", max_length=120)


class RunEventIn(BaseModel):
    token: str = Field(max_length=64)
    type: str = Field(pattern="^(started|connected|ended|failed)$")
    workflow_run_id: str | None = Field(default=None, max_length=120)
    duration_seconds: float | None = Field(default=None, ge=0, le=6 * 3600)


@public_router.get("/plays/{slug}")
def public_play(slug: str, request: Request, db: Session = Depends(get_db)):
    public_limiter.check(client_ip(request))
    play = db.query(Play).filter(Play.slug == slug.lower()).first()
    if play is None or not play.active:
        raise HTTPException(status_code=404, detail="This link is not active")
    available, reason = play_availability(db, play)
    if not available:
        return {"slug": play.slug, "title": play.title or play.name, "available": False, "message": reason,
                "avatar_ready": False, "manifest_url": None, "poster_url": None, "widget": None}
    avatar = play.avatar
    ready = bool(avatar and avatar.status == "ready")
    return {
        "available": True,
        "message": "",
        "slug": play.slug,
        "name": play.name,
        "title": play.title or play.name,
        "avatar_ready": ready,
        "manifest_url": pack_url(avatar, "manifest.json") if ready and avatar else None,
        "poster_url": pack_url(avatar, "poster.jpg") if ready and avatar else None,
        "widget": {"src": play.widget_src, "attrs": json.loads(play.widget_attrs or "{}")} if play.widget_src else None,
        "ads": public_ads(play),
        "intro": public_intro(play),
    }


@public_router.post("/runs")
def open_run(body: RunOpenIn, request: Request, db: Session = Depends(get_db)):
    public_limiter.check(client_ip(request))
    play = db.query(Play).filter(Play.slug == body.slug.lower()).first()
    if play is None or not play.active:
        raise HTTPException(status_code=404, detail="This link is not active")
    available, reason = play_availability(db, play)
    if not available:
        raise HTTPException(status_code=403, detail=reason)
    run = Run(
        play_id=play.id,
        workspace_id=play.workspace_id,
        token=secrets.token_urlsafe(24),
        viewer_id=body.viewer_id.strip(),
        viewer_name=body.name.strip(),
        source=body.source.strip(),
        user_agent=(request.headers.get("user-agent") or "")[:400],
    )
    db.add(run)
    db.commit()
    return {"run_id": run.id, "token": run.token}


@public_router.post("/runs/{run_id}/events")
def run_event(run_id: str, body: RunEventIn, request: Request, db: Session = Depends(get_db)):
    public_limiter.check(client_ip(request))
    run = db.get(Run, run_id)
    if run is None or not hmac.compare_digest(run.token, body.token):
        raise HTTPException(status_code=404, detail="Run not found")
    now = utcnow()
    if body.type == "started":
        run.started_at = run.started_at or now
        if run.status == "opened":
            run.status = "started"
    elif body.type == "connected":
        run.connected_at = run.connected_at or now
        run.status = "connected"
        if body.workflow_run_id:
            run.workflow_run_id = body.workflow_run_id
    elif body.type == "ended":
        run.ended_at = now
        run.status = "ended" if run.connected_at else "failed"
        if body.duration_seconds is not None:
            run.duration_seconds = body.duration_seconds
        if body.workflow_run_id and not run.workflow_run_id:
            run.workflow_run_id = body.workflow_run_id
    elif body.type == "failed":
        run.ended_at = now
        if run.status != "ended":
            run.status = "failed"
    attach_pending_webhooks(db, run)
    db.commit()
    return {"ok": True}


# ---------------------------------------------------------------- Dograh webhook


def _dig(payload: dict, *keys: str) -> str:
    for key in keys:
        node = payload
        for part in key.split("."):
            node = node.get(part) if isinstance(node, dict) else None
        if node not in (None, ""):
            return str(node)
    return ""


@webhook_router.post("/dograh")
async def dograh_webhook(request: Request, token: str = Query(default=""), db: Session = Depends(get_db)):
    expected = get_settings().webhook_token
    if not expected or not hmac.compare_digest(token, expected):
        raise HTTPException(status_code=401, detail="Bad webhook token")
    try:
        payload = await request.json()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Body must be JSON") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Body must be a JSON object")

    ob_run = _dig(payload, "ob_run", "initial_context.ob_run", "context.ob_run")[:64]
    workflow_run_id = _dig(payload, "workflow_run_id", "call_id", "run_id")[:120]
    # Unfilled template variables arrive as literal "{{...}}" text: treat them as empty
    if ob_run.startswith("{{"):
        ob_run = ""
    if workflow_run_id.startswith("{{"):
        workflow_run_id = ""
    event = WebhookEvent(ob_run=ob_run, workflow_run_id=workflow_run_id, payload=json.dumps(payload)[:200_000])
    db.add(event)

    run = db.get(Run, ob_run) if ob_run else None
    if run is None and workflow_run_id:
        run = db.query(Run).filter(Run.workflow_run_id == workflow_run_id).first()
    if run is None:
        # Kept in webhook_events; attached later when a run reports this workflow run id.
        db.commit()
        return {"ok": True, "matched": False, "event_id": event.id}

    apply_webhook(run, payload, workflow_run_id)
    event.run_id = run.id
    db.commit()
    return {"ok": True, "matched": True, "run_id": run.id}


def attach_pending_webhooks(db: Session, run: Run) -> None:
    """Apply webhooks that arrived before the page told us this run's Dograh workflow run id."""
    if not run.workflow_run_id:
        return
    pending = (
        db.query(WebhookEvent)
        .filter(WebhookEvent.run_id.is_(None), WebhookEvent.workflow_run_id == run.workflow_run_id)
        .order_by(WebhookEvent.received_at)
        .all()
    )
    for event in pending:
        try:
            payload = json.loads(event.payload)
        except ValueError:
            continue
        apply_webhook(run, payload, event.workflow_run_id)
        event.run_id = run.id


def apply_webhook(run: Run, payload: dict, workflow_run_id: str) -> None:
    run.webhook_payload = json.dumps(payload)[:200_000]
    run.webhook_at = utcnow()
    if workflow_run_id and not run.workflow_run_id:
        run.workflow_run_id = workflow_run_id
    run.disposition = _dig(payload, "disposition", "call_disposition", "gathered_context.call_disposition")[:120]
    run.transcript_url = _dig(payload, "transcript_url")[:1000]
    run.recording_url = _dig(payload, "recording_url")[:1000]
    duration = _dig(payload, "duration", "call_duration_seconds", "cost_info.call_duration_seconds")
    if duration:
        try:
            run.duration_seconds = float(duration)
        except ValueError:
            pass
    if run.status in {"opened", "started", "connected"}:
        run.status = "ended"
        run.ended_at = run.ended_at or utcnow()
