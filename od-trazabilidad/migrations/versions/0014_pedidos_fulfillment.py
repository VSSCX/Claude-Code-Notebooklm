"""historial de pedidos Fulfillment

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-22

Solo crea una tabla nueva: no toca ninguna existente (no hay riesgo para los datos).
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0014"
down_revision: Union[str, Sequence[str], None] = "0013"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "pedidos_fulfillment",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("cliente", sa.Unicode(length=40), nullable=False, server_default="PARIS MKP"),
        sa.Column("archivo", sa.Unicode(length=120), nullable=False, server_default=""),
        sa.Column("referencia", sa.Unicode(length=80), nullable=False, server_default=""),
        sa.Column("fecha", sa.Unicode(length=10), nullable=False, server_default=""),
        sa.Column("vehiculo", sa.Unicode(length=20), nullable=False, server_default=""),
        sa.Column("cubicaje", sa.Unicode(length=200), nullable=False, server_default=""),
        sa.Column("productos", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("unidades", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("pedido_sap", sa.Unicode(length=20), nullable=False, server_default=""),
        sa.Column("entrega", sa.Unicode(length=20), nullable=False, server_default=""),
        sa.Column("grupo", sa.Unicode(length=20), nullable=False, server_default=""),
        sa.Column("etapa", sa.Unicode(length=20), nullable=False, server_default=""),
        sa.Column("estado", sa.Unicode(length=12), nullable=False, server_default="en_curso"),
        sa.Column("mensaje", sa.Unicode(length=400), nullable=False, server_default=""),
        sa.Column("usuario", sa.Unicode(length=60), nullable=False, server_default=""),
        sa.Column("datos", sa.UnicodeText(), nullable=False, server_default=""),
        sa.Column("creado", sa.DateTime(), nullable=False),
        sa.Column("actualizado", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_pedidos_fulfillment_pedido_sap", "pedidos_fulfillment", ["pedido_sap"])
    op.create_index("ix_pedidos_fulfillment_entrega", "pedidos_fulfillment", ["entrega"])
    op.create_index("ix_pedidos_fulfillment_grupo", "pedidos_fulfillment", ["grupo"])
    op.create_index("ix_pedidos_fulfillment_creado", "pedidos_fulfillment", ["creado"])


def downgrade() -> None:
    op.drop_table("pedidos_fulfillment")
