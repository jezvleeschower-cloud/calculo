"""Pruebas de las funciones para datos reales: DEM, suelo, cobertura, lluvia, importaciones, análisis,
administración, reportes y respaldos. Las fuentes externas se simulan; ver test_live.py para las reales."""

import io
import json
import math
import sqlite3
import zipfile
from datetime import date, timedelta

import numpy as np
import pytest

from app.services import land_cover, rainfall, soil
from app.services.terrain import d8, fill_depressions
from tests.conftest import POLYGON, auth_for, strip_api
from tests.helpers import geotiff_utm, polygon, valley


def create_parcel(client, headers, name="Parcela", geometry=POLYGON):
    r = client.post("/api/parcels", json={"name": name, "geometry": geometry}, headers=headers)
    assert r.status_code == 201, r.text
    return r.json()


def upload_dem(client, headers, parcel_id, content, acquired=None):
    data = {"acquiredOn": acquired} if acquired else {}
    r = client.post(f"/api/parcels/{parcel_id}/dem", files={"file": ("dem.tif", content, "image/tiff")}, data=data, headers=headers)
    assert r.status_code == 201, r.text
    return r.json()


# ---------------------------------------------------------------- autenticación


def test_me_refresh_and_logout_revokes_token(client):
    h = auth_for(client, "analista@demo.mx")
    me = client.get("/api/auth/me", headers=h).json()
    assert me["role"] == "analyst" and "simulate" in me["permissions"]
    new = client.post("/api/auth/refresh", headers=h).json()["token"]
    assert client.get("/api/auth/me", headers=h).status_code == 401  # el anterior quedó revocado
    h2 = {"Authorization": f"Bearer {new}"}
    assert client.post("/api/auth/logout", headers=h2).status_code == 204
    assert client.get("/api/auth/me", headers=h2).status_code == 401


# ---------------------------------------------------------------- parcelas, historial y bitácora


def test_patch_parcel_records_history_and_audit(client, tech, admin):
    p = create_parcel(client, tech)
    small = polygon(-93.2, 16.7, -93.195, 16.705)
    r = client.patch(f"/api/parcels/{p['id']}", json={"name": "Renombrada", "description": "Lote norte", "geometry": small}, headers=tech)
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "Renombrada" and r.json()["areaM2"] < p["areaM2"]
    client.put(f"/api/parcels/{p['id']}/land-cover", json={"type": "Pastizal", "cn": 69, "source": "measured"}, headers=tech)
    hist = client.get(f"/api/parcels/{p['id']}/history", headers=tech).json()
    assert [h["change"] for h in hist] == ["created", "updated", "input:landCover"]
    assert hist[1]["before"]["name"] == "Parcela" and hist[1]["after"]["name"] == "Renombrada"
    # Borrado: el historial sobrevive y lo ve el administrador.
    assert client.delete(f"/api/parcels/{p['id']}", headers=tech).status_code == 204
    assert client.get(f"/api/parcels/{p['id']}/history", headers=tech).status_code == 404
    hist = client.get(f"/api/parcels/{p['id']}/history", headers=admin).json()
    assert hist[-1]["change"] == "deleted"
    logs = client.get("/api/audit-logs", params={"entityId": p["id"]}, headers=admin).json()["items"]
    assert {"parcel.create", "parcel.update", "input.landCover.update", "parcel.delete"} <= {l["action"] for l in logs}
    assert client.get("/api/audit-logs", headers=tech).status_code == 403


def test_parcel_size_limit(client, tech):
    huge = polygon(-94, 16, -93, 17)
    assert client.post("/api/parcels", json={"name": "Enorme", "geometry": huge}, headers=tech).status_code == 422


