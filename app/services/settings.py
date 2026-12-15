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


# Allowed range for each setting. Anything outside is refused, so a typo can't set a 900% commission
# or a zero-minute payment window.
RULES = {
    'commission_pct': (0, 40), 'gateway_pct': (0, 5), 'delivery_fee': (0, 300), 'delivery_per_km': (0, 50),
    'min_order': (0, 2000), 'radius_km': (1, 25), 'pay_minutes': (5, 180), 'absent_wait_minutes': (5, 30),
    'dual_approval_rupees': (0, 100000), 'accept_minutes': (3, 60), 'ready_minutes': (10, 240),
    'rider_minutes': (3, 60), 'complaint_hours': (1, 48), 'auto_refund_limit': (0, 1000),
    'sell_veg': (0, 1), 'sell_fruit': (0, 1), 'sub_cutoff_hour': (12, 22), 'window_capacity': (1, 500),
    'evening_hour': (14, 20),
}


def validate(key, raw):
    """Returns (int value, None) or (None, error text)."""
    import math
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None, 'must be a number'
    if not math.isfinite(value):
        return None, 'must be a number'
    if value != int(value):
        return None, 'must be a whole number'
    if key in ('sell_veg', 'sell_fruit') and value:
        from ..catalog import food_allowed
        if not food_allowed():
            return None, 'needs the FSSAI licence number set on the server (FSSAI_LICENCE) first'
    lo, hi = RULES.get(key, (0, 10000))
    if not lo <= value <= hi:
        return None, f'must be between {lo} and {hi}'
    return int(value), None


# Changing these moves money between buyers, growers, riders and Greeni: a second staff member must approve.
MONEY_KEYS = {'commission_pct', 'gateway_pct', 'delivery_fee', 'delivery_per_km', 'auto_refund_limit',
              'dual_approval_rupees', 'min_order'}
