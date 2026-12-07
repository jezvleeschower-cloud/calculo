"""Valida el cálculo de terreno contra una referencia externa (QGIS o WhiteboxTools). Criterio de F2.

Pasos para cada parcela real:
1. Descarga o reúne el DEM (el mismo que usa la API: POST /parcels/{id}/dem/fetch o el GeoTIFF cargado).
2. En QGIS: Ráster > Análisis > Pendiente (grados) sobre ese DEM  ->  slope_ref.tif
   En WhiteboxTools: FillDepressions + D8FlowAccumulation (out_type=cells)  ->  acc_ref.tif
3. Ejecuta:

    python scripts/validate_reference.py --dem dem.tif --parcel parcela.geojson \
        --slope-ref slope_ref.tif --acc-ref acc_ref.tif --out validacion.json

Reporta el error de pendiente (MAE, RMSE, sesgo), la correlación de la acumulación (log) y el
traslape de cauces. Criterio sugerido: MAE de pendiente < 1° y traslape de cauces (Jaccard) > 0.6.
"""

import argparse
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services import dem as dem_service  # noqa: E402
from app.services.geo import bounds_of  # noqa: E402
from app.services.terrain import build  # noqa: E402


def load_geometry(path: str) -> dict:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if data.get("type") == "FeatureCollection":
        data = data["features"][0]
    return data.get("geometry", data)


def compare(dem_path: str, geometry: dict, slope_ref: str | None, acc_ref: str | None, stream_pct: float) -> dict:
    bounds = bounds_of(geometry)
    meta = dem_service.inspect_geotiff(dem_path)
    shape = dem_service.grid_shape(bounds, meta["resolution_m"])
    t = build(dem_service.read_to_grid(dem_path, bounds, shape), bounds, geometry)
    m = t["mask"]
    report = {"dem": dem_path, "grid": list(shape), "resolutionM": round(max(t["dx"], t["dy"]), 2), "cellsInParcel": int(m.sum())}
    if slope_ref:
        ref = dem_service.read_to_grid(slope_ref, bounds, shape)
        diff = t["slope"][m] - ref[m]
        report["slope"] = {
            "maeDeg": round(float(np.abs(diff).mean()), 3),
            "rmseDeg": round(float(np.sqrt((diff**2).mean())), 3),
            "biasDeg": round(float(diff.mean()), 3),
            "meanOursDeg": round(float(t["slope"][m].mean()), 3),
            "meanRefDeg": round(float(ref[m].mean()), 3),
        }
    if acc_ref:
        ref = dem_service.read_to_grid(acc_ref, bounds, shape)
        # La referencia puede estar a otra resolución: se compara en escala logarítmica y por cauces.
        ours_l, ref_l = np.log1p(t["acc"][m]), np.log1p(np.clip(ref[m], 0, None))
        thr_o, thr_r = np.percentile(ours_l, stream_pct), np.percentile(ref_l, stream_pct)
        s_o, s_r = ours_l >= thr_o, ref_l >= thr_r
        report["accumulation"] = {
            "pearsonLog": round(float(np.corrcoef(ours_l, ref_l)[0, 1]), 3),
            "streamPercentile": stream_pct,
            "streamJaccard": round(float((s_o & s_r).sum() / max((s_o | s_r).sum(), 1)), 3),
        }
    return report


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dem", required=True)
    ap.add_argument("--parcel", required=True, help="GeoJSON con el polígono de la parcela (WGS84)")
    ap.add_argument("--slope-ref")
    ap.add_argument("--acc-ref")
    ap.add_argument("--stream-pct", type=float, default=95)
    ap.add_argument("--out")
    args = ap.parse_args()
    report = compare(args.dem, load_geometry(args.parcel), args.slope_ref, args.acc_ref, args.stream_pct)
    text = json.dumps(report, indent=2, ensure_ascii=False)
    print(text)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