def test_import_parcels_geojson_csv_and_shapefile(client, tech):
    fc = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"nombre": "Lote A"}, "geometry": polygon(-93.2, 16.7, -93.199, 16.701)},
        {"type": "Feature", "properties": {}, "geometry": {"type": "Point", "coordinates": [0, 0]}},
        {"type": "Feature", "properties": {"name": "Multi"}, "geometry": {"type": "MultiPolygon", "coordinates": [
            polygon(-93.1, 16.7, -93.099, 16.701)["coordinates"], polygon(-93.09, 16.7, -93.089, 16.701)["coordinates"]]}},
    ]}
    r = client.post("/api/parcels/import", files={"file": ("lotes.geojson", json.dumps(fc).encode())}, headers=tech).json()
    assert sorted(p["name"] for p in r["created"]) == ["Lote A", "Multi (1)", "Multi (2)"]
    assert r["errors"] == [{"row": 2, "message": "La geometría no es Polygon ni MultiPolygon"}]

    csv = "name,wkt\nCSV 1,\"POLYGON((-93.2 16.7,-93.199 16.7,-93.199 16.701,-93.2 16.7))\"\nmalo,POLYGON((x))\n"
    r = client.post("/api/parcels/import", files={"file": ("p.csv", csv.encode())}, headers=tech).json()
    assert [p["name"] for p in r["created"]] == ["CSV 1"] and r["errors"][0]["row"] == 3

    verts = "nombre,lng,lat\nV,-93.2,16.7\nV,-93.199,16.7\nV,-93.199,16.701\n"
    r = client.post("/api/parcels/import", files={"file": ("v.csv", verts.encode())}, headers=tech).json()
    assert r["created"][0]["name"] == "V" and r["created"][0]["areaM2"] > 0

    import shapefile

    shp, shx, dbf = io.BytesIO(), io.BytesIO(), io.BytesIO()
    with shapefile.Writer(shp=shp, shx=shx, dbf=dbf, shapeType=shapefile.POLYGON) as w:
        w.field("NOMBRE", "C")
        w.poly(polygon(-93.2, 16.7, -93.199, 16.701)["coordinates"])
        w.record("Desde SHP")
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w") as z:
        z.writestr("lote.shp", shp.getvalue())
        z.writestr("lote.shx", shx.getvalue())
        z.writestr("lote.dbf", dbf.getvalue())
        z.writestr("lote.prj", 'GEOGCS["WGS 84",DATUM["WGS_1984",SPHEROID["WGS 84",6378137,298.257223563]],PRIMEM["Greenwich",0],UNIT["degree",0.0174532925199433]]')
    r = client.post("/api/parcels/import", files={"file": ("lote.zip", zbuf.getvalue())}, headers=tech).json()
    assert [p["name"] for p in r["created"]] == ["Desde SHP"] and r["errors"] == []
    assert client.post("/api/parcels/import", files={"file": ("x.kml", b"<kml/>")}, headers=tech).status_code == 422


# ---------------------------------------------------------------- terreno real


def test_terrain_algorithms_on_known_surfaces():
    # Pozo en un plano: el relleno lo deja al nivel del borde y todo drena hacia afuera.
    z = np.fromfunction(lambda r, c: 10 + 0.1 * c, (9, 9))
    z[4, 4] = 5
    filled = fill_depressions(z)
    # El pozo se llena hasta su punto de desborde (el vecino oeste, 10.3) más una pendiente mínima.
    assert 10.3 < filled[4, 4] < 10.31 and np.allclose(filled[0], z[0])
    dirs, acc = d8(filled)
    assert acc.max() >= 9 and (dirs[:, 0] == -1).all()  # la columna oeste (más baja) es la salida
    # La acumulación total que sale por el borde suma todas las celdas.
    assert acc[:, 0].sum() == pytest.approx(81)


def test_uploaded_dem_matches_analytic_slope_and_flow(client, tech):
    """Criterio de F2: pendiente y rutas sobre un DEM de solución conocida (plano inclinado 5 %, en UTM)."""
    geom = polygon(-93.2, 16.7, -93.195, 16.705)
    p = create_parcel(client, tech, "DEM plano", geom)
    tif = geotiff_utm([-93.2, 16.7, -93.195, 16.705], lambda x, y: 1000 - 0.05 * x, res_m=10)
    dem = upload_dem(client, tech, p["id"], tif, "2024-01-15")
    assert dem["status"] == "ready" and dem["resolutionM"] == pytest.approx(10, rel=0.01) and "32615" in dem["crs"]
    mesh = client.get(f"/api/parcels/{p['id']}/mesh", headers=tech).json()
    assert mesh["source"]["key"] == "upload" and mesh["source"]["kind"] == "measured"
    assert mesh["width"] > 30 and mesh["height"] > 30
    slope = client.get(f"/api/parcels/{p['id']}/rasters/slope", headers=tech).json()
    expected = math.degrees(math.atan(0.05))
    assert slope["min"] == pytest.approx(expected, rel=0.05) and slope["max"] == pytest.approx(expected, rel=0.05)
    # El agua baja hacia el este: cada ruta termina al este de donde empieza.
    for f in client.get(f"/api/parcels/{p['id']}/flow-paths", headers=tech).json()["features"]:
        (x0, _), (x1, _) = f["geometry"]["coordinates"]
        assert x1 >= x0


def test_dem_rejects_files_that_do_not_cover(client, tech):
    p = create_parcel(client, tech, "Sin cobertura", polygon(-93.2, 16.7, -93.195, 16.705))
    tif = geotiff_utm([-93.0, 16.9, -92.99, 16.91], lambda x, y: 1000 - 0.01 * x, pad_m=0)
    r = client.post(f"/api/parcels/{p['id']}/dem", files={"file": ("dem.tif", tif)}, headers=tech)
    assert r.status_code == 422 and "no cubre" in r.json()["detail"]
    r = client.post(f"/api/parcels/{p['id']}/dem", files={"file": ("dem.tif", b"no es tiff")}, headers=tech)
    assert r.status_code == 422


