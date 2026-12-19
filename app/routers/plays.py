from __future__ import annotations

import io
import json
import re
from urllib.parse import urlencode, urlparse

import segno
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..embed import EmbedError, parse_embed_snippet
from ..models import Avatar, Play, User
from ..security import current_user
from ..usage import check_play_limit, play_availability, resolve_workspace

router = APIRouter(prefix="/api/plays", tags=["plays"])

SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,78}[a-z0-9])?$")


class PlayIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    slug: str = Field(min_length=2, max_length=80)
    title: str = Field(default="", max_length=200)
    avatar_id: str | None = None
    workspace_id: str | None = None  # only used when creating; plays stay in their workspace
    embed_snippet: str | None = None  # paste from Dograh; leave empty to keep the current one
    embed_origins: str | None = None  # websites allowed to embed this play, one per line; None = keep
    active: bool = True


class LinkIn(BaseModel):
    viewer_id: str = Field(default="", max_length=120)
    name: str = Field(default="", max_length=120)
    source: str = Field(default="", max_length=120)


def play_out(p: Play, db: Session) -> dict:
    settings = get_settings()
    available, reason = play_availability(db, p)
    return {
        "available": available,
        "unavailable_reason": reason,
        "id": p.id,
        "slug": p.slug,
        "name": p.name,
        "workspace_id": p.workspace_id,
        "workspace_name": p.workspace.name if p.workspace else None,
        "workspace_active": bool(p.workspace and p.workspace.active),
        "title": p.title,
        "avatar_id": p.avatar_id,
        "avatar_name": p.avatar.name if p.avatar else None,
        "avatar_ready": bool(p.avatar and p.avatar.status == "ready"),
        "widget_src": p.widget_src,
        "widget_attrs": json.loads(p.widget_attrs or "{}"),
        "widget_configured": bool(p.widget_src),
        "active": p.active,
        "url": f"{settings.public_base_url}/t/{p.slug}",
        "embed_origins": origins_list(p.embed_origins),
        "embed_url": f"{settings.public_base_url}/embed/{p.slug}",
        "embed_code": embed_code(settings.public_base_url, p.slug),
        "created_at": p.created_at.isoformat(),
    }


def origins_list(raw: str | None) -> list[str]:
    return [o for o in (raw or "").split("\n") if o]


def normalize_origins(raw: str) -> str:
    """Validate 'https://site.com' style origins (one per line or comma separated)."""
    out: list[str] = []
    for item in re.split(r"[\s,]+", raw or ""):
        item = item.strip().rstrip("/")
        if not item:
            continue
        parsed = urlparse(item)
        local = parsed.hostname in {"localhost", "127.0.0.1"}
        if parsed.scheme not in {"https", "http"} or (parsed.scheme == "http" and not local) or not parsed.netloc \
                or parsed.path or parsed.query or parsed.fragment:
            raise HTTPException(status_code=400,
                                detail=f"'{item}' is not a website origin. Use the form https://www.example.com")
        origin = f"{parsed.scheme}://{parsed.netloc.lower()}"
        if origin not in out:
            out.append(origin)
    if len(out) > 20:
        raise HTTPException(status_code=400, detail="At most 20 websites can embed one play")
    return "\n".join(out)


def embed_code(base: str, slug: str) -> str:
    return (
        f'<iframe src="{base}/embed/{slug}?src=website" allow="microphone; autoplay" '
        'title="AI avatar" loading="lazy" '
        'style="width:100%;max-width:420px;aspect-ratio:9/16;border:0;border-radius:12px"></iframe>'
    )


