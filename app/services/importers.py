"""Lectura de archivos de importación: GeoJSON, Shapefile (.zip), CSV y Excel (RF-01.3, RF-01.5, RF-04.8)."""

import csv
import io
import json
import zipfile
from pathlib import PurePath

from fastapi import HTTPException

NAME_FIELDS = ("name", "nombre", "parcela", "parcel")


class RowError(Exception):
    pass


def _polygons(geom: dict) -> list[dict]:
    if not isinstance(geom, dict):
        return []
    if geom.get("type") == "Polygon":
        return [geom]
    if geom.get("type") == "MultiPolygon":
        return [{"type": "Polygon", "coordinates": c} for c in geom["coordinates"]]
    return []


def _name_from(props: dict | None, fallback: str) -> str:
    for key, value in (props or {}).items():
        if key.lower() in NAME_FIELDS and value not in (None, ""):
            return str(value)[:160]
    return fallback


def parse_parcels(filename: str, content: bytes) -> list[dict]:
    """Devuelve [{name, geometry, row}] en WGS84. Lanza 422 si el formato no se reconoce."""
    suffix = PurePath(filename.lower()).suffix
    base = PurePath(filename).stem
    if suffix in (".geojson", ".json"):
        return _from_geojson(content, base)
    if suffix == ".zip":
        return _from_shapefile_zip(content, base)
    if suffix == ".csv":
        return _from_csv(content, base)
    raise HTTPException(422, "Formato no soportado: usa .geojson, .json, .zip (Shapefile) o .csv")


