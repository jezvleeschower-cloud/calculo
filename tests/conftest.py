import os
import tempfile

TMP = tempfile.mkdtemp()
# TEST_DATABASE_URL permite correr las mismas pruebas sobre PostgreSQL/PostGIS (ver CI).
os.environ["DATABASE_URL"] = os.getenv("TEST_DATABASE_URL") or f"sqlite:///{TMP}/test.db"
os.environ["SECRET_KEY"] = "test-secret-key-with-at-least-32-characters"
os.environ["STORAGE_DIR"] = f"{TMP}/storage"
os.environ["JOB_MODE"] = "inline"
os.environ["HTTP_RETRIES"] = "1"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

POLYGON = {
    "type": "Polygon",
    "coordinates": [[[-93.2, 16.7], [-93.19, 16.7], [-93.19, 16.71], [-93.2, 16.71], [-93.2, 16.7]]],
}


@pytest.fixture(scope="session")
def client():
    with TestClient(app) as c:
        yield c


def auth_for(client, email):
    r = client.post("/api/auth/login", json={"email": email, "password": "demo123"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


@pytest.fixture(scope="session")
def tech(client):
    return auth_for(client, "tecnico@demo.mx")


@pytest.fixture(scope="session")
def producer(client):
    return auth_for(client, "productor@demo.mx")


@pytest.fixture(scope="session")
def viewer(client):
    return auth_for(client, "consulta@demo.mx")


@pytest.fixture(scope="session")
def analyst(client):
    return auth_for(client, "analista@demo.mx")


@pytest.fixture(scope="session")
def admin(client):
    return auth_for(client, "admin@demo.mx")


def strip_api(url: str) -> str:
    """Las URLs firmadas son absolutas (PUBLIC_API_URL); el cliente de pruebas usa la ruta."""
    return url[url.index("/api/"):]
