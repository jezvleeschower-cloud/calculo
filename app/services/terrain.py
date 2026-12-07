"""Terreno de la parcela.

Si la parcela tiene un DEM listo (OpenTopography o GeoTIFF cargado), se remuestrea a la malla de la
parcela. Si no, y ALLOW_SYNTHETIC_DEM=true, se usa el terreno sintético determinista del MVP, marcado
como `synthetic`. Sobre la malla se calculan: relleno de depresiones (priority-flood), pendientes,
dirección de flujo D8 y acumulación. El resultado se guarda en `result_layers` (archivo .npz) y en memoria.
"""

import hashlib
import heapq
import json
import math

import numpy as np
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import ALLOW_SYNTHETIC_DEM
from ..models import DemFile, Parcel, ResultLayer
from .. import storage
from .geo import bounds_of

SIZE = 60
OFFSETS = [(-1, 0), (-1, 1), (0, 1), (1, 1), (1, 0), (1, -1), (0, -1), (-1, -1)]
_cache: dict[str, dict] = {}
ARRAYS = ("z_raw", "z", "slope", "dirs", "acc", "mask")


def _hash01(text: str) -> float:
    return int.from_bytes(hashlib.sha256(text.encode()).digest()[:8], "big") / 2**64


def generate_dem(parcel_id: str, size: int = SIZE) -> np.ndarray:
    p1, p2, p3 = (_hash01(parcel_id + s) for s in "abc")
    x = np.linspace(0, 1, size)[None, :]
    y = np.linspace(0, 1, size)[:, None]  # fila 0 = norte
    tau = 2 * np.pi
    z = (
        600
        + 40 * (0.6 * (1 - y) + 0.4 * (1 - x))
        + 6 * np.sin(tau * (x * 1.5 + p1)) * np.cos(tau * (y * 1.2 + p2))
        + 3 * np.sin(tau * (x * 3 + y * 2 + p3))
    )
    return np.round(z, 1)


def cell_size_m(west: float, south: float, east: float, north: float, shape: tuple[int, int] = (SIZE, SIZE)) -> tuple[float, float]:
    h, w = shape
    lat = math.radians((south + north) / 2)
    dx = (east - west) * 111320 * math.cos(lat) / (w - 1)
    dy = (north - south) * 110574 / (h - 1)
    return dx, dy


def slope_deg(z: np.ndarray, dx: float, dy: float) -> np.ndarray:
    dz_dy, dz_dx = np.gradient(z, dy, dx)
    return np.degrees(np.arctan(np.hypot(dz_dx, dz_dy)))


def fill_depressions(z: np.ndarray, epsilon: float = 1e-4) -> np.ndarray:
    """Relleno de depresiones priority-flood con pendiente mínima (Barnes et al., 2014).

    El agua sale por el borde de la malla; cada celda interior queda con al menos un vecino más bajo.
    """
    h, w = z.shape
    filled = z.astype("float64").copy()
    closed = np.zeros((h, w), dtype=bool)
    heap: list[tuple[float, int, int]] = []
    for r in range(h):
        for c in (0, w - 1):
            if not closed[r, c]:
                closed[r, c] = True
                heapq.heappush(heap, (filled[r, c], r, c))
    for c in range(1, w - 1):
        for r in (0, h - 1):
            if not closed[r, c]:
                closed[r, c] = True
                heapq.heappush(heap, (filled[r, c], r, c))
    while heap:
        zc, r, c = heapq.heappop(heap)
        for dr, dc in OFFSETS:
            rr, cc = r + dr, c + dc
            if 0 <= rr < h and 0 <= cc < w and not closed[rr, cc]:
                closed[rr, cc] = True
                if filled[rr, cc] <= zc:
                    filled[rr, cc] = zc + epsilon
                heapq.heappush(heap, (filled[rr, cc], rr, cc))
    return filled


def d8(z: np.ndarray, dx: float = 1.0, dy: float = 1.0) -> tuple[np.ndarray, np.ndarray]:
    """Dirección de flujo D8 (índice plano del vecino de mayor caída, -1 si sale) y acumulación de celdas."""
    h, w = z.shape
    padded = np.pad(z.astype("float64"), 1, constant_values=np.inf)
    diag = math.hypot(dx, dy)
    best_drop = np.zeros((h, w))
    best = np.full((h, w), -1, dtype=np.int64)
    rows, cols = np.indices((h, w))
    for dr, dc in OFFSETS:
        neighbor = padded[1 + dr : 1 + dr + h, 1 + dc : 1 + dc + w]
        dist = diag if dr and dc else (dy if dr else dx)
        drop = (z - neighbor) / dist
        better = drop > best_drop
        best_drop = np.where(better, drop, best_drop)
        best = np.where(better, (rows + dr) * w + (cols + dc), best)
    direction = best.ravel()
    acc = np.ones(h * w)
    # De mayor a menor elevación: cuando una celda se procesa, ya recibió toda su área aguas arriba.
    for idx in np.argsort(-z.ravel(), kind="stable"):
        target = direction[idx]
        if target >= 0:
            acc[target] += acc[idx]
    return direction.reshape(h, w), acc.reshape(h, w)


def polygon_mask(geometry: dict, bounds: list[float], shape: tuple[int, int]) -> np.ndarray:
    from rasterio.features import geometry_mask

    from .dem import grid_transform

    mask = geometry_mask([geometry], out_shape=shape, transform=grid_transform(bounds, shape), invert=True, all_touched=True)
    return mask if mask.any() else np.ones(shape, dtype=bool)


