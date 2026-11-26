"""domini osservati e codice SDI dei clienti

Revision ID: 0010
Revises: 0009
Create Date: 2026-11-26 15:00:00+00:00

- `domini_osservati`: i domini email visti su mail collegate con certezza alle commesse di un cliente, da confermare
  come domini del cliente (o da scartare);
- `clienti.codice_sdi`: il codice destinatario per la fatturazione elettronica, letto da offerte e ordini.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = '0010'
down_revision = '0009'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'domini_osservati',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('dominio', sa.String(length=255), nullable=False),
        sa.Column('cliente_id', sa.Integer(), nullable=False),
        sa.Column('conteggio', sa.Integer(), nullable=False),
        sa.Column('stato', sa.String(length=16), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('ultimo_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['cliente_id'], ['clienti.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('dominio', 'cliente_id'),
    )
    with op.batch_alter_table('domini_osservati', schema=None) as batch_op:
        for colonna in ('dominio', 'cliente_id', 'stato'):
            batch_op.create_index(batch_op.f(f'ix_domini_osservati_{colonna}'), [colonna], unique=False)
    with op.batch_alter_table('clienti', schema=None) as batch_op:
        batch_op.add_column(sa.Column('codice_sdi', sa.String(length=10), nullable=False, server_default=''))


def downgrade() -> None:
    with op.batch_alter_table('clienti', schema=None) as batch_op:
        batch_op.drop_column('codice_sdi')
    op.drop_table('domini_osservati')
