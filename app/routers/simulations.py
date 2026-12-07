from datetime import date, datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..access import visible_parcel
from ..audit import audit
from ..db import get_db
from ..models import DemFile, Parcel, PlotHistory, RainEvent, RainStation, Simulation, User, aware, iso, new_id
from ..routers.inputs import get_inputs
from ..security import current_user, require, signed_url, verify_signed
from ..services.analysis import channels
from ..services.hydrology import scs_runoff, simulate
from ..services.rain_store import daily_records, haversine_km
from ..services.rainfall import completeness
from ..services.raster import continuous_png, risk_png
from ..services.risk import risk_levels, risk_stats, runoff_grid
from ..services.terrain import terrain_for

router = APIRouter()


class RunIn(BaseModel):
    intensityMmH: float | None = Field(default=None, gt=0, le=500)
    durationMin: float | None = Field(default=None, gt=0, le=10080)
    rainEventId: str | None = Field(default=None, description="Usar la intensidad y duración de un evento registrado")

    @model_validator(mode="after")
    def _need_rain(self):
        if self.rainEventId is None and (self.intensityMmH is None or self.durationMin is None):
            raise ValueError("Indica intensityMmH y durationMin, o rainEventId")
        return self


class ScenarioIn(BaseModel):
    label: str = Field(min_length=1, max_length=60)
    intensityMmH: float = Field(gt=0, le=500)
    durationMin: float = Field(gt=0, le=10080)


class CompareIn(BaseModel):
    scenarios: list[ScenarioIn] = Field(min_length=1, max_length=10)


def sim_out(s: Simulation) -> dict:
    return {
        "id": s.id,
        "parcelId": s.parcel_id,
        "createdAt": iso(s.created_at),
        "params": s.params,
        "stats": s.stats,
        "hyetograph": s.hyetograph,
    }


def _cn(db: Session, parcel_id: str) -> float:
    return get_inputs(db, parcel_id)["landCover"]["cn"]


def _sim_with_parcel(db: Session, user: User, simulation_id: str) -> tuple[Simulation, Parcel]:
    sim = db.get(Simulation, simulation_id)
    if sim is None:
        raise HTTPException(404, "Simulación no encontrada")
    return sim, visible_parcel(db, user, sim.parcel_id)


@router.post("/parcels/{parcel_id}/simulations", status_code=201)
def run_simulation(
    parcel_id: str,
    body: RunIn,
    request: Request,
    user: User = Depends(require("simulate")),
    db: Session = Depends(get_db),
):
    parcel = visible_parcel(db, user, parcel_id)
    intensity, duration, event = body.intensityMmH, body.durationMin, None
    if body.rainEventId:
        event = db.get(RainEvent, body.rainEventId)
        if event is None or (event.parcel_id and event.parcel_id != parcel.id):
            raise HTTPException(404, "Evento de lluvia no encontrado")
        if event.total_mm <= 0:
            raise HTTPException(422, "El evento no tiene lluvia")
        intensity, duration = event.intensity_mm_h, event.duration_min
    inputs = get_inputs(db, parcel.id)
    result = simulate(parcel.area_m2, inputs["landCover"]["cn"], intensity, duration)
    # Procedencia de cada entrada (measured / estimated) para que el front y los reportes la muestren.
    result["params"]["inputSources"] = {k: v.get("source") for k, v in inputs.items()}
    result["params"]["hydroGroup"] = inputs["soil"]["hydroGroup"]
    if event is not None:
        result["params"]["rainEventId"] = event.id
        result["params"]["rainSource"] = event.source
    sim = Simulation(
        id=new_id(),
        parcel_id=parcel.id,
        params=result["params"],
        stats=result["stats"],
        hyetograph=result["hyetograph"],
        created_by=user.id,
    )
    db.add(sim)
    audit(db, user, "simulation.run", "simulation", sim.id, request, {"parcelId": parcel.id})
    db.commit()
    db.refresh(sim)
    return sim_out(sim)


