import numpy as np


def _norm(a: np.ndarray, mask: np.ndarray | None = None) -> np.ndarray:
    ref = a if mask is None else a[mask]
    lo, hi = float(ref.min()), float(ref.max())
    return (a - lo) / (hi - lo) if hi > lo else np.zeros_like(a)


def risk_levels(terrain: dict, kind: str, medium: float, high: float) -> np.ndarray:
    """Índice 0-1 por celda y clasificación en 1 (bajo), 2 (medio) y 3 (alto).

    erosión: domina la pendiente. inundación: domina la acumulación y las zonas bajas.
    """
    mask = terrain.get("mask")
    slope = np.clip(_norm(terrain["slope"], mask), 0, 1)
    accum = np.clip(_norm(np.log1p(terrain["acc"]), mask), 0, 1)
    low_ground = 1 - np.clip(_norm(terrain.get("z_raw", terrain["z"]), mask), 0, 1)
    index = 0.75 * slope + 0.25 * accum if kind == "erosion" else 0.6 * accum + 0.4 * low_ground
    return np.where(index >= high, 3, np.where(index >= medium, 2, 1))


def risk_stats(levels: np.ndarray, area_ha: float, mask: np.ndarray | None = None) -> list[dict]:
    """Porcentaje y área por nivel, contando solo las celdas dentro de la parcela."""
    values = levels if mask is None else levels[mask]
    total = values.size
    out = []
    for lvl, name in ((1, "low"), (2, "medium"), (3, "high")):
        pct = float((values == lvl).sum() / total * 100)
        out.append({"level": name, "percent": round(pct, 1), "areaHa": round(area_ha * pct / 100, 2)})
    return out


def runoff_grid(terrain: dict, runoff_mm: float) -> np.ndarray:
    """Escurrimiento espacial: más en pendientes y zonas de acumulación."""
    mask = terrain.get("mask")
    factor = 0.5 + 0.5 * np.clip(_norm(terrain["slope"], mask), 0, 1) + 0.3 * np.clip(_norm(np.log1p(terrain["acc"]), mask), 0, 1)
    return runoff_mm * factor
