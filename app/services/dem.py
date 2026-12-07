"""DEM reales: descarga desde OpenTopography, validación de GeoTIFF cargados y remuestreo a la malla de la parcela."""

import math

import numpy as np

from ..config import (
    DEM_MAX_GRID,
    DEM_MIN_GRID,
    OPENTOPOGRAPHY_API_KEY,
    OPENTOPOGRAPHY_URL,
)
from .external import ExternalError, request

DEM_TYPES = {"COP30", "COP90", "NASADEM", "SRTMGL1", "SRTMGL1_E", "SRTMGL3", "AW3D30", "AW3D30_E", "SRTM15Plus"}
# Margen alrededor de la parcela (grados, ~200 m) para calcular bien las pendientes en el borde.
PAD_DEG = 0.002


def fetch_opentopography(bounds: list[float], demtype: str) -> bytes:
    if not OPENTOPOGRAPHY_API_KEY:
        raise ExternalError(
            "Falta OPENTOPOGRAPHY_API_KEY. Solicita una clave gratuita en opentopography.org y defínela en el .env, "
            "o carga un GeoTIFF propio con POST /parcels/{id}/dem."
        )
    if demtype not in DEM_TYPES:
        raise ExternalError(f"Tipo de DEM no soportado: {demtype}")
    west, south, east, north = bounds
    params = {
        "demtype": demtype,
        "south": round(south - PAD_DEG, 6),
        "north": round(north + PAD_DEG, 6),
        "west": round(west - PAD_DEG, 6),
        "east": round(east + PAD_DEG, 6),
        "outputFormat": "GTiff",
        "API_Key": OPENTOPOGRAPHY_API_KEY,
    }
    r = request("GET", OPENTOPOGRAPHY_URL, provider="OpenTopography", params=params)
    if r.status_code != 200 or not r.content[:4] in (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"):
        raise ExternalError(f"OpenTopography respondió {r.status_code}: {r.text[:300]}")
    return r.content


def inspect_geotiff(path) -> dict:
    """Valida el GeoTIFF y devuelve metadatos: CRS, límites en WGS84, resolución en metros."""
    import rasterio
    from rasterio.errors import RasterioIOError
    from rasterio.warp import transform_bounds

    try:
        with rasterio.open(path) as ds:
            if ds.crs is None:
                raise ExternalError("El GeoTIFF no tiene sistema de referencia (CRS)")
            if ds.count < 1:
                raise ExternalError("El GeoTIFF no tiene bandas")
            west, south, east, north = transform_bounds(ds.crs, "EPSG:4326", *ds.bounds, densify_pts=21)
            if ds.crs.is_geographic:
                lat = math.radians((south + north) / 2)
                res_m = max(abs(ds.res[0]) * 111320 * math.cos(lat), abs(ds.res[1]) * 110574)
            else:
                res_m = max(abs(ds.res[0]), abs(ds.res[1])) * (ds.crs.linear_units_factor[1] if ds.crs.linear_units_factor else 1)
            return {
                "crs": ds.crs.to_string(),
                "bounds": [west, south, east, north],
                "resolution_m": round(float(res_m), 2),
                "width": ds.width,
                "height": ds.height,
            }
    except RasterioIOError as exc:
        raise ExternalError(f"El archivo no es un GeoTIFF válido: {exc}")


def covers(dem_bounds: list[float], parcel_bounds: list[float], tol: float = 1e-6) -> bool:
    w, s, e, n = dem_bounds
    pw, ps, pe, pn = parcel_bounds
    return w <= pw + tol and s <= ps + tol and e >= pe - tol and n >= pn - tol


def grid_shape(bounds: list[float], resolution_m: float) -> tuple[int, int]:
    """Tamaño de malla: resolución nativa, acotada entre DEM_MIN_GRID y DEM_MAX_GRID celdas por lado."""
    west, south, east, north = bounds
    lat = math.radians((south + north) / 2)
    width_m = max((east - west) * 111320 * math.cos(lat), 1.0)
    height_m = max((north - south) * 110574, 1.0)
    cell = max(resolution_m, max(width_m, height_m) / (DEM_MAX_GRID - 1))
    cell = min(cell, min(width_m, height_m) / (DEM_MIN_GRID - 1))
    w = int(min(DEM_MAX_GRID, max(DEM_MIN_GRID, round(width_m / cell) + 1)))
    h = int(min(DEM_MAX_GRID, max(DEM_MIN_GRID, round(height_m / cell) + 1)))
    return h, w


def grid_transform(bounds: list[float], shape: tuple[int, int]):
    """Malla con centros de celda en los bordes de la parcela (misma convención que el DEM sintético)."""
    from rasterio.transform import from_origin

    west, south, east, north = bounds
    h, w = shape
    dx = (east - west) / (w - 1)
    dy = (north - south) / (h - 1)
    return from_origin(west - dx / 2, north + dy / 2, dx, dy)


def read_to_grid(path, bounds: list[float], shape: tuple[int, int]) -> np.ndarray:
    """Remuestrea (bilineal) el DEM a la malla de la parcela en EPSG:4326."""
    import rasterio
    from rasterio.warp import Resampling, reproject

    dst = np.full(shape, np.nan, dtype="float64")
    with rasterio.open(path) as ds:
        src = ds.read(1, masked=True).astype("float64").filled(np.nan)
        reproject(
            source=src,
            destination=dst,
            src_transform=ds.transform,
            src_crs=ds.crs,
            src_nodata=np.nan,
            dst_transform=grid_transform(bounds, shape),
            dst_crs="EPSG:4326",
            dst_nodata=np.nan,
            resampling=Resampling.bilinear,
        )
    missing = np.isnan(dst)
    if missing.mean() > 0.2:
        raise ExternalError("El DEM no cubre la parcela o tiene demasiadas celdas sin dato")
    if missing.any():
        dst = _fill_nan(dst)
    return dst


def _fill_nan(a: np.ndarray) -> np.ndarray:
    """Rellena huecos pequeños con el promedio de vecinos, iterando hacia adentro."""
    a = a.copy()
    for _ in range(max(a.shape)):
        missing = np.isnan(a)
        if not missing.any():
            break
        padded = np.pad(a, 1, constant_values=np.nan)
        stack = np.stack([padded[1 + dr : 1 + dr + a.shape[0], 1 + dc : 1 + dc + a.shape[1]]
                          for dr in (-1, 0, 1) for dc in (-1, 0, 1) if dr or dc])
        with np.errstate(invalid="ignore"):
            mean = np.nanmean(stack, axis=0)
        a[missing] = mean[missing]
    return a


def sample(path, lng: float, lat: float) -> float | None:
    import rasterio
    from rasterio.warp import transform

    with rasterio.open(path) as ds:
        xs, ys = transform("EPSG:4326", ds.crs, [lng], [lat])
        row, col = ds.index(xs[0], ys[0])
        if not (0 <= row < ds.height and 0 <= col < ds.width):
            return None
        value = next(ds.sample([(xs[0], ys[0])], masked=True))[0]
        return None if np.ma.is_masked(value) else round(float(value), 2)