@router.get("/parcels/{parcel_id}/simulations")
def list_simulations(parcel_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    parcel = visible_parcel(db, user, parcel_id)
    query = select(Simulation).where(Simulation.parcel_id == parcel.id).order_by(Simulation.created_at.desc())
    return [sim_out(s) for s in db.scalars(query)]


@router.post("/parcels/{parcel_id}/scenarios/compare")
def compare_scenarios(
    parcel_id: str,
    body: CompareIn,
    user: User = Depends(require("simulate")),
    db: Session = Depends(get_db),
):
    parcel = visible_parcel(db, user, parcel_id)
    cn = _cn(db, parcel.id)
    results = []
    for sc in body.scenarios:
        r = simulate(parcel.area_m2, cn, sc.intensityMmH, sc.durationMin)
        results.append({"label": sc.label, "params": r["params"], "stats": r["stats"]})
    return results


@router.get("/simulations/{simulation_id}")
def get_simulation(simulation_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    sim, _ = _sim_with_parcel(db, user, simulation_id)
    return sim_out(sim)


def _runoff_terrain(db: Session, simulation_id: str, user: User):
    sim, parcel = _sim_with_parcel(db, user, simulation_id)
    return sim, parcel, terrain_for(db, parcel)


@router.get("/simulations/{simulation_id}/rasters/runoff")
def get_runoff_info(simulation_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    sim, _, t = _runoff_terrain(db, simulation_id, user)
    grid = runoff_grid(t, sim.stats["runoffMm"])[t["mask"]]
    return {
        "variable": "runoff",
        "unit": "mm",
        "url": signed_url(f"/simulations/{simulation_id}/rasters/runoff/image.png"),
        "bounds": t["bounds"],
        "min": round(float(grid.min()), 2),
        "max": round(float(grid.max()), 2),
    }


def _sim_terrain_public(db: Session, simulation_id: str):
    sim = db.get(Simulation, simulation_id)
    if sim is None:
        raise HTTPException(404, "Simulación no encontrada")
    parcel = db.get(Parcel, sim.parcel_id)
    return sim, terrain_for(db, parcel)


@router.get("/simulations/{simulation_id}/rasters/runoff/image.png", dependencies=[Depends(verify_signed)])
def get_runoff_image(simulation_id: str, db: Session = Depends(get_db)):
    sim, t = _sim_terrain_public(db, simulation_id)
    grid = runoff_grid(t, sim.stats["runoffMm"])
    inside = grid[t["mask"]]
    return Response(content=continuous_png(grid, float(inside.min()), float(inside.max()), t["mask"]), media_type="image/png")


def _risk_params(
    type: Literal["flood", "erosion"] = Query(...),
    medium: float = Query(..., ge=0, le=1),
    high: float = Query(..., ge=0, le=1),
):
    if medium > high:
        raise HTTPException(422, "El umbral medio no puede ser mayor que el alto")
    return type, medium, high


@router.get("/simulations/{simulation_id}/risk")
def get_risk(
    simulation_id: str,
    params=Depends(_risk_params),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    kind, medium, high = params
    sim, parcel, t = _runoff_terrain(db, simulation_id, user)
    levels = risk_levels(t, kind, medium, high)
    area_ha = parcel.area_m2 / 10000
    return {
        "raster": {
            "variable": "risk",
            "unit": "nivel",
            "url": signed_url(f"/simulations/{simulation_id}/risk/image.png", {"type": kind, "medium": medium, "high": high}),
            "bounds": t["bounds"],
            "min": 1,
            "max": 3,
        },
        "stats": risk_stats(levels, area_ha, t["mask"]),
    }


@router.get("/simulations/{simulation_id}/risk/image.png", dependencies=[Depends(verify_signed)])
def get_risk_image(simulation_id: str, params=Depends(_risk_params), db: Session = Depends(get_db)):
    kind, medium, high = params
    _, t = _sim_terrain_public(db, simulation_id)
    levels = risk_levels(t, kind, medium, high)
    return Response(content=risk_png(levels, t["mask"]), media_type="image/png")


# ---------------------------------------------------------------- comparación de periodos (RF-09.6, RF-09.9)


def _cn_at(db: Session, parcel_id: str, moment: datetime, current_cn: float) -> tuple[float, str]:
    """CN vigente en una fecha según el historial de cambios de cobertura."""
    row = db.scalar(
        select(PlotHistory)
        .where(PlotHistory.parcel_id == parcel_id, PlotHistory.change == "input:landCover", PlotHistory.created_at <= moment)
        .order_by(PlotHistory.created_at.desc())
        .limit(1)
    )
    if row and row.after and "cn" in row.after:
        return float(row.after["cn"]), "history"
    return float(current_cn), "current"


def _dem_at(db: Session, parcel_id: str, day: date) -> DemFile | None:
    dems = list(db.scalars(select(DemFile).where(DemFile.parcel_id == parcel_id, DemFile.status == "ready")))
    dated = [d for d in dems if d.acquired_on and d.acquired_on <= day]
    if dated:
        return max(dated, key=lambda d: (d.acquired_on, aware(d.created_at)))
    return max(dems, key=lambda d: aware(d.created_at)) if dems else None


@router.get("/parcels/{parcel_id}/compare-periods")
def compare_periods(
    parcel_id: str,
    aStart: date,
    aEnd: date,
    bStart: date,
    bEnd: date,
    stationId: str | None = None,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Compara dos periodos agrícolas: lluvia diaria, escurrimiento SCS-CN con el CN vigente en cada
    periodo y cambios en las rutas de flujo si el DEM cambió entre periodos."""
    parcel = visible_parcel(db, user, parcel_id)
    if aEnd < aStart or bEnd < bStart:
        raise HTTPException(422, "Cada periodo debe terminar después de empezar")
    rain_origin = _rain_origin(db, parcel, stationId)
    current_cn = _cn(db, parcel.id)
    periods = {}
    stream_sets = {}
    for label, start, end in (("a", aStart, aEnd), ("b", bStart, bEnd)):
        records = daily_records(db, start=start, end=end, **rain_origin["filter"])
        end_moment = datetime(end.year, end.month, end.day, 23, 59, 59, tzinfo=timezone.utc)
        cn, cn_origin = _cn_at(db, parcel.id, end_moment, current_cn)
        runoff = sum(scs_runoff(mm, cn) for _, mm in records)
        rain = sum(mm for _, mm in records)
        dem = _dem_at(db, parcel.id, end)
        t = terrain_for(db, parcel, dem)
        streams = {
            tuple(c) for f in channels(t)["features"] if f["properties"]["kind"] == "natural" for c in f["geometry"]["coordinates"]
        }
        stream_sets[label] = (dem.id if dem else None, streams)
        periods[label] = {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "rainMm": round(rain, 1),
            "rainyDays": sum(1 for _, mm in records if mm >= 1),
            "maxDailyMm": round(max((mm for _, mm in records), default=0.0), 1),
            "completenessPct": completeness([d for d, _ in records], start, end),
            "cn": cn,
            "cnOrigin": cn_origin,
            "runoffMm": round(runoff, 1),
            "volumeM3": round(runoff / 1000 * parcel.area_m2, 1),
            "demId": dem.id if dem else None,
        }
    (dem_a, sa), (dem_b, sb) = stream_sets["a"], stream_sets["b"]
    overlap = round(len(sa & sb) / len(sa | sb), 3) if (sa | sb) else 1.0

    def pct(a: float, b: float):
        return round(100 * (b - a) / a, 1) if a else None

    return {
        "parcelId": parcel.id,
        "rainOrigin": rain_origin["describe"],
        "periodA": periods["a"],
        "periodB": periods["b"],
        "changes": {
            "rainPct": pct(periods["a"]["rainMm"], periods["b"]["rainMm"]),
            "runoffPct": pct(periods["a"]["runoffMm"], periods["b"]["runoffMm"]),
            "cnDelta": round(periods["b"]["cn"] - periods["a"]["cn"], 1),
            "sameDem": dem_a == dem_b,
            "flowRouteOverlap": overlap,
        },
        "note": "flowRouteOverlap es la similitud (Jaccard) entre los vértices de los cauces de cada periodo; 1 = sin cambios.",
    }


def _rain_origin(db: Session, parcel: Parcel, station_id: str | None) -> dict:
    if station_id:
        station = db.get(RainStation, station_id)
        if station is None:
            raise HTTPException(404, "Estación no encontrada")
        return {"filter": {"station_id": station.id}, "describe": {"stationId": station.id, "name": station.name}}
    if db.scalar(select(RainEvent.id).where(RainEvent.parcel_id == parcel.id).limit(1)):
        return {"filter": {"parcel_id": parcel.id}, "describe": {"parcelId": parcel.id, "provider": "serie de la parcela"}}
    from ..services.geo import representative_points

    (lng, lat), *_ = representative_points(parcel.geometry, max_points=1)
    stations = [s for s in db.scalars(select(RainStation)) if db.scalar(select(RainEvent.id).where(RainEvent.station_id == s.id).limit(1))]
    if not stations:
        raise HTTPException(409, "No hay series de lluvia: usa POST /parcels/{id}/rainfall/fetch o importa eventos.")
    station = min(stations, key=lambda s: haversine_km(lng, lat, s.lng, s.lat))
    return {
        "filter": {"station_id": station.id},
        "describe": {"stationId": station.id, "name": station.name, "distanceKm": round(haversine_km(lng, lat, station.lng, station.lat), 2)},
    }
