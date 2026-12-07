from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..access import visible_parcel
from ..audit import audit, record_history
from ..db import get_db
from ..jobs import JobError, job_out, progress, submit
from ..models import LandCoverResult, Parcel, ParcelInput, RainStation, SoilProfile, User, iso
from ..security import current_user, require
from ..services import land_cover, rainfall, soil
from ..services.external import ExternalError, cached
from ..services.geo import representative_points
from ..services.rain_store import daily_records, haversine_km, station_out, store_daily
from ..services.sources import attribution

router = APIRouter()

Source = Literal["measured", "estimated"]
Provider = Literal["soilgrids", "worldcover", "nasa_power", "smn", "manual"]
SOIL_TEXTURES = Literal["Arenoso", "Franco arenoso", "Franco", "Franco arcilloso", "Arcilloso"]


class SoilIn(BaseModel):
    texture: SOIL_TEXTURES
    hydroGroup: Literal["A", "B", "C", "D"]
    infiltrationMmH: float = Field(ge=0, le=500)
    source: Source
    provider: Provider | None = Field(default=None, description="Fuente externa de la que salió el valor, si aplica")


class LandCoverIn(BaseModel):
    type: str = Field(min_length=1, max_length=80)
    cn: int = Field(ge=30, le=100)
    source: Source
    provider: Provider | None = Field(default=None, description="Fuente externa de la que salió el valor, si aplica")


class RainfallIn(BaseModel):
    totalMm: float = Field(ge=0, le=2000)
    durationMin: float = Field(gt=0, le=10080)
    returnPeriodYears: int = Field(ge=1, le=1000)
    source: Source
    provider: Provider | None = Field(default=None, description="Fuente externa de la que salió el valor, si aplica")


DEFAULTS = {
    "soil": {"texture": "Franco", "hydroGroup": "B", "infiltrationMmH": 15, "source": "estimated"},
    "landCover": {"type": "Cultivo en hileras", "cn": 81, "source": "estimated"},
    "rainfall": {"totalMm": 60, "durationMin": 120, "returnPeriodYears": 10, "source": "estimated"},
}
MODELS = {"soil": SoilIn, "landCover": LandCoverIn, "rainfall": RainfallIn}


def get_inputs(db: Session, parcel_id: str) -> dict:
    """Entradas de la parcela con valores por defecto para lo que aún no se ha guardado."""
    stored = {r.section: r.data for r in db.scalars(select(ParcelInput).where(ParcelInput.parcel_id == parcel_id))}
    return {section: {**DEFAULTS[section], **stored.get(section, {})} for section in DEFAULTS}


def save_input(db: Session, parcel_id: str, section: str, data: dict, user: User | None) -> dict:
    """Valida y guarda una sección, registrando el antes y después en el historial."""
    data = MODELS[section](**{k: data[k] for k in MODELS[section].model_fields if k in data}).model_dump(exclude_none=True)
    row = db.get(ParcelInput, (parcel_id, section))
    before = dict(row.data) if row else None
    if row:
        row.data = data
    else:
        db.add(ParcelInput(parcel_id=parcel_id, section=section, data=data))
    record_history(db, parcel_id, f"input:{section}", before, data, user)
    return data


