"""Bitácora (RF-11.5) e historial de parcelas (RF-03.10)."""

from fastapi import Request
from sqlalchemy.orm import Session

from .models import AuditLog, Parcel, PlotHistory, User, iso
from .security import client_ip


def audit(
    db: Session,
    user: User | None,
    action: str,
    entity: str | None = None,
    entity_id: str | None = None,
    request: Request | None = None,
    detail: dict | None = None,
) -> None:
    """Agrega una entrada a la bitácora. Se guarda con el commit de la operación que registra."""
    db.add(
        AuditLog(
            user_id=user.id if user else None,
            action=action,
            entity=entity,
            entity_id=entity_id,
            ip=client_ip(request),
            detail=detail,
        )
    )


def parcel_snapshot(p: Parcel) -> dict:
    return {
        "name": p.name,
        "description": p.description,
        "geometry": p.geometry,
        "areaM2": round(p.area_m2, 2),
        "ownerId": p.owner_id,
        "createdAt": iso(p.created_at),
    }


def record_history(
    db: Session, parcel_id: str, change: str, before: dict | None, after: dict | None, user: User | None
) -> None:
    db.add(PlotHistory(parcel_id=parcel_id, change=change, before=before, after=after, user_id=user.id if user else None))
