import os
from pathlib import Path


def _bool(name: str, default: str) -> bool:
    return os.getenv(name, default).strip().lower() in {"1", "true", "yes", "on"}


PUBLIC_API_URL = os.getenv("PUBLIC_API_URL", "http://localhost:8000/api").rstrip("/")
CORS_ORIGINS = [o.strip() for o in os.getenv("CORS_ORIGINS", "http://localhost:5173").split(",") if o.strip()]
SECRET_KEY = os.getenv("SECRET_KEY", "dev-only-change-me")
TOKEN_TTL_HOURS = int(os.getenv("TOKEN_TTL_HOURS", "8"))
SEED_DEMO_USERS = _bool("SEED_DEMO_USERS", "true")
DEMO_PASSWORD = os.getenv("DEMO_PASSWORD", "demo123")
ENVIRONMENT = os.getenv("ENVIRONMENT", "development")

# Migraciones al arrancar (alembic upgrade head). En producción también puede ejecutarse aparte.
AUTO_MIGRATE = _bool("AUTO_MIGRATE", "true")

# Almacenamiento de archivos (DEM, reportes, respaldos). Local por defecto.
STORAGE_DIR = Path(os.getenv("STORAGE_DIR", "./storage")).resolve()

# Las imágenes PNG se piden sin cabecera Authorization: se firman con caducidad.
SIGNED_URL_TTL_SECONDS = int(os.getenv("SIGNED_URL_TTL_SECONDS", "3600"))

# Trabajos asíncronos: "thread" (pool dentro del proceso) o "inline" (se ejecutan al crearse; pruebas).
JOB_MODE = os.getenv("JOB_MODE", "thread")
JOB_WORKERS = int(os.getenv("JOB_WORKERS", "2"))

# Límites de cálculo.
MAX_PARCEL_HA = float(os.getenv("MAX_PARCEL_HA", "1000"))
DEM_MIN_GRID = int(os.getenv("DEM_MIN_GRID", "30"))
DEM_MAX_GRID = int(os.getenv("DEM_MAX_GRID", "200"))
MAX_UPLOAD_MB = float(os.getenv("MAX_UPLOAD_MB", "100"))
# Sin DEM real, ¿se usa el terreno sintético? Debe ser false en producción.
ALLOW_SYNTHETIC_DEM = _bool("ALLOW_SYNTHETIC_DEM", "true")

# Fuentes externas.
HTTP_TIMEOUT_S = float(os.getenv("HTTP_TIMEOUT_S", "60"))
HTTP_RETRIES = int(os.getenv("HTTP_RETRIES", "3"))
OPENTOPOGRAPHY_API_KEY = os.getenv("OPENTOPOGRAPHY_API_KEY", "")
OPENTOPOGRAPHY_URL = os.getenv("OPENTOPOGRAPHY_URL", "https://portal.opentopography.org/API/globaldem")
OPENTOPOGRAPHY_DEFAULT_DEM = os.getenv("OPENTOPOGRAPHY_DEFAULT_DEM", "COP30")
SOILGRIDS_URL = os.getenv("SOILGRIDS_URL", "https://rest.isric.org/soilgrids/v2.0/properties/query")
WORLDCOVER_URL = os.getenv(
    "WORLDCOVER_URL",
    "https://esa-worldcover.s3.eu-central-1.amazonaws.com/v200/2021/map/ESA_WorldCover_10m_2021_v200_{tile}_Map.tif",
)
NASA_POWER_URL = os.getenv("NASA_POWER_URL", "https://power.larc.nasa.gov/api/temporal/daily/point")
SMN_DAILY_URL = os.getenv(
    "SMN_DAILY_URL",
    "https://smn.conagua.gob.mx/tools/RESOURCES/Normales_Climatologicas/Diarios/{state}/dia{code:05d}.txt",
)
# Días que se reutiliza una respuesta externa guardada en caché.
EXTERNAL_CACHE_DAYS = int(os.getenv("EXTERNAL_CACHE_DAYS", "30"))
