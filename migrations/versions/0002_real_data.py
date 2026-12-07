"""Datos reales: DEM, estaciones y eventos de lluvia, suelo, cobertura, historial, bitácora,
trabajos, reportes, umbrales, capas de resultado, caché externa y tokens revocados.

En PostgreSQL además: PostGIS, columna espacial parcels.geom con índice GiST, borrado en
cascada declarado en la base y bitácora de solo inserción.

Revision ID: 0002_real_data
Revises: 0001_initial
"""
import sqlalchemy as sa
from alembic import op

revision = "0002_real_data"
down_revision = "0001_initial"
branch_labels = None
depends_on = None

TS = sa.DateTime(timezone=True)

# Clase -> CN por grupo hidrológico (A, B, C, D). Valores de USDA NRCS TR-55 (1986), tabla 2-2,
# con la condición hidrológica indicada. Las clases sin equivalente en TR-55 se marcan como supuesto.
LAND_COVER = [
    # code, name, worldcover_class, A, B, C, D, reference
    ("tree_cover", "Cobertura arbórea", 10, 30, 55, 70, 77, "TR-55 2-2c: bosque, condición buena"),
    ("shrubland", "Matorral", 20, 35, 56, 70, 77, "TR-55 2-2c: mezcla arbustiva, condición regular"),
    ("grassland", "Pastizal", 30, 49, 69, 79, 84, "TR-55 2-2c: pastizal, condición regular"),
    ("cropland", "Cultivo", 40, 67, 78, 85, 89, "TR-55 2-2b: cultivo en hileras, surco recto, condición buena"),
    ("built_up", "Zona construida", 50, 77, 85, 90, 92, "TR-55 2-2a: zona residencial, 65 % impermeable"),
    ("bare", "Suelo desnudo o vegetación escasa", 60, 77, 86, 91, 94, "TR-55 2-2b: barbecho, suelo desnudo"),
    ("snow_ice", "Nieve y hielo", 70, 98, 98, 98, 98, "Supuesto: superficie impermeable"),
    ("water", "Cuerpo de agua", 80, 100, 100, 100, 100, "Supuesto: escurrimiento total"),
    ("herbaceous_wetland", "Humedal herbáceo", 90, 90, 90, 90, 90, "Supuesto: suelo saturado"),
    ("mangroves", "Manglar", 95, 90, 90, 90, 90, "Supuesto: suelo saturado"),
    ("moss_lichen", "Musgo y liquen", 100, 62, 71, 81, 89, "Supuesto: herbáceas, condición regular"),
    # Coberturas agrícolas capturadas a mano (sin clase WorldCover).
    ("row_crops_contoured", "Cultivo en hileras en contorno", None, 65, 75, 82, 86, "TR-55 2-2b: hileras en contorno, condición buena"),
    ("small_grain", "Cereal de grano pequeño", None, 63, 75, 83, 87, "TR-55 2-2b: grano pequeño, surco recto, condición buena"),
    ("pasture_good", "Pastizal en buena condición", None, 39, 61, 74, 80, "TR-55 2-2c: pastizal, condición buena"),
    ("pasture_poor", "Pastizal degradado", None, 68, 79, 86, 89, "TR-55 2-2c: pastizal, condición mala"),
    ("woods_poor", "Bosque degradado", None, 45, 66, 77, 83, "TR-55 2-2c: bosque, condición mala"),
    ("fallow_residue", "Barbecho con rastrojo", None, 74, 83, 88, 90, "TR-55 2-2b: barbecho con residuo, condición mala"),
]