def test_dem_fetch_job_with_opentopography(client, tech, monkeypatch):
    from app.services import dem as dem_service

    bounds = [-93.2, 16.7, -93.195, 16.705]
    tif = geotiff_utm(bounds, valley(), res_m=30, pad_m=300)
    calls = []
    monkeypatch.setattr(dem_service, "fetch_opentopography", lambda b, t: calls.append((b, t)) or tif)
    p = create_parcel(client, tech, "OT", polygon(*bounds))
    r = client.post(f"/api/parcels/{p['id']}/dem/fetch", json={"demtype": "COP30"}, headers=tech)
    assert r.status_code == 202, r.text
    job = client.get(f"/api/jobs/{r.json()['jobId']}", headers=tech).json()
    assert job["status"] == "succeeded" and job["progress"] == 1.0, job
    assert calls[0][1] == "COP30"
    mesh = client.get(f"/api/parcels/{p['id']}/mesh", headers=tech).json()
    assert mesh["source"]["key"] == "opentopography" and mesh["source"]["dataset"] == "COP30"
    assert "Copernicus" in mesh["source"]["attribution"]
    # Otro usuario no ve el trabajo.
    assert client.get(f"/api/jobs/{r.json()['jobId']}", headers=auth_for(client, "consulta@demo.mx")).status_code == 404
    assert client.post(f"/api/parcels/{p['id']}/dem/fetch", json={"demtype": "XYZ"}, headers=tech).status_code == 422


def test_dem_fetch_without_key_fails_cleanly(client, tech):
    p = create_parcel(client, tech, "Sin clave", polygon(-93.2, 16.7, -93.195, 16.705))
    job = client.post(f"/api/parcels/{p['id']}/dem/fetch", headers=tech).json()["job"]
    assert job["status"] == "failed" and "OPENTOPOGRAPHY_API_KEY" in job["error"]
    assert client.get(f"/api/parcels/{p['id']}/dem", headers=tech).json()[0]["status"] == "failed"
    # Sin DEM listo, sigue usando el sintético declarado.
    assert client.get(f"/api/parcels/{p['id']}/mesh", headers=tech).json()["source"]["key"] == "synthetic"


def test_channels_convergence_and_concentration_on_valley(client, tech):
    bounds = [-93.2, 16.7, -93.195, 16.705]
    p = create_parcel(client, tech, "Valle", polygon(*bounds))

    def surface(x, y):
        z = valley(0.03, 0.03)(x, y)
        # Un hoyo de 3 m (más empinado que la ladera, así que retiene agua).
        cx, cy = x.mean(), y.mean()
        return z - 3.0 * np.exp(-(((x - cx) ** 2 + (y - cy - 120) ** 2) / (2 * 25.0**2)))

    upload_dem(client, tech, p["id"], geotiff_utm(bounds, surface, res_m=10))
    ch = client.get(f"/api/parcels/{p['id']}/channels", headers=tech).json()
    natural = [f for f in ch["features"] if f["properties"]["kind"] == "natural"]
    assert natural and max(f["properties"]["order"] for f in natural) >= 2
    assert any(f["properties"]["kind"] == "suggested_drain" for f in ch["features"])
    conv = client.get(f"/api/parcels/{p['id']}/convergence", headers=tech).json()
    assert conv["features"] and all(f["properties"]["inflows"] >= 2 for f in conv["features"])
    cp = client.get(f"/api/parcels/{p['id']}/concentration-points", headers=tech).json()["features"]
    outlets = [f for f in cp if f["properties"]["type"] == "outlet"]
    deps = [f for f in cp if f["properties"]["type"] == "depression"]
    # La salida principal está en el borde este y drena la mayor parte de la parcela.
    assert outlets[0]["geometry"]["coordinates"][0] == pytest.approx(bounds[2], abs=2e-4)
    assert outlets[0]["properties"]["sharePct"] > 20
    assert deps and 0.3 < deps[0]["properties"]["maxDepthM"] < 3


def test_neighbor_impact_between_adjacent_parcels(client, tech, producer):
    # Zona propia para no cruzarse con parcelas de otras pruebas.
    west = [-92.5, 16.7, -92.495, 16.705]
    east = [-92.495, 16.7, -92.49, 16.705]
    tif = geotiff_utm([-92.5, 16.7, -92.49, 16.705], valley(0.04, 0.03), res_m=15)
    a = create_parcel(client, tech, "Arriba", polygon(*west))
    b = create_parcel(client, producer, "Abajo", polygon(*east))
    upload_dem(client, tech, a["id"], tif)
    upload_dem(client, producer, b["id"], tif)
    client.post(f"/api/parcels/{a['id']}/simulations", json={"intensityMmH": 40, "durationMin": 60}, headers=tech)
    up = client.get(f"/api/parcels/{a['id']}/neighbor-impact", headers=tech).json()
    assert [d["parcelId"] for d in up["drainsTo"]] == [b["id"]]
    assert up["drainsTo"][0]["volumeM3"] > 0
    down = client.get(f"/api/parcels/{b['id']}/neighbor-impact", headers=producer).json()
    # El productor ve que recibe agua, pero no los datos de la parcela ajena.
    assert len(down["receivesFrom"]) == 1 and down["receivesFrom"][0]["parcelId"] is None
    assert down["drainsTo"] == []


