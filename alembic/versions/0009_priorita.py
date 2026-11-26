"""priorità della commessa a cinque livelli

Revision ID: 0009
Revises: 0008
Create Date: 2026-11-26 10:00:00+00:00

- `pratiche.priorita` passa da alta/media/bassa a p1…p5 (P1 critica, P5 manutenzione);
- `pratiche.priorita_manuale`, `priorita_motivo`, `priorita_user_id`, `priorita_at`: chi l'ha impostata a mano, quando
  e perché. Una priorità manuale non viene più toccata dal calcolo automatico.

Le commesse già presenti partono così: manutenzioni in P5 (automatica), forniture in P4 fissata come impostazione
iniziale, da rivedere a mano. Le commesse nuove sono automatiche.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = '0009'
down_revision = '0008'
branch_labels = None
depends_on = None

MOTIVO_INIZIALE = "Impostazione iniziale: tutte le forniture esistenti partono da P4, da rivedere a mano."


def upgrade() -> None:
    with op.batch_alter_table('pratiche') as batch:
        batch.add_column(sa.Column('priorita_manuale', sa.Boolean(), nullable=False, server_default=sa.false()))
        batch.add_column(sa.Column('priorita_motivo', sa.Text(), nullable=False, server_default=''))
        batch.add_column(sa.Column('priorita_user_id', sa.Integer(), nullable=True))
        batch.add_column(sa.Column('priorita_at', sa.DateTime(timezone=True), nullable=True))
        batch.create_foreign_key('fk_pratiche_priorita_user', 'users', ['priorita_user_id'], ['id'])
        batch.create_index('ix_pratiche_priorita', ['priorita'])
    pratiche = sa.table(
        'pratiche', sa.column('tipo', sa.String), sa.column('priorita', sa.String),
        sa.column('priorita_manuale', sa.Boolean), sa.column('priorita_motivo', sa.Text), sa.column('priorita_at', sa.DateTime),
    )
    op.execute(pratiche.update().where(pratiche.c.tipo == 'manutenzione').values(priorita='p5', priorita_manuale=False))
    op.execute(
        pratiche.update().where(pratiche.c.tipo != 'manutenzione').values(
            priorita='p4', priorita_manuale=True, priorita_motivo=MOTIVO_INIZIALE, priorita_at=sa.func.current_timestamp()
        )
    )
    with op.batch_alter_table('pratiche') as batch:
        batch.alter_column('priorita', server_default='p4')


def downgrade() -> None:
    pratiche = sa.table('pratiche', sa.column('priorita', sa.String))
    for nuovo, vecchio in (('p1', 'alta'), ('p2', 'alta'), ('p3', 'media'), ('p4', 'bassa'), ('p5', 'bassa')):
        op.execute(pratiche.update().where(pratiche.c.priorita == nuovo).values(priorita=vecchio))
    with op.batch_alter_table('pratiche') as batch:
        batch.alter_column('priorita', server_default=None)
        batch.drop_index('ix_pratiche_priorita')
        batch.drop_constraint('fk_pratiche_priorita_user', type_='foreignkey')
        batch.drop_column('priorita_at')
        batch.drop_column('priorita_user_id')
        batch.drop_column('priorita_motivo')
        batch.drop_column('priorita_manuale')
