"""Esquema del MVP: users, parcels, parcel_inputs, simulations.

Es exactamente lo que creaba `create_all` antes de usar Alembic. Una base existente sin tabla
alembic_version se marca en esta revisión al arrancar (ver app/migrate.py) y luego se actualiza.

Revision ID: 0001_initial
Revises:
"""
import sqlalchemy as sa
from alembic import op

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("email", sa.String(190), nullable=False),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("role", sa.String(20), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
    )
    op.create_index("ix_users_email", "users", ["email"], unique=True)

    op.create_table(
        "parcels",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("geometry", sa.JSON(), nullable=False),
        sa.Column("area_m2", sa.Float(), nullable=False),
        sa.Column("owner_id", sa.String(36), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_parcels_owner_id", "parcels", ["owner_id"])

    op.create_table(
        "parcel_inputs",
        sa.Column("parcel_id", sa.String(36), sa.ForeignKey("parcels.id"), primary_key=True),
        sa.Column("section", sa.String(20), primary_key=True),
        sa.Column("data", sa.JSON(), nullable=False),
    )

    op.create_table(
        "simulations",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("parcel_id", sa.String(36), sa.ForeignKey("parcels.id"), nullable=False),
        sa.Column("params", sa.JSON(), nullable=False),
        sa.Column("stats", sa.JSON(), nullable=False),
        sa.Column("hyetograph", sa.JSON(), nullable=False),
        sa.Column("created_by", sa.String(36), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_simulations_parcel_id", "simulations", ["parcel_id"])


def downgrade() -> None:
    op.drop_table("simulations")
    op.drop_table("parcel_inputs")
    op.drop_table("parcels")
    op.drop_table("users")
