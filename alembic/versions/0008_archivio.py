"""archivio della commessa

Revision ID: 0008
Revises: 0007
Create Date: 2026-11-18 09:00:00+00:00

- `archivio_file`: i file archiviati nella cartella della commessa sul Drive condiviso (specifiche, verbali, altro),
  e insieme la coda di quelli da copiare dalla mail o da Drive;
- `pratiche.archivio_url`: il link web della cartella d'archivio della commessa.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = '0008'
down_revision = '0007'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'archivio_file',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('pratica_id', sa.Integer(), nullable=False),
        sa.Column('categoria', sa.String(length=16), nullable=False),
        sa.Column('provenienza', sa.String(length=16), nullable=False),
        sa.Column('fonte', sa.String(length=16), nullable=False),
        sa.Column('messaggio_id', sa.Integer(), nullable=True),
        sa.Column('attachment_id', sa.Text(), nullable=False),
        sa.Column('documento_id', sa.Integer(), nullable=True),
        sa.Column('evento_id', sa.Integer(), nullable=True),
        sa.Column('nome', sa.String(length=500), nullable=False),
        sa.Column('mime', sa.String(length=255), nullable=False),
        sa.Column('dimensione', sa.Integer(), nullable=True),
        sa.Column('hash', sa.String(length=64), nullable=False),
        sa.Column('md5', sa.String(length=32), nullable=False),
        sa.Column('percorso', sa.String(length=1000), nullable=False),
        sa.Column('stato', sa.String(length=16), nullable=False),
        sa.Column('tentativi', sa.Integer(), nullable=False),
        sa.Column('errore', sa.Text(), nullable=False),
        sa.Column('drive_file_id', sa.String(length=128), nullable=True),
        sa.Column('web_view_link', sa.String(length=1000), nullable=True),
        sa.Column('created_by_user_id', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('archiviato_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['pratica_id'], ['pratiche.id'], name=op.f('fk_archivio_file_pratica_id_pratiche'), ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['messaggio_id'], ['messaggi.id'], name=op.f('fk_archivio_file_messaggio_id_messaggi'), ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['documento_id'], ['documenti.id'], name=op.f('fk_archivio_file_documento_id_documenti'), ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['evento_id'], ['eventi.id'], name=op.f('fk_archivio_file_evento_id_eventi'), ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['created_by_user_id'], ['users.id'], name=op.f('fk_archivio_file_created_by_user_id_users'), ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_archivio_file')),
    )
    with op.batch_alter_table('archivio_file', schema=None) as batch_op:
        for colonna in ('pratica_id', 'messaggio_id', 'documento_id', 'evento_id', 'hash', 'stato'):
            batch_op.create_index(batch_op.f(f'ix_archivio_file_{colonna}'), [colonna], unique=False)
    with op.batch_alter_table('pratiche', schema=None) as batch_op:
        batch_op.add_column(sa.Column('archivio_url', sa.String(length=500), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('pratiche', schema=None) as batch_op:
        batch_op.drop_column('archivio_url')
    op.drop_table('archivio_file')
