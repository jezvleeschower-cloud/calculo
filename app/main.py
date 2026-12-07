import logging
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from . import jobs
from .config import AUTO_MIGRATE, CORS_ORIGINS, ENVIRONMENT, SECRET_KEY, SEED_DEMO_USERS, STORAGE_DIR
from .db import SessionLocal, engine
from .routers import admin, auth, inputs, parcels, points, rain, reports, simulations, terrain
from .seed import seed_users

log = logging.getLogger("runoff")


@asynccontextmanager
async def lifespan(app: FastAPI):
    if ENVIRONMENT == "production":
        if SECRET_KEY in ("dev-only-change-me", "cambia-esto-en-produccion") or len(SECRET_KEY) < 32:
            raise RuntimeError("Define un SECRET_KEY propio de al menos 32 caracteres en producción")
        if SEED_DEMO_USERS:
            raise RuntimeError("SEED_DEMO_USERS debe ser false en producción")
    STORAGE_DIR.mkdir(parents=True, exist_ok=True)
    if AUTO_MIGRATE:
        from .migrate import upgrade

        upgrade()
    with SessionLocal() as db:
        seed_users(db)
    yield
    jobs.shutdown()


app = FastAPI(
    title="Runoff API",
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/api/docs",
    openapi_url="/api/openapi.json",
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition"],
)

api = APIRouter(prefix="/api")
for module in (auth, parcels, inputs, terrain, simulations, points, rain, reports, admin):
    api.include_router(module.router)
app.include_router(api)


@app.get("/api/health")
def health():
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        database = "ok"
    except Exception:  # noqa: BLE001
        database = "error"
    return {"status": "ok" if database == "ok" else "degraded", "database": database}
