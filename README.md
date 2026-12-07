# Runoff Backend

API del análisis de escurrimiento superficial. Sirve al frontend `runoff-frontend` con el contrato de `docs/api-contract/formats.md` y agrega lo que pide el *Plan para datos reales y APIs* (v1.0): DEM reales, suelo, cobertura y lluvia desde fuentes externas, análisis completo, administración, reportes, respaldos y despliegue.

Stack: FastAPI, SQLAlchemy + Alembic (SQLite en desarrollo, PostgreSQL + PostGIS en producción), JWT, NumPy, rasterio, Shapely, ReportLab y openpyxl.

## Arranque

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env            # ajusta SECRET_KEY; agrega OPENTOPOGRAPHY_API_KEY para DEM reales
uvicorn app.main:app --reload --port 8000
```

- Documentación interactiva: http://localhost:8000/api/docs
- Al arrancar se aplican las migraciones (`AUTO_MIGRATE=true`). A mano: `python -m app.migrate`. Una base `runoff.db` creada por la versión anterior se conserva: se marca en la revisión 0001 y se actualiza.
- Usuarios demo (contraseña `demo123`): `admin@demo.mx`, `tecnico@demo.mx`, `analista@demo.mx`, `productor@demo.mx`, `consulta@demo.mx`.

Para conectar el frontend: en `runoff-frontend/.env` pon `VITE_USE_MOCKS=false` y `VITE_API_URL=http://localhost:8000/api`.

### Producción (Docker)

```bash
cp .env.example .env     # ENVIRONMENT=production, SECRET_KEY de 32+ caracteres, SEED_DEMO_USERS=false,
                         # ALLOW_SYNTHETIC_DEM=false, POSTGRES_PASSWORD, OPENTOPOGRAPHY_API_KEY, CORS_ORIGINS, PUBLIC_API_URL
docker compose up -d --build
```

Levanta PostgreSQL 16 + PostGIS 3.4 y la API con volúmenes para la base y los archivos. Con `ENVIRONMENT=production` la API no arranca si la clave es la de ejemplo o si los usuarios demo están activos.

## Pruebas

```bash
pytest -q                                   # 53 pruebas con fuentes externas simuladas (las 5 en vivo se omiten)
RUN_LIVE=1 pytest -q tests/test_live.py     # contra SoilGrids, WorldCover, NASA POWER, SMN (y OpenTopography con clave)
TEST_DATABASE_URL=postgresql+psycopg://... pytest -q   # mismas pruebas sobre PostGIS
```

El CI (`.github/workflows/ci.yml`) corre las pruebas en SQLite, en PostGIS y construye la imagen Docker.

## Fuentes de datos reales

Todas se consultan desde el backend (nunca desde el navegador), con reintentos con espera creciente y caché en la tabla `external_cache`. Cada valor queda marcado como `measured` o `estimated`, y `GET /sources` entrega licencia y texto de atribución, que también aparecen en los reportes.

| Variable | Fuente | Clave | Endpoint que la usa |
|---|---|---|---|
| Elevación | OpenTopography Global DEM (COP30 por defecto; también COP90, NASADEM, SRTMGL1/3, AW3D30) | `OPENTOPOGRAPHY_API_KEY` (gratuita) | `POST /parcels/{id}/dem/fetch` |
| Elevación propia | GeoTIFF cargado por el usuario (cualquier CRS, se reproyecta) | — | `POST /parcels/{id}/dem` |
| Suelo | ISRIC SoilGrids 2.0, media 0-30 cm | — | `POST /parcels/{id}/soil/fetch` |
| Grupo hidrológico e infiltración | Textura USDA → grupo NRCS y Ksat (Rawls et al., 1982) | — | idem |
| Cobertura | ESA WorldCover 10 m 2021 (tiles COG leídos por rango HTTP) | — | `POST /parcels/{id}/land-cover/fetch` |
| CN | Tabla clase-CN de TR-55 (`land_cover_catalog`) ponderada por área | — | idem, `GET /land-cover/catalog` |
| Lluvia medida | SMN CONAGUA, registro diario histórico de estaciones climatológicas | — (archivos públicos) | `POST /rain-stations/sync`, `rainfall/fetch` con `source=smn` |
| Lluvia estimada | NASA POWER diaria (PRECTOTCORR) | — | `POST /parcels/{id}/rainfall/fetch` |
| Lluvia de diseño | Gumbel sobre máximos anuales (años con ≥ 80 % de días) × 1.13 (Weiss) | — | idem (`returnPeriodYears`) |

Las consultas a SoilGrids, WorldCover, NASA POWER y SMN se probaron contra los servicios reales (`tests/test_live.py`). OpenTopography necesita la clave para probarse.

