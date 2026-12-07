from fastapi import HTTPException, UploadFile
from sqlalchemy.orm import Session

from .config import MAX_UPLOAD_MB
from .models import Parcel, User


def visible_parcel(db: Session, user: User, parcel_id: str) -> Parcel:
    """Un productor solo ve sus parcelas; el resto ve todas. Ocultar con 404 evita filtrar IDs."""
    parcel = db.get(Parcel, parcel_id)
    if parcel is None or (user.role == "producer" and parcel.owner_id != user.id):
        raise HTTPException(404, "Parcela no encontrada")
    return parcel


def can_see(user: User, parcel: Parcel) -> bool:
    return user.role != "producer" or parcel.owner_id == user.id


async def read_upload(file: UploadFile) -> bytes:
    limit = int(MAX_UPLOAD_MB * 1024 * 1024)
    content = await file.read(limit + 1)
    if len(content) > limit:
        raise HTTPException(413, f"El archivo supera {MAX_UPLOAD_MB:g} MB")
    if not content:
        raise HTTPException(422, "El archivo está vacío")
    return content
