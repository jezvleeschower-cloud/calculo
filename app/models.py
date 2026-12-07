import uuid
from datetime import date, datetime, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


def new_id() -> str:
    return str(uuid.uuid4())


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    # SQLite devuelve datetimes sin zona; los tratamos como UTC.
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).isoformat()


def aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


# ---------------------------------------------------------------- tablas del MVP


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(120))
    email: Mapped[str] = mapped_column(String(190), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(20))
    is_active: Mapped[bool] = mapped_column(default=True)


class Parcel(Base):
    __tablename__ = "parcels"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(160))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    # GeoJSON (WGS84). En PostgreSQL la migración agrega además la columna espacial `geom` con índice GiST.
    geometry: Mapped[dict] = mapped_column(JSON)
    area_m2: Mapped[float] = mapped_column(Float)
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ParcelInput(Base):
    """Datos de entrada confirmados por parcela: section = soil | landCover | rainfall."""

    __tablename__ = "parcel_inputs"

    parcel_id: Mapped[str] = mapped_column(ForeignKey("parcels.id", ondelete="CASCADE"), primary_key=True)
    section: Mapped[str] = mapped_column(String(20), primary_key=True)
    data: Mapped[dict] = mapped_column(JSON)


class Simulation(Base):
    __tablename__ = "simulations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    parcel_id: Mapped[str] = mapped_column(ForeignKey("parcels.id", ondelete="CASCADE"), index=True)
    params: Mapped[dict] = mapped_column(JSON)
    stats: Mapped[dict] = mapped_column(JSON)
    hyetograph: Mapped[list] = mapped_column(JSON)
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# ---------------------------------------------------------------- datos reales


