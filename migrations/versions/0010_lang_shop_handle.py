"""Language choice (English or Tamil) and each Poo Kadai's @handle

Revision ID: 0010_lang_shop_handle
Revises: 0009_rider_timing
Create Date: 2026-12-15 09:02:34.006546

"""
from alembic import op
import sqlalchemy as sa


revision = '0010_lang_shop_handle'
down_revision = '0009_rider_timing'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('user', schema=None) as batch_op:
        batch_op.add_column(sa.Column('lang', sa.String(length=2), nullable=True))
        batch_op.add_column(sa.Column('shop_handle', sa.String(length=24), nullable=True))
        batch_op.create_unique_constraint('uq_user_shop_handle', ['shop_handle'])


def downgrade():
    with op.batch_alter_table('user', schema=None) as batch_op:
        batch_op.drop_constraint('uq_user_shop_handle', type_='unique')
        batch_op.drop_column('shop_handle')
        batch_op.drop_column('lang')