def upgrade() -> None:
    bind = op.get_bind()
    pg = bind.dialect.name == "postgresql"

    with op.batch_alter_table("parcels") as batch:
        batch.add_column(sa.Column("description", sa.Text(), nullable=True))
        batch.add_column(sa.Column("updated_at", TS, nullable=True))

    op.create_table(
        "dem_files",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("parcel_id", sa.String(36), sa.ForeignKey("parcels.id", ondelete="CASCADE"), nullable=False),
        sa.Column("source", sa.String(40), nullable=False),
        sa.Column("dataset", sa.String(40)),
        sa.Column("resolution_m", sa.Float()),
        sa.Column("crs", sa.String(60)),
        sa.Column("bounds", sa.JSON()),
        sa.Column("path", sa.String(400)),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("error", sa.Text()),
        sa.Column("acquired_on", sa.Date()),
        sa.Column("created_by", sa.String(36), sa.ForeignKey("users.id")),
        sa.Column("created_at", TS, nullable=False),
    )
    op.create_index("ix_dem_files_parcel_id", "dem_files", ["parcel_id"])

    op.create_table(
        "rain_stations",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("source", sa.String(30), nullable=False),
        sa.Column("code", sa.String(40), nullable=False),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("state", sa.String(80)),
        sa.Column("lng", sa.Float(), nullable=False),
        sa.Column("lat", sa.Float(), nullable=False),
        sa.Column("elevation_m", sa.Float()),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("created_at", TS, nullable=False),
        sa.UniqueConstraint("source", "code", name="uq_rain_station_source_code"),
        sa.CheckConstraint("lat BETWEEN -90 AND 90 AND lng BETWEEN -180 AND 180", name="ck_rain_station_coords"),
    )

    op.create_table(
        "rain_events",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("station_id", sa.String(36), sa.ForeignKey("rain_stations.id", ondelete="CASCADE")),
        sa.Column("parcel_id", sa.String(36), sa.ForeignKey("parcels.id", ondelete="CASCADE")),
        sa.Column("start_at", TS, nullable=False),
        sa.Column("end_at", TS, nullable=False),
        sa.Column("total_mm", sa.Float(), nullable=False),
        sa.Column("intensity_mm_h", sa.Float(), nullable=False),
        sa.Column("duration_min", sa.Float(), nullable=False),
        sa.Column("source", sa.String(20), nullable=False),
        sa.Column("provider", sa.String(30), nullable=False),
        sa.Column("created_at", TS, nullable=False),
        sa.CheckConstraint("end_at >= start_at", name="ck_rain_event_dates"),
        sa.CheckConstraint("total_mm >= 0", name="ck_rain_event_mm"),
        sa.CheckConstraint("source IN ('measured', 'estimated')", name="ck_rain_event_source"),
        sa.CheckConstraint("station_id IS NOT NULL OR parcel_id IS NOT NULL", name="ck_rain_event_owner"),
    )
    op.create_index("ix_rain_events_station_start", "rain_events", ["station_id", "start_at"])
    op.create_index("ix_rain_events_parcel_start", "rain_events", ["parcel_id", "start_at"])

    op.create_table(
        "soil_profiles",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("parcel_id", sa.String(36), sa.ForeignKey("parcels.id", ondelete="CASCADE"), nullable=False),
        sa.Column("provider", sa.String(30), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("lng", sa.Float(), nullable=False),
        sa.Column("lat", sa.Float(), nullable=False),
        sa.Column("layers", sa.JSON(), nullable=False),
        sa.Column("suggestion", sa.JSON(), nullable=False),
        sa.Column("fetched_at", TS, nullable=False),
    )
    op.create_index("ix_soil_profiles_parcel_id", "soil_profiles", ["parcel_id"])

    catalog = op.create_table(
        "land_cover_catalog",
        sa.Column("code", sa.String(40), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("worldcover_class", sa.Integer(), unique=True),
        sa.Column("cn_a", sa.Integer(), nullable=False),
        sa.Column("cn_b", sa.Integer(), nullable=False),
        sa.Column("cn_c", sa.Integer(), nullable=False),
        sa.Column("cn_d", sa.Integer(), nullable=False),
        sa.Column("reference", sa.String(200), nullable=False),
        *[sa.CheckConstraint(f"cn_{g} BETWEEN 30 AND 100", name=f"ck_land_cover_cn_{g}") for g in "abcd"],
    )
    op.bulk_insert(
        catalog,
        [
            {"code": c, "name": n, "worldcover_class": wc, "cn_a": a, "cn_b": b, "cn_c": cc, "cn_d": d, "reference": ref}
            for c, n, wc, a, b, cc, d, ref in LAND_COVER
        ],
    )

    op.create_table(
        "land_cover_results",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("parcel_id", sa.String(36), sa.ForeignKey("parcels.id", ondelete="CASCADE"), nullable=False),
        sa.Column("provider", sa.String(30), nullable=False),
        sa.Column("classes", sa.JSON(), nullable=False),
        sa.Column("suggestion", sa.JSON(), nullable=False),
        sa.Column("fetched_at", TS, nullable=False),
    )
    op.create_index("ix_land_cover_results_parcel_id", "land_cover_results", ["parcel_id"])

    op.create_table(
        "points",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("parcel_id", sa.String(36), sa.ForeignKey("parcels.id", ondelete="CASCADE")),
        sa.Column("name", sa.String(120)),
        sa.Column("lng", sa.Float(), nullable=False),
        sa.Column("lat", sa.Float(), nullable=False),
        sa.Column("elevation_m", sa.Float()),
        sa.Column("elevation_source", sa.String(40)),
        sa.Column("owner_id", sa.String(36), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("created_at", TS, nullable=False),
        sa.CheckConstraint("lat BETWEEN -90 AND 90 AND lng BETWEEN -180 AND 180", name="ck_points_coords"),
    )
    op.create_index("ix_points_parcel_id", "points", ["parcel_id"])

    op.create_table(
        "plot_history",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("parcel_id", sa.String(36), nullable=False),
        sa.Column("change", sa.String(40), nullable=False),
        sa.Column("before", sa.JSON()),
        sa.Column("after", sa.JSON()),
        sa.Column("user_id", sa.String(36)),
        sa.Column("created_at", TS, nullable=False),
    )
    op.create_index("ix_plot_history_parcel_id", "plot_history", ["parcel_id"])
    op.create_index("ix_plot_history_created_at", "plot_history", ["created_at"])

    op.create_table(
        "audit_logs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(36)),
        sa.Column("action", sa.String(60), nullable=False),
        sa.Column("entity", sa.String(40)),
        sa.Column("entity_id", sa.String(36)),
        sa.Column("ip", sa.String(64)),
        sa.Column("detail", sa.JSON()),
        sa.Column("created_at", TS, nullable=False),
    )
    op.create_index("ix_audit_logs_user_id", "audit_logs", ["user_id"])
    op.create_index("ix_audit_logs_created_at", "audit_logs", ["created_at"])

    op.create_table(
        "jobs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("kind", sa.String(40), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("progress", sa.Float(), nullable=False),
        sa.Column("owner_id", sa.String(36)),
        sa.Column("params", sa.JSON()),
        sa.Column("result", sa.JSON()),
        sa.Column("error", sa.Text()),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("started_at", TS),
        sa.Column("finished_at", TS),
    )
    op.create_index("ix_jobs_owner_id", "jobs", ["owner_id"])

    op.create_table(
        "reports",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("parcel_id", sa.String(36), nullable=False),
        sa.Column("simulation_id", sa.String(36)),
        sa.Column("kind", sa.String(30), nullable=False),
        sa.Column("format", sa.String(10), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("path", sa.String(400)),
        sa.Column("input_hash", sa.String(64)),
        sa.Column("job_id", sa.String(36)),
        sa.Column("owner_id", sa.String(36), nullable=False),
        sa.Column("created_at", TS, nullable=False),
        sa.CheckConstraint("format IN ('pdf', 'xlsx')", name="ck_reports_format"),
    )
    op.create_index("ix_reports_parcel_id", "reports", ["parcel_id"])

    op.create_table(
        "susceptibility_settings",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(36)),
        sa.Column("parcel_id", sa.String(36)),
        sa.Column("thresholds", sa.JSON(), nullable=False),
        sa.Column("updated_at", TS, nullable=False),
        sa.UniqueConstraint("user_id", "parcel_id", name="uq_susceptibility_scope"),
    )

    op.create_table(
        "result_layers",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("parcel_id", sa.String(36), sa.ForeignKey("parcels.id", ondelete="CASCADE"), nullable=False),
        sa.Column("dem_key", sa.String(80), nullable=False),
        sa.Column("variables", sa.JSON(), nullable=False),
        sa.Column("path", sa.String(400), nullable=False),
        sa.Column("created_at", TS, nullable=False),
        sa.UniqueConstraint("parcel_id", "dem_key", name="uq_result_layer_parcel_dem"),
    )
    op.create_index("ix_result_layers_parcel_id", "result_layers", ["parcel_id"])

    op.create_table(
        "external_cache",
        sa.Column("key", sa.String(200), primary_key=True),
        sa.Column("provider", sa.String(30), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("fetched_at", TS, nullable=False),
    )

    op.create_table(
        "revoked_tokens",
        sa.Column("jti", sa.String(64), primary_key=True),
        sa.Column("expires_at", TS, nullable=False),
    )

    if pg:
        _postgres_extras()


def _postgres_extras() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS postgis")

    # Columna espacial sincronizada con el GeoJSON que usa la API, con índice GiST.
    op.execute("ALTER TABLE parcels ADD COLUMN geom geometry(Polygon, 4326)")
    op.execute(
        """
        CREATE FUNCTION parcels_sync_geom() RETURNS trigger AS $$
        BEGIN
            NEW.geom := ST_SetSRID(ST_GeomFromGeoJSON(NEW.geometry::text), 4326);
            RETURN NEW;
        END
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        "CREATE TRIGGER parcels_sync_geom BEFORE INSERT OR UPDATE OF geometry ON parcels "
        "FOR EACH ROW EXECUTE FUNCTION parcels_sync_geom()"
    )
    op.execute("UPDATE parcels SET geom = ST_SetSRID(ST_GeomFromGeoJSON(geometry::text), 4326)")
    op.execute("CREATE INDEX ix_parcels_geom ON parcels USING GIST (geom)")

    # Borrado en cascada declarado en la base (antes solo en la aplicación).
    for table in ("parcel_inputs", "simulations"):
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {table}_parcel_id_fkey")
        op.execute(
            f"ALTER TABLE {table} ADD CONSTRAINT {table}_parcel_id_fkey "
            "FOREIGN KEY (parcel_id) REFERENCES parcels (id) ON DELETE CASCADE"
        )

    op.execute(
        "ALTER TABLE users ADD CONSTRAINT ck_users_role "
        "CHECK (role IN ('admin', 'technician', 'analyst', 'producer', 'viewer'))"
    )
    op.execute("ALTER TABLE parcels ADD CONSTRAINT ck_parcels_area CHECK (area_m2 >= 0)")

    # Bitácora de solo inserción.
    op.execute(
        """
        CREATE FUNCTION audit_logs_append_only() RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'audit_logs es de solo inserción';
        END
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        "CREATE TRIGGER audit_logs_append_only BEFORE UPDATE OR DELETE ON audit_logs "
        "FOR EACH ROW EXECUTE FUNCTION audit_logs_append_only()"
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("DROP TRIGGER IF EXISTS audit_logs_append_only ON audit_logs")
        op.execute("DROP FUNCTION IF EXISTS audit_logs_append_only()")
        op.execute("DROP TRIGGER IF EXISTS parcels_sync_geom ON parcels")
        op.execute("DROP FUNCTION IF EXISTS parcels_sync_geom()")
        op.execute("ALTER TABLE parcels DROP COLUMN IF EXISTS geom")
        op.execute("ALTER TABLE users DROP CONSTRAINT IF EXISTS ck_users_role")
        op.execute("ALTER TABLE parcels DROP CONSTRAINT IF EXISTS ck_parcels_area")
    for table in (
        "revoked_tokens",
        "external_cache",
        "result_layers",
        "susceptibility_settings",
        "reports",
        "jobs",
        "audit_logs",
        "plot_history",
        "points",
        "land_cover_results",
        "land_cover_catalog",
        "soil_profiles",
        "rain_events",
        "rain_stations",
        "dem_files",
    ):
        op.drop_table(table)
    with op.batch_alter_table("parcels") as batch:
        batch.drop_column("updated_at")
        batch.drop_column("description")
