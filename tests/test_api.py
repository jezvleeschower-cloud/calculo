import math

import pytest

from app.services.hydrology import scs_runoff
from tests.conftest import POLYGON, auth_for, strip_api


def create_parcel(client, headers, name="Parcela prueba"):
    r = client.post("/api/parcels", json={"name": name, "geometry": POLYGON}, headers=headers)
    assert r.status_code == 201, r.text
    return r.json()


def test_login_and_bad_password(client):
    assert client.post("/api/auth/login", json={"email": "admin@demo.mx", "password": "demo123"}).json()["user"]["role"] == "admin"
    assert client.post("/api/auth/login", json={"email": "admin@demo.mx", "password": "mal"}).status_code == 401


def test_protected_route_requires_token(client):
    assert client.get("/api/parcels").status_code == 401


def test_parcel_area_and_roundtrip(client, tech):
    p = create_parcel(client, tech)
    # 0.01° x 0.01° cerca de 16.7°N ≈ 1.11 km x 1.10 km ≈ 122 ha
    assert 115e4 < p["areaM2"] < 130e4
    assert client.get(f"/api/parcels/{p['id']}", headers=tech).json()["name"] == "Parcela prueba"


def test_invalid_geometry_rejected(client, tech):
    bad = {"name": "x", "geometry": {"type": "Point", "coordinates": [0, 0]}}
    assert client.post("/api/parcels", json=bad, headers=tech).status_code == 422
    out = {"name": "x", "geometry": {"type": "Polygon", "coordinates": [[[-200, 0], [1, 0], [1, 1], [-200, 0]]]}}
    assert client.post("/api/parcels", json=out, headers=tech).status_code == 422


def test_viewer_cannot_create_parcel(client, viewer):
    r = client.post("/api/parcels", json={"name": "x", "geometry": POLYGON}, headers=viewer)
    assert r.status_code == 403


def test_producer_only_sees_own_parcels(client, tech, producer):
    mine = create_parcel(client, producer, "Del productor")
    theirs = create_parcel(client, tech, "Del técnico")
    ids = [p["id"] for p in client.get("/api/parcels", headers=producer).json()]
    assert mine["id"] in ids and theirs["id"] not in ids
    assert client.get(f"/api/parcels/{theirs['id']}", headers=producer).status_code == 404


def test_inputs_defaults_and_validation(client, tech):
    p = create_parcel(client, tech)
    soil = client.get(f"/api/parcels/{p['id']}/soil", headers=tech).json()
    assert soil["hydroGroup"] == "B"
    bad = {"texture": "Lodo", "hydroGroup": "E", "infiltrationMmH": 10, "source": "measured"}
    assert client.put(f"/api/parcels/{p['id']}/soil", json=bad, headers=tech).status_code == 422
    good = {"cn": 70, "type": "Pastizal", "source": "measured"}
    assert client.put(f"/api/parcels/{p['id']}/land-cover", json=good, headers=tech).json() == good
    assert client.get(f"/api/parcels/{p['id']}/land-cover", headers=tech).json()["cn"] == 70


def test_simulation_matches_scs_cn(client, tech):
    p = create_parcel(client, tech)
    client.put(f"/api/parcels/{p['id']}/land-cover", json={"type": "Cultivo en hileras", "cn": 81, "source": "estimated"}, headers=tech)
    r = client.post(f"/api/parcels/{p['id']}/simulations", json={"intensityMmH": 30, "durationMin": 120}, headers=tech)
    assert r.status_code == 201, r.text
    sim = r.json()
    assert math.isclose(sim["stats"]["rainfallMm"], 60.0)
    assert math.isclose(sim["stats"]["runoffMm"], round(scs_runoff(60, 81), 2), abs_tol=0.01)
    assert 21.3 < sim["stats"]["runoffMm"] < 21.5
    assert len(sim["hyetograph"]) == 12
    assert sum(h["runoffMm"] for h in sim["hyetograph"]) == pytest.approx(sim["stats"]["runoffMm"], abs=0.05)
    assert any(s["id"] == sim["id"] for s in client.get(f"/api/parcels/{p['id']}/simulations", headers=tech).json())


