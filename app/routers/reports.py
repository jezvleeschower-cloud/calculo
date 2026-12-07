"""Reportes PDF y Excel (RF-10.1 a RF-10.8)."""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import storage
from ..access import visible_parcel
from ..audit import audit
from ..db import get_db
from ..jobs import JobError, job_out, progress, submit
from ..models import Parcel, Report, Simulation, User, iso
from ..security import current_user, require
from ..services import reports as svc

router = APIRouter()
MEDIA = {
    "pdf": "application/pdf",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}


class ReportIn(BaseModel):
    parcelId: str
    simulationId: str | None = None
    format: Literal["pdf", "xlsx"] = "pdf"


def report_out(r: Report) -> dict:
    return {
        "id": r.id,
        "parcelId": r.parcel_id,
        "simulationId": r.simulation_id,
        "format": r.format,
        "status": r.status,
        "inputHash": r.input_hash,
        "jobId": r.job_id,
        "createdAt": iso(r.created_at),
        "downloadUrl": f"/reports/{r.id}/download" if r.status == "ready" else None,
    }


def _report_job(db, job, report_id: str) -> dict:
    report = db.get(Report, report_id)
    parcel = db.get(Parcel, report.parcel_id)
    if parcel is None:
        report.status = "failed"
        db.commit()
        raise JobError("La parcela ya no existe")
    sim = db.get(Simulation, report.simulation_id) if report.simulation_id else None
    report.status = "running"
    db.commit()
    data = svc.collect(db, parcel, sim)
    digest = svc.input_hash(data)
    progress(db, job, 0.5)
    if report.format == "pdf":
        content = svc.build_pdf(data, svc._images(db, parcel, sim), digest)
    else:
        content = svc.build_xlsx(data, digest)
    rel, path = storage.path_for("reports", report.id + "." + report.format)
    path.write_bytes(content)
    report.path, report.input_hash, report.status = rel, digest, "ready"
    db.commit()
    return {"reportId": report.id, "inputHash": digest, "sizeBytes": len(content)}


@router.post("/reports", status_code=202)
def create_report(body: ReportIn, request: Request, user: User = Depends(require("reports")), db: Session = Depends(get_db)):
    parcel = visible_parcel(db, user, body.parcelId)
    sim_id = body.simulationId
    if sim_id:
        sim = db.get(Simulation, sim_id)
        if sim is None or sim.parcel_id != parcel.id:
            raise HTTPException(404, "Simulación no encontrada")
    else:
        sim = svc.latest_simulation(db, parcel.id)
        sim_id = sim.id if sim else None
    report = Report(parcel_id=parcel.id, simulation_id=sim_id, format=body.format, status="queued", owner_id=user.id)
    db.add(report)
    audit(db, user, "report.create", "report", report.id, request, {"parcelId": parcel.id, "format": body.format})
    db.commit()
    job = submit(db, "report", user.id, _report_job, {"report_id": report.id})
    report.job_id = job.id
    db.commit()
    db.refresh(report)
    return {**report_out(report), "job": job_out(job)}


def _visible_report(db: Session, user: User, report_id: str) -> Report:
    report = db.get(Report, report_id)
    if report is None:
        raise HTTPException(404, "Reporte no encontrado")
    if report.owner_id != user.id and user.role != "admin":
        parcel = db.get(Parcel, report.parcel_id)
        if parcel is None or (user.role == "producer" and parcel.owner_id != user.id):
            raise HTTPException(404, "Reporte no encontrado")
    return report


@router.get("/reports")
def list_reports(parcelId: str | None = None, user: User = Depends(current_user), db: Session = Depends(get_db)):
    q = select(Report).order_by(Report.created_at.desc())
    if parcelId:
        visible_parcel(db, user, parcelId)
        q = q.where(Report.parcel_id == parcelId)
    elif user.role != "admin":
        q = q.where(Report.owner_id == user.id)
    return [report_out(r) for r in db.scalars(q)]


@router.get("/reports/{report_id}")
def get_report(report_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return report_out(_visible_report(db, user, report_id))


@router.get("/reports/{report_id}/download")
def download_report(report_id: str, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    report = _visible_report(db, user, report_id)
    if report.status != "ready" or not report.path:
        raise HTTPException(409, f"El reporte está en estado {report.status}")
    parcel = db.get(Parcel, report.parcel_id)
    name = f"reporte-{(parcel.name if parcel else report.parcel_id)[:40]}.{report.format}".replace(" ", "_")
    audit(db, user, "report.download", "report", report.id, request)
    db.commit()
    return FileResponse(storage.resolve(report.path), media_type=MEDIA[report.format], filename=name)
