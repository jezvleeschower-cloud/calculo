"""Reportes PDF y Excel (RF-10). Reproducibles: la misma entrada produce el mismo archivo.

El contenido sale solo de los datos (sin hora de generación), el PDF se genera en modo invariante y
el .xlsx se reempaqueta con fechas fijas. `input_hash` identifica la entrada.
"""

import hashlib
import io
import json
import re
import zipfile

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Parcel, Simulation, iso
from .analysis import channels, concentration_points, merge_thresholds, susceptibility
from .raster import continuous_png, risk_png
from .risk import risk_levels, risk_stats, runoff_grid
from .sources import SOURCES, attribution
from .terrain import terrain_for

LIMITATIONS = [
    "El modelo estima el escurrimiento con SCS-CN y el método racional; no sustituye mediciones de campo.",
    "La resolución del DEM limita el detalle: con 30 m, las parcelas pequeñas tienen pocas celdas reales.",
    "Los valores marcados como 'estimated' provienen de fuentes globales (SoilGrids, WorldCover, NASA POWER) "
    "o de valores por defecto, no de mediciones en la parcela.",
]


def collect(db: Session, parcel: Parcel, simulation: Simulation | None) -> dict:
    from ..routers.inputs import get_inputs

    t = terrain_for(db, parcel)
    mask = t["mask"]
    area_ha = parcel.area_m2 / 10000
    inputs = get_inputs(db, parcel.id)
    data = {
        "parcel": {
            "id": parcel.id,
            "name": parcel.name,
            "description": parcel.description,
            "areaHa": round(area_ha, 3),
            "bounds": [round(v, 6) for v in t["bounds"]],
        },
        "inputs": inputs,
        "terrain": {
            "source": t["source"],
            "resolutionM": round(max(t["dx"], t["dy"]), 1),
            "elevationMinM": round(float(t["z_raw"][mask].min()), 1),
            "elevationMaxM": round(float(t["z_raw"][mask].max()), 1),
            "slopeMeanDeg": round(float(t["slope"][mask].mean()), 2),
            "slopeMaxDeg": round(float(t["slope"][mask].max()), 2),
            "channels": sum(1 for f in channels(t)["features"] if f["properties"]["kind"] == "natural"),
            "concentrationPoints": [f["properties"] | {"coordinates": f["geometry"]["coordinates"]}
                                    for f in concentration_points(t)["features"]][:20],
        },
        "susceptibility": {
            kind: risk_stats(susceptibility(t, kind, merge_thresholds(None)), area_ha, mask) for kind in ("erosion", "flood")
        },
        "simulation": None,
        "risk": None,
        "sources": sorted({t["source"]["key"], "nrcs", *[v.get("provider") for v in inputs.values() if v.get("provider")]} - {None}),
    }
    if simulation is not None:
        data["simulation"] = {
            "id": simulation.id,
            "createdAt": iso(simulation.created_at),
            "params": simulation.params,
            "stats": simulation.stats,
            "hyetograph": simulation.hyetograph,
        }
        data["risk"] = {kind: risk_stats(risk_levels(t, kind, 0.4, 0.7), area_ha, mask) for kind in ("flood", "erosion")}
    return data


def input_hash(data: dict) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()


def _images(db: Session, parcel: Parcel, simulation: Simulation | None) -> list[tuple[str, bytes]]:
    t = terrain_for(db, parcel)
    m = t["mask"]
    imgs = [
        ("Elevación (m)", continuous_png(t["z_raw"], float(t["z_raw"][m].min()), float(t["z_raw"][m].max()), m)),
        ("Pendiente (°)", continuous_png(t["slope"], float(t["slope"][m].min()), float(t["slope"][m].max()), m)),
        ("Acumulación de flujo (log)", continuous_png(np.log1p(t["acc"]), 0, float(np.log1p(t["acc"][m]).max()), m)),
    ]
    if simulation is not None:
        g = runoff_grid(t, simulation.stats["runoffMm"])
        imgs.append(("Escurrimiento (mm)", continuous_png(g, float(g[m].min()), float(g[m].max()), m)))
        imgs.append(("Riesgo de inundación", risk_png(risk_levels(t, "flood", 0.4, 0.7), m)))
        imgs.append(("Riesgo de erosión", risk_png(risk_levels(t, "erosion", 0.4, 0.7), m)))
    return imgs


