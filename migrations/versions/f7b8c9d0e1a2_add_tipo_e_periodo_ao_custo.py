"""add tipo e periodo ao custo

Revision ID: f7b8c9d0e1a2
Revises: e5a7c9d1b3f2
Create Date: 2026-11-30 00:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'f7b8c9d0e1a2'
down_revision = 'e5a7c9d1b3f2'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('custo', schema=None) as batch_op:
        batch_op.add_column(sa.Column(
            'tipo', sa.String(length=20), nullable=False, server_default='fixo'
        ))
        batch_op.add_column(sa.Column('total_parcelas', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column(
            'data_inicio', sa.Date(), nullable=False, server_default='2000-01-01'
        ))


def downgrade():
    with op.batch_alter_table('custo', schema=None) as batch_op:
        batch_op.drop_column('data_inicio')
        batch_op.drop_column('total_parcelas')
        batch_op.drop_column('tipo')
