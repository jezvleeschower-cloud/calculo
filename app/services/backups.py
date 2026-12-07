"""Respaldos de la base de datos y restauración (RF-11.7).

SQLite: API de respaldo en caliente de sqlite3. PostgreSQL: pg_dump en formato custom (requiere el
cliente de PostgreSQL en el contenedor). Restaurar se hace con el servicio detenido:

    python -m app.services.backups restore <archivo>
"""

import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy.engine import make_url

from .. import storage
from ..db import DATABASE_URL, IS_SQLITE

BACKUP_DIR = "backups"


def _sqlite_path(url: str = DATABASE_URL) -> Path:
    return Path(make_url(url).database).resolve()


def create_backup() -> dict:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    if IS_SQLITE:
        rel, dest = storage.path_for(BACKUP_DIR, f"runoff-{stamp}.db")
        src = sqlite3.connect(_sqlite_path())
        try:
            out = sqlite3.connect(dest)
            with out:
                src.backup(out)
            out.close()
        finally:
            src.close()
    else:
        if shutil.which("pg_dump") is None:
            raise HTTPException(501, "pg_dump no está instalado en el servidor")
        rel, dest = storage.path_for(BACKUP_DIR, f"runoff-{stamp}.dump")
        url = make_url(DATABASE_URL).set(drivername="postgresql")
        result = subprocess.run(
            ["pg_dump", "--format=custom", f"--file={dest}", url.render_as_string(hide_password=False)],
            capture_output=True, text=True, timeout=1800,
        )
        if result.returncode != 0:
            dest.unlink(missing_ok=True)
            raise HTTPException(500, f"pg_dump falló: {result.stderr[:300]}")
    return _info(dest)


def _info(path: Path) -> dict:
    stat = path.stat()
    return {
        "name": path.name,
        "sizeBytes": stat.st_size,
        "createdAt": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(),
        "engine": "sqlite" if path.suffix == ".db" else "postgresql",
    }


def list_backups() -> list[dict]:
    folder = storage.resolve(BACKUP_DIR)
    if not folder.exists():
        return []
    files = [p for p in folder.iterdir() if p.suffix in (".db", ".dump")]
    return [_info(p) for p in sorted(files, key=lambda p: p.name, reverse=True)]


def restore(name: str, target_url: str = DATABASE_URL) -> None:
    """Restaura un respaldo sobre la base indicada. Detén la API antes de usarlo."""
    path = storage.resolve(f"{BACKUP_DIR}/{Path(name).name}")
    if not path.exists():
        raise FileNotFoundError(path)
    if path.suffix == ".db":
        src = sqlite3.connect(path)
        try:
            out = sqlite3.connect(_sqlite_path(target_url))
            with out:
                src.backup(out)
            out.close()
        finally:
            src.close()
        return
    url = make_url(target_url).set(drivername="postgresql")
    subprocess.run(
        ["pg_restore", "--clean", "--if-exists", "--no-owner", f"--dbname={url.render_as_string(hide_password=False)}", str(path)],
        check=True,
    )


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] == "create":
        print(create_backup())
    elif len(sys.argv) == 3 and sys.argv[1] == "restore":
        restore(sys.argv[2])
        print(f"Restaurado {sys.argv[2]}")
    elif len(sys.argv) == 2 and sys.argv[1] == "list":
        for b in list_backups():
            print(b["name"], b["sizeBytes"], b["createdAt"])
    else:
        print("Uso: python -m app.services.backups create | list | restore <archivo>")
        sys.exit(2)
