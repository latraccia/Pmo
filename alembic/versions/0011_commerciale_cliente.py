"""commerciale di riferimento del cliente

Revision ID: 0011
Revises: 0010
Create Date: 2026-11-27 16:00:00+00:00

Ogni commerciale segue i suoi clienti: `clienti.commerciale_user_id` è il commerciale di riferimento, e le commesse del
cliente lo ereditano (lo vedono, e ne ricevono i solleciti nel riepilogo giornaliero).
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = '0011'
down_revision = '0010'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('clienti', schema=None) as batch_op:
        batch_op.add_column(sa.Column('commerciale_user_id', sa.Integer(), nullable=True))
        batch_op.create_foreign_key('fk_clienti_commerciale_user_id', 'users', ['commerciale_user_id'], ['id'], ondelete='SET NULL')
        batch_op.create_index('ix_clienti_commerciale_user_id', ['commerciale_user_id'], unique=False)


def downgrade() -> None:
    with op.batch_alter_table('clienti', schema=None) as batch_op:
        batch_op.drop_index('ix_clienti_commerciale_user_id')
        batch_op.drop_constraint('fk_clienti_commerciale_user_id', type_='foreignkey')
        batch_op.drop_column('commerciale_user_id')
