"""copie della stessa mail in più caselle

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-01 10:00:00+00:00

La stessa mail (stesso Message-ID) può arrivare in più caselle collegate: la prima importata è l'originale, le altre
sono copie (`messaggi.copia_di_id`) che non vanno a Claude e non creano eventi.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = '0012'
down_revision = '0011'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('messaggi', schema=None) as batch_op:
        batch_op.add_column(sa.Column('copia_di_id', sa.Integer(), nullable=True))
        batch_op.create_foreign_key('fk_messaggi_copia_di_id', 'messaggi', ['copia_di_id'], ['id'], ondelete='SET NULL')
        batch_op.create_index('ix_messaggi_copia_di_id', ['copia_di_id'], unique=False)
        batch_op.create_index('ix_messaggi_message_id_header', ['message_id_header'], unique=False)


def downgrade() -> None:
    with op.batch_alter_table('messaggi', schema=None) as batch_op:
        batch_op.drop_index('ix_messaggi_message_id_header')
        batch_op.drop_index('ix_messaggi_copia_di_id')
        batch_op.drop_constraint('fk_messaggi_copia_di_id', type_='foreignkey')
        batch_op.drop_column('copia_di_id')
