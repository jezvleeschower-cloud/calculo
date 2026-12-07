"""Puntos con coordenadas y elevación (RF-01.2) e importación desde CSV o Excel (RF-01.3)."""

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import storage
from ..access import read_upload, visible_parcel
from ..audit import audit
from ..config import OPENTOPOGRAPHY_DEFAULT_DEM
from ..db import get_db
from ..models import Parcel, SurveyPoint, User, iso
from ..security import current_user, require
from ..services import dem as dem_service
from ..services.external import ExternalError, cached
from ..services.importers import read_table
from ..services.terrain import active_dem

router = APIRouter()


class PointIn(BaseModel):
    lng: float = Field(ge=-180, le=180)
    lat: float = Field(ge=-90, le=90)
    elevationM: float | None = Field(default=None, ge=-500, le=9000)
    name: str | None = Field(default=None, max_length=120)
    parcelId: str | None = None
    lookupElevation: bool = Field(default=True, description="Si falta la elevación, consultarla del DEM u OpenTopography")


def point_out(p: SurveyPoint) -> dict:
    return {
        "id": p.id,
        "parcelId": p.parcel_id,
        "name": p.name,
        "lng": p.lng,
        "lat": p.lat,
        "elevationM": p.elevation_m,
        "elevationSource": p.elevation_source,
        "createdAt": iso(p.created_at),
    }


def lookup_elevation(db: Session, lng: float, lat: float, parcel: Parcel | None) -> tuple[float | None, str | None]:
    """Primero el DEM de la parcela; si no cubre, OpenTopography con un recorte mínimo alrededor del punto."""
    if parcel is not None:
        dem = active_dem(db, parcel.id)
        if dem is not None:
            value = dem_service.sample(storage.resolve(dem.path), lng, lat)
            if value is not None:
                return value, f"dem:{dem.source}"

    def load():
        pad = 0.003
        content = dem_service.fetch_opentopography([lng - pad, lat - pad, lng + pad, lat + pad], OPENTOPOGRAPHY_DEFAULT_DEM)
        _, path = storage.path_for("tmp", f"pt_{lng:.5f}_{lat:.5f}.tif")
        path.write_bytes(content)
        try:
            return {"z": dem_service.sample(path, lng, lat)}
        finally:
            path.unlink(missing_ok=True)

    payload, _ = cached(db, f"opentopo_pt:{OPENTOPOGRAPHY_DEFAULT_DEM}:{lng:.5f}:{lat:.5f}", "opentopography", load)
    return payload["z"], f"opentopography:{OPENTOPOGRAPHY_DEFAULT_DEM}"


def _parcel_for(db: Session, user: User, parcel_id: str | None) -> Parcel | None:
    return visible_parcel(db, user, parcel_id) if parcel_id else None


@router.get("/points")
def list_points(parcelId: str | None = None, user: User = Depends(current_user), db: Session = Depends(get_db)):
    q = select(SurveyPoint).order_by(SurveyPoint.created_at)
    if parcelId:
        visible_parcel(db, user, parcelId)
        q = q.where(SurveyPoint.parcel_id == parcelId)
    elif user.role == "producer":
        q = q.where(SurveyPoint.owner_id == user.id)
    return [point_out(p) for p in db.scalars(q)]


@router.post("/points", status_code=201)
def create_point(body: PointIn, request: Request, user: User = Depends(require("parcel:write")), db: Session = Depends(get_db)):
    parcel = _parcel_for(db, user, body.parcelId)
    elevation, source = body.elevationM, "measured" if body.elevationM is not None else None
    warning = None
    if elevation is None and body.lookupElevation:
        try:
            elevation, source = lookup_elevation(db, body.lng, body.lat, parcel)
        except ExternalError as exc:
            warning = f"Sin elevación: {exc}"
    point = SurveyPoint(
        parcel_id=parcel.id if parcel else None, name=body.name, lng=body.lng, lat=body.lat,
        elevation_m=elevation, elevation_source=source, owner_id=user.id,
    )
    db.add(point)
    audit(db, user, "point.create", "point", point.id, request)
    db.commit()
    out = point_out(point)
    if warning:
        out["warning"] = warning
    return out


@router.delete("/points/{point_id}", status_code=204)
def delete_point(point_id: str, user: User = Depends(require("parcel:write")), db: Session = Depends(get_db)):
    point = db.get(SurveyPoint, point_id)
    if point is None or (user.role == "producer" and point.owner_id != user.id):
        raise HTTPException(404, "Punto no encontrado")
    db.delete(point)
    db.commit()


def _float(value, field: str, lo: float, hi: float, required: bool = True) -> float | None:
    if value in (None, ""):
        if required:
            raise ValueError(f"{field} vacío")
        return None
    try:
        v = float(str(value).replace(",", ".")) if not isinstance(value, (int, float)) else float(value)
    except ValueError:
        raise ValueError(f"{field} no es numérico")
    if not lo <= v <= hi:
        raise ValueError(f"{field} fuera de rango ({lo} a {hi})")
    return v


@router.post("/points/import")
async def import_points(
    request: Request,
    file: UploadFile = File(...),
    parcelId: str | None = Form(default=None),
    dryRun: bool = Form(default=False),
    user: User = Depends(require("parcel:write")),
    db: Session = Depends(get_db),
):
    """CSV o Excel con columnas lng (o lon/x), lat (o y), elevation (opcional, o z/elevacion) y name (opcional).
    Con dryRun=true solo valida. Devuelve los errores por fila."""
    parcel = _parcel_for(db, user, parcelId)
    rows = read_table(file.filename or "x.csv", await read_upload(file))
    alias = {"lon": "lng", "x": "lng", "longitud": "lng", "y": "lat", "latitud": "lat",
             "z": "elevation", "elevacion": "elevation", "elevación": "elevation", "altitud": "elevation", "nombre": "name"}
    valid, errors = [], []
    for i, raw in enumerate(rows, start=2):
        r = {alias.get(str(k).strip().lower(), str(k).strip().lower()): v for k, v in raw.items()}
        try:
            lng = _float(r.get("lng"), "lng", -180, 180)
            lat = _float(r.get("lat"), "lat", -90, 90)
            z = _float(r.get("elevation"), "elevation", -500, 9000, required=False)
        except ValueError as exc:
            errors.append({"row": i, "message": str(exc)})
            continue
        valid.append(SurveyPoint(
            parcel_id=parcel.id if parcel else None, name=(str(r["name"])[:120] if r.get("name") else None),
            lng=lng, lat=lat, elevation_m=z, elevation_source="measured" if z is not None else None, owner_id=user.id,
        ))
    if not dryRun:
        db.add_all(valid)
        audit(db, user, "point.import", "parcel", parcel.id if parcel else None, request,
              {"file": file.filename, "imported": len(valid), "errors": len(errors)})
        db.commit()
    return {"imported": 0 if dryRun else len(valid), "valid": len(valid), "errors": errors, "dryRun": dryRun}
