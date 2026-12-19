"""A play's welcome clip: a short recording played the moment a viewer taps Start.

Starting a Dograh call takes several seconds on the voice server. The clip fills that wait: the talk page
has it downloaded already, so it plays at once, with the avatar's lips following it, and fades out when the
agent's first words arrive. Uploads are re-encoded to AAC (plays everywhere, Safari included), turned to
mono, levelled and cut to MAX_SECONDS.
"""
from __future__ import annotations

import json
import secrets
import shutil
import subprocess
import tempfile
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..models import Play, User
from ..security import current_user

router = APIRouter(prefix="/api/plays/{play_id}/intro", tags=["intro"])

MAX_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_SECONDS = 15.0
MIN_SECONDS = 0.5


class IntroError(ValueError):
    pass


def intro_dir(play_id: str) -> Path:
    return get_settings().intros_dir / play_id


def intro_out(play: Play) -> dict:
    if not play.intro_file:
        return {"url": None, "seconds": 0}
    return {"url": f"/media/intros/{play.id}/{play.intro_file}", "seconds": round(play.intro_seconds or 0, 2)}


def public_intro(play: Play) -> dict | None:
    return intro_out(play) if play.intro_file else None


def _probe_seconds(path: Path) -> float:
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
            capture_output=True, text=True, timeout=30, check=True,
        ).stdout
        return float(json.loads(out)["format"]["duration"])
    except (subprocess.SubprocessError, KeyError, ValueError, OSError) as exc:
        raise IntroError("This doesn't look like an audio file. Upload an MP3, WAV, M4A or OGG recording.") from exc


def encode_intro(src: Path, dst: Path) -> float:
    """Re-encode an uploaded recording for the talk page. Returns its length in seconds."""
    if _probe_seconds(src) < MIN_SECONDS:
        raise IntroError("The recording is too short.")
    cmd = [
        "ffmpeg", "-v", "error", "-y", "-i", str(src), "-vn", "-t", str(MAX_SECONDS),
        "-ac", "1", "-ar", "48000",
        # Even loudness, so the clip and the agent's voice sound about the same
        "-af", "loudnorm=I=-16:TP=-1.5:LRA=11",
        "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", str(dst),
    ]
    try:
        subprocess.run(cmd, capture_output=True, timeout=120, check=True)
    except (subprocess.SubprocessError, OSError) as exc:
        raise IntroError("The recording could not be read. Try an MP3 or WAV file.") from exc
    return _probe_seconds(dst)


def remove_play_intro(play_id: str) -> None:
    shutil.rmtree(intro_dir(play_id), ignore_errors=True)


def _play(db: Session, play_id: str) -> Play:
    play = db.get(Play, play_id)
    if play is None:
        raise HTTPException(status_code=404, detail="Play not found")
    return play


@router.get("")
def get_intro(play_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return intro_out(_play(db, play_id))


@router.post("")
async def upload_intro(play_id: str, file: UploadFile = File(...), user: User = Depends(current_user),
                       db: Session = Depends(get_db)):
    play = _play(db, play_id)
    raw = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="The file is larger than 10 MB")
    if not raw:
        raise HTTPException(status_code=400, detail="The file is empty")
    folder = intro_dir(play.id)
    folder.mkdir(parents=True, exist_ok=True)
    # A new name for every upload, so browsers never play a cached older clip
    name = f"intro-{secrets.token_hex(6)}.m4a"
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "upload"
        src.write_bytes(raw)
        out = Path(tmp) / name
        try:
            seconds = encode_intro(src, out)
        except IntroError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        shutil.move(str(out), folder / name)
    old = play.intro_file
    play.intro_file = name
    play.intro_seconds = seconds
    db.commit()
    if old and old != name:
        (folder / old).unlink(missing_ok=True)
    db.refresh(play)
    return intro_out(play)


@router.delete("")
def delete_intro(play_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    play = _play(db, play_id)
    play.intro_file = ""
    play.intro_seconds = 0
    db.commit()
    remove_play_intro(play.id)
    return intro_out(play)
