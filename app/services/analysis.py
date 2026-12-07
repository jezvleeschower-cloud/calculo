"""Análisis hidrológico sobre la malla: cauces (RF-05.6), convergencias (RF-05.7), puntos de
concentración (RF-05.8), susceptibilidad con umbrales (RF-08.6) e impacto de vecinos (RF-08.9)."""

from collections import deque

import numpy as np

from .terrain import OFFSETS, lnglat_of

DEFAULT_THRESHOLDS = {
    # Pendiente en grados: >= medium es medio, >= high es alto (erosión).
    "slopeDeg": {"medium": 5.0, "high": 15.0},
    # Área de aporte en hectáreas: >= medium es medio, >= high es alto (erosión concentrada e inundación).
    "flowAccumulationHa": {"medium": 1.0, "high": 5.0},
    # Altura sobre el punto más bajo de la parcela en metros: <= medium es medio, <= high es alto (inundación).
    "relativeHeightM": {"medium": 2.0, "high": 0.5},
    # Profundidad mínima para considerar una depresión (m).
    "depressionDepthM": 0.05,
}


def _cell_ha(t: dict) -> float:
    return t["dx"] * t["dy"] / 10000


def _feature(geom_type: str, coords, **props) -> dict:
    return {"type": "Feature", "properties": props, "geometry": {"type": geom_type, "coordinates": coords}}


def _inflows(dirs: np.ndarray) -> list[list[int]]:
    flat = dirs.ravel()
    inflow: list[list[int]] = [[] for _ in range(flat.size)]
    for idx, target in enumerate(flat):
        if target >= 0:
            inflow[target].append(idx)
    return inflow


def channel_threshold_cells(t: dict, min_area_ha: float | None) -> float:
    cells_in = int(t["mask"].sum())
    if min_area_ha is not None:
        return max(2.0, min_area_ha / _cell_ha(t))
    # Por defecto: 2 % del área de la parcela, al menos 5 celdas.
    return max(5.0, 0.02 * cells_in)


def strahler(t: dict, stream: np.ndarray, inflow: list[list[int]]) -> np.ndarray:
    flat_stream = stream.ravel()
    order = np.zeros(flat_stream.size, dtype=int)
    for idx in np.argsort(-t["z"].ravel(), kind="stable"):
        if not flat_stream[idx]:
            continue
        ups = [order[u] for u in inflow[idx] if flat_stream[u]]
        if not ups:
            order[idx] = 1
        else:
            top = max(ups)
            order[idx] = top + 1 if ups.count(top) >= 2 else top
    return order.reshape(stream.shape)


def channels(t: dict, min_area_ha: float | None = None) -> dict:
    """Red de cauces naturales (celdas con área de aporte >= umbral) en tramos entre confluencias,
    más drenes sugeridos que vacían cada depresión hacia el cauce o la salida más cercana."""
    acc, dirs, mask = t["acc"], t["dirs"], t["mask"]
    thr = channel_threshold_cells(t, min_area_ha)
    stream = (acc >= thr) & mask
    flat_stream = stream.ravel()
    flat_dirs = dirs.ravel()
    inflow = _inflows(dirs)
    order = strahler(t, stream, inflow).ravel()
    cell_ha = _cell_ha(t)

    def stream_inflows(idx):
        return [u for u in inflow[idx] if flat_stream[u]]

    starts = [i for i in np.flatnonzero(flat_stream) if len(stream_inflows(i)) != 1]
    features = []
    for start in starts:
        path = [int(start)]
        cur = int(start)
        while True:
            nxt = int(flat_dirs[cur])
            if nxt < 0:
                break
            path.append(nxt)
            if not flat_stream[nxt] or len(stream_inflows(nxt)) != 1:
                break
            cur = nxt
        if len(path) < 2:
            continue
        features.append(
            _feature(
                "LineString",
                [lnglat_of(t, i) for i in path],
                kind="natural",
                order=int(order[path[0]]),
                maxAccumulation=int(acc.ravel()[path[-1]]),
                contributingAreaHa=round(float(acc.ravel()[path[-1]]) * cell_ha, 3),
                lengthM=round(_path_length(t, path), 1),
            )
        )

    for dep in depressions(t):
        path = [dep["cell"]]
        cur = dep["cell"]
        for _ in range(acc.size):
            nxt = int(flat_dirs[cur])
            if nxt < 0:
                break
            path.append(nxt)
            if flat_stream[nxt] or not mask.ravel()[nxt]:
                break
            cur = nxt
        if len(path) >= 2:
            features.append(
                _feature(
                    "LineString",
                    [lnglat_of(t, i) for i in path],
                    kind="suggested_drain",
                    drainsDepressionM3=dep["volumeM3"],
                    lengthM=round(_path_length(t, path), 1),
                )
            )
    return {
        "type": "FeatureCollection",
        "properties": {"thresholdCells": round(thr, 1), "thresholdHa": round(thr * cell_ha, 3)},
        "features": features,
    }