def build(z_raw: np.ndarray, bounds: list[float], geometry: dict) -> dict:
    west, south, east, north = bounds
    dx, dy = cell_size_m(west, south, east, north, z_raw.shape)
    z = fill_depressions(z_raw)
    direction, acc = d8(z, dx, dy)
    return {
        "bounds": [west, south, east, north],
        "z_raw": z_raw,
        "z": z,
        "slope": slope_deg(z_raw, dx, dy),
        "dirs": direction,
        "acc": acc,
        "mask": polygon_mask(geometry, bounds, z_raw.shape),
        "dx": dx,
        "dy": dy,
    }


def active_dem(db: Session, parcel_id: str) -> DemFile | None:
    return db.scalar(
        select(DemFile)
        .where(DemFile.parcel_id == parcel_id, DemFile.status == "ready")
        .order_by(DemFile.created_at.desc())
        .limit(1)
    )


def _geometry_hash(geometry: dict) -> str:
    return hashlib.sha256(json.dumps(geometry, sort_keys=True).encode()).hexdigest()[:12]


_ACTIVE = object()


def terrain_for(db: Session, parcel: Parcel, dem=_ACTIVE) -> dict:
    """Terreno de la parcela con su DEM activo, o con el DEM indicado (para comparar periodos)."""
    if dem is _ACTIVE:
        dem = active_dem(db, parcel.id)
    if dem is None and not ALLOW_SYNTHETIC_DEM:
        raise HTTPException(409, "La parcela no tiene DEM. Descárgalo (POST /dem/fetch) o carga un GeoTIFF (POST /dem).")
    dem_key = f"{dem.id if dem else 'synthetic'}:{_geometry_hash(parcel.geometry)}"
    cache_key = f"{parcel.id}|{dem_key}"
    if cache_key in _cache:
        return _cache[cache_key]

    bundle = _load_layer(db, parcel.id, dem_key)
    if bundle is None:
        bounds = bounds_of(parcel.geometry)
        if dem is None:
            z_raw = generate_dem(parcel.id)
        else:
            from .dem import grid_shape, read_to_grid

            z_raw = np.round(read_to_grid(storage.resolve(dem.path), bounds, grid_shape(bounds, dem.resolution_m or 30)), 2)
        bundle = build(z_raw, bounds, parcel.geometry)
        _save_layer(db, parcel.id, dem_key, bundle)

    if dem is None:
        bundle["source"] = {"key": "synthetic", "kind": "estimated", "demId": None, "dataset": None, "nativeResolutionM": None}
    else:
        bundle["source"] = {
            "key": dem.source,
            "kind": "measured" if dem.source == "upload" else "estimated",
            "demId": dem.id,
            "dataset": dem.dataset,
            "nativeResolutionM": dem.resolution_m,
        }
    _cache[cache_key] = bundle
    return bundle


def _load_layer(db: Session, parcel_id: str, dem_key: str) -> dict | None:
    row = db.scalar(select(ResultLayer).where(ResultLayer.parcel_id == parcel_id, ResultLayer.dem_key == dem_key))
    if row is None:
        return None
    try:
        with np.load(storage.resolve(row.path)) as data:
            bundle = {k: data[k] for k in ARRAYS}
            meta = json.loads(str(data["meta"]))
    except (OSError, KeyError, ValueError):
        db.delete(row)
        db.commit()
        return None
    bundle["mask"] = bundle["mask"].astype(bool)
    return {**bundle, **meta}


def _save_layer(db: Session, parcel_id: str, dem_key: str, bundle: dict) -> None:
    rel, path = storage.path_for("layers", parcel_id, dem_key.replace(":", "_") + ".npz")
    meta = {"bounds": bundle["bounds"], "dx": bundle["dx"], "dy": bundle["dy"]}
    with open(path, "wb") as fh:
        np.savez_compressed(fh, **{k: bundle[k] for k in ARRAYS}, meta=json.dumps(meta))
    variables = {
        "elevation": {"unit": "m", "min": float(bundle["z_raw"].min()), "max": float(bundle["z_raw"].max())},
        "slope": {"unit": "°", "min": float(bundle["slope"].min()), "max": float(bundle["slope"].max())},
        "accumulation": {"unit": "celdas", "min": float(bundle["acc"].min()), "max": float(bundle["acc"].max())},
    }
    db.add(ResultLayer(parcel_id=parcel_id, dem_key=dem_key, variables=variables, path=rel))
    db.commit()


def forget_terrain(parcel_id: str) -> None:
    for key in [k for k in _cache if k.startswith(parcel_id + "|")]:
        _cache.pop(key, None)


def lnglat_of(terrain: dict, idx: int) -> list[float]:
    h, w = terrain["z"].shape
    west, south, east, north = terrain["bounds"]
    r, c = divmod(int(idx), w)
    return [round(west + c / (w - 1) * (east - west), 6), round(north - r / (h - 1) * (north - south), 6)]


def flow_paths(terrain: dict, percentile: float = 92) -> dict:
    """Celdas de alta acumulación como LineString desde la celda hacia su vecino de descenso."""
    acc, dirs, mask = terrain["acc"], terrain["dirs"], terrain["mask"]
    threshold = np.percentile(acc[mask], percentile)
    w = acc.shape[1]
    cell_ha = terrain["dx"] * terrain["dy"] / 10000
    features = []
    rows, cols = np.where((acc >= threshold) & mask)
    for r, c in zip(rows, cols):
        idx = int(r * w + c)
        target = int(dirs.ravel()[idx])
        if target < 0 or acc[r, c] < 2:
            continue
        features.append(
            {
                "type": "Feature",
                "properties": {"accumulation": int(acc[r, c]), "contributingAreaHa": round(float(acc[r, c]) * cell_ha, 3)},
                "geometry": {"type": "LineString", "coordinates": [lnglat_of(terrain, idx), lnglat_of(terrain, target)]},
            }
        )
    return {"type": "FeatureCollection", "features": features}
