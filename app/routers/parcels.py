from fastapi import APIRouter, Depends, File, HTTPException, Request, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .. import storage
from ..access import read_upload, visible_parcel
from ..audit import audit, parcel_snapshot, record_history
from ..db import get_db
from ..models import DemFile, Parcel, ParcelInput, PlotHistory, Simulation, User, iso
from ..security import current_user, require
from ..services.geo import check_parcel_size, polygon_area_m2, validate_polygon
from ..services.importers import parse_parcels
from ..services.terrain import forget_terrain

router = APIRouter()


class ParcelIn(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    description: str | None = Field(default=None, max_length=2000)
    geometry: dict


class ParcelPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    description: str | None = Field(default=None, max_length=2000)
    geometry: dict | None = None


def parcel_out(p: Parcel) -> dict:
    return {
        "id": p.id,
        "name": p.name,
        "description": p.description,
        "geometry": p.geometry,
        "areaM2": round(p.area_m2, 2),
        "createdAt": iso(p.created_at),
        "updatedAt": iso(p.updated_at),
        "ownerId": p.owner_id,
    }


def _new_parcel(name: str, geometry: dict, owner: User, description: str | None = None) -> Parcel:
    geometry = validate_polygon(geometry)
    area = polygon_area_m2(geometry)
    check_parcel_size(area)
    return Parcel(name=name.strip(), description=description, geometry=geometry, area_m2=area, owner_id=owner.id)


@router.get("/parcels")
def list_parcels(user: User = Depends(current_user), db: Session = Depends(get_db)):
    query = select(Parcel).order_by(Parcel.created_at.desc())
    if user.role == "producer":
        query = query.where(Parcel.owner_id == user.id)
    return [parcel_out(p) for p in db.scalars(query)]


@router.post("/parcels", status_code=201)
def create_parcel(
    body: ParcelIn, request: Request, user: User = Depends(require("parcel:write")), db: Session = Depends(get_db)
):
    parcel = _new_parcel(body.name, body.geometry, user, body.description)
    db.add(parcel)
    db.flush()
    record_history(db, parcel.id, "created", None, parcel_snapshot(parcel), user)
    audit(db, user, "parcel.create", "parcel", parcel.id, request)
    db.commit()
    db.refresh(parcel)
    return parcel_out(parcel)


@router.post("/parcels/import")
async def import_parcels(
    request: Request,
    file: UploadFile = File(...),
    user: User = Depends(require("parcel:write")),
    db: Session = Depends(get_db),
):
    """Importa parcelas desde GeoJSON, Shapefile (.zip con .shp/.shx/.dbf/.prj) o CSV (wkt o vértices).
    Crea las válidas y devuelve los errores por fila de las demás."""
    content = await read_upload(file)
    items = parse_parcels(file.filename or "archivo", content)
    created, errors = [], []
    for item in items:
        if "error" in item:
            errors.append({"row": item["row"], "message": item["error"]})
            continue
        try:
            parcel = _new_parcel(item["name"], item["geometry"], user)
        except HTTPException as exc:
            errors.append({"row": item["row"], "name": item.get("name"), "message": exc.detail})
            continue
        db.add(parcel)
        db.flush()
        record_history(db, parcel.id, "created", None, parcel_snapshot(parcel), user)
        created.append(parcel)
    audit(db, user, "parcel.import", "parcel", None, request, {"file": file.filename, "created": len(created), "errors": len(errors)})
    db.commit()
    return {"created": [parcel_out(p) for p in created], "errors": errors}


@router.get("/parcels/{parcel_id}")
def get_parcel(parcel_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return parcel_out(visible_parcel(db, user, parcel_id))


@router.patch("/parcels/{parcel_id}")
def update_parcel(
    parcel_id: str,
    body: ParcelPatch,
    request: Request,
    user: User = Depends(require("parcel:write")),
    db: Session = Depends(get_db),
):
    parcel = visible_parcel(db, user, parcel_id)
    before = parcel_snapshot(parcel)
    changes = body.model_dump(exclude_unset=True)
    if "name" in changes and changes["name"] is not None:
        parcel.name = changes["name"].strip()
    if "description" in changes:
        parcel.description = changes["description"]
    if changes.get("geometry") is not None:
        geometry = validate_polygon(changes["geometry"])
        area = polygon_area_m2(geometry)
        check_parcel_size(area)
        parcel.geometry, parcel.area_m2 = geometry, area
    from ..models import utcnow

    parcel.updated_at = utcnow()
    after = parcel_snapshot(parcel)
    record_history(db, parcel.id, "updated", before, after, user)
    audit(db, user, "parcel.update", "parcel", parcel.id, request, {"fields": sorted(changes)})
    db.commit()
    forget_terrain(parcel.id)
    return parcel_out(parcel)


@router.delete("/parcels/{parcel_id}", status_code=204)
def delete_parcel(
    parcel_id: str, request: Request, user: User = Depends(require("parcel:write")), db: Session = Depends(get_db)
):
    parcel = visible_parcel(db, user, parcel_id)
    record_history(db, parcel.id, "deleted", parcel_snapshot(parcel), None, user)
    audit(db, user, "parcel.delete", "parcel", parcel.id, request, {"name": parcel.name})
    dem_paths = [d.path for d in db.scalars(select(DemFile).where(DemFile.parcel_id == parcel.id))]
    # El borrado en cascada está declarado en la base (PostgreSQL y SQLite con foreign_keys=ON);
    # se repite aquí para bases creadas antes de la migración 0002.
    db.execute(delete(Simulation).where(Simulation.parcel_id == parcel.id))
    db.execute(delete(ParcelInput).where(ParcelInput.parcel_id == parcel.id))
    db.delete(parcel)
    db.commit()
    for path in dem_paths:
        storage.remove(path)
    forget_terrain(parcel_id)
    return Response(status_code=204)


@router.get("/parcels/{parcel_id}/history")
def parcel_history(parcel_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Historial de cambios. Disponible también tras borrar la parcela para administradores."""
    if db.get(Parcel, parcel_id) is not None:
        visible_parcel(db, user, parcel_id)
    elif user.role != "admin":
        raise HTTPException(404, "Parcela no encontrada")
    rows = db.scalars(select(PlotHistory).where(PlotHistory.parcel_id == parcel_id).order_by(PlotHistory.created_at))
    users = {u.id: u.name for u in db.scalars(select(User))}
    return [
        {
            "id": h.id,
            "change": h.change,
            "before": h.before,
            "after": h.after,
            "userId": h.user_id,
            "userName": users.get(h.user_id),
            "createdAt": iso(h.created_at),
        }
        for h in rows
    ]
