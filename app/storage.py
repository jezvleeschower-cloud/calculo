"""Almacenamiento de archivos (DEM, capas de resultado, reportes, respaldos).

Local en STORAGE_DIR. Las rutas guardadas en la base son relativas, de modo que el mismo esquema
sirve para un almacenamiento de objetos (S3 o compatible) cambiando solo este módulo.
"""

from pathlib import Path

from fastapi import HTTPException

from .config import STORAGE_DIR


def path_for(*parts: str) -> tuple[str, Path]:
    """Devuelve (ruta relativa para la base, ruta absoluta) y crea la carpeta."""
    rel = "/".join(parts)
    absolute = resolve(rel)
    absolute.parent.mkdir(parents=True, exist_ok=True)
    return rel, absolute


def resolve(rel: str) -> Path:
    absolute = (STORAGE_DIR / rel).resolve()
    if STORAGE_DIR not in absolute.parents:
        raise HTTPException(400, "Ruta de almacenamiento inválida")
    return absolute


def remove(rel: str | None) -> None:
    if rel:
        p = resolve(rel)
        if p.exists():
            p.unlink()
