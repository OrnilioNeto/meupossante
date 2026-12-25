"""add cache de voos e controle de requisicoes da api

Revision ID: a9b0c1d2e3f4
Revises: f7b8c9d0e1a2
Create Date: 2026-12-25 00:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'a9b0c1d2e3f4'
down_revision = 'f7b8c9d0e1a2'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'cache_voos',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('chave', sa.String(length=50), nullable=False),
        sa.Column('conteudo', sa.Text(), nullable=False),
        sa.Column('atualizado_em', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('chave'),
    )
    op.create_table(
        'requisicao_api_voos',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('fonte', sa.String(length=30), nullable=False),
        sa.Column('requisitado_em', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        'ix_requisicao_api_voos_requisitado_em',
        'requisicao_api_voos',
        ['requisitado_em'],
        unique=False,
    )


def downgrade():
    op.drop_index('ix_requisicao_api_voos_requisitado_em', table_name='requisicao_api_voos')
    op.drop_table('requisicao_api_voos')
    op.drop_table('cache_voos')