def test_susceptibility_settings(client, tech, analyst):
    p = create_parcel(client, tech)
    s = client.get("/api/susceptibility/settings", headers=analyst).json()
    assert s["scope"] == "default" and s["thresholds"]["slopeDeg"]["high"] == 15
    r = client.put("/api/susceptibility/settings", json={"slopeDeg": {"medium": 1, "high": 2}}, headers=analyst)
    assert r.status_code == 200 and r.json()["thresholds"]["flowAccumulationHa"]["high"] == 5
    assert client.put("/api/susceptibility/settings", json={"slopeDeg": {"medium": 9, "high": 2}}, headers=analyst).status_code == 422
    strict = client.get(f"/api/parcels/{p['id']}/susceptibility", params={"type": "erosion"}, headers=analyst).json()
    default = client.get(f"/api/parcels/{p['id']}/susceptibility", params={"type": "erosion"}, headers=tech).json()
    high = lambda d: next(x["percent"] for x in d["stats"] if x["level"] == "high")  # noqa: E731
    assert high(strict) > high(default)
    assert client.get(strip_api(strict["raster"]["url"])).content[:4] == b"\x89PNG"
    # Umbral por parcela gana sobre el del usuario.
    client.put("/api/susceptibility/settings", params={"parcelId": p["id"]}, json={"slopeDeg": {"medium": 80, "high": 85}}, headers=tech)
    per_parcel = client.get(f"/api/parcels/{p['id']}/susceptibility", params={"type": "erosion"}, headers=analyst).json()
    assert high(per_parcel) == 0
    assert client.get("/api/susceptibility/settings", params={"parcelId": p["id"]}, headers=analyst).json()["scope"] == "parcel"


# ---------------------------------------------------------------- suelo


@pytest.mark.parametrize("sand,silt,clay,usda,group", [
    (92, 5, 3, "sand", "A"), (65, 25, 10, "sandy loam", "A"), (40, 40, 20, "loam", "B"),
    (20, 65, 15, "silt loam", "B"), (60, 10, 30, "sandy clay loam", "C"), (30, 35, 35, "clay loam", "D"),
    (10, 55, 35, "silty clay loam", "D"), (20, 20, 60, "clay", "D"), (5, 45, 50, "silty clay", "D"),
])
def test_usda_texture_and_hydro_group(sand, silt, clay, usda, group):
    c = soil.classify(sand, silt, clay)
    assert c["usdaClass"] == usda and c["hydroGroup"] == group


def _soil_layers(sand, silt, clay):
    depth = {d: None for d in soil.DEPTHS}
    mk = lambda v: {**depth, "0-5cm": v, "5-15cm": v, "15-30cm": v}  # noqa: E731
    return {"sand": mk(sand), "silt": mk(silt), "clay": mk(clay), "soc": mk(12.0), "phh2o": mk(6.5), "bdod": mk(1.3), "cec": mk(20.0)}


def test_soil_fetch_suggests_and_applies(client, tech, monkeypatch):
    calls = []
    monkeypatch.setattr(soil, "query_point", lambda lng, lat: calls.append((lng, lat)) or _soil_layers(55, 20, 25))
    p = create_parcel(client, tech, "Suelo", polygon(-93.2, 16.7, -93.198, 16.702))
    r = client.post(f"/api/parcels/{p['id']}/soil/fetch", json={"apply": False}, headers=tech)
    assert r.status_code == 200, r.text
    s = r.json()
    assert s["suggestion"]["usdaClass"] == "sandy clay loam" and s["suggestion"]["hydroGroup"] == "C"
    assert s["suggestion"]["source"] == "estimated" and s["status"] == "suggested" and "SoilGrids" in s["attribution"][0]
    assert client.get(f"/api/parcels/{p['id']}/soil", headers=tech).json()["hydroGroup"] == "B"  # sin aplicar
    s2 = client.post(f"/api/parcels/{p['id']}/soil/fetch", json={"apply": True}, headers=tech).json()
    assert s2["cached"] is True and len(calls) == 1  # misma celda: caché
    soil_in = client.get(f"/api/parcels/{p['id']}/soil", headers=tech).json()
    assert soil_in == {"texture": "Franco arcilloso", "hydroGroup": "C", "infiltrationMmH": 4.3, "source": "estimated", "provider": "soilgrids"}


def test_soil_fetch_without_data_is_502(client, tech, monkeypatch):
    monkeypatch.setattr(soil, "query_point", lambda lng, lat: {k: {} for k in soil.PROPERTIES})
    p = create_parcel(client, tech, "Agua", polygon(-90.0, 20.0, -89.998, 20.002))
    r = client.post(f"/api/parcels/{p['id']}/soil/fetch", headers=tech)
    assert r.status_code == 502 and "a mano" in r.json()["detail"]


# ---------------------------------------------------------------- cobertura


