"""The grower's home screen: their Poo Kadai as buyers see it, what it sold, and what is on its shelf.

Only the grower's own orders and listings are read. Sales are goods only (what the rider weighed, before
complaints), by India date, from orders that were paid and not cancelled.
"""
from collections import Counter
from datetime import datetime, timedelta

from sqlalchemy import func

from ..models import Listing, Order, OrderItem, db, utcnow

IST = timedelta(hours=5, minutes=30)
SOLD = ('placed', 'accepted', 'ready', 'rider', 'picked', 'incident', 'handover', 'delivered', 'disputed', 'settled')
LOW = 2          # at or below this many units left, a flower is "running low"


def _goods(o):
    return o.final_subtotal_paise if o.final_subtotal_paise is not None else (o.subtotal_paise or 0)


def _day_start(day):
    return datetime.combine(day, datetime.min.time()) - IST


def sales(user, now=None):
    """The last 7 India days of sales, oldest first, plus this week against the 7 days before it."""
    now = now or utcnow()
    today = (now + IST).date()
    first = today - timedelta(days=13)
    by_day = Counter()
    for o in Order.query.filter(Order.seller_id == user.id, Order.status.in_(SOLD),
                                Order.created_at >= _day_start(first)).all():
        by_day[(o.created_at + IST).date()] += _goods(o)
    days = [(today - timedelta(days=6 - i), by_day[today - timedelta(days=6 - i)]) for i in range(7)]
    week = sum(p for _, p in days)
    before = sum(by_day[today - timedelta(days=13 - i)] for i in range(7))
    change = round(100 * (week - before) / before) if before else None
    return {'days': days, 'top': max([p for _, p in days] + [1]), 'week': week, 'before': before, 'change': change}


def shelf(user, now=None):
    """Every flower in the shop, the ones buyers can order first, with how much sold in the last 7 days:
    [{'l': listing, 'state': live|low|sold_out|off, 'sold': qty, 'left_pct': 0-100}]."""
    now = now or utcnow()
    since = now - timedelta(days=7)
    sold = dict(db.session.query(OrderItem.listing_id, func.sum(func.coalesce(OrderItem.weighed_qty, OrderItem.qty)))
                .join(Order, Order.id == OrderItem.order_id)
                .filter(Order.seller_id == user.id, Order.status.in_(SOLD), Order.created_at >= since)
                .group_by(OrderItem.listing_id).all())
    rows = []
    for l in Listing.query.filter_by(seller_id=user.id).order_by(Listing.created_at.desc()).all():
        if l.is_live:
            state = 'low' if l.qty_available <= LOW else 'live'
        elif l.in_stock and l.qty_available <= 0:
            state = 'sold_out'
        else:
            state = 'off'
        n = float(sold.get(l.id) or 0)
        total = n + max(l.qty_available or 0, 0)
        rows.append({'l': l, 'state': state, 'sold': n,
                     'left_pct': round(100 * max(l.qty_available or 0, 0) / total) if total else 0})
    order = {'low': 0, 'live': 1, 'sold_out': 2, 'off': 3}
    rows.sort(key=lambda r: (order[r['state']], -r['sold']))
    return rows


def best_seller(rows):
    """The flower that sold most this week, if any sold."""
    top = max(rows, key=lambda r: r['sold'], default=None)
    return top if top and top['sold'] > 0 else None
