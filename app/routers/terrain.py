from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import storage
from ..access import can_see, read_upload, visible_parcel
from ..audit import audit
from ..config import OPENTOPOGRAPHY_DEFAULT_DEM
from ..db import get_db
from ..jobs import JobError, job_out, progress, submit
from ..models import DemFile, Parcel, Simulation, SusceptibilitySetting, User, iso
from ..security import current_user, require, signed_url, verify_signed
from ..services import analysis, dem as dem_service
from ..services.external import ExternalError
from ..services.geo import bounds_of
from ..services.raster import continuous_png, risk_png
from ..services.risk import risk_stats
from ..services.sources import attribution
from ..services.terrain import forget_terrain, flow_paths, terrain_for

router = APIRouter()
VARIABLES = {"elevation": ("z_raw", "m"), "slope": ("slope", "°")}


def _load(db: Session, user: User, parcel_id: str) -> tuple[Parcel, dict]:
    parcel = visible_parcel(db, user, parcel_id)
    return parcel, terrain_for(db, parcel)


def _grid(terrain: dict, variable: str):
    if variable not in VARIABLES:
        raise HTTPException(404, "Variable no disponible")
    key, unit = VARIABLES[variable]
    return terrain[key], unit


def source_out(t: dict) -> dict:
    s = t["source"]
    return {**s, "attribution": attribution(s["key"])}


