"""The migrations must build exactly the schema the models describe, so a model change without a
migration fails here instead of on the live database."""
import os
import subprocess
import sys

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect, text

from app.models import db

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _flask(db_path, *args):
    env = dict(os.environ, FLASK_ENV='development', GREENI_SKIP_SCHEMA='1',
               DATABASE_URL='sqlite:///' + db_path.replace('\\', '/'))
    out = subprocess.run([sys.executable, '-m', 'flask', '--app', 'run', *args], cwd=ROOT, env=env,
                         capture_output=True, text=True)
    assert out.returncode == 0, out.stderr[-2000:]
    return out


def _head(engine):
    with engine.connect() as c:
        return c.execute(text('select version_num from alembic_version')).scalar()


def test_migrations_match_the_models(tmp_path):
    path = str(tmp_path / 'm.db')
    _flask(path, 'db', 'upgrade')
    engine = create_engine('sqlite:///' + path)
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn, opts={'compare_type': True}), db.metadata)
    assert diff == [], f'Models changed without a migration (run `flask db migrate`): {diff}'


def test_init_db_adopts_a_database_made_before_migrations(tmp_path):
    path = str(tmp_path / 'old.db')
    _flask(path, 'db', 'upgrade', '0001_baseline')   # the schema db.create_all() made before migrations,
    engine = create_engine('sqlite:///' + path)
    with engine.begin() as c:                        # with no record of which migration it is at
        c.execute(text('drop table alembic_version'))
        c.execute(text("insert into user (phone, name) values ('9000000001', 'Lakshmi R')"))
    _flask(path, 'init-db')
    assert 'alembic_version' in inspect(engine).get_table_names()
    with engine.connect() as c:
        assert c.execute(text('select count(*) from user')).scalar() == 1   # data kept
    heads = _flask(path, 'db', 'heads').stdout.split()[0]
    assert _head(engine) == heads