def _upscale(png: bytes, size: int = 360) -> bytes:
    from PIL import Image

    im = Image.open(io.BytesIO(png))
    scale = max(1, size // max(im.size))
    im = im.resize((im.width * scale, im.height * scale), Image.NEAREST)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


LEVELS = {"low": "Bajo", "medium": "Medio", "high": "Alto"}
KINDS = {"flood": "inundación", "erosion": "erosión"}
SECTIONS = {"soil": "Suelo", "landCover": "Cobertura", "rainfall": "Precipitación"}


def build_pdf(data: dict, images: list[tuple[str, bytes]], digest: str) -> bytes:
    from reportlab import rl_config

    rl_config.invariant = 1
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import cm
    from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    styles = getSampleStyleSheet()
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=letter, title=f"Reporte {data['parcel']['name']}", author="Runoff",
                            leftMargin=2 * cm, rightMargin=2 * cm, topMargin=2 * cm, bottomMargin=2 * cm)
    story = []

    def table(rows, widths=None):
        tb = Table(rows, colWidths=widths, hAlign="LEFT")
        tb.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#2f6b3f")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTSIZE", (0, 0), (-1, -1), 8.5),
            ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#b8c9bc")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ]))
        return tb

    p = data["parcel"]
    story += [Paragraph(f"Análisis de escurrimiento: {p['name']}", styles["Title"]),
              Paragraph(f"Área: {p['areaHa']} ha · Límites: {p['bounds']}", styles["Normal"])]
    if p.get("description"):
        story.append(Paragraph(p["description"], styles["Normal"]))
    story.append(Spacer(1, 8))

    story.append(Paragraph("Datos de entrada", styles["Heading2"]))
    rows = [["Sección", "Valores", "Origen"]]
    for section, values in data["inputs"].items():
        shown = ", ".join(f"{k}: {v}" for k, v in values.items() if k not in ("source", "provider", "method", "reference0to30cm"))
        origin = values.get("source", "") + (f" ({values['provider']})" if values.get("provider") else "")
        rows.append([SECTIONS.get(section, section), Paragraph(shown, styles["BodyText"]), origin])
    story += [table(rows, [3 * cm, 11 * cm, 3 * cm]), Spacer(1, 8)]

    tr = data["terrain"]
    story.append(Paragraph("Terreno", styles["Heading2"]))
    story.append(table([
        ["Fuente", "Resolución", "Elevación (m)", "Pendiente media / máx (°)", "Cauces"],
        [f"{tr['source']['key']} {tr['source'].get('dataset') or ''} ({tr['source']['kind']})", f"{tr['resolutionM']} m",
         f"{tr['elevationMinM']} – {tr['elevationMaxM']}", f"{tr['slopeMeanDeg']} / {tr['slopeMaxDeg']}", str(tr["channels"])],
    ]))

    if data["simulation"]:
        s = data["simulation"]["stats"]
        story += [Spacer(1, 8), Paragraph("Simulación", styles["Heading2"])]
        story.append(table([
            ["Lluvia (mm)", "Escurrimiento (mm)", "Infiltración (mm)", "Volumen (m³)", "Caudal pico (m³/s)", "C", "CN"],
            [s["rainfallMm"], s["runoffMm"], s["infiltrationMm"], s["volumeM3"], s["peakFlowM3s"], s["runoffCoefficient"], s["cn"]],
        ]))
        story.append(Paragraph(f"Método: {s['method']}", styles["BodyText"]))
        rows = [["Tipo", "Bajo %", "Medio %", "Alto %"]]
        for kind, stats in data["risk"].items():
            rows.append([f"Riesgo de {KINDS[kind]}"] + [f"{x['percent']} ({x['areaHa']} ha)" for x in stats])
        for kind, stats in data["susceptibility"].items():
            rows.append([f"Susceptibilidad a {KINDS[kind]}"] + [f"{x['percent']} ({x['areaHa']} ha)" for x in stats])
        story += [Spacer(1, 6), table(rows)]

    story += [Spacer(1, 8), Paragraph("Mapas", styles["Heading2"])]
    cells = [[Image(io.BytesIO(_upscale(png)), width=7.5 * cm, height=7.5 * cm), Paragraph(title, styles["BodyText"])]
             for title, png in images]
    grid = []
    for i in range(0, len(cells), 2):
        pair = cells[i : i + 2]
        grid.append([c[0] for c in pair] + [""] * (2 - len(pair)))
        grid.append([c[1] for c in pair] + [""] * (2 - len(pair)))
    story.append(Table(grid, hAlign="LEFT"))

    story += [Spacer(1, 8), Paragraph("Fuentes y atribución", styles["Heading2"])]
    for key in data["sources"]:
        story.append(Paragraph(f"• {attribution(key)}", styles["BodyText"]))
    story += [Spacer(1, 6), Paragraph("Limitaciones", styles["Heading2"])]
    for text in LIMITATIONS:
        story.append(Paragraph(f"• {text}", styles["BodyText"]))
    story += [Spacer(1, 6), Paragraph(f"Huella de los datos de entrada (SHA-256): {digest}", styles["Italic"])]
    doc.build(story)
    return buf.getvalue()