@router.get("/parcels/{parcel_id}/mesh")
def get_mesh(parcel_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    _, t = _load(db, user, parcel_id)
    z = t["z_raw"]
    h, w = z.shape
    return {
        "width": w,
        "height": h,
        "bounds": t["bounds"],
        "crs": "EPSG:4326",
        "resolutionM": round(max(t["dx"], t["dy"]), 1),
        "min": round(float(z.min()), 1),
        "max": round(float(z.max()), 1),
        "values": [round(float(v), 1) for v in z.ravel()],
        "source": source_out(t),
    }


@router.get("/parcels/{parcel_id}/rasters/{variable}")
def get_raster_info(parcel_id: str, variable: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    _, t = _load(db, user, parcel_id)
    grid, unit = _grid(t, variable)
    inside = grid[t["mask"]]
    return {
        "variable": variable,
        "unit": unit,
        "url": signed_url(f"/parcels/{parcel_id}/rasters/{variable}/image.png"),
        "bounds": t["bounds"],
        "min": round(float(inside.min()), 2),
        "max": round(float(inside.max()), 2),
        "source": source_out(t),
    }


# MapLibre pide la imagen sin cabecera Authorization: la URL lleva firma HMAC y caducidad.
@router.get("/parcels/{parcel_id}/rasters/{variable}/image.png", dependencies=[Depends(verify_signed)])
def get_raster_image(parcel_id: str, variable: str, db: Session = Depends(get_db)):
    parcel = db.get(Parcel, parcel_id)
    if parcel is None:
        raise HTTPException(404, "Parcela no encontrada")
    t = terrain_for(db, parcel)
    grid, _ = _grid(t, variable)
    inside = grid[t["mask"]]
    png = continuous_png(grid, float(inside.min()), float(inside.max()), t["mask"])
    return Response(content=png, media_type="image/png", headers={"Cache-Control": "private, max-age=300"})


@router.get("/parcels/{parcel_id}/flow-paths")
def get_flow_paths(parcel_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    _, t = _load(db, user, parcel_id)
    return flow_paths(t)


# ---------------------------------------------------------------- DEM


def dem_out(d: DemFile) -> dict:
    return {
        "id": d.id,
        "parcelId": d.parcel_id,
        "source": d.source,
        "dataset": d.dataset,
        "resolutionM": d.resolution_m,
        "crs": d.crs,
        "bounds": d.bounds,
        "status": d.status,
        "error": d.error,
        "acquiredOn": d.acquired_on.isoformat() if d.acquired_on else None,
        "createdAt": iso(d.created_at),
        "attribution": attribution(d.source),
    }


@router.get("/parcels/{parcel_id}/dem")
def list_dems(parcel_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """DEM de la parcela, el más reciente primero. El primero con status=ready es el que se usa."""
    visible_parcel(db, user, parcel_id)
    rows = db.scalars(select(DemFile).where(DemFile.parcel_id == parcel_id).order_by(DemFile.created_at.desc()))
    return [dem_out(d) for d in rows]


@router.post("/parcels/{parcel_id}/dem", status_code=201)
async def upload_dem(
    parcel_id: str,
    request: Request,
    file: UploadFile = File(...),
    acquiredOn: date | None = Form(default=None),
    user: User = Depends(require("parcel:write")),
    db: Session = Depends(get_db),
):
    """Carga un GeoTIFF propio (cualquier CRS). Debe cubrir toda la parcela (RF-02.1)."""
    parcel = visible_parcel(db, user, parcel_id)
    content = await read_upload(file)
    dem = DemFile(parcel_id=parcel.id, source="upload", dataset=(file.filename or "upload")[:40], status="pending",
                  acquired_on=acquiredOn, created_by=user.id)
    db.add(dem)
    db.flush()
    rel, path = storage.path_for("dem", parcel.id, f"{dem.id}.tif")
    path.write_bytes(content)
    try:
        meta = dem_service.inspect_geotiff(path)
        if not dem_service.covers(meta["bounds"], bounds_of(parcel.geometry)):
            raise ExternalError("El GeoTIFF no cubre toda la parcela")
        dem_service.read_to_grid(path, bounds_of(parcel.geometry), (8, 8))  # valida que haya datos dentro
    except ExternalError as exc:
        db.rollback()
        path.unlink(missing_ok=True)
        raise HTTPException(422, str(exc))
    dem.path, dem.crs, dem.bounds, dem.resolution_m, dem.status = rel, meta["crs"], meta["bounds"], meta["resolution_m"], "ready"
    audit(db, user, "dem.upload", "parcel", parcel.id, request, {"demId": dem.id, "resolutionM": meta["resolution_m"]})
    db.commit()
    forget_terrain(parcel.id)
    return dem_out(dem)


class DemFetchIn(BaseModel):
    demtype: str = OPENTOPOGRAPHY_DEFAULT_DEM


def _dem_fetch_job(db, job, parcel_id: str, dem_id: str, demtype: str) -> dict:
    dem = db.get(DemFile, dem_id)
    parcel = db.get(Parcel, parcel_id)
    if parcel is None or dem is None:
        raise JobError("La parcela ya no existe")
    try:
        progress(db, job, 0.1)
        content = dem_service.fetch_opentopography(bounds_of(parcel.geometry), demtype)
        progress(db, job, 0.7)
        rel, path = storage.path_for("dem", parcel.id, f"{dem.id}.tif")
        path.write_bytes(content)
        meta = dem_service.inspect_geotiff(path)
    except ExternalError as exc:
        dem.status, dem.error = "failed", str(exc)
        db.commit()
        raise JobError(str(exc))
    dem.path, dem.crs, dem.bounds, dem.resolution_m, dem.status = rel, meta["crs"], meta["bounds"], meta["resolution_m"], "ready"
    db.commit()
    forget_terrain(parcel.id)
    progress(db, job, 0.8)
    terrain_for(db, parcel)  # Precalcula pendientes y flujo y los guarda en result_layers.
    return {"dem": dem_out(dem)}


@router.post("/parcels/{parcel_id}/dem/fetch", status_code=202)
def fetch_dem(
    parcel_id: str,
    request: Request,
    body: DemFetchIn | None = None,
    user: User = Depends(require("data:fetch")),
    db: Session = Depends(get_db),
):
    """Descarga el DEM de OpenTopography (COP30 por defecto). Responde 202 con el trabajo (RF-02.1, RF-02.2)."""
    parcel = visible_parcel(db, user, parcel_id)
    body = body or DemFetchIn()
    if body.demtype not in dem_service.DEM_TYPES:
        raise HTTPException(422, f"demtype debe ser uno de {sorted(dem_service.DEM_TYPES)}")
    dem = DemFile(parcel_id=parcel.id, source="opentopography", dataset=body.demtype, status="pending", created_by=user.id,
                  acquired_on=date.today())
    db.add(dem)
    audit(db, user, "dem.fetch", "parcel", parcel.id, request, {"demtype": body.demtype})
    db.commit()
    job = submit(db, "dem.fetch", user.id, _dem_fetch_job, {"parcel_id": parcel.id, "dem_id": dem.id, "demtype": body.demtype})
    return {"jobId": job.id, "demId": dem.id, "job": job_out(job)}


# ---------------------------------------------------------------- análisis


@router.get("/parcels/{parcel_id}/channels")
def get_channels(
    parcel_id: str,
    minAreaHa: float | None = Query(default=None, gt=0),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Cauces naturales (tramos con orden de Strahler) y drenes sugeridos para vaciar depresiones (RF-05.6)."""
    _, t = _load(db, user, parcel_id)
    return analysis.channels(t, minAreaHa)


@router.get("/parcels/{parcel_id}/convergence")
def get_convergence(
    parcel_id: str,
    minAreaHa: float | None = Query(default=None, gt=0),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Zonas donde convergen rutas de escurrimiento (RF-05.7)."""
    _, t = _load(db, user, parcel_id)
    return analysis.convergence(t, minAreaHa)


@router.get("/parcels/{parcel_id}/concentration-points")
def get_concentration_points(
    parcel_id: str,
    minAreaHa: float | None = Query(default=None, gt=0),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Salidas de la parcela y depresiones donde se concentra el agua (RF-05.8)."""
    _, t = _load(db, user, parcel_id)
    return analysis.concentration_points(t, minAreaHa)


def _latest_runoff_m3(db: Session, parcel_id: str) -> float | None:
    sim = db.scalar(select(Simulation).where(Simulation.parcel_id == parcel_id).order_by(Simulation.created_at.desc()).limit(1))
    return sim.stats.get("volumeM3") if sim else None


@router.get("/parcels/{parcel_id}/neighbor-impact")
def get_neighbor_impact(
    parcel_id: str,
    searchM: float = Query(default=500, gt=0, le=5000),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Parcelas que reciben escurrimiento de esta y parcelas que le aportan (RF-08.9).

    Se proyecta un segmento aguas abajo desde cada salida y se busca qué parcela cruza. Las parcelas
    que el usuario no puede ver se informan sin nombre ni ID.
    """
    from shapely.geometry import LineString, shape

    parcel, t = _load(db, user, parcel_id)
    poly = shape(parcel.geometry)
    deg = searchM / 111000
    candidates = [
        p for p in db.scalars(select(Parcel).where(Parcel.id != parcel.id))
        if shape(p.geometry).distance(poly) <= deg
    ]

    def describe(p: Parcel) -> dict:
        return {"parcelId": p.id, "name": p.name} if can_see(user, p) else {"parcelId": None, "name": "Parcela de otro productor"}

    def receivers(src_terrain: dict, targets: list[Parcel]) -> list[tuple[dict, Parcel, LineString]]:
        hits = []
        for o in analysis.outlets(src_terrain):
            ray = LineString(analysis.downstream_ray(src_terrain, o))
            for target in targets:
                if ray.intersects(shape(target.geometry)):
                    hits.append((o, target, ray))
        return hits

    own_volume = _latest_runoff_m3(db, parcel.id)
    drains_to: dict[str, dict] = {}
    for o, target, _ in receivers(t, candidates):
        entry = drains_to.setdefault(target.id, {**describe(target), "outlets": [], "sharePct": 0.0})
        entry["outlets"].append(_pt(t, o))
        entry["sharePct"] = round(min(100.0, entry["sharePct"] + o["sharePct"]), 1)
    for entry in drains_to.values():
        entry["volumeM3"] = round(own_volume * entry["sharePct"] / 100, 1) if own_volume is not None else None

    receives_from = []
    for other in candidates:
        other_t = terrain_for(db, other)
        hits = receivers(other_t, [parcel])
        if not hits:
            continue
        share = round(min(100.0, sum(o["sharePct"] for o, _, _ in hits)), 1)
        vol = _latest_runoff_m3(db, other.id)
        receives_from.append(
            {
                **describe(other),
                "outlets": [_pt(other_t, o) for o, _, _ in hits],
                "sharePct": share,
                "volumeM3": round(vol * share / 100, 1) if vol is not None else None,
            }
        )
    return {
        "parcelId": parcel.id,
        "searchM": searchM,
        "drainsTo": list(drains_to.values()),
        "receivesFrom": receives_from,
        "note": "sharePct es el porcentaje del área de la parcela de origen que drena por esas salidas; "
        "volumeM3 usa la última simulación de la parcela de origen.",
    }


def _pt(t: dict, outlet: dict) -> dict:
    return {"coordinates": analysis.lnglat_of(t, outlet["cell"]), "contributingAreaHa": outlet["contributingAreaHa"]}


# ---------------------------------------------------------------- susceptibilidad con umbrales


def thresholds_for(db: Session, user: User, parcel_id: str | None) -> dict:
    """Umbrales de la parcela si existen; si no, los del usuario; si no, los de fábrica."""
    row = None
    if parcel_id:
        row = db.scalar(select(SusceptibilitySetting).where(SusceptibilitySetting.parcel_id == parcel_id))
    if row is None:
        row = db.scalar(
            select(SusceptibilitySetting).where(
                SusceptibilitySetting.user_id == user.id, SusceptibilitySetting.parcel_id.is_(None)
            )
        )
    return analysis.merge_thresholds(row.thresholds if row else None)


@router.get("/parcels/{parcel_id}/susceptibility")
def get_susceptibility(
    parcel_id: str,
    type: Literal["erosion", "flood"] = Query(...),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Susceptibilidad por celda con los umbrales configurables de pendiente, flujo y altura (RF-08.6)."""
    parcel, t = _load(db, user, parcel_id)
    thresholds = thresholds_for(db, user, parcel.id)
    levels = analysis.susceptibility(t, type, thresholds)
    return {
        "type": type,
        "thresholds": thresholds,
        "raster": {
            "variable": "susceptibility",
            "unit": "nivel",
            "url": signed_url(f"/parcels/{parcel_id}/susceptibility/image.png", {"type": type, "u": user.id}),
            "bounds": t["bounds"],
            "min": 1,
            "max": 3,
        },
        "stats": risk_stats(levels, parcel.area_m2 / 10000, t["mask"]),
        "source": source_out(t),
    }


@router.get("/parcels/{parcel_id}/susceptibility/image.png", dependencies=[Depends(verify_signed)])
def get_susceptibility_image(
    parcel_id: str,
    type: Literal["erosion", "flood"] = Query(...),
    u: str = Query(...),
    db: Session = Depends(get_db),
):
    parcel = db.get(Parcel, parcel_id)
    owner = db.get(User, u)
    if parcel is None or owner is None:
        raise HTTPException(404, "Parcela no encontrada")
    t = terrain_for(db, parcel)
    levels = analysis.susceptibility(t, type, thresholds_for(db, owner, parcel.id))
    return Response(content=risk_png(levels, t["mask"]), media_type="image/png")
