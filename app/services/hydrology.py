import math


def _r(value: float, digits: int = 2) -> float:
    return round(value, digits)


def scs_s(cn: float) -> float:
    return 25400 / cn - 254


def scs_runoff(rain_mm: float, cn: float) -> float:
    """Escurrimiento directo (mm) por el método SCS-CN."""
    s = scs_s(cn)
    ia = 0.2 * s
    if rain_mm <= ia:
        return 0.0
    return (rain_mm - ia) ** 2 / (rain_mm + 0.8 * s)


def simulate(area_m2: float, cn: float, intensity_mm_h: float, duration_min: float) -> dict:
    rain_mm = intensity_mm_h * duration_min / 60
    runoff_mm = scs_runoff(rain_mm, cn)
    coef = runoff_mm / rain_mm if rain_mm > 0 else 0.0
    area_ha = area_m2 / 10000

    # Hietograma: lluvia distribuida con pico cerca de la primera mitad.
    n = 12
    center = (n - 1) * 0.4
    sigma = n / 5
    weights = [0.4 + 1.2 * math.exp(-((i - center) ** 2) / (2 * sigma**2)) for i in range(n)]
    sum_w = sum(weights)
    dt_min = duration_min / n
    cum_p = 0.0
    prev_q = 0.0
    hyetograph = []
    for i, w in enumerate(weights):
        depth = rain_mm * w / sum_w
        cum_p += depth
        cum_q = scs_runoff(cum_p, cn)
        hyetograph.append(
            {
                "tMin": round(i * dt_min),
                "intensityMmH": _r(depth / (dt_min / 60), 2),
                "runoffMm": _r(cum_q - prev_q, 2),
            }
        )
        prev_q = cum_q

    return {
        "params": {"intensityMmH": intensity_mm_h, "durationMin": duration_min, "cn": cn},
        "stats": {
            "rainfallMm": _r(rain_mm),
            "runoffMm": _r(runoff_mm),
            "infiltrationMm": _r(rain_mm - runoff_mm),
            "volumeM3": _r(runoff_mm / 1000 * area_m2, 1),
            "peakFlowM3s": _r(coef * intensity_mm_h * area_ha / 360, 3),
            "runoffCoefficient": _r(coef, 3),
            "cn": cn,
            "method": "SCS-CN + método racional",
        },
        "hyetograph": hyetograph,
    }
