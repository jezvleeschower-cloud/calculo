from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import DEMO_PASSWORD, SEED_DEMO_USERS
from .models import User
from .security import hash_password

DEMO_USERS = [
    ("Ana Admin", "admin@demo.mx", "admin"),
    ("Tomás Técnico", "tecnico@demo.mx", "technician"),
    ("Hilda Hidróloga", "analista@demo.mx", "analyst"),
    ("Paco Productor", "productor@demo.mx", "producer"),
    ("Carla Consulta", "consulta@demo.mx", "viewer"),
]


def seed_users(db: Session) -> None:
    if not SEED_DEMO_USERS or db.scalar(select(User.id).limit(1)):
        return
    for name, email, role in DEMO_USERS:
        db.add(User(name=name, email=email, role=role, password_hash=hash_password(DEMO_PASSWORD)))
    db.commit()
