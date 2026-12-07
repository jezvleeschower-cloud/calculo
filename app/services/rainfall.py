"""Precipitación: NASA POWER (rejilla diaria), SMN CONAGUA (estaciones, registro diario) y análisis
de frecuencia (Gumbel) para lluvias de diseño por periodo de retorno."""

import math
import re
from datetime import date, datetime, timedelta, timezone

from ..config import NASA_POWER_URL, SMN_DAILY_URL
from .external import ExternalError, get_json, request

# Carpetas del SMN por número de estado (clave INEGI = primeros dígitos de la clave de estación).
SMN_STATES = {
    1: "ags", 2: "bc", 3: "bcs", 4: "camp", 5: "coah", 6: "col", 7: "chis", 8: "chih", 9: "df", 10: "dgo",
    11: "gto", 12: "gro", 13: "hgo", 14: "jal", 15: "mex", 16: "mich", 17: "mor", 18: "nay", 19: "nl",
    20: "oax", 21: "pue", 22: "qro", 23: "qroo", 24: "slp", 25: "sin", 26: "son", 27: "tab", 28: "tamps",
    29: "tlax", 30: "ver", 31: "yuc", 32: "zac",
}


# ---------------------------------------------------------------- NASA POWER


def nasa_power_daily(lng: float, lat: float, start: date, end: date) -> list[tuple[date, float]]:
    """Serie diaria PRECTOTCORR (mm/día). Omite días sin dato (-999)."""
    params = {
        "parameters": "PRECTOTCORR",
        "community": "AG",
        "longitude": round(lng, 4),
        "latitude": round(lat, 4),
        "start": start.strftime("%Y%m%d"),
        "end": end.strftime("%Y%m%d"),
        "format": "JSON",
    }
    data = get_json(NASA_POWER_URL, provider="NASA POWER", params=params)
    try:
        series = data["properties"]["parameter"]["PRECTOTCORR"]
        fill = data.get("header", {}).get("fill_value", -999.0)
    except (KeyError, TypeError):
        raise ExternalError(f"NASA POWER devolvió un formato inesperado: {str(data)[:200]}")
    out = []
    for key, value in sorted(series.items()):
        if value is None or value == fill or value < 0:
            continue
        out.append((datetime.strptime(key, "%Y%m%d").date(), float(value)))
    return out


# ---------------------------------------------------------------- SMN CONAGUA


def smn_url(code: int) -> str:
    state = SMN_STATES.get(code // 1000)
    if state is None:
        raise ExternalError(f"Clave de estación SMN inválida: {code}")
    return SMN_DAILY_URL.format(state=state, code=code)


def _header_value(text: str, label: str) -> str | None:
    m = re.search(rf"^\s*{label}\s*:\s*(.*?)\s*$", text, flags=re.MULTILINE)
    return m.group(1).strip() if m else None


def _number(value: str | None) -> float | None:
    if not value:
        return None
    m = re.search(r"-?\d+(?:\.\d+)?", value)
    return float(m.group()) if m else None


def parse_smn_daily(text: str) -> dict:
    """Interpreta el archivo de registro diario histórico del SMN.

    Encabezado con ESTACIÓN, NOMBRE, ESTADO, LATITUD, LONGITUD, ALTITUD y luego filas
    `FECHA PRECIP EVAP TMAX TMIN`. Los valores faltantes vienen como "Nulo".
    """
    station = {
        "code": _header_value(text, "ESTACI[OÓ]N"),
        "name": _header_value(text, "NOMBRE"),
        "state": _header_value(text, "ESTADO"),
        "situation": _header_value(text, "SITUACI[OÓ]N"),
        "lat": _number(_header_value(text, "LATITUD")),
        "lng": _number(_header_value(text, "LONGITUD")),
        "elevation_m": _number(_header_value(text, "ALTITUD")),
    }
    if not station["code"] or station["lat"] is None or station["lng"] is None:
        raise ExternalError("El archivo del SMN no tiene el encabezado esperado")
    records = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 2 or not re.match(r"^\d{4}-\d{2}-\d{2}$", parts[0]):
            continue
        try:
            day = date.fromisoformat(parts[0])
        except ValueError:
            continue
        precip = parts[1]
        if precip.lower().startswith("nulo"):
            continue
        try:
            mm = float(precip)
        except ValueError:
            continue
        if mm < 0:
            continue
        records.append((day, mm))
    return {"station": station, "records": records}


def smn_daily(code: int) -> dict:
    r = request("GET", smn_url(code), provider="SMN CONAGUA")
    if r.status_code == 404:
        raise ExternalError(f"El SMN no tiene registro diario para la estación {code}")
    if r.status_code != 200:
        raise ExternalError(f"SMN CONAGUA respondió {r.status_code}")
    r.encoding = r.encoding or "latin-1"
    return parse_smn_daily(r.text)


# ---------------------------------------------------------------- análisis


def completeness(days: list[date], start: date, end: date) -> float:
    """Porcentaje de días con dato en el periodo [start, end]."""
    expected = (end - start).days + 1
    if expected <= 0:
        return 0.0
    present = len({d for d in days if start <= d <= end})
    return round(100 * present / expected, 1)


def gumbel(annual_max: list[float], return_periods=(2, 5, 10, 25, 50, 100)) -> dict[int, float]:
    """Precipitación máxima para cada periodo de retorno (método de momentos de Gumbel)."""
    n = len(annual_max)
    mean = sum(annual_max) / n
    std = math.sqrt(sum((x - mean) ** 2 for x in annual_max) / (n - 1))
    out = {}
    for t in return_periods:
        k = -(math.sqrt(6) / math.pi) * (0.5772 + math.log(math.log(t / (t - 1))))
        out[t] = round(mean + k * std, 1)
    return out


def annual_maxima(records: list[tuple[date, float]], min_completeness: float = 80.0) -> dict[int, float]:
    """Máximo diario por año, solo de años con completitud suficiente."""
    by_year: dict[int, list[tuple[date, float]]] = {}
    for d, mm in records:
        by_year.setdefault(d.year, []).append((d, mm))
    out = {}
    for year, rows in by_year.items():
        start, end = date(year, 1, 1), date(year, 12, 31)
        if completeness([d for d, _ in rows], start, end) >= min_completeness:
            out[year] = max(mm for _, mm in rows)
    return out


def design_rainfall(records: list[tuple[date, float]], return_period: int) -> dict:
    """Lluvia de diseño de 24 h para el periodo de retorno pedido. Requiere 10 años completos."""
    maxima = annual_maxima(records)
    if len(maxima) < 10:
        raise ExternalError(
            f"Hay {len(maxima)} años con datos suficientes; se necesitan al menos 10 para el análisis de frecuencia."
        )
    table = gumbel(list(maxima.values()))
    if return_period not in table:
        table.update(gumbel(list(maxima.values()), (return_period,)))
    # Factor de Weiss (1964): la lluvia máxima de 24 h es ~1.13 veces la máxima en un día de observación.
    total = round(table[return_period] * 1.13, 1)
    return {
        "totalMm": total,
        "durationMin": 1440,
        "returnPeriodYears": return_period,
        "yearsUsed": len(maxima),
        "dailyMaxByReturnPeriod": table,
        "method": "Gumbel por momentos sobre máximos diarios anuales (años con >= 80 % de días), factor 1.13 (Weiss).",
    }


def day_bounds(d: date) -> tuple[datetime, datetime]:
    start = datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
    return start, start + timedelta(days=1)
