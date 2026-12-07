"""Utilidades de prueba: GeoTIFF sintéticos con superficies de solución conocida."""

import io

import numpy as np


def polygon(west, south, east, north):
    return {"type": "Polygon", "coordinates": [[[west, south], [east, south], [east, north], [west, north], [west, south]]]}


def geotiff_utm(bounds, surface, res_m=10.0, crs="EPSG:32615", pad_m=200.0, nodata=None) -> bytes:
    """GeoTIFF en UTM que cubre `bounds` (WGS84) con margen. `surface(x_m, y_m)` da la elevación,
    con x hacia el este e y hacia el norte en metros desde la esquina suroeste del recorte."""
    import rasterio
    from rasterio.transform import from_origin
    from rasterio.warp import transform_bounds

    left, bottom, right, top = transform_bounds("EPSG:4326", crs, *bounds)
    left, bottom, right, top = left - pad_m, bottom - pad_m, right + pad_m, top + pad_m
    w = int(np.ceil((right - left) / res_m))
    h = int(np.ceil((top - bottom) / res_m))
    x = (np.arange(w) + 0.5) * res_m
    y = (h - np.arange(h) - 0.5) * res_m  # fila 0 = norte
    xx, yy = np.meshgrid(x, y)
    z = surface(xx, yy).astype("float32")
    buf = io.BytesIO()
    with rasterio.MemoryFile() as mem:
        with mem.open(driver="GTiff", width=w, height=h, count=1, dtype="float32", crs=crs,
                      transform=from_origin(left, top, res_m, res_m), nodata=nodata) as ds:
            ds.write(z, 1)
        buf.write(mem.read())
    return buf.getvalue()


def valley(slope_east=0.05, side_slope=0.02, base=1000.0, y_center=None):
    """Plano que baja hacia el este con un valle en V a lo largo del centro (el agua converge al eje)."""

    def surface(x, y):
        yc = y_center if y_center is not None else (y.max() + y.min()) / 2
        return base - slope_east * x + side_slope * np.abs(y - yc)

    return surface
