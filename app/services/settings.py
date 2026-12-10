"""Business settings: admin overrides stored in the database, else config defaults."""
from flask import current_app

from ..models import Setting, db


def get(key):
    row = db.session.get(Setting, key)
    if row is not None:
        return row.value
    return current_app.config['DEFAULT_SETTINGS'][key]


def all_settings():
    return {k: get(k) for k in current_app.config['DEFAULT_SETTINGS']}


def put(key, value):
    if key not in current_app.config['DEFAULT_SETTINGS']:
        raise KeyError(key)
    row = db.session.get(Setting, key) or Setting(key=key)
    row.value = int(value)
    db.session.add(row)
