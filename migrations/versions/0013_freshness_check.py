"""Live freshness checks, and the check a buyer saw when ordering

Revision ID: 0013_freshness_check
Revises: 0012_rider_shift
Create Date: 2026-12-22 12:00:00

"""
from alembic import op
import sqlalchemy as sa


revision = '0013_freshness_check'
down_revision = '0012_rider_shift'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'freshness_check',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('listing_id', sa.Integer(), nullable=False),
        sa.Column('seller_id', sa.Integer(), nullable=False),
        sa.Column('token', sa.String(length=48), nullable=False),
        sa.Column('issued_at', sa.DateTime(), nullable=False),
        sa.Column('captured_at', sa.DateTime(), nullable=True),
        sa.Column('item', sa.String(length=60), nullable=True),
        sa.Column('photo', sa.String(length=60), nullable=True),
        sa.Column('photo_hash', sa.String(length=16), nullable=True),
        sa.Column('picked', sa.String(length=10), nullable=True),
        sa.Column('kept', sa.String(length=10), nullable=True),
        sa.Column('verdict', sa.String(length=10), nullable=True),
        sa.Column('score', sa.Float(), nullable=True),
        sa.Column('mixed', sa.Boolean(), nullable=False),
        sa.Column('model', sa.String(length=40), nullable=True),
        sa.Column('sample', sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(['listing_id'], ['listing.id']),
        sa.ForeignKeyConstraint(['seller_id'], ['user.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('token'),
    )
    with op.batch_alter_table('freshness_check', schema=None) as batch_op:
        for col in ('listing_id', 'seller_id', 'captured_at', 'photo'):
            batch_op.create_index(batch_op.f(f'ix_freshness_check_{col}'), [col], unique=False)
    with op.batch_alter_table('order_item', schema=None) as batch_op:
        batch_op.add_column(sa.Column('freshness_check_id', sa.Integer(), nullable=True))
        batch_op.create_foreign_key('fk_order_item_freshness_check', 'freshness_check', ['freshness_check_id'], ['id'])


def downgrade():
    with op.batch_alter_table('order_item', schema=None) as batch_op:
        batch_op.drop_constraint('fk_order_item_freshness_check', type_='foreignkey')
        batch_op.drop_column('freshness_check_id')
    op.drop_table('freshness_check')
