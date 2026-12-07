"""Cobertura del suelo: ESA WorldCover (tiles COG de 3°x3°) y CN ponderado por área con la tabla clase-CN."""

import math
import os

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import WORLDCOVER_URL
from ..models import LandCoverCatalog
from .external import ExternalError

# Lectura de COG por HTTP sin listar directorios remotos.
os.environ.setdefault("GDAL_DISABLE_READDIR_ON_OPEN", "EMPTY_DIR")
os.environ.setdefault("CPL_VSIL_CURL_ALLOWED_EXTENSIONS", ".tif")


def tile_name(lng: float, lat: float) -> str:
    lat0 = math.floor(lat / 3) * 3
    lng0 = math.floor(lng / 3) * 3
    return f"{'N' if lat0 >= 0 else 'S'}{abs(lat0):02d}{'E' if lng0 >= 0 else 'W'}{abs(lng0):03d}"


def tiles_for_bounds(west: float, south: float, east: float, north: float) -> list[str]:
    names = []
    for lat in range(math.floor(south / 3) * 3, math.floor(north / 3) * 3 + 1, 3):
        for lng in range(math.floor(west / 3) * 3, math.floor(east / 3) * 3 + 1, 3):
            names.append(tile_name(lng + 0.5, lat + 0.5))
    return names


def worldcover_counts(geometry: dict) -> dict[int, int]:
    """Número de píxeles de 10 m por clase WorldCover dentro del polígono."""
    import rasterio
    from rasterio.errors import RasterioIOError
    from rasterio.features import geometry_mask
    from rasterio.windows import from_bounds

    from .geo import bounds_of

    west, south, east, north = bounds_of(geometry)
    counts: dict[int, int] = {}
    for tile in tiles_for_bounds(west, south, east, north):
        url = "/vsicurl/" + WORLDCOVER_URL.format(tile=tile)
        try:
            with rasterio.Env(GDAL_HTTP_MAX_RETRY="3", GDAL_HTTP_RETRY_DELAY="2"), rasterio.open(url) as ds:
                b = ds.bounds
                w, s, e, n = max(west, b.left), max(south, b.bottom), min(east, b.right), min(north, b.top)
                if w >= e or s >= n:
                    continue
                window = from_bounds(w, s, e, n, ds.transform).round_offsets().round_lengths()
                data = ds.read(1, window=window, boundless=False)
                if data.size == 0:
                    continue
                transform = ds.window_transform(window)
                inside = geometry_mask([geometry], out_shape=data.shape, transform=transform, invert=True, all_touched=True)
                values, n_px = np.unique(data[inside], return_counts=True)
                for v, c in zip(values.tolist(), n_px.tolist()):
                    if v != 0:  # 0 = sin dato
                        counts[int(v)] = counts.get(int(v), 0) + int(c)
        except RasterioIOError as exc:
            if "404" in str(exc) or "does not exist" in str(exc).lower():
                continue  # Tile sobre océano: no existe.
            raise ExternalError(f"No se pudo leer ESA WorldCover ({tile}): {exc}")
    if not counts:
        raise ExternalError("ESA WorldCover no tiene datos dentro de la parcela")
    return counts


def catalog(db: Session) -> list[LandCoverCatalog]:
    return list(db.scalars(select(LandCoverCatalog).order_by(LandCoverCatalog.code)))


def cn_for(entry: LandCoverCatalog, hydro_group: str) -> int:
    return getattr(entry, f"cn_{hydro_group.lower()}")


def weighted_cn(db: Session, counts: dict[int, int], hydro_group: str) -> dict:
    """CN ponderado por área de cada clase y la clase dominante."""
    by_class = {e.worldcover_class: e for e in catalog(db) if e.worldcover_class is not None}
    total = sum(counts.values())
    classes = []
    cn_sum = 0.0
    for cls, n in sorted(counts.items(), key=lambda kv: -kv[1]):
        entry = by_class.get(cls)
        if entry is None:
            continue
        share = n / total
        cn = cn_for(entry, hydro_group)
        cn_sum += cn * share
        classes.append(
            {
                "class": cls,
                "code": entry.code,
                "name": entry.name,
                "percent": round(share * 100, 2),
                "areaM2": round(n * 100.0, 0),  # píxel de 10 m x 10 m
                "cn": cn,
                "reference": entry.reference,
            }
        )
    if not classes:
        raise ExternalError("Las clases de WorldCover no están en el catálogo clase-CN")
    dominant = classes[0]
    cn = int(round(cn_sum))
    return {
        "classes": classes,
        "suggestion": {
            "type": dominant["name"] if dominant["percent"] >= 80 else f"Mixta (predomina {dominant['name'].lower()})",
            "cn": max(30, min(100, cn)),
            "cnExact": round(cn_sum, 2),
            "hydroGroup": hydro_group,
            "source": "estimated",
            "provider": "worldcover",
            "method": "CN ponderado por área de las clases ESA WorldCover con la tabla clase-CN (TR-55).",
        },
    }
