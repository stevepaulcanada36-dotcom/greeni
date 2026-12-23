"""Email sign-in, phone and email checked dates, and photos kept in the database

Revision ID: 0014_email_signin
Revises: 0013_freshness_check
Create Date: 2026-12-23 14:00:00

"""
from alembic import op
import sqlalchemy as sa


revision = '0014_email_signin'
down_revision = '0013_freshness_check'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('user', schema=None) as batch_op:
        batch_op.alter_column('phone', existing_type=sa.String(length=15), nullable=True)
        batch_op.add_column(sa.Column('phone_verified_at', sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column('email', sa.String(length=200), nullable=True))
        batch_op.add_column(sa.Column('email_verified_at', sa.DateTime(), nullable=True))
        batch_op.create_index(batch_op.f('ix_user_email'), ['email'], unique=True)
    # Everyone so far signed in with a code sent to their phone.
    op.execute(sa.text('UPDATE "user" SET phone_verified_at = created_at'))
    with op.batch_alter_table('otp_code', schema=None) as batch_op:
        batch_op.alter_column('phone', existing_type=sa.String(length=15), type_=sa.String(length=254),
                              existing_nullable=False)
    op.create_table(
        'stored_photo',
        sa.Column('name', sa.String(length=60), nullable=False),
        sa.Column('data', sa.LargeBinary(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint('name'),
    )


def downgrade():
    op.drop_table('stored_photo')
    # Codes last 5 minutes; ones sent to an email address don't fit the old column.
    op.execute(sa.text('DELETE FROM otp_code'))
    with op.batch_alter_table('otp_code', schema=None) as batch_op:
        batch_op.alter_column('phone', existing_type=sa.String(length=254), type_=sa.String(length=15),
                              existing_nullable=False)
    # Stops with an error if someone has no phone number: decide what to do with them first.
    with op.batch_alter_table('user', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_user_email'))
        batch_op.drop_column('email_verified_at')
        batch_op.drop_column('email')
        batch_op.drop_column('phone_verified_at')
        batch_op.alter_column('phone', existing_type=sa.String(length=15), nullable=False)
