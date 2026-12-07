"""Llamadas HTTP a fuentes externas: reintentos con espera creciente y caché en la base."""

import logging
import time
from datetime import timedelta

import httpx
from sqlalchemy.orm import Session

from ..config import EXTERNAL_CACHE_DAYS, HTTP_RETRIES, HTTP_TIMEOUT_S
from ..models import ExternalCache, aware, utcnow

log = logging.getLogger("runoff.external")
USER_AGENT = "runoff-backend/1.0 (analisis de escurrimiento)"


class ExternalError(Exception):
    """La fuente externa no respondió o respondió algo inesperado. El mensaje es para el usuario."""


def request(method: str, url: str, *, provider: str, retries: int = HTTP_RETRIES, **kwargs) -> httpx.Response:
    """Petición con reintentos ante errores de red, 429 y 5xx (espera 1 s, 2 s, 4 s...)."""
    last = None
    for attempt in range(retries):
        try:
            r = httpx.request(
                method, url, timeout=HTTP_TIMEOUT_S, follow_redirects=True,
                headers={"User-Agent": USER_AGENT, **kwargs.pop("headers", {})}, **kwargs,
            )
            if r.status_code == 429 or r.status_code >= 500:
                last = f"{provider} respondió {r.status_code}"
            else:
                return r
        except httpx.HTTPError as exc:
            last = f"{provider} no respondió ({type(exc).__name__})"
        if attempt < retries - 1:
            time.sleep(2**attempt)
    raise ExternalError(last or f"{provider} no disponible")


def get_json(url: str, *, provider: str, params: dict | None = None) -> dict:
    r = request("GET", url, provider=provider, params=params)
    if r.status_code != 200:
        raise ExternalError(f"{provider} respondió {r.status_code}: {r.text[:200]}")
    try:
        return r.json()
    except ValueError:
        raise ExternalError(f"{provider} devolvió una respuesta que no es JSON")


def cached(db: Session, key: str, provider: str, loader, max_age_days: int = EXTERNAL_CACHE_DAYS) -> tuple[dict, bool]:
    """Devuelve (payload, desde_cache). Guarda la respuesta del loader para reutilizarla."""
    row = db.get(ExternalCache, key)
    if row and aware(row.fetched_at) > utcnow() - timedelta(days=max_age_days):
        return row.payload, True
    payload = loader()
    if row:
        row.payload, row.fetched_at = payload, utcnow()
    else:
        db.add(ExternalCache(key=key, provider=provider, payload=payload))
    db.commit()
    return payload, False
