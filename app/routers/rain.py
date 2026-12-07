"""Estaciones, eventos y series de lluvia (RF-04)."""

from datetime import date, datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..access import read_upload, visible_parcel
from ..audit import audit
from ..db import get_db
from ..jobs import JobError, job_out, progress, submit
from ..models import RainEvent, RainStation, User, aware
from ..security import current_user, require
from ..services import rainfall
from ..services.external import ExternalError
from ..services.importers import read_table
from ..services.rain_store import aggregate, event_out, haversine_km, station_out, store_daily
from ..services.rainfall import day_bounds

router = APIRouter()


# ---------------------------------------------------------------- estaciones


class StationIn(BaseModel):
    code: str = Field(min_length=1, max_length=40)
    name: str = Field(min_length=1, max_length=160)
    lng: float = Field(ge=-180, le=180)
    lat: float = Field(ge=-90, le=90)
    elevationM: float | None = None
    state: str | None = None
    source: Literal["manual", "smn", "other"] = "manual"
    active: bool = True


@router.get("/rain-stations")
def list_stations(
    lng: float | None = Query(default=None, ge=-180, le=180),
    lat: float | None = Query(default=None, ge=-90, le=90),
    maxKm: float | None = Query(default=None, gt=0),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Estaciones con su completitud. Con lng/lat se ordenan por distancia."""
    stations = list(db.scalars(select(RainStation).order_by(RainStation.name)))
    if lng is not None and lat is not None:
        with_d = sorted(((s, haversine_km(lng, lat, s.lng, s.lat)) for s in stations), key=lambda x: x[1])
        return [station_out(db, s, d) for s, d in with_d if maxKm is None or d <= maxKm]
    return [station_out(db, s) for s in stations]


@router.post("/rain-stations", status_code=201)
def create_station(body: StationIn, request: Request, user: User = Depends(require("rain:write")), db: Session = Depends(get_db)):
    if db.scalar(select(RainStation).where(RainStation.source == body.source, RainStation.code == body.code)):
        raise HTTPException(409, "Ya existe una estación con esa clave y fuente")
    s = RainStation(source=body.source, code=body.code, name=body.name, state=body.state, lng=body.lng, lat=body.lat,
                    elevation_m=body.elevationM, active=body.active)
    db.add(s)
    audit(db, user, "rain_station.create", "rain_station", s.id, request)
    db.commit()
    return station_out(db, s)


class SyncIn(BaseModel):
    codes: list[int] = Field(min_length=1, max_length=50, description="Claves SMN, por ejemplo 7202")


def _sync_job(db, job, codes: list[int]) -> dict:
    synced, failed = [], []
    for i, code in enumerate(codes):
        try:
            data = rainfall.smn_daily(code)
        except ExternalError as exc:
            failed.append({"code": code, "message": str(exc)})
            continue
        st = data["station"]
        station = db.scalar(select(RainStation).where(RainStation.source == "smn", RainStation.code == str(code)))
        if station is None:
            station = RainStation(source="smn", code=str(code))
            db.add(station)
        station.name, station.state = st["name"] or str(code), st["state"]
        station.lng, station.lat, station.elevation_m = st["lng"], st["lat"], st["elevation_m"]
        station.active = (st.get("situation") or "OPERANDO").upper().startswith("OPERANDO")
        db.flush()
        n = store_daily(db, data["records"], source="measured", provider="smn", station_id=station.id)
        db.commit()
        synced.append({**station_out(db, station), "daysImported": n})
        progress(db, job, (i + 1) / len(codes))
    if not synced:
        raise JobError("; ".join(f"{f['code']}: {f['message']}" for f in failed) or "Sin estaciones")
    return {"synced": synced, "failed": failed}


@router.post("/rain-stations/sync", status_code=202)
def sync_stations(body: SyncIn, request: Request, user: User = Depends(require("rain:write")), db: Session = Depends(get_db)):
    """Descarga del SMN (CONAGUA) la ficha y el registro diario histórico de cada estación."""
    audit(db, user, "rain_station.sync", "rain_station", None, request, {"codes": body.codes})
    db.commit()
    job = submit(db, "rain_station.sync", user.id, _sync_job, {"codes": body.codes})
    return {"jobId": job.id, "job": job_out(job)}


# ---------------------------------------------------------------- eventos


class EventIn(BaseModel):
    stationId: str | None = None
    parcelId: str | None = None
    start: datetime
    end: datetime
    totalMm: float = Field(ge=0, le=2000)
    source: Literal["measured", "estimated"] = "measured"

    @model_validator(mode="after")
    def _check(self):
        if not self.stationId and not self.parcelId:
            raise ValueError("Indica stationId o parcelId")
        if aware(self.end) <= aware(self.start):
            raise ValueError("El fin debe ser posterior al inicio")
        return self


def _make_event(start: datetime, end: datetime, mm: float, **kw) -> RainEvent:
    start, end = aware(start), aware(end)
    minutes = (end - start).total_seconds() / 60
    return RainEvent(start_at=start, end_at=end, total_mm=round(mm, 2), duration_min=round(minutes, 2),
                     intensity_mm_h=round(mm / (minutes / 60), 3), **kw)


def _check_owner(db: Session, user: User, station_id: str | None, parcel_id: str | None) -> None:
    if station_id and db.get(RainStation, station_id) is None:
        raise HTTPException(404, "Estación no encontrada")
    if parcel_id:
        visible_parcel(db, user, parcel_id)


@router.get("/rain-events")
def list_events(
    stationId: str | None = None,
    parcelId: str | None = None,
    start: date | None = Query(default=None, alias="from"),
    end: date | None = Query(default=None, alias="to"),
    minMm: float = Query(default=0, ge=0),
    limit: int = Query(default=500, ge=1, le=10000),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    q = select(RainEvent)
    if stationId:
        q = q.where(RainEvent.station_id == stationId)
    if parcelId:
        visible_parcel(db, user, parcelId)
        q = q.where(RainEvent.parcel_id == parcelId)
    if start:
        q = q.where(RainEvent.start_at >= day_bounds(start)[0])
    if end:
        q = q.where(RainEvent.start_at < day_bounds(end)[1])
    if minMm:
        q = q.where(RainEvent.total_mm >= minMm)
    return [event_out(e) for e in db.scalars(q.order_by(RainEvent.start_at).limit(limit))]


@router.post("/rain-events", status_code=201)
def create_event(body: EventIn, request: Request, user: User = Depends(require("rain:write")), db: Session = Depends(get_db)):
    """Evento con inicio, fin y lámina; calcula duración (min) e intensidad (mm/h) (RF-04.1 a RF-04.4)."""
    _check_owner(db, user, body.stationId, body.parcelId)
    e = _make_event(body.start, body.end, body.totalMm, station_id=body.stationId, parcel_id=body.parcelId,
                    source=body.source, provider="manual")
    db.add(e)
    audit(db, user, "rain_event.create", "rain_event", e.id, request)
    db.commit()
    return event_out(e)


def _parse_dt(value, field: str) -> datetime:
    if isinstance(value, datetime):
        return aware(value)
    if isinstance(value, date):
        return day_bounds(value)[0]
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{field} vacío")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%d/%m/%Y %H:%M", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    try:
        return aware(datetime.fromisoformat(text))
    except ValueError:
        raise ValueError(f"{field} con formato de fecha no reconocido: {text}")


@router.post("/rain-events/import")
async def import_events(
    request: Request,
    file: UploadFile = File(...),
    stationId: str | None = Form(default=None),
    parcelId: str | None = Form(default=None),
    source: Literal["measured", "estimated"] = Form(default="measured"),
    dryRun: bool = Form(default=False),
    user: User = Depends(require("rain:write")),
    db: Session = Depends(get_db),
):
    """Importa eventos desde CSV o Excel con validación por fila (RF-04.8, RF-04.11).

    Columnas: `start`, `end`, `mm` (eventos) o `date`, `mm` (diario). Opcional `station_code` para
    asignar cada fila a una estación existente. Las filas con error no se importan y se reportan.
    """
    _check_owner(db, user, stationId, parcelId)
    rows = read_table(file.filename or "x.csv", await read_upload(file))
    alias = {"inicio": "start", "fin": "end", "fecha": "date", "precip": "mm", "precipitacion": "mm", "lluvia": "mm",
             "total_mm": "mm", "estacion": "station_code", "clave": "station_code"}
    stations = {s.code: s.id for s in db.scalars(select(RainStation))}
    valid, errors, seen = [], [], set()
    for i, raw in enumerate(rows, start=2):
        r = {alias.get(str(k).strip().lower(), str(k).strip().lower()): v for k, v in raw.items()}
        try:
            sid = stationId
            if r.get("station_code") not in (None, ""):
                code = str(r["station_code"]).strip().removesuffix(".0")
                sid = stations.get(code)
                if sid is None:
                    raise ValueError(f"Estación {code} no registrada")
            if not sid and not parcelId:
                raise ValueError("Sin estación ni parcela")
            if r.get("date") not in (None, "") and r.get("start") in (None, ""):
                start = _parse_dt(r["date"], "date")
                end = day_bounds(start.date())[1]
            else:
                start, end = _parse_dt(r.get("start"), "start"), _parse_dt(r.get("end"), "end")
            if end <= start:
                raise ValueError("El fin debe ser posterior al inicio")
            mm = float(str(r.get("mm", "")).replace(",", "."))
            if not 0 <= mm <= 2000:
                raise ValueError("mm fuera de rango (0 a 2000)")
            key = (sid, parcelId, start)
            if key in seen:
                raise ValueError("Fila duplicada (misma estación/parcela e inicio)")
            seen.add(key)
        except (ValueError, TypeError) as exc:
            errors.append({"row": i, "message": str(exc)})
            continue
        valid.append(_make_event(start, end, mm, station_id=sid, parcel_id=None if sid else parcelId,
                                 source=source, provider="import"))
    if not dryRun:
        db.add_all(valid)
        audit(db, user, "rain_event.import", "rain_event", None, request,
              {"file": file.filename, "imported": len(valid), "errors": len(errors)})
        db.commit()
    return {"imported": 0 if dryRun else len(valid), "valid": len(valid), "errors": errors, "dryRun": dryRun}


# ---------------------------------------------------------------- series


@router.get("/rain-series")
def rain_series(
    period: Literal["day", "month", "year"] = "month",
    stationId: str | None = None,
    parcelId: str | None = None,
    start: date | None = Query(default=None, alias="from"),
    end: date | None = Query(default=None, alias="to"),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Serie agregada por día, mes o año con completitud (RF-04.9, RF-04.10, RF-09.7)."""
    if not stationId and not parcelId:
        raise HTTPException(422, "Indica stationId o parcelId")
    q = select(RainEvent)
    if stationId:
        q = q.where(RainEvent.station_id == stationId)
    if parcelId:
        visible_parcel(db, user, parcelId)
        q = q.where(RainEvent.parcel_id == parcelId)
    if start:
        q = q.where(RainEvent.start_at >= day_bounds(start)[0])
    if end:
        q = q.where(RainEvent.start_at < day_bounds(end)[1])
    events = list(db.scalars(q.order_by(RainEvent.start_at)))
    series = aggregate(events, period, start, end)
    sources = sorted({e.source for e in events})
    return {
        "period": period,
        "stationId": stationId,
        "parcelId": parcelId,
        "sources": sources,
        "totalMm": round(sum(b["totalMm"] for b in series), 2),
        "series": series,
    }
