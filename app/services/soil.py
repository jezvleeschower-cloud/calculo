"""Suelo: consulta a SoilGrids 2.0, clase textural USDA, grupo hidrológico NRCS e infiltración.

Tablas documentadas:
- Clase textural: triángulo de texturas del USDA (Soil Survey Manual).
- Grupo hidrológico por textura: asociación usada con TR-55 (arenas y franco arenoso = A; franco y
  franco limoso = B; franco arcillo arenoso = C; texturas arcillosas = D). La clasificación oficial
  NEH 630 cap. 7 usa Ksat y profundidad; esta es una aproximación declarada.
- Conductividad hidráulica saturada por textura: Rawls, Brakensiek y Saxton (1982), mm/h.
"""

from ..config import SOILGRIDS_URL
from .external import ExternalError, get_json

PROPERTIES = ["clay", "sand", "silt", "soc", "phh2o", "bdod", "cec"]
DEPTHS = ["0-5cm", "5-15cm", "15-30cm", "30-60cm", "60-100cm", "100-200cm"]
REFERENCE_DEPTHS = {"0-5cm": 5, "5-15cm": 10, "15-30cm": 15}  # espesor en cm, intervalo 0-30 cm

# Unidades de SoilGrids tras dividir por d_factor.
UNITS = {"clay": "%", "sand": "%", "silt": "%", "soc": "g/kg", "phh2o": "pH", "bdod": "g/cm³", "cec": "cmol(c)/kg"}

USDA_TO_FRONT = {
    "sand": "Arenoso",
    "loamy sand": "Arenoso",
    "sandy loam": "Franco arenoso",
    "loam": "Franco",
    "silt loam": "Franco",
    "silt": "Franco",
    "sandy clay loam": "Franco arcilloso",
    "clay loam": "Franco arcilloso",
    "silty clay loam": "Franco arcilloso",
    "sandy clay": "Arcilloso",
    "silty clay": "Arcilloso",
    "clay": "Arcilloso",
}
USDA_ES = {
    "sand": "arena",
    "loamy sand": "arena franca",
    "sandy loam": "franco arenoso",
    "loam": "franco",
    "silt loam": "franco limoso",
    "silt": "limo",
    "sandy clay loam": "franco arcillo arenoso",
    "clay loam": "franco arcilloso",
    "silty clay loam": "franco arcillo limoso",
    "sandy clay": "arcillo arenoso",
    "silty clay": "arcillo limoso",
    "clay": "arcilla",
}
HYDRO_GROUP = {
    "sand": "A", "loamy sand": "A", "sandy loam": "A",
    "loam": "B", "silt loam": "B", "silt": "B",
    "sandy clay loam": "C",
    "clay loam": "D", "silty clay loam": "D", "sandy clay": "D", "silty clay": "D", "clay": "D",
}
KSAT_MM_H = {
    "sand": 210.0, "loamy sand": 61.1, "sandy loam": 25.9, "loam": 13.2, "silt loam": 6.8, "silt": 6.8,
    "sandy clay loam": 4.3, "clay loam": 2.3, "silty clay loam": 1.5, "sandy clay": 1.2,
    "silty clay": 0.9, "clay": 0.6,
}


def usda_texture(sand: float, silt: float, clay: float) -> str:
    """Clase textural USDA a partir de porcentajes (se normalizan a 100)."""
    total = sand + silt + clay
    if total <= 0:
        raise ValueError("Fracciones vacías")
    sand, silt, clay = (100 * v / total for v in (sand, silt, clay))
    # Reglas del triángulo de texturas USDA, en el orden del algoritmo de referencia del NRCS.
    if silt + 1.5 * clay < 15:
        return "sand"
    if silt + 2 * clay < 30:
        return "loamy sand"
    if (7 <= clay < 20 and sand > 52) or (clay < 7 and silt < 50):
        return "sandy loam"
    if 7 <= clay < 27 and 28 <= silt < 50 and sand <= 52:
        return "loam"
    if (silt >= 50 and 12 <= clay < 27) or (50 <= silt < 80 and clay < 12):
        return "silt loam"
    if silt >= 80 and clay < 12:
        return "silt"
    if 20 <= clay < 35 and silt < 28 and sand > 45:
        return "sandy clay loam"
    if 27 <= clay < 40 and 20 < sand <= 45:
        return "clay loam"
    if 27 <= clay < 40 and sand <= 20:
        return "silty clay loam"
    if clay >= 35 and sand > 45:
        return "sandy clay"
    if clay >= 40 and silt >= 40:
        return "silty clay"
    return "clay"


def classify(sand: float, silt: float, clay: float) -> dict:
    usda = usda_texture(sand, silt, clay)
    return {
        "texture": USDA_TO_FRONT[usda],
        "usdaClass": usda,
        "usdaClassEs": USDA_ES[usda],
        "hydroGroup": HYDRO_GROUP[usda],
        "infiltrationMmH": KSAT_MM_H[usda],
    }


def query_point(lng: float, lat: float) -> dict:
    """Consulta SoilGrids y devuelve {propiedad: {profundidad: valor convertido}}."""
    params = [("lon", lng), ("lat", lat), ("value", "mean")]
    params += [("property", p) for p in PROPERTIES] + [("depth", d) for d in DEPTHS]
    data = get_json(SOILGRIDS_URL, provider="SoilGrids", params=params)
    try:
        layers = data["properties"]["layers"]
    except (KeyError, TypeError):
        raise ExternalError("SoilGrids devolvió un formato inesperado")
    out: dict = {}
    for layer in layers:
        factor = layer.get("unit_measure", {}).get("d_factor", 1) or 1
        out[layer["name"]] = {
            d["label"]: (None if d["values"].get("mean") is None else round(d["values"]["mean"] / factor, 3))
            for d in layer["depths"]
        }
    return out


def reference_value(layers: dict, prop: str) -> float | None:
    """Media ponderada por espesor en 0-30 cm."""
    values = layers.get(prop, {})
    num = den = 0.0
    for depth, thickness in REFERENCE_DEPTHS.items():
        v = values.get(depth)
        if v is not None:
            num += v * thickness
            den += thickness
    return round(num / den, 3) if den else None


def suggestion_from_layers(samples: list[dict]) -> dict:
    """Promedia las muestras (una por punto) y clasifica."""
    ref = {}
    for prop in PROPERTIES:
        vals = [v for v in (reference_value(s, prop) for s in samples) if v is not None]
        ref[prop] = round(sum(vals) / len(vals), 3) if vals else None
    if ref["sand"] is None or ref["silt"] is None or ref["clay"] is None:
        raise ExternalError(
            "SoilGrids no tiene datos de textura en este punto (zona urbana, agua o fuera de cobertura). "
            "Captura el suelo a mano."
        )
    cls = classify(ref["sand"], ref["silt"], ref["clay"])
    return {
        **cls,
        "source": "estimated",
        "provider": "soilgrids",
        "reference0to30cm": {k: {"value": v, "unit": UNITS[k]} for k, v in ref.items()},
        "method": "Textura USDA con media 0-30 cm de SoilGrids; grupo hidrológico y Ksat por textura (NRCS; Rawls et al., 1982).",
    }
