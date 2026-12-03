"""Workspace usage and limits."""
from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session

from .config import get_settings
from .models import Avatar, Play, Run, Workspace


def month_start_utc(now: datetime | None = None) -> datetime:
    tz = ZoneInfo(get_settings().app_timezone)
    local = (now or datetime.now(timezone.utc)).astimezone(tz)
    start = local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return start.astimezone(timezone.utc)


def minutes_this_month(db: Session, workspace_id: str) -> float:
    seconds = (
        db.query(func.coalesce(func.sum(Run.duration_seconds), 0.0))
        .filter(Run.workspace_id == workspace_id, Run.opened_at >= month_start_utc())
        .scalar()
    )
    return round(float(seconds or 0.0) / 60.0, 1)


def workspace_usage(db: Session, ws: Workspace) -> dict:
    avatars = db.query(func.count(Avatar.id)).filter(Avatar.workspace_id == ws.id).scalar() or 0
    plays = db.query(func.count(Play.id)).filter(Play.workspace_id == ws.id).scalar() or 0
    minutes = minutes_this_month(db, ws.id)
    return {
        "avatars": avatars,
        "plays": plays,
        "minutes_this_month": minutes,
        "month_started": month_start_utc().isoformat(),
        "limits": {"avatars": ws.max_avatars, "plays": ws.max_plays, "monthly_minutes": ws.monthly_minutes},
        "minutes_exhausted": ws.monthly_minutes is not None and minutes >= ws.monthly_minutes,
    }


def resolve_workspace(db: Session, workspace_id: str | None) -> Workspace:
    """The named workspace, or the oldest one when none is given (API clients that predate workspaces)."""
    if workspace_id:
        ws = db.get(Workspace, workspace_id)
        if ws is None:
            raise HTTPException(status_code=400, detail="Workspace not found")
        return ws
    ws = db.query(Workspace).order_by(Workspace.created_at, Workspace.id).first()
    if ws is None:
        raise HTTPException(status_code=400, detail="Create a workspace first")
    return ws


def check_avatar_limit(db: Session, ws: Workspace) -> None:
    if ws.max_avatars is None:
        return
    count = db.query(func.count(Avatar.id)).filter(Avatar.workspace_id == ws.id).scalar() or 0
    if count >= ws.max_avatars:
        raise HTTPException(status_code=403, detail=f"{ws.name} has reached its limit of {ws.max_avatars} avatars")


def check_play_limit(db: Session, ws: Workspace) -> None:
    if ws.max_plays is None:
        return
    count = db.query(func.count(Play.id)).filter(Play.workspace_id == ws.id).scalar() or 0
    if count >= ws.max_plays:
        raise HTTPException(status_code=403, detail=f"{ws.name} has reached its limit of {ws.max_plays} plays")


def play_availability(db: Session, play: Play) -> tuple[bool, str]:
    """Whether viewers may use this play right now, and a viewer-facing reason if not."""
    ws = play.workspace
    if not play.active:
        return False, "This link is not active."
    if ws is not None and not ws.active:
        return False, "This broadcast isn't available right now."
    if ws is not None and ws.monthly_minutes is not None and minutes_this_month(db, ws.id) >= ws.monthly_minutes:
        return False, "This broadcast has reached its viewing limit for this month. Please try again later."
    return True, ""