def test_land_cover_weighted_cn_matches_manual_nrcs(client, tech, monkeypatch):
    """Criterio de F3: CN ponderado = cálculo manual con la tabla TR-55."""
    monkeypatch.setattr(land_cover, "worldcover_counts", lambda geom: {40: 6000, 10: 3000, 30: 1000})
    p = create_parcel(client, tech, "Cobertura")
    client.put(f"/api/parcels/{p['id']}/soil", json={"texture": "Franco arcilloso", "hydroGroup": "C", "infiltrationMmH": 4, "source": "measured"}, headers=tech)
    r = client.post(f"/api/parcels/{p['id']}/land-cover/fetch", json={"apply": True}, headers=tech)
    assert r.status_code == 202
    job = r.json()["job"]
    assert job["status"] == "succeeded", job
    manual = 0.6 * 85 + 0.3 * 70 + 0.1 * 79  # cultivo, bosque y pastizal en grupo C
    assert job["result"]["suggestion"]["cnExact"] == pytest.approx(manual)
    assert [c["code"] for c in job["result"]["classes"]] == ["cropland", "tree_cover", "grassland"]
    lc = client.get(f"/api/parcels/{p['id']}/land-cover", headers=tech).json()
    assert lc["cn"] == round(manual) and lc["source"] == "estimated" and lc["type"].startswith("Mixta")
    cat = client.get("/api/land-cover/catalog", headers=tech).json()
    assert next(c for c in cat if c["code"] == "cropland")["cn"] == {"A": 67, "B": 78, "C": 85, "D": 89}


def test_worldcover_tile_names():
    assert land_cover.tile_name(-93.2, 16.7) == "N15W096"
    assert land_cover.tile_name(-58.4, -34.6) == "S36W060"
    assert land_cover.tiles_for_bounds(-93.1, 17.9, -92.9, 18.1) == ["N15W096", "N15W093", "N18W096", "N18W093"]


# ---------------------------------------------------------------- lluvia


def _synthetic_daily(start: date, years: int, seed: int = 7) -> list[tuple[date, float]]:
    rng = np.random.default_rng(seed)
    out, d = [], start
    end = date(start.year + years, 1, 1)
    while d < end:
        wet = rng.random() < 0.3
        out.append((d, round(float(rng.gamma(0.8, 12)) if wet else 0.0, 1)))
        d += timedelta(days=1)
    return out


def test_gumbel_matches_manual_formula():
    maxima = [45.0, 60.2, 38.5, 72.1, 55.0, 49.9, 66.3, 41.0, 58.8, 80.5]
    mean = sum(maxima) / 10
    std = math.sqrt(sum((x - mean) ** 2 for x in maxima) / 9)
    k25 = -(math.sqrt(6) / math.pi) * (0.5772 + math.log(math.log(25 / 24)))
    assert rainfall.gumbel(maxima)[25] == pytest.approx(round(mean + k25 * std, 1))


def test_rainfall_fetch_nasa_power_design_storm(client, tech, monkeypatch):
    series = _synthetic_daily(date(1995, 1, 1), 30)
    monkeypatch.setattr(rainfall, "nasa_power_daily", lambda lng, lat, s, e: [r for r in series if s <= r[0] <= e])
    p = create_parcel(client, tech, "Lluvia NASA")
    r = client.post(f"/api/parcels/{p['id']}/rainfall/fetch",
                    json={"source": "nasa_power", "start": "1995-01-01", "end": "2024-12-31", "returnPeriodYears": 25, "apply": True},
                    headers=tech)
    job = r.json()["job"]
    assert job["status"] == "succeeded", job
    res = job["result"]
    maxima = rainfall.annual_maxima(series)
    assert res["design"]["yearsUsed"] == 30 and res["completenessPct"] == 100.0
    assert res["suggestion"]["totalMm"] == pytest.approx(round(rainfall.gumbel(list(maxima.values()))[25] * 1.13, 1))
    rf = client.get(f"/api/parcels/{p['id']}/rainfall", headers=tech).json()
    assert rf["durationMin"] == 1440 and rf["returnPeriodYears"] == 25 and rf["source"] == "estimated"
    assert rf["provider"] == "nasa_power"
    # El reporte atribuye la fuente de la lluvia.
    from app.db import SessionLocal
    from app.models import Parcel
    from app.services.reports import collect

    with SessionLocal() as db:
        assert "nasa_power" in collect(db, db.get(Parcel, p["id"]), None)["sources"]
    yearly = client.get("/api/rain-series", params={"parcelId": p["id"], "period": "year"}, headers=tech).json()
    assert len(yearly["series"]) == 30 and yearly["sources"] == ["estimated"]
    assert yearly["totalMm"] == pytest.approx(sum(mm for _, mm in series), abs=0.5)
    # Repetir no duplica la serie.
    client.post(f"/api/parcels/{p['id']}/rainfall/fetch", json={"source": "nasa_power", "start": "1995-01-01", "end": "2024-12-31"}, headers=tech)
    again = client.get("/api/rain-series", params={"parcelId": p["id"], "period": "year"}, headers=tech).json()
    assert again["totalMm"] == yearly["totalMm"]


def test_rainfall_fetch_short_series_fails(client, tech, monkeypatch):
    monkeypatch.setattr(rainfall, "nasa_power_daily", lambda lng, lat, s, e: _synthetic_daily(date(2020, 1, 1), 3))
    p = create_parcel(client, tech, "Corta")
    job = client.post(f"/api/parcels/{p['id']}/rainfall/fetch", json={"start": "2020-01-01", "end": "2022-12-31"}, headers=tech).json()["job"]
    assert job["status"] == "failed" and "10" in job["error"]


