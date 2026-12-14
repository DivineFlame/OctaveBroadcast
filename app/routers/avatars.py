from __future__ import annotations

import shutil
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..jobs import enqueue_avatar_processing
from ..models import Avatar, User, utcnow
from ..security import current_user
from ..usage import check_avatar_limit, resolve_workspace


def pack_url(a: Avatar, name: str) -> str:
    """Address of a file in an avatar's pack, tagged with when the avatar last changed.

    Reprocessing rewrites the pack under the same file names and browsers cache them for a day, so the tag
    makes them load the new files instead of mixing old and new ones.
    """
    stamp = a.updated_at or a.created_at
    version = f"?v={int(stamp.timestamp())}" if stamp else ""
    return f"/media/avatars/{a.id}/pack/{name}{version}"


router = APIRouter(prefix="/api/avatars", tags=["avatars"])

ALLOWED_EXT = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi"}
CONSENT_TEXT = (
    "I confirm that the person in this video is me, or that I have their written permission, "
    "and I agree to their face and voice being used to create an AI avatar that will be clearly "
    "labelled as AI."
)


def avatar_out(a: Avatar) -> dict:
    settings = get_settings()
    manifest = pack_url(a, "manifest.json") if a.status == "ready" else None
    return {
        "id": a.id,
        "name": a.name,
        "workspace_id": a.workspace_id,
        "workspace_name": a.workspace.name if a.workspace else None,
        "status": a.status,
        "progress": a.progress,
        "message": a.message,
        "source_filename": a.source_filename,
        "source_kept": bool(a.source_path),
        "consent_name": a.consent_name,
        "consent_at": a.consent_at.isoformat() if a.consent_at else None,
        "idle_start": a.idle_start,
        "idle_end": a.idle_end,
        "listen_start": a.listen_start,
        "listen_end": a.listen_end,
        "duration_seconds": a.duration_seconds,
        "patch_count": a.patch_count,
        "pack_bytes": a.pack_bytes,
        "manifest_url": manifest,
        "poster_url": pack_url(a, "poster.jpg") if a.status == "ready" else None,
        "voice_sample_url": f"/api/avatars/{a.id}/voice-sample" if a.status == "ready" else None,
        "created_at": a.created_at.isoformat(),
        "updated_at": a.updated_at.isoformat() if a.updated_at else None,
        "public_base_url": settings.public_base_url,
    }


def _opt_float(value: str | None, label: str) -> float | None:
    if value is None or str(value).strip() == "":
        return None
    try:
        v = float(value)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"{label} must be a number of seconds") from exc
    if v < 0:
        raise HTTPException(status_code=400, detail=f"{label} can't be negative")
    return v


def _check_range(start: float | None, end: float | None, label: str) -> None:
    if (start is None) != (end is None):
        raise HTTPException(status_code=400, detail=f"Give both start and end for the {label} loop, or neither")
    if start is not None and end is not None and not (2.0 <= end - start <= 20.0):
        raise HTTPException(status_code=400, detail=f"The {label} loop should be 2 to 20 seconds long")


@router.get("")
def list_avatars(workspace_id: str | None = Query(None), user: User = Depends(current_user),
                 db: Session = Depends(get_db)):
    q = db.query(Avatar)
    if workspace_id:
        q = q.filter(Avatar.workspace_id == workspace_id)
    rows = q.order_by(Avatar.created_at.desc()).all()
    return [avatar_out(a) for a in rows]


@router.get("/consent-text")
def consent_text(user: User = Depends(current_user)):
    return {"text": CONSENT_TEXT}


