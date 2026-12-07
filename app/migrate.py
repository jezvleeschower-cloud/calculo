"""Migraciones con Alembic.

`upgrade()` lleva la base a la última revisión. Si encuentra una base creada antes con `create_all`
(tablas del MVP sin `alembic_version`), primero la marca en la revisión 0001 para no perder datos.

Uso manual:  python -m app.migrate
"""
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import inspect

from .db import engine

ROOT = Path(__file__).resolve().parent.parent


def alembic_config() -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    return cfg


def upgrade() -> None:
    cfg = alembic_config()
    tables = set(inspect(engine).get_table_names())
    if "alembic_version" not in tables and "users" in tables:
        command.stamp(cfg, "0001_initial")
    command.upgrade(cfg, "head")


if __name__ == "__main__":
    upgrade()
    print("Base de datos actualizada.")