def _make_get(section: str):
    def handler(parcel_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
        visible_parcel(db, user, parcel_id)
        return get_inputs(db, parcel_id)[section]

    return handler


def _make_put(section: str):
    model = MODELS[section]

    def handler(
        parcel_id: str,
        body: model,
        request: Request,
        user: User = Depends(require("inputs:write")),
        db: Session = Depends(get_db),
    ):
        visible_parcel(db, user, parcel_id)
        data = save_input(db, parcel_id, section, body.model_dump(exclude_none=True), user)
        audit(db, user, f"input.{section}.update", "parcel", parcel_id, request)
        db.commit()
        return data

    return handler


for section, path in (("soil", "soil"), ("landCover", "land-cover"), ("rainfall", "rainfall")):
    router.add_api_route(f"/parcels/{{parcel_id}}/{path}", _make_get(section), methods=["GET"])
    router.add_api_route(f"/parcels/{{parcel_id}}/{path}", _make_put(section), methods=["PUT"])


# ---------------------------------------------------------------- suelo (SoilGrids)


class FetchIn(BaseModel):
    apply: bool = Field(default=False, description="Guardar la sugerencia como entrada de la parcela (marcada estimated)")


def _soil_cell_key(lng: float, lat: float) -> str:
    # Celda de ~250 m, la resolución de SoilGrids.
    return f"soilgrids:{round(lng / 0.0025) * 0.0025:.4f}:{round(lat / 0.0025) * 0.0025:.4f}"


@router.post("/parcels/{parcel_id}/soil/fetch")
def fetch_soil(
    parcel_id: str,
    request: Request,
    body: FetchIn | None = None,
    user: User = Depends(require("data:fetch")),
    db: Session = Depends(get_db),
):
    """Sugiere textura, grupo hidrológico e infiltración desde SoilGrids (RF-03.1 a RF-03.4)."""
    parcel = visible_parcel(db, user, parcel_id)
    body = body or FetchIn()
    samples, points, from_cache = [], [], True
    try:
        for lng, lat in representative_points(parcel.geometry):
            layers, hit = cached(db, _soil_cell_key(lng, lat), "soilgrids", lambda: soil.query_point(lng, lat))
            samples.append(layers)
            points.append([round(lng, 6), round(lat, 6)])
            from_cache = from_cache and hit
        suggestion = soil.suggestion_from_layers(samples)
    except ExternalError as exc:
        raise HTTPException(502, str(exc))
    profile = SoilProfile(
        parcel_id=parcel.id,
        provider="soilgrids",
        status="confirmed" if body.apply else "suggested",
        lng=points[0][0],
        lat=points[0][1],
        layers={"samples": samples, "points": points},
        suggestion=suggestion,
    )
    db.add(profile)
    if body.apply:
        save_input(db, parcel.id, "soil", suggestion, user)
    audit(db, user, "soil.fetch", "parcel", parcel.id, request, {"applied": body.apply, "points": len(points)})
    db.commit()
    return {
        "id": profile.id,
        "status": profile.status,
        "suggestion": suggestion,
        "samplePoints": points,
        "layers": samples[0],
        "cached": from_cache,
        "attribution": [attribution("soilgrids"), attribution("nrcs")],
    }


@router.get("/parcels/{parcel_id}/soil/profiles")
def list_soil_profiles(parcel_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    visible_parcel(db, user, parcel_id)
    rows = db.scalars(select(SoilProfile).where(SoilProfile.parcel_id == parcel_id).order_by(SoilProfile.fetched_at.desc()))
    return [
        {"id": p.id, "provider": p.provider, "status": p.status, "suggestion": p.suggestion, "fetchedAt": iso(p.fetched_at)}
        for p in rows
    ]


# ---------------------------------------------------------------- cobertura (WorldCover)


@router.get("/land-cover/catalog")
def land_cover_catalog(user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Tabla clase-CN por grupo hidrológico (reemplaza la tabla fija del front)."""
    return [
        {
            "code": e.code,
            "name": e.name,
            "worldcoverClass": e.worldcover_class,
            "cn": {"A": e.cn_a, "B": e.cn_b, "C": e.cn_c, "D": e.cn_d},
            "reference": e.reference,
        }
        for e in land_cover.catalog(db)
    ]


def _land_cover_job(db, job, parcel_id: str, apply: bool, user_id: str) -> dict:
    parcel = db.get(Parcel, parcel_id)
    if parcel is None:
        raise JobError("La parcela ya no existe")
    hydro_group = get_inputs(db, parcel_id)["soil"]["hydroGroup"]
    progress(db, job, 0.1)
    try:
        counts = land_cover.worldcover_counts(parcel.geometry)
        progress(db, job, 0.8)
        result = land_cover.weighted_cn(db, counts, hydro_group)
    except ExternalError as exc:
        raise JobError(str(exc))
    row = LandCoverResult(parcel_id=parcel_id, provider="worldcover", classes=result["classes"], suggestion=result["suggestion"])
    db.add(row)
    if apply:
        save_input(db, parcel_id, "landCover", result["suggestion"], db.get(User, user_id))
    db.commit()
    return {**result, "id": row.id, "applied": apply, "attribution": [attribution("worldcover"), attribution("nrcs")]}


@router.post("/parcels/{parcel_id}/land-cover/fetch", status_code=202)
def fetch_land_cover(
    parcel_id: str,
    request: Request,
    body: FetchIn | None = None,
    user: User = Depends(require("data:fetch")),
    db: Session = Depends(get_db),
):
    """Sugiere cobertura y CN desde ESA WorldCover (RF-03.5 a RF-03.7). Responde 202 con el trabajo."""
    parcel = visible_parcel(db, user, parcel_id)
    body = body or FetchIn()
    audit(db, user, "land_cover.fetch", "parcel", parcel.id, request)
    db.commit()
    job = submit(db, "land_cover.fetch", user.id, _land_cover_job, {"parcel_id": parcel.id, "apply": body.apply, "user_id": user.id})
    return {"jobId": job.id, "job": job_out(job)}


# ---------------------------------------------------------------- precipitación (NASA POWER / SMN)


class RainfallFetchIn(BaseModel):
    source: Literal["nasa_power", "smn"] = "nasa_power"
    stationCode: int | None = Field(default=None, description="Clave SMN; si falta se usa la estación sincronizada más cercana")
    start: date | None = None
    end: date | None = None
    returnPeriodYears: int = Field(default=10, ge=2, le=1000)
    apply: bool = False


def _rainfall_job(db, job, parcel_id: str, user_id: str, **opts) -> dict:
    parcel = db.get(Parcel, parcel_id)
    if parcel is None:
        raise JobError("La parcela ya no existe")
    (lng, lat), *_ = representative_points(parcel.geometry, max_points=1)
    today = date.today()
    start = date.fromisoformat(opts["start"]) if opts.get("start") else date(today.year - 30, 1, 1)
    end = date.fromisoformat(opts["end"]) if opts.get("end") else date(today.year - 1, 12, 31)
    if end < start:
        raise JobError("La fecha final es anterior a la inicial")
    progress(db, job, 0.1)
    try:
        if opts["source"] == "nasa_power":
            records = rainfall.nasa_power_daily(lng, lat, start, end)
            n = store_daily(db, records, source="estimated", provider="nasa_power", parcel_id=parcel_id)
            origin = {"provider": "nasa_power", "lng": round(lng, 4), "lat": round(lat, 4), "kind": "estimated"}
        else:
            station = _smn_station(db, opts.get("stationCode"), lng, lat)
            progress(db, job, 0.3)
            if opts.get("stationCode") or not daily_records(db, station_id=station.id, start=start, end=end):
                data = rainfall.smn_daily(int(station.code))
                store_daily(db, data["records"], source="measured", provider="smn", station_id=station.id)
            records = daily_records(db, station_id=station.id, start=start, end=end)
            n = len(records)
            origin = {
                "provider": "smn",
                "station": station_out(db, station, haversine_km(lng, lat, station.lng, station.lat)),
                "kind": "measured",
            }
        db.commit()
        progress(db, job, 0.7)
        design = rainfall.design_rainfall(records, opts["returnPeriodYears"])
    except ExternalError as exc:
        db.commit()
        raise JobError(str(exc))
    suggestion = {
        "totalMm": design["totalMm"],
        "durationMin": design["durationMin"],
        "returnPeriodYears": design["returnPeriodYears"],
        "source": "measured" if opts["source"] == "smn" else "estimated",
        "provider": opts["source"],
    }
    if opts.get("apply"):
        save_input(db, parcel_id, "rainfall", suggestion, db.get(User, user_id))
        db.commit()
    days = [d for d, _ in records]
    return {
        "suggestion": suggestion,
        "design": design,
        "origin": origin,
        "period": {"start": start.isoformat(), "end": end.isoformat()},
        "daysImported": n,
        "completenessPct": rainfall.completeness(days, start, end),
        "applied": bool(opts.get("apply")),
        "attribution": [attribution(opts["source"])],
    }


def _smn_station(db: Session, code: int | None, lng: float, lat: float) -> RainStation:
    if code is not None:
        station = db.scalar(select(RainStation).where(RainStation.source == "smn", RainStation.code == str(code)))
        if station is None:
            data = rainfall.smn_daily(code)
            st = data["station"]
            station = RainStation(
                source="smn", code=str(code), name=st["name"] or str(code), state=st["state"],
                lng=st["lng"], lat=st["lat"], elevation_m=st["elevation_m"],
                active=(st.get("situation") or "").upper().startswith("OPERANDO"),
            )
            db.add(station)
            db.flush()
        return station
    stations = list(db.scalars(select(RainStation).where(RainStation.source == "smn", RainStation.active.is_(True))))
    if not stations:
        raise ExternalError("No hay estaciones SMN sincronizadas. Indica stationCode o usa POST /rain-stations/sync.")
    return min(stations, key=lambda s: haversine_km(lng, lat, s.lng, s.lat))


@router.post("/parcels/{parcel_id}/rainfall/fetch", status_code=202)
def fetch_rainfall(
    parcel_id: str,
    request: Request,
    body: RainfallFetchIn | None = None,
    user: User = Depends(require("data:fetch")),
    db: Session = Depends(get_db),
):
    """Importa la serie diaria (NASA POWER o SMN) y sugiere la lluvia de diseño (RF-04.1, RF-04.5)."""
    parcel = visible_parcel(db, user, parcel_id)
    body = body or RainfallFetchIn()
    audit(db, user, "rainfall.fetch", "parcel", parcel.id, request, {"source": body.source})
    db.commit()
    params = {"parcel_id": parcel.id, "user_id": user.id, **body.model_dump(mode="json")}
    job = submit(db, "rainfall.fetch", user.id, _rainfall_job, params)
    return {"jobId": job.id, "job": job_out(job)}
