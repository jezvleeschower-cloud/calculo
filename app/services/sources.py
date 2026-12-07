"""Fuentes de datos con licencia y texto de atribución (se muestran en la API, el front y los reportes)."""

SOURCES = {
    "opentopography": {
        "name": "OpenTopography Global DEM API",
        "datasets": ["COP30", "COP90", "NASADEM", "SRTMGL1", "SRTMGL3", "AW3D30"],
        "license": "Depende del dataset: Copernicus DEM (licencia Copernicus), NASADEM/SRTM (dominio público), ALOS (JAXA)",
        "attribution": "Elevación: OpenTopography (opentopography.org). Copernicus DEM © DLR e.V. 2010-2014 y "
        "© Airbus Defence and Space GmbH 2014-2018, proporcionado bajo el programa COPERNICUS de la Unión Europea.",
        "url": "https://portal.opentopography.org/apidocs/",
        "kind": "estimated",
    },
    "upload": {
        "name": "DEM cargado por el usuario",
        "license": "La del archivo cargado",
        "attribution": "Elevación: archivo GeoTIFF cargado por el usuario.",
        "url": None,
        "kind": "measured",
    },
    "synthetic": {
        "name": "Terreno sintético",
        "license": "N/A",
        "attribution": "Terreno sintético de demostración: no representa la elevación real.",
        "url": None,
        "kind": "estimated",
    },
    "soilgrids": {
        "name": "ISRIC SoilGrids 2.0",
        "license": "CC BY 4.0",
        "attribution": "Suelo: ISRIC SoilGrids 2.0 (Poggio et al., 2021), CC BY 4.0.",
        "url": "https://rest.isric.org",
        "kind": "estimated",
    },
    "worldcover": {
        "name": "ESA WorldCover 10 m 2021 v200",
        "license": "CC BY 4.0",
        "attribution": "Cobertura: © ESA WorldCover project 2021 / Contains modified Copernicus Sentinel data (2021) "
        "processed by ESA WorldCover consortium, CC BY 4.0.",
        "url": "https://esa-worldcover.org",
        "kind": "estimated",
    },
    "nasa_power": {
        "name": "NASA POWER (diaria)",
        "license": "Uso libre con atribución",
        "attribution": "Precipitación: NASA Langley Research Center (LaRC) POWER Project, financiado por el "
        "NASA Earth Science/Applied Science Program. Dato de rejilla (MERRA-2/IMERG), no medición de estación.",
        "url": "https://power.larc.nasa.gov",
        "kind": "estimated",
    },
    "smn": {
        "name": "SMN CONAGUA, Base de Datos Climatológica Nacional (registro diario)",
        "license": "Datos abiertos del Gobierno de México",
        "attribution": "Precipitación: Servicio Meteorológico Nacional, CONAGUA. Registro diario histórico de estaciones climatológicas.",
        "url": "https://smn.conagua.gob.mx",
        "kind": "measured",
    },
    "nrcs": {
        "name": "USDA NRCS TR-55 y NEH 630",
        "license": "Dominio público (EE. UU.)",
        "attribution": "Números de curva y grupos hidrológicos: USDA NRCS, Technical Release 55 (1986) y "
        "National Engineering Handbook, Part 630. Conductividad por textura: Rawls, Brakensiek y Saxton (1982).",
        "url": "https://www.nrcs.usda.gov",
        "kind": "estimated",
    },
    "osm": {
        "name": "OpenStreetMap (mapa base)",
        "license": "ODbL",
        "attribution": "Mapa base © colaboradores de OpenStreetMap.",
        "url": "https://www.openstreetmap.org/copyright",
        "kind": "estimated",
    },
}


def attribution(key: str) -> str:
    return SOURCES.get(key, {}).get("attribution", key)
