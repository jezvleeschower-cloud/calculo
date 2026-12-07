"""Trabajos asíncronos (descarga de DEM, cobertura, lluvia, reportes).

Cada trabajo queda en la tabla `jobs` con estado y progreso, y se consulta con GET /jobs/{id}.
JOB_MODE=thread los ejecuta en un pool del proceso; JOB_MODE=inline los ejecuta al crearse (pruebas).
Para varios servidores, `_dispatch` es el único punto que cambia por una cola externa (RQ o Celery).
"""

import logging
import traceback
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

from fastapi import HTTPException

from .config import JOB_MODE, JOB_WORKERS
from .db import SessionLocal
from .models import Job, utcnow

log = logging.getLogger("runoff.jobs")
_pool: ThreadPoolExecutor | None = None

# fn(db, job, **params) -> dict (resultado). Puede llamar a progress(db, job, 0..1).
JobFn = Callable[..., dict]


class JobError(Exception):
    """Error esperado: su mensaje se muestra al usuario tal cual."""


def progress(db, job: Job, value: float) -> None:
    job.progress = round(max(0.0, min(1.0, value)), 3)
    db.commit()


def submit(db, kind: str, owner_id: str | None, fn: JobFn, params: dict) -> Job:
    job = Job(kind=kind, owner_id=owner_id, params=params, status="queued", progress=0)
    db.add(job)
    db.commit()
    db.refresh(job)
    _dispatch(job.id, fn, params)
    db.refresh(job)
    return job


def _dispatch(job_id: str, fn: JobFn, params: dict) -> None:
    global _pool
    if JOB_MODE == "inline":
        _run(job_id, fn, params)
        return
    if _pool is None:
        _pool = ThreadPoolExecutor(max_workers=JOB_WORKERS, thread_name_prefix="job")
    _pool.submit(_run, job_id, fn, params)


def _run(job_id: str, fn: JobFn, params: dict) -> None:
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        job.status = "running"
        job.started_at = utcnow()
        db.commit()
        try:
            result = fn(db, job, **params)
            job.status = "succeeded"
            job.result = result
            job.progress = 1.0
        except (JobError, HTTPException) as exc:
            db.rollback()
            job = db.get(Job, job_id)
            job.status = "failed"
            job.error = str(exc.detail if isinstance(exc, HTTPException) else exc)
        except Exception as exc:  # noqa: BLE001
            log.error("Trabajo %s falló:\n%s", job_id, traceback.format_exc())
            db.rollback()
            job = db.get(Job, job_id)
            job.status = "failed"
            job.error = f"Error interno: {type(exc).__name__}: {exc}"
        job.finished_at = utcnow()
        db.commit()


def job_out(job: Job) -> dict:
    from .models import iso

    return {
        "id": job.id,
        "kind": job.kind,
        "status": job.status,
        "progress": job.progress,
        "result": job.result,
        "error": job.error,
        "createdAt": iso(job.created_at),
        "startedAt": iso(job.started_at),
        "finishedAt": iso(job.finished_at),
    }


def shutdown() -> None:
    if _pool is not None:
        _pool.shutdown(wait=False, cancel_futures=True)
