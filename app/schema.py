"""Bring the database schema up to date with the migrations in /migrations.

Databases made before migrations existed (by db.create_all) have the tables but no alembic_version row.
They are stamped at the baseline first, so `upgrade` doesn't try to create tables that are already there.
Tests skip all this and use db.create_all() on an in-memory database.
"""
import os

from flask import current_app
from sqlalchemy import inspect

from .models import db

BASELINE = '0001_baseline'
MIGRATIONS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'migrations')


def ensure_schema():
    from flask_migrate import stamp, upgrade
    tables = set(inspect(db.engine).get_table_names())
    if 'user' in tables and 'alembic_version' not in tables:
        current_app.logger.info('Existing database without migration history: marking it as %s', BASELINE)
        stamp(directory=MIGRATIONS, revision=BASELINE)
    upgrade(directory=MIGRATIONS)