Decisiones tomadas (sección 7 del plan), todas configurables: COP30 como DEM principal con carga de DEM propio; SMN para lluvia medida y NASA POWER como respaldo; D8 con relleno de depresiones priority-flood; grupo hidrológico por tabla NRCS sobre SoilGrids, editable a mano; cobertura global; parcela máxima de 1000 ha (`MAX_PARCEL_HA`) y malla de 30 a 200 celdas por lado.

## Endpoints

Todos bajo `/api`. Salvo las imágenes PNG (URL firmada con caducidad), requieren `Authorization: Bearer <token>`. Los marcados con 202 crean un trabajo: consulta su estado con `GET /jobs/{id}`.

### Usados por el front actual

| Método | Ruta | Uso |
|---|---|---|
| POST | `/auth/login` | Inicio de sesión |
| GET/POST | `/parcels` | Listar / crear parcela |
| GET/PATCH/DELETE | `/parcels/{id}` | Detalle / editar nombre, descripción y polígono / eliminar |
| GET/PUT | `/parcels/{id}/soil`, `/land-cover`, `/rainfall` | Entradas confirmadas |
| GET | `/parcels/{id}/mesh` | Malla de elevación con `source` (DEM real o sintético) |
| GET | `/parcels/{id}/rasters/{elevation\|slope}` | Metadatos y URL firmada de la imagen |
| GET | `/parcels/{id}/flow-paths` | Rutas de escurrimiento (GeoJSON) |
| GET/POST | `/parcels/{id}/simulations` | Historial / simular (intensidad y duración, o `rainEventId`) |
| POST | `/parcels/{id}/scenarios/compare` | Comparación de escenarios |
| GET | `/simulations/{id}`, `/simulations/{id}/rasters/runoff`, `/simulations/{id}/risk` | Resultado, raster y riesgo |

### Nuevos (sección 5 del plan)

| Método | Ruta | Req. |
|---|---|---|
| GET/POST | `/parcels/{id}/dem` | Listar DEM / cargar GeoTIFF (RF-02.1) |
| POST 202 | `/parcels/{id}/dem/fetch` | DEM de OpenTopography (RF-02.1, RF-02.2) |
| GET | `/jobs/{id}`, `/jobs` | Estado y progreso de trabajos |
| POST | `/parcels/{id}/soil/fetch` | Sugerencia de suelo, `{"apply": true}` la guarda (RF-03.1 a 03.4) |
| POST 202 | `/parcels/{id}/land-cover/fetch` | Cobertura y CN (RF-03.5 a 03.7) |
| POST 202 | `/parcels/{id}/rainfall/fetch` | Serie diaria y lluvia de diseño (RF-04.1, RF-04.5) |
| GET | `/parcels/{id}/channels` | Cauces (orden de Strahler) y drenes sugeridos (RF-05.6) |
| GET | `/parcels/{id}/convergence` | Convergencia de rutas (RF-05.7) |
| GET | `/parcels/{id}/concentration-points` | Salidas y depresiones (RF-05.8) |
| GET | `/parcels/{id}/neighbor-impact` | Parcelas que reciben o aportan agua (RF-08.9) |
| GET | `/parcels/{id}/susceptibility?type=erosion\|flood` | Susceptibilidad con umbrales (RF-08.6) |
| GET/PUT | `/susceptibility/settings[?parcelId=]` | Umbrales de pendiente, flujo y altura por usuario o parcela (RF-08.6) |
| POST | `/parcels/import` | GeoJSON, Shapefile (.zip) o CSV con errores por fila (RF-01.3, RF-01.5) |
| GET/POST/DELETE | `/points`, POST `/points/import` | Puntos con elevación; CSV o Excel (RF-01.2, RF-01.3) |
| GET | `/parcels/{id}/history` | Historial antes/después (RF-03.10) |
| GET | `/audit-logs` | Bitácora con filtros por usuario, acción, entidad y fecha (RF-11.5) |
| GET/POST | `/rain-stations`, POST 202 `/rain-stations/sync` | Estaciones con completitud; sincronización SMN (RF-04.5) |
| GET/POST | `/rain-events`, POST `/rain-events/import` | Eventos con mm, mm/h y duración; importación validada (RF-04.1 a 04.4, 04.8, 04.11) |
| GET | `/rain-series?period=day\|month\|year` | Series agregadas con completitud (RF-04.9, 04.10, 09.7) |
| GET | `/parcels/{id}/compare-periods` | Lluvia, escurrimiento, CN y rutas entre dos periodos (RF-09.6, 09.9) |
| POST 202 | `/reports`; GET `/reports`, `/reports/{id}`, `/reports/{id}/download` | Reportes PDF o Excel reproducibles (RF-10) |
| GET/POST | `/users`; PATCH `/users/{id}`; PUT `/users/{id}/roles` | Administración de usuarios y roles (RF-11.2, 11.3) |
| GET/POST | `/auth/me`, `/auth/refresh`, `/auth/logout` | Usuario actual, renovación y cierre de sesión en servidor (RF-11.1) |
| GET/POST | `/admin/backups` | Respaldos (RF-11.7) |
| GET | `/land-cover/catalog`, `/sources` | Tabla clase-CN y atribuciones |

