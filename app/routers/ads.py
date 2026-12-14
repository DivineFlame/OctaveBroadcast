"""Ads (images and GIFs) shown around the avatar on a play's talk page."""
from __future__ import annotations

import re
import shutil
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..adimages import SLOT_SIZES, AdImageError, fit_ad_image
from ..config import get_settings
from ..db import get_db
from ..models import Play, PlayAd, User
from ..ratelimit import RateLimiter, client_ip
from ..security import current_user

router = APIRouter(prefix="/api/plays/{play_id}/ads", tags=["ads"])
public_router = APIRouter(tags=["ads"])

SIDES = tuple(SLOT_SIZES)
MAX_PER_SIDE = 10
MAX_UPLOAD_BYTES = 15 * 1024 * 1024
click_limiter = RateLimiter(limit=30, window_seconds=60)


class AdUpdate(BaseModel):
    link_url: str | None = Field(default=None, max_length=500)
    active: bool | None = None


class MoveIn(BaseModel):
    direction: str = Field(pattern="^(up|down)$")


class AdSettings(BaseModel):
    rotate_seconds: int | None = Field(default=None, ge=3, le=120)
    enabled: bool | None = None


def clean_link(url: str | None) -> str:
    url = (url or "").strip()
    if not url:
        return ""
    low = url.lower()
    if re.match(r"^[a-z][a-z0-9+-]*:", low) and not low.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="The link must be a web address, like https://example.com/offer")
    if "://" not in url:
        url = "https://" + url
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or " " in url:
        raise HTTPException(status_code=400, detail="The link must be a web address, like https://example.com/offer")
    return url


def ad_dir(play_id: str):
    return get_settings().ads_dir / play_id


def ad_out(ad: PlayAd) -> dict:
    return {
        "id": ad.id, "side": ad.side, "src": f"/media/ads/{ad.play_id}/{ad.filename}",
        "original_name": ad.original_name, "width": ad.width, "height": ad.height, "animated": ad.animated,
        "bytes": ad.bytes, "link_url": ad.link_url, "active": ad.active, "clicks": ad.clicks,
        "sort_order": ad.sort_order, "created_at": ad.created_at.isoformat(),
    }


def _play(db: Session, play_id: str) -> Play:
    play = db.get(Play, play_id)
    if play is None:
        raise HTTPException(status_code=404, detail="Play not found")
    return play


def _ad(db: Session, play_id: str, ad_id: str) -> PlayAd:
    ad = db.get(PlayAd, ad_id)
    if ad is None or ad.play_id != play_id:
        raise HTTPException(status_code=404, detail="Ad not found")
    return ad


def _listing(play: Play) -> dict:
    return {
        "rotate_seconds": play.ad_rotate_seconds,
        "enabled": play.ads_enabled,
        "slot_sizes": {k: {"w": w, "h": h} for k, (w, h) in SLOT_SIZES.items()},
        "max_per_side": MAX_PER_SIDE,
        "ads": [ad_out(a) for a in play.ads],
    }


@router.get("")
def list_ads(play_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return _listing(_play(db, play_id))


@router.put("/settings")
def ad_settings(play_id: str, body: AdSettings, user: User = Depends(current_user), db: Session = Depends(get_db)):
    play = _play(db, play_id)
    if body.rotate_seconds is not None:
        play.ad_rotate_seconds = body.rotate_seconds
    if body.enabled is not None:
        play.ads_enabled = body.enabled
    db.commit()
    db.refresh(play)
    return _listing(play)


@router.post("")
async def upload_ad(
    play_id: str,
    side: str = Form(...),
    link_url: str = Form(""),
    file: UploadFile = File(...),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    play = _play(db, play_id)
    if side not in SIDES:
        raise HTTPException(status_code=400, detail="Choose top, bottom, left or right")
    link = clean_link(link_url)
    same_side = [a for a in play.ads if a.side == side]
    if len(same_side) >= MAX_PER_SIDE:
        raise HTTPException(status_code=400, detail=f"Up to {MAX_PER_SIDE} ads per side")
    raw = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="The file is larger than 15 MB")
    if not raw:
        raise HTTPException(status_code=400, detail="The file is empty")
    try:
        fitted = fit_ad_image(raw, side)
    except AdImageError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    ad = PlayAd(play_id=play.id, side=side, filename="", original_name=(file.filename or "")[:255],
                width=fitted.width, height=fitted.height, animated=fitted.animated, bytes=len(fitted.data),
                link_url=link, sort_order=max([a.sort_order for a in same_side], default=-1) + 1)
    db.add(ad)
    db.flush()
    ad.filename = f"{ad.id}.webp"
    folder = ad_dir(play.id)
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / f".{ad.filename}.tmp"
    tmp.write_bytes(fitted.data)
    tmp.replace(folder / ad.filename)
    db.commit()
    db.refresh(play)
    return _listing(play)


@router.patch("/{ad_id}")
def update_ad(play_id: str, ad_id: str, body: AdUpdate, user: User = Depends(current_user),
              db: Session = Depends(get_db)):
    ad = _ad(db, play_id, ad_id)
    if body.link_url is not None:
        ad.link_url = clean_link(body.link_url)
    if body.active is not None:
        ad.active = body.active
    db.commit()
    return _listing(_play(db, play_id))


@router.post("/{ad_id}/move")
def move_ad(play_id: str, ad_id: str, body: MoveIn, user: User = Depends(current_user),
            db: Session = Depends(get_db)):
    ad = _ad(db, play_id, ad_id)
    play = _play(db, play_id)
    same = sorted([a for a in play.ads if a.side == ad.side], key=lambda a: a.sort_order)
    i = same.index(ad)
    j = i - 1 if body.direction == "up" else i + 1
    if 0 <= j < len(same):
        same[i], same[j] = same[j], same[i]
        for k, a in enumerate(same):
            a.sort_order = k
        db.commit()
    db.refresh(play)
    return _listing(play)


@router.delete("/{ad_id}")
def delete_ad(play_id: str, ad_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    ad = _ad(db, play_id, ad_id)
    path = ad_dir(play_id) / ad.filename
    db.delete(ad)
    db.commit()
    path.unlink(missing_ok=True)
    return _listing(_play(db, play_id))


def remove_play_ads(play_id: str) -> None:
    shutil.rmtree(ad_dir(play_id), ignore_errors=True)


def public_ads(play: Play) -> dict:
    """What the talk page needs: active ads in order, per side."""
    items = [
        {"id": a.id, "side": a.side, "src": f"/media/ads/{a.play_id}/{a.filename}", "link": bool(a.link_url)}
        for a in sorted(play.ads, key=lambda a: (a.side, a.sort_order)) if a.active
    ] if play.ads_enabled else []
    return {"enabled": play.ads_enabled, "rotate_seconds": play.ad_rotate_seconds, "items": items}


@public_router.get("/go/ad/{ad_id}")
def follow_ad(ad_id: str, request: Request, db: Session = Depends(get_db)):
    """Count the click and send the viewer to the ad's link (only ever a link saved by the team)."""
    ad = db.get(PlayAd, ad_id)
    if ad is None or not ad.link_url:
        raise HTTPException(status_code=404, detail="Not found")
    try:
        click_limiter.check(f"{client_ip(request)}:{ad_id}")
        ad.clicks += 1
        db.commit()
    except HTTPException:
        pass  # too many clicks from one visitor: still send them on, just don't count it
    return RedirectResponse(ad.link_url, status_code=302)