SMN_SAMPLE = """COMISIÓN NACIONAL DEL AGUA
 ESTACIÓN   : 7202
 NOMBRE     : TUXTLA GUTIERREZ (DGE)
 ESTADO     : CHIAPAS
 SITUACIÓN  : OPERANDO
 LATITUD    : 16.75277778 °
 LONGITUD   : -93.11666667 °
 ALTITUD    : 543 msnm

FECHA\t\tPRECIP\tEVAP\tTMAX\tTMIN
\t\t(mm)\t(mm)\t(°C )\t(°C)
2020-06-01\t12.5\t3.7\t34\t12
2020-06-02\t0\t3.7\t30\t9
2020-06-03\tNulo\t7.1\t34.5\t13
2020-06-05\t40.2\t3.6\t31\t16.5
"""


def test_parse_smn_daily_file():
    data = rainfall.parse_smn_daily(SMN_SAMPLE)
    assert data["station"]["code"] == "7202" and data["station"]["lat"] == pytest.approx(16.7528, abs=1e-4)
    assert data["records"] == [(date(2020, 6, 1), 12.5), (date(2020, 6, 2), 0.0), (date(2020, 6, 5), 40.2)]
    assert rainfall.smn_url(7202).endswith("/chis/dia07202.txt")
    assert rainfall.smn_url(23001).endswith("/qroo/dia23001.txt")


def test_station_sync_events_import_and_series(client, tech, viewer, monkeypatch):
    monkeypatch.setattr(rainfall, "smn_daily", lambda code: rainfall.parse_smn_daily(SMN_SAMPLE))
    r = client.post("/api/rain-stations/sync", json={"codes": [7202]}, headers=tech).json()
    assert r["job"]["status"] == "succeeded", r["job"]
    st = r["job"]["result"]["synced"][0]
    assert st["code"] == "7202" and st["days"] == 3 and st["completenessPct"] == 60.0  # 3 de 5 días
    near = client.get("/api/rain-stations", params={"lng": -93.19, "lat": 16.7}, headers=viewer).json()
    assert near[0]["code"] == "7202" and 7 < near[0]["distanceKm"] < 10
    assert client.post("/api/rain-stations/sync", json={"codes": [7202]}, headers=viewer).status_code == 403

    csv = ("station_code,start,end,mm\n"
           "7202,2020-06-10 14:00,2020-06-10 15:30,30\n"
           "7202,2020-06-11 10:00,2020-06-11 09:00,5\n"
           "9999,2020-06-12 10:00,2020-06-12 11:00,5\n"
           "7202,2020-06-13 10:00,2020-06-13 11:00,abc\n")
    dry = client.post("/api/rain-events/import", files={"file": ("e.csv", csv.encode())}, data={"dryRun": "true"}, headers=tech).json()
    assert dry["imported"] == 0 and dry["valid"] == 1 and [e["row"] for e in dry["errors"]] == [3, 4, 5]
    res = client.post("/api/rain-events/import", files={"file": ("e.csv", csv.encode())}, headers=tech).json()
    assert res["imported"] == 1
    ev = client.get("/api/rain-events", params={"stationId": st["id"], "minMm": 25}, headers=tech).json()
    storm = next(e for e in ev if e["provider"] == "import")
    assert storm["durationMin"] == 90 and storm["intensityMmH"] == 20 and storm["source"] == "measured"
    monthly = client.get("/api/rain-series", params={"stationId": st["id"], "period": "month"}, headers=tech).json()
    assert monthly["series"][0]["period"] == "2020-06" and monthly["series"][0]["totalMm"] == pytest.approx(12.5 + 40.2 + 30)

    # Simular con un evento registrado.
    p = create_parcel(client, tech, "Con evento")
    sim = client.post(f"/api/parcels/{p['id']}/simulations", json={"rainEventId": storm["id"]}, headers=tech).json()
    assert sim["params"]["intensityMmH"] == 20 and sim["params"]["durationMin"] == 90
    assert sim["params"]["rainSource"] == "measured" and sim["stats"]["rainfallMm"] == 30


def test_rain_event_validation_and_excel_import(client, tech):
    from openpyxl import Workbook

    p = create_parcel(client, tech, "Eventos")
    bad = {"parcelId": p["id"], "start": "2021-01-01T10:00:00Z", "end": "2021-01-01T09:00:00Z", "totalMm": 5}
    assert client.post("/api/rain-events", json=bad, headers=tech).status_code == 422
    ok = {**bad, "end": "2021-01-01T12:00:00Z"}
    e = client.post("/api/rain-events", json=ok, headers=tech).json()
    assert e["durationMin"] == 120 and e["intensityMmH"] == 2.5
    wb = Workbook()
    wb.active.append(["fecha", "lluvia"])
    wb.active.append([date(2021, 2, 1), 10])
    wb.active.append([date(2021, 2, 2), -3])
    buf = io.BytesIO()
    wb.save(buf)
    r = client.post("/api/rain-events/import", files={"file": ("d.xlsx", buf.getvalue())}, data={"parcelId": p["id"]}, headers=tech).json()
    assert r["imported"] == 1 and r["errors"][0]["row"] == 3


