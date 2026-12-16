"""Rider shifts: time online, for the rider's dashboard

Revision ID: 0012_rider_shift
Revises: 0011_demand_evening
Create Date: 2026-12-16 09:00:00

"""
from alembic import op
import sqlalchemy as sa


revision = '0012_rider_shift'
down_revision = '0011_demand_evening'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'rider_shift',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('rider_id', sa.Integer(), nullable=False),
        sa.Column('started_at', sa.DateTime(), nullable=False),
        sa.Column('ended_at', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['rider_id'], ['user.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    with op.batch_alter_table('rider_shift', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_rider_shift_rider_id'), ['rider_id'], unique=False)


def downgrade():
    with op.batch_alter_table('rider_shift', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_rider_shift_rider_id'))
    op.drop_table('rider_shift')