def _from_geojson(content: bytes, base: str) -> list[dict]:
    try:
        data = json.loads(content.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise HTTPException(422, "El archivo no es un GeoJSON válido")
    crs = (data.get("crs") or {}).get("properties", {}).get("name", "") if isinstance(data, dict) else ""
    if crs and not any(t in crs for t in ("4326", "CRS84")):
        raise HTTPException(422, f"El GeoJSON debe estar en WGS84 (EPSG:4326); viene en {crs}")
    if data.get("type") == "FeatureCollection":
        features = data.get("features") or []
    elif data.get("type") == "Feature":
        features = [data]
    else:
        features = [{"type": "Feature", "properties": {}, "geometry": data}]
    out = []
    for i, f in enumerate(features, start=1):
        polys = _polygons(f.get("geometry"))
        name = _name_from(f.get("properties"), f"{base} {i}")
        if not polys:
            out.append({"row": i, "error": "La geometría no es Polygon ni MultiPolygon"})
        for j, poly in enumerate(polys, start=1):
            out.append({"row": i, "name": name if len(polys) == 1 else f"{name} ({j})", "geometry": poly})
    return out


def _from_shapefile_zip(content: bytes, base: str) -> list[dict]:
    import shapefile
    from rasterio.crs import CRS
    from rasterio.warp import transform_geom

    try:
        zf = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile:
        raise HTTPException(422, "El .zip está dañado")
    names = {PurePath(n).suffix.lower(): n for n in zf.namelist() if not n.startswith("__MACOSX")}
    if ".shp" not in names or ".dbf" not in names:
        raise HTTPException(422, "El .zip debe contener al menos .shp, .shx y .dbf")
    src_crs = None
    if ".prj" in names:
        try:
            src_crs = CRS.from_wkt(zf.read(names[".prj"]).decode("utf-8", "ignore"))
        except Exception:  # noqa: BLE001
            raise HTTPException(422, "No se pudo leer el sistema de referencia (.prj)")
    reader = shapefile.Reader(
        shp=io.BytesIO(zf.read(names[".shp"])),
        shx=io.BytesIO(zf.read(names[".shx"])) if ".shx" in names else None,
        dbf=io.BytesIO(zf.read(names[".dbf"])),
    )
    fields = [f[0] for f in reader.fields[1:]]
    out = []
    for i, sr in enumerate(reader.iterShapeRecords(), start=1):
        geom = sr.shape.__geo_interface__
        if src_crs is not None and not src_crs.to_epsg() == 4326:
            geom = transform_geom(src_crs, "EPSG:4326", geom)
        props = dict(zip(fields, sr.record))
        polys = _polygons(json.loads(json.dumps(geom)))
        name = _name_from(props, f"{base} {i}")
        if not polys:
            out.append({"row": i, "error": "La figura no es un polígono"})
        for j, poly in enumerate(polys, start=1):
            out.append({"row": i, "name": name if len(polys) == 1 else f"{name} ({j})", "geometry": poly})
    return out


def _from_csv(content: bytes, base: str) -> list[dict]:
    """Dos formatos: columna `wkt` con POLYGON, o una fila por vértice con `name,lng,lat` (en orden)."""
    from shapely import wkt
    from shapely.errors import ShapelyError
    from shapely.geometry import mapping

    rows = read_table("x.csv", content)
    if not rows:
        raise HTTPException(422, "El CSV está vacío")
    cols = {c.lower() for c in rows[0]}
    out: list[dict] = []
    if "wkt" in cols:
        for i, row in enumerate(rows, start=2):
            r = {k.lower(): v for k, v in row.items()}
            try:
                geom = mapping(wkt.loads(r["wkt"]))
            except (ShapelyError, TypeError, ValueError):
                out.append({"row": i, "error": "WKT inválido"})
                continue
            polys = _polygons(json.loads(json.dumps(geom)))
            if not polys:
                out.append({"row": i, "error": "El WKT no es POLYGON ni MULTIPOLYGON"})
            name = _name_from(r, f"{base} {i - 1}")
            for j, poly in enumerate(polys, start=1):
                out.append({"row": i, "name": name if len(polys) == 1 else f"{name} ({j})", "geometry": poly})
        return out
    if not {"lng", "lat"} <= cols and not {"lon", "lat"} <= cols:
        raise HTTPException(422, "El CSV necesita una columna wkt, o columnas name, lng (o lon) y lat")
    groups: dict[str, list] = {}
    first_row: dict[str, int] = {}
    for i, row in enumerate(rows, start=2):
        r = {k.lower(): v for k, v in row.items()}
        name = _name_from(r, base)
        try:
            groups.setdefault(name, []).append([float(r.get("lng") or r.get("lon")), float(r["lat"])])
        except (TypeError, ValueError):
            out.append({"row": i, "error": "lng/lat no numéricos"})
        first_row.setdefault(name, i)
    for name, ring in groups.items():
        out.append({"row": first_row[name], "name": name, "geometry": {"type": "Polygon", "coordinates": [ring]}})
    return out


def read_table(filename: str, content: bytes) -> list[dict]:
    """CSV (coma o punto y coma) o Excel (.xlsx) a lista de dicts con encabezados."""
    suffix = PurePath(filename.lower()).suffix
    if suffix in (".xlsx", ".xlsm"):
        from openpyxl import load_workbook

        try:
            wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        except Exception:  # noqa: BLE001
            raise HTTPException(422, "No se pudo leer el archivo de Excel")
        ws = wb.worksheets[0]
        it = ws.iter_rows(values_only=True)
        header = next(it, None)
        if not header:
            return []
        keys = [str(h).strip() if h is not None else f"col{i}" for i, h in enumerate(header)]
        return [dict(zip(keys, row)) for row in it if any(v not in (None, "") for v in row)]
    if suffix in (".csv", ".txt"):
        text = content.decode("utf-8-sig", errors="replace")
        dialect = csv.Sniffer().sniff(text[:2048], delimiters=",;\t") if text.strip() else csv.excel
        return [
            {k.strip(): (v.strip() if isinstance(v, str) else v) for k, v in row.items() if k}
            for row in csv.DictReader(io.StringIO(text), dialect=dialect)
        ]
    raise HTTPException(422, "Formato no soportado: usa .csv o .xlsx")
