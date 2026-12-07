from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..audit import audit
from ..db import get_db
from ..models import User
from ..security import PERMISSIONS, create_token, current_payload, current_user, revoke, verify_password

router = APIRouter()


class LoginIn(BaseModel):
    email: str
    password: str


def user_out(user: User) -> dict:
    return {"id": user.id, "name": user.name, "email": user.email, "role": user.role}


@router.post("/auth/login")
def login(body: LoginIn, request: Request, db: Session = Depends(get_db)):
    email = body.email.strip().lower()
    user = db.scalar(select(User).where(User.email == email))
    if user is None or not user.is_active or not verify_password(body.password, user.password_hash):
        audit(db, user, "auth.login_failed", "user", user.id if user else None, request, {"email": email})
        db.commit()
        raise HTTPException(401, "Credenciales inválidas")
    audit(db, user, "auth.login", "user", user.id, request)
    db.commit()
    return {"token": create_token(user), "user": user_out(user)}


@router.get("/auth/me")
def me(user: User = Depends(current_user)):
    return {**user_out(user), "permissions": sorted(PERMISSIONS.get(user.role, set()))}


@router.post("/auth/refresh")
def refresh(
    request: Request,
    payload: dict = Depends(current_payload),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Entrega un token nuevo y revoca el actual."""
    revoke(db, payload)
    audit(db, user, "auth.refresh", "user", user.id, request)
    db.commit()
    return {"token": create_token(user), "user": user_out(user)}


@router.post("/auth/logout", status_code=204)
def logout(
    request: Request,
    payload: dict = Depends(current_payload),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    revoke(db, payload)
    audit(db, user, "auth.logout", "user", user.id, request)
    db.commit()
    return Response(status_code=204)
