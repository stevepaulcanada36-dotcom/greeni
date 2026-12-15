"""Per-request caches for numbers shown many times on one page (ratings and sales of each grower),
loaded with one grouped query each instead of one query per grower."""
from flask import g, has_request_context
from sqlalchemy import func

from ..models import Order, Rating, db


def _store():
    if not has_request_context():
        return None
    if not hasattr(g, '_stats'):
        g._stats = {'rating': {}, 'sales': {}}
    return g._stats


def cached(kind, key):
    s = _store()
    return s[kind].get(key) if s else None


def prefetch(user_ids, role='seller'):
    s = _store()
    ids = [i for i in set(user_ids) if s is not None and (i, role) not in s['rating']]
    if not ids:
        return
    rows = db.session.query(Rating.to_id, func.avg(Rating.stars), func.count(Rating.id)).filter(
        Rating.to_id.in_(ids), Rating.target_role == role).group_by(Rating.to_id).all()
    found = {uid: (round(float(avg), 1) if avg else None, n) for uid, avg, n in rows}
    for i in ids:
        s['rating'][(i, role)] = found.get(i, (None, 0))
    if role == 'seller':
        sales = dict(db.session.query(Order.seller_id, func.count(Order.id)).filter(
            Order.seller_id.in_(ids), Order.status == 'settled').group_by(Order.seller_id).all())
        for i in ids:
            s['sales'][i] = sales.get(i, 0)


def forget():
    """Call after a change that affects ratings or sales within the same request."""
    if has_request_context() and hasattr(g, '_stats'):
        del g._stats