class DemFile(Base):
    __tablename__ = "dem_files"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    parcel_id: Mapped[str] = mapped_column(ForeignKey("parcels.id", ondelete="CASCADE"), index=True)
    source: Mapped[str] = mapped_column(String(40))  # opentopography | upload
    dataset: Mapped[str | None] = mapped_column(String(40), nullable=True)  # COP30, NASADEM...
    resolution_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    crs: Mapped[str | None] = mapped_column(String(60), nullable=True)
    bounds: Mapped[list | None] = mapped_column(JSON, nullable=True)
    path: Mapped[str | None] = mapped_column(String(400), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending | ready | failed
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    acquired_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    created_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class RainStation(Base):
    __tablename__ = "rain_stations"
    __table_args__ = (UniqueConstraint("source", "code", name="uq_rain_station_source_code"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    source: Mapped[str] = mapped_column(String(30))  # smn | manual | nasa_power
    code: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(160))
    state: Mapped[str | None] = mapped_column(String(80), nullable=True)
    lng: Mapped[float] = mapped_column(Float)
    lat: Mapped[float] = mapped_column(Float)
    elevation_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class RainEvent(Base):
    __tablename__ = "rain_events"
    __table_args__ = (
        CheckConstraint("end_at >= start_at", name="ck_rain_event_dates"),
        CheckConstraint("total_mm >= 0", name="ck_rain_event_mm"),
        Index("ix_rain_events_station_start", "station_id", "start_at"),
        Index("ix_rain_events_parcel_start", "parcel_id", "start_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    station_id: Mapped[str | None] = mapped_column(ForeignKey("rain_stations.id", ondelete="CASCADE"), nullable=True)
    parcel_id: Mapped[str | None] = mapped_column(ForeignKey("parcels.id", ondelete="CASCADE"), nullable=True)
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    end_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    total_mm: Mapped[float] = mapped_column(Float)
    intensity_mm_h: Mapped[float] = mapped_column(Float)
    duration_min: Mapped[float] = mapped_column(Float)
    source: Mapped[str] = mapped_column(String(20))  # measured | estimated
    provider: Mapped[str] = mapped_column(String(30))  # smn | nasa_power | manual | import
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SoilProfile(Base):
    __tablename__ = "soil_profiles"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    parcel_id: Mapped[str] = mapped_column(ForeignKey("parcels.id", ondelete="CASCADE"), index=True)
    provider: Mapped[str] = mapped_column(String(30))
    status: Mapped[str] = mapped_column(String(20), default="suggested")  # suggested | confirmed
    lng: Mapped[float] = mapped_column(Float)
    lat: Mapped[float] = mapped_column(Float)
    layers: Mapped[dict] = mapped_column(JSON)
    suggestion: Mapped[dict] = mapped_column(JSON)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class LandCoverCatalog(Base):
    __tablename__ = "land_cover_catalog"
    __table_args__ = tuple(
        CheckConstraint(f"cn_{g} BETWEEN 30 AND 100", name=f"ck_land_cover_cn_{g}") for g in "abcd"
    )

    code: Mapped[str] = mapped_column(String(40), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    worldcover_class: Mapped[int | None] = mapped_column(Integer, nullable=True, unique=True)
    cn_a: Mapped[int] = mapped_column(Integer)
    cn_b: Mapped[int] = mapped_column(Integer)
    cn_c: Mapped[int] = mapped_column(Integer)
    cn_d: Mapped[int] = mapped_column(Integer)
    reference: Mapped[str] = mapped_column(String(200))


class LandCoverResult(Base):
    __tablename__ = "land_cover_results"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    parcel_id: Mapped[str] = mapped_column(ForeignKey("parcels.id", ondelete="CASCADE"), index=True)
    provider: Mapped[str] = mapped_column(String(30))
    classes: Mapped[list] = mapped_column(JSON)
    suggestion: Mapped[dict] = mapped_column(JSON)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SurveyPoint(Base):
    """Puntos con coordenadas y elevación (RF-01.2, RF-01.3)."""

    __tablename__ = "points"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    parcel_id: Mapped[str | None] = mapped_column(ForeignKey("parcels.id", ondelete="CASCADE"), nullable=True, index=True)
    name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    lng: Mapped[float] = mapped_column(Float)
    lat: Mapped[float] = mapped_column(Float)
    elevation_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    elevation_source: Mapped[str | None] = mapped_column(String(40), nullable=True)
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PlotHistory(Base):
    """Antes y después de cada cambio de parcela (RF-03.10). Sin FK: sobrevive al borrado."""

    __tablename__ = "plot_history"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    parcel_id: Mapped[str] = mapped_column(String(36), index=True)
    change: Mapped[str] = mapped_column(String(40))  # created | updated | deleted | input:soil ...
    before: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    after: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class AuditLog(Base):
    """Bitácora (RF-11.5). La aplicación solo inserta; en PostgreSQL un trigger impide UPDATE/DELETE."""

    __tablename__ = "audit_logs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    action: Mapped[str] = mapped_column(String(60))
    entity: Mapped[str | None] = mapped_column(String(40), nullable=True)
    entity_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    detail: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    kind: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(20), default="queued")  # queued | running | succeeded | failed
    progress: Mapped[float] = mapped_column(Float, default=0)
    owner_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    params: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Report(Base):
    __tablename__ = "reports"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    parcel_id: Mapped[str] = mapped_column(String(36), index=True)
    simulation_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    kind: Mapped[str] = mapped_column(String(30), default="parcel")
    format: Mapped[str] = mapped_column(String(10))  # pdf | xlsx
    status: Mapped[str] = mapped_column(String(20), default="queued")
    path: Mapped[str | None] = mapped_column(String(400), nullable=True)
    input_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    job_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    owner_id: Mapped[str] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SusceptibilitySetting(Base):
    """Umbrales por usuario (parcel_id vacío) o por parcela (RF-08.6)."""

    __tablename__ = "susceptibility_settings"
    __table_args__ = (UniqueConstraint("user_id", "parcel_id", name="uq_susceptibility_scope"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    parcel_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    thresholds: Mapped[dict] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ResultLayer(Base):
    """Rásters de resultado ya calculados, para no recalcular en cada petición."""

    __tablename__ = "result_layers"
    __table_args__ = (UniqueConstraint("parcel_id", "dem_key", name="uq_result_layer_parcel_dem"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    parcel_id: Mapped[str] = mapped_column(ForeignKey("parcels.id", ondelete="CASCADE"), index=True)
    dem_key: Mapped[str] = mapped_column(String(80))
    variables: Mapped[dict] = mapped_column(JSON)  # variable -> {unit, min, max}
    path: Mapped[str] = mapped_column(String(400))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ExternalCache(Base):
    __tablename__ = "external_cache"

    key: Mapped[str] = mapped_column(String(200), primary_key=True)
    provider: Mapped[str] = mapped_column(String(30))
    payload: Mapped[dict] = mapped_column(JSON)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class RevokedToken(Base):
    __tablename__ = "revoked_tokens"

    jti: Mapped[str] = mapped_column(String(64), primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
