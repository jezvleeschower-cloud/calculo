"""Usuarios y roles (RF-11.2, RF-11.3), bitácora (RF-11.5), respaldos (RF-11.7), trabajos, umbrales y fuentes."""

from datetime import date, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..access import visible_parcel
from ..audit import audit
from ..db import get_db
from ..jobs import job_out
from ..models import AuditLog, Job, SusceptibilitySetting, User, iso, utcnow
from ..security import ROLES, current_user, hash_password, require
from ..services import backups
from ..services.analysis import DEFAULT_THRESHOLDS, merge_thresholds
from ..services.rainfall import day_bounds
from ..services.sources import SOURCES

router = APIRouter()
Role = Literal["admin", "technician", "analyst", "producer", "viewer"]


# ---------------------------------------------------------------- usuarios


class UserIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    email: str = Field(min_length=3, max_length=190, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: str = Field(min_length=8, max_length=200)
    role: Role


class UserPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    email: str | None = Field(default=None, min_length=3, max_length=190, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: str | None = Field(default=None, min_length=8, max_length=200)
    isActive: bool | None = None


class RolesIn(BaseModel):
    role: Role | None = None
    roles: list[Role] | None = Field(default=None, description="Compatibilidad: se usa el primero")


def admin_user_out(u: User) -> dict:
    return {"id": u.id, "name": u.name, "email": u.email, "role": u.role, "roles": [u.role], "isActive": u.is_active}


def _active_admins(db: Session) -> int:
    return db.scalar(select(func.count(User.id)).where(User.role == "admin", User.is_active.is_(True)))


@router.get("/users")
def list_users(user: User = Depends(require("users:admin")), db: Session = Depends(get_db)):
    return [admin_user_out(u) for u in db.scalars(select(User).order_by(User.name))]


@router.post("/users", status_code=201)
def create_user(body: UserIn, request: Request, user: User = Depends(require("users:admin")), db: Session = Depends(get_db)):
    email = body.email.strip().lower()
    if db.scalar(select(User).where(User.email == email)):
        raise HTTPException(409, "Ya existe un usuario con ese correo")
    new = User(name=body.name.strip(), email=email, role=body.role, password_hash=hash_password(body.password))
    db.add(new)
    db.flush()
    audit(db, user, "user.create", "user", new.id, request, {"email": email, "role": body.role})
    db.commit()
    return admin_user_out(new)


@router.patch("/users/{user_id}")
def update_user(user_id: str, body: UserPatch, request: Request, user: User = Depends(require("users:admin")), db: Session = Depends(get_db)):
    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(404, "Usuario no encontrado")
    changes = body.model_dump(exclude_unset=True)
    if changes.get("isActive") is False and target.role == "admin" and target.is_active and _active_admins(db) <= 1:
        raise HTTPException(409, "No se puede desactivar al último administrador activo")
    if "email" in changes and changes["email"]:
        email = changes["email"].strip().lower()
        if db.scalar(select(User).where(User.email == email, User.id != target.id)):
            raise HTTPException(409, "Ya existe un usuario con ese correo")
        target.email = email
    if changes.get("name"):
        target.name = changes["name"].strip()
    if changes.get("password"):
        target.password_hash = hash_password(changes["password"])
    if "isActive" in changes and changes["isActive"] is not None:
        target.is_active = changes["isActive"]
    detail = {k: v for k, v in changes.items() if k != "password"}
    if "password" in changes:
        detail["password"] = "changed"
    audit(db, user, "user.update", "user", target.id, request, detail)
    db.commit()
    return admin_user_out(target)


@router.put("/users/{user_id}/roles")
def set_roles(user_id: str, body: RolesIn, request: Request, user: User = Depends(require("users:admin")), db: Session = Depends(get_db)):
    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(404, "Usuario no encontrado")
    role = body.role or (body.roles[0] if body.roles else None)
    if role not in ROLES:
        raise HTTPException(422, f"Rol inválido; usa uno de {list(ROLES)}")
    if target.role == "admin" and role != "admin" and target.is_active and _active_admins(db) <= 1:
        raise HTTPException(409, "No se puede quitar el rol al último administrador activo")
    before = target.role
    target.role = role
    audit(db, user, "user.role", "user", target.id, request, {"before": before, "after": role})
    db.commit()
    return admin_user_out(target)


# ---------------------------------------------------------------- bitácora


@router.get("/audit-logs")
def audit_logs(
    userId: str | None = None,
    action: str | None = None,
    entity: str | None = None,
    entityId: str | None = None,
    start: date | None = Query(default=None, alias="from"),
    end: date | None = Query(default=None, alias="to"),
    limit: int = Query(default=200, ge=1, le=5000),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(require("audit:read")),
    db: Session = Depends(get_db),
):
    q = select(AuditLog)
    if userId:
        q = q.where(AuditLog.user_id == userId)
    if action:
        q = q.where(AuditLog.action.like(f"{action}%"))
    if entity:
        q = q.where(AuditLog.entity == entity)
    if entityId:
        q = q.where(AuditLog.entity_id == entityId)
    if start:
        q = q.where(AuditLog.created_at >= day_bounds(start)[0])
    if end:
        q = q.where(AuditLog.created_at < day_bounds(end)[1])
    total = db.scalar(select(func.count()).select_from(q.subquery()))
    rows = db.scalars(q.order_by(AuditLog.created_at.desc()).offset(offset).limit(limit))
    names = {u.id: u.name for u in db.scalars(select(User))}
    return {
        "total": total,
        "items": [
            {
                "id": a.id,
                "userId": a.user_id,
                "userName": names.get(a.user_id),
                "action": a.action,
                "entity": a.entity,
                "entityId": a.entity_id,
                "ip": a.ip,
                "detail": a.detail,
                "createdAt": iso(a.created_at),
            }
            for a in rows
        ],
    }


# ---------------------------------------------------------------- respaldos


@router.get("/admin/backups")
def list_backups(user: User = Depends(require("backups"))):
    return backups.list_backups()


@router.post("/admin/backups", status_code=201)
def create_backup(request: Request, user: User = Depends(require("backups")), db: Session = Depends(get_db)):
    info = backups.create_backup()
    audit(db, user, "backup.create", "backup", None, request, {"file": info["name"], "sizeBytes": info["sizeBytes"]})
    db.commit()
    return info


# ---------------------------------------------------------------- trabajos


@router.get("/jobs/{job_id}")
def get_job(job_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    job = db.get(Job, job_id)
    if job is None or (job.owner_id != user.id and user.role != "admin"):
        raise HTTPException(404, "Trabajo no encontrado")
    return job_out(job)


@router.get("/jobs")
def list_jobs(limit: int = Query(default=50, ge=1, le=500), user: User = Depends(current_user), db: Session = Depends(get_db)):
    q = select(Job).order_by(Job.created_at.desc()).limit(limit)
    if user.role != "admin":
        q = q.where(Job.owner_id == user.id)
    return [job_out(j) for j in db.scalars(q)]


# ---------------------------------------------------------------- umbrales de susceptibilidad


class Range(BaseModel):
    medium: float = Field(ge=0)
    high: float = Field(ge=0)


class ThresholdsIn(BaseModel):
    slopeDeg: Range | None = None
    flowAccumulationHa: Range | None = None
    relativeHeightM: Range | None = None
    depressionDepthM: float | None = Field(default=None, ge=0, le=10)


def _validate(t: dict) -> None:
    for key in ("slopeDeg", "flowAccumulationHa"):
        if t[key]["medium"] > t[key]["high"]:
            raise HTTPException(422, f"{key}: medium no puede ser mayor que high")
    if t["relativeHeightM"]["high"] > t["relativeHeightM"]["medium"]:
        raise HTTPException(422, "relativeHeightM: high (más bajo, más riesgo) no puede ser mayor que medium")
    if t["slopeDeg"]["high"] > 90:
        raise HTTPException(422, "slopeDeg no puede pasar de 90°")


def _setting(db: Session, user: User, parcel_id: str | None) -> SusceptibilitySetting | None:
    q = select(SusceptibilitySetting)
    if parcel_id:
        return db.scalar(q.where(SusceptibilitySetting.parcel_id == parcel_id))
    return db.scalar(q.where(SusceptibilitySetting.user_id == user.id, SusceptibilitySetting.parcel_id.is_(None)))


@router.get("/susceptibility/settings")
def get_thresholds(parcelId: str | None = None, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Umbrales de la parcela (si se indica) o del usuario. `scope` dice de dónde salen."""
    if parcelId:
        visible_parcel(db, user, parcelId)
    row = _setting(db, user, parcelId)
    if row is None and parcelId:
        row = _setting(db, user, None)
        scope = "user" if row else "default"
    else:
        scope = ("parcel" if parcelId else "user") if row else "default"
    return {"scope": scope, "parcelId": parcelId, "thresholds": merge_thresholds(row.thresholds if row else None),
            "defaults": DEFAULT_THRESHOLDS}


@router.put("/susceptibility/settings")
def put_thresholds(
    body: ThresholdsIn,
    request: Request,
    parcelId: str | None = None,
    user: User = Depends(require("simulate")),
    db: Session = Depends(get_db),
):
    if parcelId:
        visible_parcel(db, user, parcelId)
    row = _setting(db, user, parcelId)
    current = merge_thresholds(row.thresholds if row else None)
    merged = merge_thresholds({**current, **body.model_dump(exclude_none=True)})
    _validate(merged)
    if row is None:
        row = SusceptibilitySetting(user_id=None if parcelId else user.id, parcel_id=parcelId, thresholds=merged)
        db.add(row)
    else:
        row.thresholds, row.updated_at = merged, utcnow()
    audit(db, user, "susceptibility.update", "parcel" if parcelId else "user", parcelId or user.id, request, merged)
    db.commit()
    return {"scope": "parcel" if parcelId else "user", "parcelId": parcelId, "thresholds": merged}


# ---------------------------------------------------------------- fuentes


@router.get("/sources")
def list_sources(user: User = Depends(current_user)):
    """Fuentes de datos con licencia y texto de atribución, para mostrar en la interfaz."""
    return [{"key": k, **v} for k, v in SOURCES.items()]
