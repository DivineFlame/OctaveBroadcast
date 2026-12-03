"""Admin team accounts. Every account has full admin access."""
from __future__ import annotations

import re

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import User
from ..security import current_user, hash_password

router = APIRouter(prefix="/api/users", tags=["users"])
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class UserIn(BaseModel):
    email: str = Field(max_length=255)
    password: str = Field(min_length=10, max_length=200)


def user_out(u: User, me: User) -> dict:
    return {"id": u.id, "email": u.email, "created_at": u.created_at.isoformat(), "is_me": u.id == me.id}


@router.get("")
def list_users(me: User = Depends(current_user), db: Session = Depends(get_db)):
    return [user_out(u, me) for u in db.query(User).order_by(User.created_at).all()]


@router.post("")
def create_user(body: UserIn, me: User = Depends(current_user), db: Session = Depends(get_db)):
    email = body.email.strip().lower()
    if not EMAIL_RE.match(email):
        raise HTTPException(status_code=400, detail="Enter a valid email address")
    if db.query(User).filter(User.email == email).first():
        raise HTTPException(status_code=409, detail="An account with this email already exists")
    user = User(email=email, password_hash=hash_password(body.password))
    db.add(user)
    db.commit()
    return user_out(user, me)


@router.delete("/{user_id}")
def delete_user(user_id: str, me: User = Depends(current_user), db: Session = Depends(get_db)):
    if user_id == me.id:
        raise HTTPException(status_code=400, detail="You can't remove your own account")
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    if db.query(User).count() <= 1:
        raise HTTPException(status_code=400, detail="At least one account must remain")
    db.delete(user)
    db.commit()
    return {"ok": True}