def _path_length(t: dict, path: list[int]) -> float:
    w = t["z"].shape[1]
    total = 0.0
    for a, b in zip(path, path[1:]):
        ra, ca = divmod(a, w)
        rb, cb = divmod(b, w)
        total += float(np.hypot((ca - cb) * t["dx"], (ra - rb) * t["dy"]))
    return total


def convergence(t: dict, min_area_ha: float | None = None) -> dict:
    """Celdas donde se unen dos o más rutas con área de aporte significativa."""
    acc, dirs, mask = t["acc"], t["dirs"], t["mask"]
    thr = channel_threshold_cells(t, min_area_ha) / 2
    flat_acc = acc.ravel()
    inflow = _inflows(dirs)
    cell_ha = _cell_ha(t)
    features = []
    for idx in np.flatnonzero(mask.ravel()):
        strong = [u for u in inflow[idx] if flat_acc[u] >= thr]
        if len(strong) >= 2:
            features.append(
                _feature(
                    "Point",
                    lnglat_of(t, idx),
                    inflows=len(strong),
                    accumulation=int(flat_acc[idx]),
                    contributingAreaHa=round(float(flat_acc[idx]) * cell_ha, 3),
                    convergenceIndex=round(sum(float(flat_acc[u]) for u in strong) / float(flat_acc[idx]), 3),
                )
            )
    features.sort(key=lambda f: -f["properties"]["accumulation"])
    return {"type": "FeatureCollection", "properties": {"thresholdCells": round(thr, 1)}, "features": features}


def depressions(t: dict, min_depth: float = DEFAULT_THRESHOLDS["depressionDepthM"]) -> list[dict]:
    """Depresiones del DEM original (diferencia con el DEM rellenado), agrupadas por vecindad."""
    depth = t["z"] - t["z_raw"]
    wet = (depth > min_depth) & t["mask"]
    h, w = depth.shape
    seen = np.zeros_like(wet)
    out = []
    cell_m2 = t["dx"] * t["dy"]
    for r0, c0 in zip(*np.nonzero(wet)):
        if seen[r0, c0]:
            continue
        cells = []
        queue = deque([(r0, c0)])
        seen[r0, c0] = True
        while queue:
            r, c = queue.popleft()
            cells.append((r, c))
            for dr, dc in OFFSETS:
                rr, cc = r + dr, c + dc
                if 0 <= rr < h and 0 <= cc < w and wet[rr, cc] and not seen[rr, cc]:
                    seen[rr, cc] = True
                    queue.append((rr, cc))
        deepest = max(cells, key=lambda rc: depth[rc])
        out.append(
            {
                "cell": int(deepest[0] * w + deepest[1]),
                "maxDepthM": round(float(depth[deepest]), 3),
                "areaM2": round(len(cells) * cell_m2, 1),
                "volumeM3": round(float(sum(depth[rc] for rc in cells)) * cell_m2, 1),
            }
        )
    out.sort(key=lambda d: -d["volumeM3"])
    return out


