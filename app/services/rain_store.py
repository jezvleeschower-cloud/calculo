"""Guardar y consultar series de lluvia en rain_events."""

from datetime import date, datetime, timedelta, timezone

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from ..models import RainEvent, RainStation, aware, iso
from .rainfall import completeness, day_bounds


def store_daily(
    db: Session,
    records: list[tuple[date, float]],
    *,
    source: str,
    provider: str,
    station_id: str | None = None,
    parcel_id: str | None = None,
) -> int:
    """Reemplaza los registros diarios del mismo proveedor en el rango y guarda los nuevos (incluye días con 0 mm,
    necesarios para medir la completitud)."""
    if not records:
        return 0
    first, last = min(d for d, _ in records), max(d for d, _ in records)
    start, _ = day_bounds(first)
    _, end = day_bounds(last)
    q = delete(RainEvent).where(
        RainEvent.provider == provider, RainEvent.start_at >= start, RainEvent.start_at < end, RainEvent.duration_min == 1440
    )
    q = q.where(RainEvent.station_id == station_id) if station_id else q.where(RainEvent.parcel_id == parcel_id)
    db.execute(q)
    rows = []
    for d, mm in records:
        s, e = day_bounds(d)
        rows.append(
            {
                "id": _uuid(),
                "station_id": station_id,
                "parcel_id": parcel_id,
                "start_at": s,
                "end_at": e,
                "total_mm": round(mm, 2),
                "intensity_mm_h": round(mm / 24, 3),
                "duration_min": 1440.0,
                "source": source,
                "provider": provider,
                "created_at": datetime.now(timezone.utc),
            }
        )
    for i in range(0, len(rows), 2000):
        db.execute(RainEvent.__table__.insert(), rows[i : i + 2000])
    return len(rows)


def _uuid() -> str:
    import uuid

    return str(uuid.uuid4())


def event_out(e: RainEvent) -> dict:
    return {
        "id": e.id,
        "stationId": e.station_id,
        "parcelId": e.parcel_id,
        "start": iso(e.start_at),
        "end": iso(e.end_at),
        "totalMm": e.total_mm,
        "intensityMmH": e.intensity_mm_h,
        "durationMin": e.duration_min,
        "source": e.source,
        "provider": e.provider,
    }


def station_stats(db: Session, station_id: str) -> dict:
    first, last, n = db.execute(
        select(func.min(RainEvent.start_at), func.max(RainEvent.start_at), func.count(RainEvent.id)).where(
            RainEvent.station_id == station_id, RainEvent.duration_min == 1440
        )
    ).one()
    if not n:
        return {"firstDate": None, "lastDate": None, "days": 0, "completenessPct": 0.0}
    first_d, last_d = aware(first).date(), aware(last).date()
    expected = (last_d - first_d).days + 1
    return {
        "firstDate": first_d.isoformat(),
        "lastDate": last_d.isoformat(),
        "days": n,
        "completenessPct": round(100 * n / expected, 1),
    }


def station_out(db: Session, s: RainStation, distance_km: float | None = None) -> dict:
    out = {
        "id": s.id,
        "source": s.source,
        "code": s.code,
        "name": s.name,
        "state": s.state,
        "lng": s.lng,
        "lat": s.lat,
        "elevationM": s.elevation_m,
        "active": s.active,
        **station_stats(db, s.id),
    }
    if distance_km is not None:
        out["distanceKm"] = round(distance_km, 2)
    return out


def haversine_km(lng1: float, lat1: float, lng2: float, lat2: float) -> float:
    import math

    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def daily_records(
    db: Session, *, station_id: str | None = None, parcel_id: str | None = None, provider: str | None = None,
    start: date | None = None, end: date | None = None,
) -> list[tuple[date, float]]:
    q = select(RainEvent.start_at, RainEvent.total_mm).where(RainEvent.duration_min == 1440)
    if station_id:
        q = q.where(RainEvent.station_id == station_id)
    if parcel_id:
        q = q.where(RainEvent.parcel_id == parcel_id)
    if provider:
        q = q.where(RainEvent.provider == provider)
    if start:
        q = q.where(RainEvent.start_at >= day_bounds(start)[0])
    if end:
        q = q.where(RainEvent.start_at < day_bounds(end)[1])
    return [(aware(s).date(), mm) for s, mm in db.execute(q.order_by(RainEvent.start_at))]


def aggregate(events: list[RainEvent], period: str, start: date | None, end: date | None) -> list[dict]:
    """Suma por día, mes o año con número de días con dato y completitud del periodo."""
    buckets: dict[str, dict] = {}
    for e in events:
        s = aware(e.start_at)
        key = s.strftime({"day": "%Y-%m-%d", "month": "%Y-%m", "year": "%Y"}[period])
        b = buckets.setdefault(key, {"period": key, "totalMm": 0.0, "maxDailyMm": 0.0, "events": 0, "days": set()})
        b["totalMm"] += e.total_mm
        b["events"] += 1
        if e.duration_min == 1440:
            b["maxDailyMm"] = max(b["maxDailyMm"], e.total_mm)
        b["days"].add(s.date())
    out = []
    for key in sorted(buckets):
        b = buckets[key]
        p_start, p_end = _period_range(key, period)
        if start:
            p_start = max(p_start, start)
        if end:
            p_end = min(p_end, end)
        out.append(
            {
                "period": key,
                "totalMm": round(b["totalMm"], 2),
                "maxDailyMm": round(b["maxDailyMm"], 2),
                "events": b["events"],
                "daysWithData": len(b["days"]),
                "completenessPct": completeness(list(b["days"]), p_start, p_end),
            }
        )
    return out


def _period_range(key: str, period: str) -> tuple[date, date]:
    if period == "day":
        d = date.fromisoformat(key)
        return d, d
    if period == "month":
        y, m = map(int, key.split("-"))
        nxt = date(y + (m == 12), m % 12 + 1, 1)
        return date(y, m, 1), nxt - timedelta(days=1)
    y = int(key)
    return date(y, 1, 1), date(y, 12, 31)