def build_xlsx(data: dict, digest: str) -> bytes:
    from datetime import datetime

    from openpyxl import Workbook
    from openpyxl.styles import Font

    wb = Workbook()
    fixed = datetime(2000, 1, 1)
    wb.properties.created = fixed
    wb.properties.modified = fixed
    wb.properties.creator = "Runoff"

    def sheet(ws, header, rows):
        ws.append(header)
        for c in ws[1]:
            c.font = Font(bold=True)
        for r in rows:
            ws.append(r)

    ws = wb.active
    ws.title = "Resumen"
    p, tr = data["parcel"], data["terrain"]
    sheet(ws, ["Campo", "Valor"], [
        ["Parcela", p["name"]], ["ID", p["id"]], ["Área (ha)", p["areaHa"]],
        ["Fuente DEM", f"{tr['source']['key']} {tr['source'].get('dataset') or ''}"], ["Tipo de dato DEM", tr["source"]["kind"]],
        ["Resolución (m)", tr["resolutionM"]], ["Elevación mín (m)", tr["elevationMinM"]], ["Elevación máx (m)", tr["elevationMaxM"]],
        ["Pendiente media (°)", tr["slopeMeanDeg"]], ["Cauces", tr["channels"]], ["Huella SHA-256", digest],
    ])
    sheet(wb.create_sheet("Entradas"), ["Sección", "Campo", "Valor"],
          [[s, k, json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v]
           for s, vals in data["inputs"].items() for k, v in vals.items()])
    if data["simulation"]:
        sim = data["simulation"]
        sheet(wb.create_sheet("Simulación"), ["Variable", "Valor"], [[k, v] for k, v in sim["stats"].items()]
              + [[f"param.{k}", json.dumps(v) if isinstance(v, dict) else v] for k, v in sim["params"].items()])
        sheet(wb.create_sheet("Hietograma"), ["t (min)", "Intensidad (mm/h)", "Escurrimiento (mm)"],
              [[h["tMin"], h["intensityMmH"], h["runoffMm"]] for h in sim["hyetograph"]])
        sheet(wb.create_sheet("Riesgo"), ["Tipo", "Nivel", "%", "ha"],
              [[k, LEVELS[x["level"]], x["percent"], x["areaHa"]] for k, st in data["risk"].items() for x in st])
    sheet(wb.create_sheet("Susceptibilidad"), ["Tipo", "Nivel", "%", "ha"],
          [[k, LEVELS[x["level"]], x["percent"], x["areaHa"]] for k, st in data["susceptibility"].items() for x in st])
    sheet(wb.create_sheet("Puntos de concentración"), ["Tipo", "lng", "lat", "Detalle"],
          [[c.get("type"), c["coordinates"][0], c["coordinates"][1],
            json.dumps({k: v for k, v in c.items() if k not in ("type", "coordinates")})] for c in tr["concentrationPoints"]])
    sheet(wb.create_sheet("Fuentes"), ["Fuente", "Licencia", "Atribución"],
          [[SOURCES[k]["name"], SOURCES[k]["license"], SOURCES[k]["attribution"]] for k in data["sources"] if k in SOURCES]
          + [["Limitación", "", t] for t in LIMITATIONS])
    raw = io.BytesIO()
    wb.save(raw)
    return _fixed_zip(raw.getvalue())


def _fixed_zip(content: bytes) -> bytes:
    """Reempaqueta el .xlsx con fechas fijas para que el archivo sea reproducible."""
    src = zipfile.ZipFile(io.BytesIO(content))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for item in sorted(src.infolist(), key=lambda i: i.filename):
            info = zipfile.ZipInfo(item.filename, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            body = src.read(item.filename)
            if item.filename == "docProps/core.xml":
                # openpyxl escribe la hora de guardado en dcterms:modified; se fija para que no cambie.
                body = re.sub(rb"(<dcterms:(?:created|modified)[^>]*>)[^<]*(</dcterms:)", rb"\g<1>2000-01-01T00:00:00Z\g<2>", body)
            dst.writestr(info, body)
    return out.getvalue()


def latest_simulation(db: Session, parcel_id: str) -> Simulation | None:
    return db.scalar(select(Simulation).where(Simulation.parcel_id == parcel_id).order_by(Simulation.created_at.desc()).limit(1))
