import math

from fastapi import HTTPException

EARTH_R = 6378137.0


def _rad(deg: float) -> float:
    return deg * math.pi / 180


def _ring_area(ring: list) -> float:
    """Área (m²) con proyección equirrectangular local. Suficiente para parcelas agrícolas."""
    lat0 = _rad(sum(p[1] for p in ring) / len(ring))
    pts = [(EARTH_R * _rad(lng) * math.cos(lat0), EARTH_R * _rad(lat)) for lng, lat in ring]
    total = 0.0
    for i in range(len(pts)):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % len(pts)]
        total += x1 * y2 - x2 * y1
    return abs(total) / 2


def polygon_area_m2(geometry: dict) -> float:
    outer, *holes = geometry["coordinates"]
    return max(_ring_area(outer) - sum(_ring_area(h) for h in holes), 0.0)


def validate_polygon(geometry: dict) -> dict:
    if not isinstance(geometry, dict) or geometry.get("type") != "Polygon" or not geometry.get("coordinates"):
        raise HTTPException(422, "La geometría debe ser un Polygon GeoJSON")
    rings = []
    for ring in geometry["coordinates"]:
        try:
            pts = [[float(p[0]), float(p[1])] for p in ring]
        except (TypeError, ValueError, IndexError):
            raise HTTPException(422, "Coordenadas inválidas")
        if len(pts) < 3:
            raise HTTPException(422, "Un anillo necesita al menos 3 vértices")
        if pts[0] != pts[-1]:
            pts.append(list(pts[0]))
        for lng, lat in pts:
            if not (-180 <= lng <= 180 and -90 <= lat <= 90):
                raise HTTPException(422, "Coordenadas fuera de rango")
        rings.append(pts)
    return {"type": "Polygon", "coordinates": rings}


def bounds_of(geometry: dict) -> list[float]:
    """[oeste, sur, este, norte] en WGS84."""
    coords = [p for ring in geometry["coordinates"] for p in ring]
    lngs = [p[0] for p in coords]
    lats = [p[1] for p in coords]
    return [min(lngs), min(lats), max(lngs), max(lats)]


def check_parcel_size(area_m2: float) -> None:
    from ..config import MAX_PARCEL_HA

    if area_m2 <= 0:
        raise HTTPException(422, "El polígono no tiene área")
    if MAX_PARCEL_HA and area_m2 / 10000 > MAX_PARCEL_HA:
        raise HTTPException(422, f"La parcela mide {area_m2 / 10000:.1f} ha; el máximo es {MAX_PARCEL_HA:g} ha")


def representative_points(geometry: dict, max_points: int = 5) -> list[tuple[float, float]]:
    """Punto interior representativo y, en parcelas grandes, puntos adicionales dentro del polígono."""
    from shapely.geometry import Point, shape

    poly = shape(geometry)
    center = poly.representative_point()
    points = [(center.x, center.y)]
    if polygon_area_m2(geometry) > 25e4 and max_points > 1:
        west, south, east, north = poly.bounds
        for fx, fy in ((0.25, 0.25), (0.75, 0.25), (0.25, 0.75), (0.75, 0.75)):
            p = Point(west + fx * (east - west), south + fy * (north - south))
            if poly.contains(p):
                points.append((p.x, p.y))
            if len(points) >= max_points:
                break
    return points