def test_compare_periods_uses_cn_history(client, tech, monkeypatch):
    series = _synthetic_daily(date(2010, 1, 1), 12, seed=3)
    monkeypatch.setattr(rainfall, "nasa_power_daily", lambda lng, lat, s, e: [r for r in series if s <= r[0] <= e])
    p = create_parcel(client, tech, "Periodos")
    client.post(f"/api/parcels/{p['id']}/rainfall/fetch", json={"start": "2010-01-01", "end": "2021-12-31"}, headers=tech)
    client.put(f"/api/parcels/{p['id']}/land-cover", json={"type": "Bosque", "cn": 60, "source": "measured"}, headers=tech)
    r = client.get(f"/api/parcels/{p['id']}/compare-periods",
                   params={"aStart": "2012-05-01", "aEnd": "2012-10-31", "bStart": "2020-05-01", "bEnd": "2020-10-31"}, headers=tech)
    assert r.status_code == 200, r.text
    c = r.json()
    rain_a = sum(mm for d, mm in series if date(2012, 5, 1) <= d <= date(2012, 10, 31))
    assert c["periodA"]["rainMm"] == pytest.approx(rain_a, abs=0.1)
    assert c["periodA"]["completenessPct"] == 100.0 and c["changes"]["sameDem"] is True
    assert c["changes"]["flowRouteOverlap"] == 1.0


# ---------------------------------------------------------------- puntos


def test_points_create_and_import(client, tech, monkeypatch):
    from app.services import dem as dem_service

    bounds = [-93.2, 16.7, -93.195, 16.705]
    p = create_parcel(client, tech, "Puntos", polygon(*bounds))
    upload_dem(client, tech, p["id"], geotiff_utm(bounds, lambda x, y: 800 + 0 * x, res_m=20))
    pt = client.post("/api/points", json={"lng": -93.197, "lat": 16.702, "parcelId": p["id"]}, headers=tech).json()
    assert pt["elevationM"] == pytest.approx(800) and pt["elevationSource"] == "dem:upload"
    manual = client.post("/api/points", json={"lng": -93.1, "lat": 16.7, "elevationM": 612.5}, headers=tech).json()
    assert manual["elevationSource"] == "measured"
    monkeypatch.setattr(dem_service, "fetch_opentopography", lambda b, t: (_ for _ in ()).throw(dem_service.ExternalError("sin clave")))
    warn = client.post("/api/points", json={"lng": -92.0, "lat": 17.0}, headers=tech).json()
    assert warn["elevationM"] is None and "sin clave" in warn["warning"]
    csv = "x,y,z,nombre\n-93.2,16.7,700,A\n-93.19,91,700,B\n-93.18,16.7,,C\n"
    r = client.post("/api/points/import", files={"file": ("p.csv", csv.encode())}, data={"parcelId": p["id"]}, headers=tech).json()
    assert r["imported"] == 2 and r["errors"] == [{"row": 3, "message": "lat fuera de rango (-90 a 90)"}]
    assert len(client.get("/api/points", params={"parcelId": p["id"]}, headers=tech).json()) == 3


# ---------------------------------------------------------------- administración


def test_user_admin_and_roles(client, admin, tech):
    assert client.get("/api/users", headers=tech).status_code == 403
    u = client.post("/api/users", json={"name": "Nuevo", "email": "Nuevo@Campo.mx", "password": "secreto123", "role": "viewer"}, headers=admin)
    assert u.status_code == 201 and u.json()["email"] == "nuevo@campo.mx"
    uid = u.json()["id"]
    assert client.post("/api/users", json={"name": "x", "email": "nuevo@campo.mx", "password": "secreto123", "role": "viewer"}, headers=admin).status_code == 409
    login = lambda: client.post("/api/auth/login", json={"email": "nuevo@campo.mx", "password": "secreto123"})  # noqa: E731
    assert login().status_code == 200
    assert client.put(f"/api/users/{uid}/roles", json={"roles": ["technician"]}, headers=admin).json()["role"] == "technician"
    assert client.patch(f"/api/users/{uid}", json={"isActive": False}, headers=admin).json()["isActive"] is False
    assert login().status_code == 401
    me = client.get("/api/auth/me", headers=admin).json()
    assert client.patch(f"/api/users/{me['id']}", json={"isActive": False}, headers=admin).status_code == 409
    assert client.put(f"/api/users/{me['id']}/roles", json={"role": "viewer"}, headers=admin).status_code == 409
    actions = {l["action"] for l in client.get("/api/audit-logs", params={"entityId": uid}, headers=admin).json()["items"]}
    assert {"user.create", "user.role", "user.update", "auth.login"} <= actions