## Permisos

| Rol | Parcelas y entradas | Consultar fuentes externas | Simular | Lluvia | Reportes | Usuarios, bitácora, respaldos |
|---|:-:|:-:|:-:|:-:|:-:|:-:|
| admin | sí | sí | sí | sí | sí | sí |
| technician | sí | sí | sí | sí | sí | no |
| analyst | no | no | sí | no | sí | no |
| producer | solo las suyas | solo las suyas | no | no | sí | no |
| viewer | no | no | no | no | no | no |

Un productor solo ve sus propias parcelas; para las ajenas responde 404. En el impacto de vecinos ve que recibe agua de otra parcela, pero no su nombre ni ID.

## Cálculo

- **Escurrimiento:** SCS-CN, `S = 25400/CN − 254`, `Ia = 0.2·S`, `Q = (P − Ia)² / (P + 0.8·S)`. Caudal pico por el método racional.
- **Terreno:** el DEM se reproyecta y remuestrea (bilineal) a una malla sobre la parcela; relleno de depresiones priority-flood (Barnes et al., 2014); pendiente por diferencias finitas en metros; dirección D8 y acumulación. Las imágenes son transparentes fuera del polígono y las estadísticas cuentan solo celdas dentro.
- **Cauces:** celdas con área de aporte ≥ 2 % de la parcela (o `minAreaHa`), en tramos entre confluencias con orden de Strahler. Drenes sugeridos: ruta desde cada depresión hasta el cauce o la salida.
- **Susceptibilidad:** erosión por pendiente (sube un nivel donde el flujo concentrado es alto); inundación por área de aporte y altura sobre el punto más bajo.
- **Capas de resultado:** el terreno calculado se guarda en `result_layers` (`.npz`), así no se recalcula en cada petición ni tras reiniciar.

## Validación

- `tests/test_real_data.py` comprueba el cálculo con superficies de solución conocida: un plano al 5 % en UTM da 2.86° en todas las celdas, el agua baja en la dirección correcta, un pozo se llena hasta su punto de desborde, el CN ponderado coincide con el cálculo manual con TR-55 y la lluvia de diseño con la fórmula de Gumbel.
- Para validar **parcelas reales** contra QGIS o WhiteboxTools (criterio de F2) usa `scripts/validate_reference.py`; el encabezado del script explica los pasos. Queda pendiente hacerlo con dos parcelas reales del proyecto.

## Base de datos

Migraciones en `migrations/versions`: `0001_initial` (el esquema del MVP) y `0002_real_data` (tablas `dem_files`, `rain_stations`, `rain_events`, `soil_profiles`, `land_cover_catalog`, `land_cover_results`, `points`, `plot_history`, `audit_logs`, `jobs`, `reports`, `susceptibility_settings`, `result_layers`, `external_cache`, `revoked_tokens`, con restricciones de rango y fechas). En PostgreSQL además: extensión PostGIS, columna `parcels.geom` (Polygon 4326) sincronizada por trigger con índice GiST, borrado en cascada declarado y bitácora de solo inserción.

Archivos (DEM, capas, reportes, respaldos) en `STORAGE_DIR`; las rutas guardadas son relativas para poder pasar a un almacenamiento de objetos cambiando `app/storage.py`.

## Respaldos

`POST /admin/backups` (o `python -m app.services.backups create`) usa la API de respaldo de SQLite o `pg_dump`. Para restaurar, con la API detenida:

```bash
python -m app.services.backups list
python -m app.services.backups restore runoff-AAAAMMDDTHHMMSS.db
```

La restauración en SQLite está cubierta por una prueba; en PostgreSQL usa `pg_restore --clean`.

## Limitaciones

1. **Precisión.** El modelo estima; no sustituye mediciones de campo. Con DEM de 30 m las parcelas pequeñas tienen pocas celdas reales (la malla se remuestrea a 30 celdas como mínimo, pero no gana detalle).
2. **Servicio web del SMN con token.** No se integró porque su formato no está publicado; se usan los archivos diarios públicos del SMN, que dan la misma serie diaria.
3. **Trabajos en el mismo proceso.** `JOB_MODE=thread` sirve para un servidor. Con varias réplicas, `app/jobs.py::_dispatch` es el único punto que cambia por una cola (RQ o Celery).
4. **PostgreSQL.** Las pruebas locales se hicieron en SQLite; las de PostGIS corren en el CI.
