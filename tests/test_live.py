"""Pruebas contra las fuentes reales. Se omiten salvo con RUN_LIVE=1 (necesitan internet).

    RUN_LIVE=1 pytest -q tests/test_live.py

OpenTopography además requiere OPENTOPOGRAPHY_API_KEY.
"""

import os
from datetime import date

import pytest

from app.services import land_cover, rainfall, soil

pytestmark = pytest.mark.skipif(os.getenv("RUN_LIVE") != "1", reason="RUN_LIVE=1 para consultar las fuentes reales")

# Parcela agrícola cerca de Tuxtla Gutiérrez, Chiapas.
LNG, LAT = -93.195, 16.705
GEOM = {"type": "Polygon", "coordinates": [[[-93.2, 16.7], [-93.19, 16.7], [-93.19, 16.71], [-93.2, 16.71], [-93.2, 16.7]]]}


def test_soilgrids_live():
    layers = soil.query_point(LNG, LAT)
    s = soil.suggestion_from_layers([layers])
    assert s["hydroGroup"] in "ABCD" and 0 < s["reference0to30cm"]["clay"]["value"] < 100


def test_worldcover_live(client):
    from app.db import SessionLocal

    counts = land_cover.worldcover_counts(GEOM)
    assert sum(counts.values()) > 10000  # ~122 ha a 10 m
    with SessionLocal() as db:
        result = land_cover.weighted_cn(db, counts, "B")
    assert 30 <= result["suggestion"]["cn"] <= 100


def test_nasa_power_live():
    data = rainfall.nasa_power_daily(LNG, LAT, date(2023, 1, 1), date(2023, 12, 31))
    assert len(data) >= 360 and all(mm >= 0 for _, mm in data)


def test_smn_daily_live():
    data = rainfall.smn_daily(7202)
    assert data["station"]["name"].startswith("TUXTLA") and len(data["records"]) > 10000
    design = rainfall.design_rainfall(data["records"], 10)
    assert 50 < design["totalMm"] < 400


@pytest.mark.skipif(not os.getenv("OPENTOPOGRAPHY_API_KEY"), reason="Falta OPENTOPOGRAPHY_API_KEY")
def test_opentopography_live(tmp_path):
    from app.services import dem

    content = dem.fetch_opentopography([-93.2, 16.7, -93.19, 16.71], "COP30")
    path = tmp_path / "cop30.tif"
    path.write_bytes(content)
    meta = dem.inspect_geotiff(path)
    assert 20 < meta["resolution_m"] < 40
