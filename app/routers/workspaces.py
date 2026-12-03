"""Workspaces: one per person or client, each with its own avatars, plays, results and limits."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Avatar, Play, User, Workspace
from ..security import current_user
from ..usage import workspace_usage

router = APIRouter(prefix="/api/workspaces", tags=["workspaces"])


class WorkspaceIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    contact_name: str = Field(default="", max_length=200)
    contact_email: str = Field(default="", max_length=255)
    contact_phone: str = Field(default="", max_length=50)
    notes: str = Field(default="", max_length=5000)
    active: bool = True
    max_avatars: int | None = Field(default=None, ge=0, le=10_000)
    max_plays: int | None = Field(default=None, ge=0, le=10_000)
    monthly_minutes: int | None = Field(default=None, ge=0, le=10_000_000)


def workspace_out(ws: Workspace, db: Session) -> dict:
    return {
        "id": ws.id,
        "name": ws.name,
        "contact_name": ws.contact_name,
        "contact_email": ws.contact_email,
        "contact_phone": ws.contact_phone,
        "notes": ws.notes,
        "active": ws.active,
        "max_avatars": ws.max_avatars,
        "max_plays": ws.max_plays,
        "monthly_minutes": ws.monthly_minutes,
        "usage": workspace_usage(db, ws),
        "created_at": ws.created_at.isoformat(),
    }


def _apply(ws: Workspace, body: WorkspaceIn, db: Session) -> None:
    name = body.name.strip()
    clash = db.query(Workspace).filter(func.lower(Workspace.name) == name.lower(), Workspace.id != ws.id).first()
    if clash:
        raise HTTPException(status_code=409, detail="Another workspace already has this name")
    ws.name = name
    ws.contact_name = body.contact_name.strip()
    ws.contact_email = body.contact_email.strip()
    ws.contact_phone = body.contact_phone.strip()
    ws.notes = body.notes.strip()
    ws.active = body.active
    ws.max_avatars = body.max_avatars
    ws.max_plays = body.max_plays
    ws.monthly_minutes = body.monthly_minutes


@router.get("")
def list_workspaces(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return [workspace_out(ws, db) for ws in db.query(Workspace).order_by(func.lower(Workspace.name)).all()]


@router.post("")
def create_workspace(body: WorkspaceIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    ws = Workspace(name="")
    _apply(ws, body, db)
    db.add(ws)
    db.commit()
    db.refresh(ws)
    return workspace_out(ws, db)


@router.get("/{workspace_id}")
def get_workspace(workspace_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    ws = db.get(Workspace, workspace_id)
    if ws is None:
        raise HTTPException(status_code=404, detail="Workspace not found")
    return workspace_out(ws, db)


@router.put("/{workspace_id}")
def update_workspace(workspace_id: str, body: WorkspaceIn, user: User = Depends(current_user),
                     db: Session = Depends(get_db)):
    ws = db.get(Workspace, workspace_id)
    if ws is None:
        raise HTTPException(status_code=404, detail="Workspace not found")
    _apply(ws, body, db)
    db.commit()
    db.refresh(ws)
    return workspace_out(ws, db)


@router.delete("/{workspace_id}")
def delete_workspace(workspace_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    ws = db.get(Workspace, workspace_id)
    if ws is None:
        raise HTTPException(status_code=404, detail="Workspace not found")
    if db.query(Avatar).filter(Avatar.workspace_id == ws.id).count() or db.query(Play).filter(Play.workspace_id == ws.id).count():
        raise HTTPException(status_code=409, detail="Delete this workspace's plays and avatars first")
    if db.query(Workspace).count() <= 1:
        raise HTTPException(status_code=400, detail="At least one workspace must remain")
    db.delete(ws)
    db.commit()
    return {"ok": True}
