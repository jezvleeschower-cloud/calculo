import hashlib
import hmac
import secrets
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import jwt
from fastapi import Depends, HTTPException, Query, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from .config import PUBLIC_API_URL, SECRET_KEY, SIGNED_URL_TTL_SECONDS, TOKEN_TTL_HOURS
from .db import get_db
from .models import RevokedToken, User

ALGORITHM = "HS256"
bearer = HTTPBearer(auto_error=False)
ROLES = ("admin", "technician", "analyst", "producer", "viewer")

# Mismos permisos que src/utils/roles.js del frontend, más los de administración.
PERMISSIONS = {
    "admin": {
        "parcel:write", "inputs:write", "simulate", "data:fetch", "rain:write", "reports",
        "users:admin", "audit:read", "backups",
    },
    "technician": {"parcel:write", "inputs:write", "simulate", "data:fetch", "rain:write", "reports"},
    "analyst": {"simulate", "reports"},
    "producer": {"parcel:write", "inputs:write", "data:fetch", "reports"},
    "viewer": set(),
}


def hash_password(password: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 200_000).hex()
    return f"pbkdf2${salt}${digest}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt, _ = stored.split("$")
    except ValueError:
        return False
    return hmac.compare_digest(hash_password(password, salt), stored)


def create_token(user: User) -> str:
    payload = {
        "sub": user.id,
        "jti": secrets.token_hex(16),
        "exp": datetime.now(timezone.utc) + timedelta(hours=TOKEN_TTL_HOURS),
    }
    return jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)


def decode_token(token: str) -> dict:
    try:
        return jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
    except jwt.PyJWTError:
        raise HTTPException(401, "Token inválido o expirado")


def current_payload(
    creds: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
) -> dict:
    if creds is None:
        raise HTTPException(401, "No autenticado")
    payload = decode_token(creds.credentials)
    if payload.get("jti") and db.get(RevokedToken, payload["jti"]):
        raise HTTPException(401, "Sesión cerrada")
    return payload


def current_user(payload: dict = Depends(current_payload), db: Session = Depends(get_db)) -> User:
    user = db.get(User, payload["sub"])
    if user is None or not user.is_active:
        raise HTTPException(401, "Usuario inactivo")
    return user


def revoke(db: Session, payload: dict) -> None:
    jti = payload.get("jti")
    if not jti or db.get(RevokedToken, jti):
        return
    db.add(RevokedToken(jti=jti, expires_at=datetime.fromtimestamp(payload["exp"], timezone.utc)))
    # Limpieza de tokens revocados que ya expiraron.
    db.query(RevokedToken).filter(RevokedToken.expires_at < datetime.now(timezone.utc)).delete()


def can(user: User, action: str) -> bool:
    return action in PERMISSIONS.get(user.role, set())


def require(action: str):
    def dependency(user: User = Depends(current_user)) -> User:
        if not can(user, action):
            raise HTTPException(403, "No tienes permiso para esta acción")
        return user

    return dependency


def client_ip(request: Request | None) -> str | None:
    if request is None:
        return None
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else None


# ---------------------------------------------------------------- URLs firmadas
# MapLibre pide las imágenes sin cabecera Authorization. En lugar de dejarlas públicas,
# la API devuelve la URL con caducidad y firma HMAC sobre la ruta y los parámetros.


def _signature(path: str, params: dict, exp: int) -> str:
    canonical = path + "?" + urlencode(sorted({**params, "exp": exp}.items()))
    return hmac.new(SECRET_KEY.encode(), canonical.encode(), hashlib.sha256).hexdigest()[:32]


def signed_url(path: str, params: dict | None = None, ttl: int = SIGNED_URL_TTL_SECONDS) -> str:
    """`path` relativo a /api, por ejemplo /parcels/{id}/rasters/slope/image.png."""
    params = {k: str(v) for k, v in (params or {}).items()}
    exp = int(time.time()) + ttl
    query = urlencode({**params, "exp": exp, "sig": _signature(path, params, exp)})
    return f"{PUBLIC_API_URL}{path}?{query}"


def verify_signed(request: Request, exp: int = Query(...), sig: str = Query(...)) -> None:
    path = request.url.path.removeprefix("/api")
    params = {k: v for k, v in request.query_params.items() if k not in {"exp", "sig"}}
    if exp < time.time():
        raise HTTPException(403, "La URL expiró")
    if not hmac.compare_digest(_signature(path, params, exp), sig):
        raise HTTPException(403, "Firma inválida")