def test_sources_have_attribution(client, viewer):
    sources = {s["key"]: s for s in client.get("/api/sources", headers=viewer).json()}
    assert {"opentopography", "soilgrids", "worldcover", "nasa_power", "smn", "nrcs"} <= set(sources)
    assert all(s["attribution"] and s["license"] for s in sources.values())


# ---------------------------------------------------------------- reportes y respaldos


@pytest.mark.parametrize("fmt", ["pdf", "xlsx"])
def test_reports_are_reproducible(client, tech, viewer, fmt):
    p = create_parcel(client, tech, f"Reporte {fmt}")
    client.post(f"/api/parcels/{p['id']}/simulations", json={"intensityMmH": 35, "durationMin": 60}, headers=tech)
    files = []
    for _ in range(2):
        r = client.post("/api/reports", json={"parcelId": p["id"], "format": fmt}, headers=tech)
        assert r.status_code == 202, r.text
        rep = client.get(f"/api/reports/{r.json()['id']}", headers=tech).json()
        assert rep["status"] == "ready", rep
        dl = client.get(f"/api/reports/{rep['id']}/download", headers=tech)
        assert dl.status_code == 200 and "attachment" in dl.headers["content-disposition"]
        files.append((rep["inputHash"], dl.content))
    assert files[0][0] == files[1][0]
    assert files[0][1] == files[1][1]
    assert files[0][1][:4] == (b"%PDF" if fmt == "pdf" else b"PK\x03\x04")
    assert client.post("/api/reports", json={"parcelId": p["id"]}, headers=viewer).status_code == 403


def test_backup_and_restore(client, admin, tech, tmp_path):
    from app.services import backups

    assert client.post("/api/admin/backups", headers=tech).status_code == 403
    r = client.post("/api/admin/backups", headers=admin)
    assert r.status_code == 201, r.text
    info = r.json()
    assert info["sizeBytes"] > 0
    assert client.get("/api/admin/backups", headers=admin).json()[0]["name"] == info["name"]
    if info["engine"] == "postgresql":
        import subprocess

        from app import storage

        # El volcado es legible por pg_restore y contiene las tablas.
        listing = subprocess.run(["pg_restore", "--list", str(storage.resolve(f"backups/{info['name']}"))],
                                 capture_output=True, text=True, check=True).stdout
        assert "TABLE public users" in listing and "TABLE public audit_logs" in listing
        return
    target = tmp_path / "restaurada.db"
    backups.restore(info["name"], f"sqlite:///{target}")
    con = sqlite3.connect(target)
    try:
        users = con.execute("SELECT count(*) FROM users").fetchone()[0]
        version = con.execute("SELECT version_num FROM alembic_version").fetchone()[0]
    finally:
        con.close()
    assert users >= 5 and version == "0002_real_data"


def test_migration_stamps_legacy_database(tmp_path):
    """Una base creada con create_all (MVP) se marca en 0001 y se actualiza sin perder datos."""
    import os
    import subprocess
    import sys

    db_path = tmp_path / "legacy.db"
    con = sqlite3.connect(db_path)
    con.executescript("""
        CREATE TABLE users (id VARCHAR(36) PRIMARY KEY, name VARCHAR(120) NOT NULL, email VARCHAR(190) NOT NULL,
            password_hash VARCHAR(255) NOT NULL, role VARCHAR(20) NOT NULL, is_active BOOLEAN NOT NULL);
        CREATE UNIQUE INDEX ix_users_email ON users (email);
        CREATE TABLE parcels (id VARCHAR(36) PRIMARY KEY, name VARCHAR(160) NOT NULL, geometry JSON NOT NULL,
            area_m2 FLOAT NOT NULL, owner_id VARCHAR(36) NOT NULL REFERENCES users(id), created_at DATETIME NOT NULL);
        CREATE TABLE parcel_inputs (parcel_id VARCHAR(36) REFERENCES parcels(id), section VARCHAR(20), data JSON NOT NULL,
            PRIMARY KEY (parcel_id, section));
        CREATE TABLE simulations (id VARCHAR(36) PRIMARY KEY, parcel_id VARCHAR(36) NOT NULL REFERENCES parcels(id),
            params JSON NOT NULL, stats JSON NOT NULL, hyetograph JSON NOT NULL, created_by VARCHAR(36) NOT NULL REFERENCES users(id),
            created_at DATETIME NOT NULL);
        INSERT INTO users VALUES ('u1', 'Ana', 'a@b.mx', 'x', 'admin', 1);
        INSERT INTO parcels VALUES ('p1', 'Vieja', '{}', 10, 'u1', '2025-01-01 00:00:00');
    """)
    con.close()
    env = {**os.environ, "DATABASE_URL": f"sqlite:///{db_path}"}
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    out = subprocess.run([sys.executable, "-m", "app.migrate"], cwd=root, env=env, capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    con = sqlite3.connect(db_path)
    try:
        assert con.execute("SELECT name, description FROM parcels").fetchone() == ("Vieja", None)
        assert con.execute("SELECT version_num FROM alembic_version").fetchone()[0] == "0002_real_data"
        assert con.execute("SELECT count(*) FROM land_cover_catalog").fetchone()[0] >= 11
    finally:
        con.close()