def outlets(t: dict, min_area_ha: float | None = None) -> list[dict]:
    """Celdas de la parcela por donde el agua sale (su vecino aguas abajo está fuera de la parcela)."""
    acc, dirs, mask = t["acc"], t["dirs"], t["mask"]
    flat_mask = mask.ravel()
    flat_dirs = dirs.ravel()
    flat_acc = acc.ravel()
    thr = channel_threshold_cells(t, min_area_ha) / 2
    cells_in = float(mask.sum())
    cell_ha = _cell_ha(t)
    out = []
    for idx in np.flatnonzero(flat_mask):
        target = int(flat_dirs[idx])
        if (target < 0 or not flat_mask[target]) and flat_acc[idx] >= thr:
            out.append(
                {
                    "cell": int(idx),
                    "target": target,
                    "accumulation": int(flat_acc[idx]),
                    "contributingAreaHa": round(float(flat_acc[idx]) * cell_ha, 3),
                    "sharePct": round(100 * min(float(flat_acc[idx]), cells_in) / cells_in, 1),
                }
            )
    out.sort(key=lambda o: -o["accumulation"])
    return out


def concentration_points(t: dict, min_area_ha: float | None = None) -> dict:
    features = [
        _feature(
            "Point",
            lnglat_of(t, o["cell"]),
            type="outlet",
            accumulation=o["accumulation"],
            contributingAreaHa=o["contributingAreaHa"],
            sharePct=o["sharePct"],
        )
        for o in outlets(t, min_area_ha)
    ]
    features += [
        _feature("Point", lnglat_of(t, d["cell"]), type="depression", maxDepthM=d["maxDepthM"], areaM2=d["areaM2"], volumeM3=d["volumeM3"])
        for d in depressions(t)
    ]
    return {"type": "FeatureCollection", "features": features}


# ---------------------------------------------------------------- susceptibilidad


def merge_thresholds(stored: dict | None) -> dict:
    merged = {k: (dict(v) if isinstance(v, dict) else v) for k, v in DEFAULT_THRESHOLDS.items()}
    for k, v in (stored or {}).items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k].update(v)
        elif k in merged:
            merged[k] = v
    return merged


def _level_ge(values: np.ndarray, medium: float, high: float) -> np.ndarray:
    return np.where(values >= high, 3, np.where(values >= medium, 2, 1))


def _level_le(values: np.ndarray, medium: float, high: float) -> np.ndarray:
    return np.where(values <= high, 3, np.where(values <= medium, 2, 1))


def susceptibility(t: dict, kind: str, thresholds: dict) -> np.ndarray:
    """Nivel 1-3 por celda. Erosión: pendiente, subiendo un nivel donde el flujo concentrado es alto.
    Inundación: el mayor entre área de aporte y altura relativa baja."""
    flow_ha = t["acc"] * _cell_ha(t)
    flow = _level_ge(flow_ha, thresholds["flowAccumulationHa"]["medium"], thresholds["flowAccumulationHa"]["high"])
    if kind == "erosion":
        slope = _level_ge(t["slope"], thresholds["slopeDeg"]["medium"], thresholds["slopeDeg"]["high"])
        return np.where((flow == 3) & (slope >= 2), np.minimum(slope + 1, 3), slope)
    z = t["z_raw"]
    rel = z - float(z[t["mask"]].min())
    height = _level_le(rel, thresholds["relativeHeightM"]["medium"], thresholds["relativeHeightM"]["high"])
    return np.maximum(flow, height)


# ---------------------------------------------------------------- vecinos


def downstream_ray(t: dict, outlet: dict, length_m: float = 150.0) -> list[list[float]]:
    """Segmento desde la salida en la dirección del último paso de flujo (o hacia el borde más cercano)."""
    h, w = t["z"].shape
    r, c = divmod(outlet["cell"], w)
    if outlet["target"] >= 0:
        tr, tc = divmod(outlet["target"], w)
        dr, dc = tr - r, tc - c
    else:  # Sale por el borde de la malla.
        dr = -1 if r == 0 else (1 if r == h - 1 else 0)
        dc = -1 if c == 0 else (1 if c == w - 1 else 0)
    if dr == 0 and dc == 0:
        dr = 1
    start = lnglat_of(t, outlet["cell"])
    norm = float(np.hypot(dc * t["dx"], dr * t["dy"]))
    west, south, east, north = t["bounds"]
    deg_per_m_lng = (east - west) / ((w - 1) * t["dx"])
    deg_per_m_lat = (north - south) / ((h - 1) * t["dy"])
    end = [
        start[0] + dc * t["dx"] / norm * length_m * deg_per_m_lng,
        start[1] - dr * t["dy"] / norm * length_m * deg_per_m_lat,
    ]
    return [start, [round(end[0], 6), round(end[1], 6)]]