def test_viewer_cannot_simulate(client, tech, viewer):
    p = create_parcel(client, tech)
    assert client.post(f"/api/parcels/{p['id']}/simulations", json={"intensityMmH": 10, "durationMin": 60}, headers=viewer).status_code == 403


def test_compare_scenarios_ordered(client, tech, analyst):
    p = create_parcel(client, tech)
    body = {"scenarios": [
        {"label": "Baja", "intensityMmH": 10, "durationMin": 60},
        {"label": "Alta", "intensityMmH": 60, "durationMin": 60},
    ]}
    res = client.post(f"/api/parcels/{p['id']}/scenarios/compare", json=body, headers=analyst).json()
    assert [r["label"] for r in res] == ["Baja", "Alta"]
    assert res[1]["stats"]["runoffMm"] > res[0]["stats"]["runoffMm"]


def test_terrain_mesh_and_rasters(client, tech):
    p = create_parcel(client, tech)
    mesh = client.get(f"/api/parcels/{p['id']}/mesh", headers=tech).json()
    assert mesh["width"] == mesh["height"] == 60 and len(mesh["values"]) == 3600
    assert mesh["min"] <= mesh["max"]
    info = client.get(f"/api/parcels/{p['id']}/rasters/slope", headers=tech).json()
    assert info["unit"] == "°" and "/rasters/slope/image.png?" in info["url"]
    assert mesh["source"]["key"] == "synthetic"
    png = client.get(strip_api(info["url"]))
    assert png.status_code == 200 and png.content[:8] == b"\x89PNG\r\n\x1a\n"
    # Sin firma, o con la firma alterada, la imagen no se entrega.
    assert client.get(f"/api/parcels/{p['id']}/rasters/slope/image.png").status_code == 422
    assert client.get(strip_api(info["url"]).replace("sig=", "sig=0")).status_code == 403
    assert client.get(f"/api/parcels/{p['id']}/rasters/humedad", headers=tech).status_code == 404


def test_flow_paths_are_linestrings(client, tech):
    p = create_parcel(client, tech)
    fc = client.get(f"/api/parcels/{p['id']}/flow-paths", headers=tech).json()
    assert fc["type"] == "FeatureCollection" and fc["features"]
    assert all(f["geometry"]["type"] == "LineString" for f in fc["features"])


def test_risk_percentages_and_png(client, tech):
    p = create_parcel(client, tech)
    sim = client.post(f"/api/parcels/{p['id']}/simulations", json={"intensityMmH": 20, "durationMin": 90}, headers=tech).json()
    for kind in ("flood", "erosion"):
        r = client.get(f"/api/simulations/{sim['id']}/risk", params={"type": kind, "medium": 0.4, "high": 0.7}, headers=tech).json()
        assert [s["level"] for s in r["stats"]] == ["low", "medium", "high"]
        assert abs(sum(s["percent"] for s in r["stats"]) - 100) < 0.5
        assert f"/risk/image.png?type={kind}&medium=0.4&high=0.7&exp=" in r["raster"]["url"]
        assert client.get(strip_api(r["raster"]["url"])).content[:4] == b"\x89PNG"
    assert client.get(f"/api/simulations/{sim['id']}/risk", params={"type": "flood", "medium": 0.8, "high": 0.2}, headers=tech).status_code == 422


def test_runoff_raster_and_delete(client, tech):
    p = create_parcel(client, tech)
    sim = client.post(f"/api/parcels/{p['id']}/simulations", json={"intensityMmH": 20, "durationMin": 90}, headers=tech).json()
    info = client.get(f"/api/simulations/{sim['id']}/rasters/runoff", headers=tech).json()
    assert info["unit"] == "mm" and info["min"] <= info["max"]
    assert client.get(strip_api(info["url"])).content[:4] == b"\x89PNG"
    assert client.delete(f"/api/parcels/{p['id']}", headers=tech).status_code == 204
    assert client.get(f"/api/parcels/{p['id']}", headers=tech).status_code == 404