@router.post("")
def create_avatar(
    name: str = Form(...),
    consent_name: str = Form(...),
    consent_confirmed: bool = Form(...),
    idle_start: str | None = Form(None),
    idle_end: str | None = Form(None),
    listen_start: str | None = Form(None),
    listen_end: str | None = Form(None),
    workspace_id: str | None = Form(None),
    video: UploadFile = File(...),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    settings = get_settings()
    if not consent_confirmed or not consent_name.strip():
        raise HTTPException(status_code=400, detail="Consent is required before uploading a face video")
    ext = Path(video.filename or "").suffix.lower()
    if ext not in ALLOWED_EXT:
        raise HTTPException(status_code=400, detail=f"Upload a video file ({', '.join(sorted(ALLOWED_EXT))})")
    i_s, i_e = _opt_float(idle_start, "Idle start"), _opt_float(idle_end, "Idle end")
    l_s, l_e = _opt_float(listen_start, "Listening start"), _opt_float(listen_end, "Listening end")
    _check_range(i_s, i_e, "idle")
    _check_range(l_s, l_e, "listening")
    ws = resolve_workspace(db, workspace_id)
    check_avatar_limit(db, ws)

    avatar = Avatar(
        workspace_id=ws.id,
        name=name.strip()[:200] or "My avatar",
        status="uploaded",
        message="Upload received",
        source_filename=(video.filename or "video")[:255],
        consent_name=consent_name.strip()[:200],
        consent_text=CONSENT_TEXT,
        consent_at=utcnow(),
        idle_start=i_s,
        idle_end=i_e,
        listen_start=l_s,
        listen_end=l_e,
    )
    db.add(avatar)
    db.flush()

    target_dir = settings.uploads_dir / avatar.id
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"source{ext}"
    max_bytes = settings.max_upload_mb * 1024 * 1024
    written = 0
    with target.open("wb") as out:
        while chunk := video.file.read(1024 * 1024):
            written += len(chunk)
            if written > max_bytes:
                out.close()
                shutil.rmtree(target_dir, ignore_errors=True)
                db.rollback()
                raise HTTPException(status_code=413, detail=f"Video is larger than {settings.max_upload_mb} MB")
            out.write(chunk)
    avatar.source_path = str(target)
    avatar.status = "queued"
    avatar.message = "Waiting for the processing worker"
    db.commit()

    enqueue_avatar_processing(avatar.id)
    db.refresh(avatar)
    return avatar_out(avatar)


@router.get("/{avatar_id}")
def get_avatar(avatar_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    avatar = db.get(Avatar, avatar_id)
    if avatar is None:
        raise HTTPException(status_code=404, detail="Avatar not found")
    return avatar_out(avatar)


@router.post("/{avatar_id}/reprocess")
def reprocess(avatar_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    avatar = db.get(Avatar, avatar_id)
    if avatar is None:
        raise HTTPException(status_code=404, detail="Avatar not found")
    if avatar.status == "processing":
        raise HTTPException(status_code=409, detail="This avatar is already being processed")
    if not avatar.source_path or not Path(avatar.source_path).exists():
        raise HTTPException(status_code=409, detail="The original video is no longer stored; upload it again")
    avatar.status, avatar.progress, avatar.message = "queued", 0, "Waiting for the processing worker"
    db.commit()
    enqueue_avatar_processing(avatar.id)
    db.refresh(avatar)
    return avatar_out(avatar)


@router.delete("/{avatar_id}")
def delete_avatar(avatar_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    settings = get_settings()
    avatar = db.get(Avatar, avatar_id)
    if avatar is None:
        raise HTTPException(status_code=404, detail="Avatar not found")
    db.delete(avatar)
    db.commit()
    shutil.rmtree(settings.uploads_dir / avatar_id, ignore_errors=True)
    shutil.rmtree(settings.avatars_dir / avatar_id, ignore_errors=True)
    shutil.rmtree(settings.private_dir / avatar_id, ignore_errors=True)
    return {"ok": True}


@router.get("/{avatar_id}/voice-sample")
def voice_sample(avatar_id: str, user: User = Depends(current_user)):
    path = get_settings().private_dir / avatar_id / "voice_sample.wav"
    if not path.exists():
        raise HTTPException(status_code=404, detail="No voice sample yet")
    return FileResponse(path, media_type="audio/wav", filename=f"voice-sample-{avatar_id[:8]}.wav")
