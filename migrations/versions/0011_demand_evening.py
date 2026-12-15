"""Ask for a sold-out flower for tomorrow, and the grower's evening price drop

Revision ID: 0011_demand_evening
Revises: 0010_lang_shop_handle
Create Date: 2026-12-15 18:00:00

"""
from alembic import op
import sqlalchemy as sa


revision = '0011_demand_evening'
down_revision = '0010_lang_shop_handle'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('listing', schema=None) as batch_op:
        batch_op.add_column(sa.Column('evening_pct', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('evening_from_paise', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('evening_at', sa.DateTime(), nullable=True))
    op.create_table(
        'demand_request',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('buyer_id', sa.Integer(), nullable=False),
        sa.Column('seller_id', sa.Integer(), nullable=False),
        sa.Column('listing_id', sa.Integer(), nullable=False),
        sa.Column('qty', sa.Float(), nullable=False),
        sa.Column('area_key', sa.String(length=40), nullable=False),
        sa.Column('for_date', sa.Date(), nullable=False),
        sa.Column('notified_at', sa.DateTime(), nullable=True),
        sa.Column('order_id', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['buyer_id'], ['user.id']),
        sa.ForeignKeyConstraint(['seller_id'], ['user.id']),
        sa.ForeignKeyConstraint(['listing_id'], ['listing.id']),
        sa.ForeignKeyConstraint(['order_id'], ['order.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('buyer_id', 'listing_id', 'for_date', name='uq_demand_request_day'),
    )
    with op.batch_alter_table('demand_request', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_demand_request_buyer_id'), ['buyer_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_demand_request_seller_id'), ['seller_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_demand_request_listing_id'), ['listing_id'], unique=False)


def downgrade():
    with op.batch_alter_table('demand_request', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_demand_request_listing_id'))
        batch_op.drop_index(batch_op.f('ix_demand_request_seller_id'))
        batch_op.drop_index(batch_op.f('ix_demand_request_buyer_id'))
    op.drop_table('demand_request')
    with op.batch_alter_table('listing', schema=None) as batch_op:
        batch_op.drop_column('evening_at')
        batch_op.drop_column('evening_from_paise')
        batch_op.drop_column('evening_pct')