def _apply(play: Play, body: PlayIn, db: Session) -> None:
    slug = body.slug.strip().lower()
    if not SLUG_RE.match(slug):
        raise HTTPException(status_code=400, detail="Slug: use lowercase letters, numbers and dashes")
    clash = db.query(Play).filter(Play.slug == slug, Play.id != play.id).first()
    if clash:
        raise HTTPException(status_code=409, detail="Another play already uses this slug")
    if body.avatar_id:
        avatar = db.get(Avatar, body.avatar_id)
        if avatar is None:
            raise HTTPException(status_code=400, detail="Avatar not found")
        if avatar.workspace_id != play.workspace_id:
            raise HTTPException(status_code=400, detail="Pick an avatar from this play's workspace")
    play.slug = slug
    play.name = body.name.strip()
    play.title = body.title.strip()
    play.avatar_id = body.avatar_id or None
    play.active = body.active
    if body.embed_origins is not None:
        play.embed_origins = normalize_origins(body.embed_origins)
    if body.embed_snippet is not None and body.embed_snippet.strip():
        try:
            src, attrs = parse_embed_snippet(body.embed_snippet)
        except EmbedError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        play.widget_src = src
        play.widget_attrs = json.dumps(attrs)


@router.get("")
def list_plays(workspace_id: str | None = Query(None), user: User = Depends(current_user),
               db: Session = Depends(get_db)):
    q = db.query(Play)
    if workspace_id:
        q = q.filter(Play.workspace_id == workspace_id)
    return [play_out(p, db) for p in q.order_by(Play.created_at.desc()).all()]


@router.post("")
def create_play(body: PlayIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    ws = resolve_workspace(db, body.workspace_id)
    check_play_limit(db, ws)
    play = Play(slug="", name="", workspace_id=ws.id)
    _apply(play, body, db)
    db.add(play)
    db.commit()
    db.refresh(play)
    return play_out(play, db)


@router.get("/{play_id}")
def get_play(play_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    play = db.get(Play, play_id)
    if play is None:
        raise HTTPException(status_code=404, detail="Play not found")
    return play_out(play, db)


@router.put("/{play_id}")
def update_play(play_id: str, body: PlayIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    play = db.get(Play, play_id)
    if play is None:
        raise HTTPException(status_code=404, detail="Play not found")
    _apply(play, body, db)
    db.commit()
    db.refresh(play)
    return play_out(play, db)


@router.delete("/{play_id}")
def delete_play(play_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    play = db.get(Play, play_id)
    if play is None:
        raise HTTPException(status_code=404, detail="Play not found")
    db.delete(play)
    db.commit()
    from .ads import remove_play_ads
    from .intro import remove_play_intro
    remove_play_ads(play_id)
    remove_play_intro(play_id)
    return {"ok": True}


@router.post("/{play_id}/links")
def make_link(play_id: str, body: LinkIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    play = db.get(Play, play_id)
    if play is None:
        raise HTTPException(status_code=404, detail="Play not found")
    params = {k: v.strip() for k, v in {"v": body.viewer_id, "name": body.name, "src": body.source}.items() if v.strip()}
    url = f"{get_settings().public_base_url}/t/{play.slug}"
    if params:
        url += "?" + urlencode(params)
    return {"url": url}


@router.get("/{play_id}/qr.svg")
def qr_code(play_id: str, url: str = Query(max_length=1000), download: bool = False,
            user: User = Depends(current_user), db: Session = Depends(get_db)):
    """QR code for one of this play's links (printed flyers, posters, WhatsApp images)."""
    play = db.get(Play, play_id)
    if play is None:
        raise HTTPException(status_code=404, detail="Play not found")
    base = f"{get_settings().public_base_url}/t/{play.slug}"
    if not (url == base or url.startswith(base + "?")):
        raise HTTPException(status_code=400, detail="QR codes can only be made for this play's links")
    buf = io.BytesIO()
    segno.make(url, error="m").save(buf, kind="svg", scale=8, border=3, dark="#111827")
    headers = {"Cache-Control": "private, max-age=3600"}
    if download:
        headers["Content-Disposition"] = f'attachment; filename="qr-{play.slug}.svg"'
    return Response(buf.getvalue(), media_type="image/svg+xml", headers=headers)
