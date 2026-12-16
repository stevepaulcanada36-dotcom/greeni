"""The rider's dashboard numbers: money by stage, time online, busy areas, and how they are doing.

Everything here is read from orders, payouts, incidents and shifts the rider already has. Busy areas are
counts by neighbourhood only: never a buyer's name, phone or address.
"""
from collections import Counter
from datetime import datetime, timedelta

from sqlalchemy import func

from ..areas import distance_km
from ..models import DeliveryIncident, Order, Payout, RiderShift, db, utcnow
from . import settings as cfg

IST = timedelta(hours=5, minutes=30)
SHIFT_CAP = timedelta(hours=12)      # a rider who forgot to go offline is not counted as online all night
STRIKES_MAX = 3
DONE = ('delivered', 'disputed', 'settled')
PERIODS = ('today', 'week', 'month')


def ist_day_start(now=None, days_back=0):
    """Midnight in India, as the naive UTC time the database stores."""
    now = now or utcnow()
    day = (now + IST).date() - timedelta(days=days_back)
    return datetime.combine(day, datetime.min.time()) - IST


def period_start(period, now=None):
    now = now or utcnow()
    today = (now + IST).date()
    if period == 'week':
        day = today - timedelta(days=today.weekday())          # Monday
    elif period == 'month':
        day = today.replace(day=1)
    else:
        day = today
    return datetime.combine(day, datetime.min.time()) - IST


def est_minutes(km):
    """Rough minutes for a job: handling at both ends, then 4 minutes a km on a scooter in town traffic."""
    return 5 + round((km or 0) * 4)


# Going online and offline

def set_online(user, on, now=None):
    """Switch a rider on or off and keep their shifts in step. The caller commits."""
    now = now or utcnow()
    user.rider_online = bool(on)
    open_shift = (RiderShift.query.filter_by(rider_id=user.id, ended_at=None)
                  .order_by(RiderShift.id.desc()).first())
    if on and open_shift is None:
        db.session.add(RiderShift(rider_id=user.id, started_at=now))
    elif not on:
        for s in RiderShift.query.filter_by(rider_id=user.id, ended_at=None).all():
            s.ended_at = min(now, s.started_at + SHIFT_CAP)


def online_minutes(user, now=None):
    """Minutes online since midnight India time, counting each shift at most 12 hours."""
    now = now or utcnow()
    start = ist_day_start(now)
    total = timedelta()
    for s in RiderShift.query.filter(RiderShift.rider_id == user.id,
                                     (RiderShift.ended_at.is_(None)) | (RiderShift.ended_at > start)).all():
        end = s.ended_at or min(now, s.started_at + SHIFT_CAP)
        span = min(end, now) - max(s.started_at, start)
        if span > timedelta():
            total += span
    return int(total.total_seconds() // 60)


# Money

def _fee(o, payout):
    return payout.amount_paise if payout is not None else (o.delivery_fee_paise or 0)


def stage(o, payout):
    """Where this delivery's money is: ('window', until) | ('held', None) | ('sending', None) |
    ('to_send', None) | ('failed', None) | ('paid', reference)."""
    if o.status == 'disputed':
        return 'held', None
    if o.status == 'delivered':
        return 'window', o.complaint_deadline
    if payout is None:
        return 'to_send', None
    if payout.status == 'paid':
        return 'paid', payout.reference
    if payout.status == 'failed':
        return 'failed', None
    if payout.batch_id:
        return 'sending', None
    return 'to_send', None


def _payouts(order_ids):
    if not order_ids:
        return {}
    return {p.order_id: p for p in Payout.query.filter(Payout.kind == 'rider', Payout.order_id.in_(order_ids)).all()}


def money(user, now=None):
    """The money card on the rider's home page."""
    now = now or utcnow()
    today = ist_day_start(now)
    week = period_start('week', now)
    done_today = Order.query.filter(Order.rider_id == user.id, Order.delivered_at >= today,
                                    Order.status.in_(DONE)).all()
    pays = _payouts([o.id for o in done_today])
    waiting = Order.query.filter(Order.rider_id == user.id, Order.status == 'delivered').all()
    held = db.session.query(func.coalesce(func.sum(Order.delivery_fee_paise), 0)).filter(
        Order.rider_id == user.id, Order.status == 'disputed').scalar()
    to_send = db.session.query(func.coalesce(func.sum(Payout.amount_paise), 0)).filter(
        Payout.user_id == user.id, Payout.kind == 'rider', Payout.status.in_(('pending', 'failed'))).scalar()
    paid_week = db.session.query(func.coalesce(func.sum(func.coalesce(Payout.sent_paise, Payout.amount_paise)), 0)).filter(
        Payout.user_id == user.id, Payout.kind == 'rider', Payout.status == 'paid', Payout.paid_at >= week).scalar()
    deadlines = [o.complaint_deadline for o in waiting if o.complaint_deadline]
    return {
        'today': sum(_fee(o, pays.get(o.id)) for o in done_today),
        'today_count': len(done_today),
        'waiting': sum(o.delivery_fee_paise or 0 for o in waiting),
        'waiting_until': min(deadlines) if deadlines else None,
        'held': held,
        'to_send': to_send,
        'paid_week': paid_week,
        'no_upi': not (user.upi_id or '').strip(),
    }


def deliveries(user, period, now=None):
    """One row per delivery in the period, newest first, with where its money is."""
    now = now or utcnow()
    orders = (Order.query.filter(Order.rider_id == user.id, Order.delivered_at >= period_start(period, now),
                                 Order.status.in_(DONE))
              .order_by(Order.delivered_at.desc()).limit(200).all())
    pays = _payouts([o.id for o in orders])
    rows = []
    for o in orders:
        p = pays.get(o.id)
        st, info = stage(o, p)
        rows.append({'order': o, 'fee': _fee(o, p), 'stage': st, 'info': info,
                     'km': distance_km(o.seller.area_key, o.drop_area)})
    return rows


def totals(rows):
    out = Counter()
    for r in rows:
        out['earned'] += r['fee']
        out[r['stage']] += r['fee']
    out['count'] = len(rows)
    return out


def last_7_days(user, now=None):
    """Fees by India date for the last 7 days, oldest first: [(date, paise)]."""
    now = now or utcnow()
    start = ist_day_start(now, days_back=6)
    by_day = Counter()
    for fee, at in db.session.query(Order.delivery_fee_paise, Order.delivered_at).filter(
            Order.rider_id == user.id, Order.delivered_at >= start, Order.status.in_(DONE)).all():
        by_day[(at + IST).date()] += fee or 0
    first = (now + IST).date() - timedelta(days=6)
    return [(first + timedelta(days=i), by_day[first + timedelta(days=i)]) for i in range(7)]


# Busy areas

def busy_now(user, now=None):
    """Ready jobs near the rider, counted by pickup neighbourhood: [(area_key, count, km)]."""
    now = now or utcnow()
    radius = cfg.get('radius_km')
    counts, dist = Counter(), {}
    for o in Order.query.filter(Order.status == 'ready', Order.ready_at <= now).all():
        if user.id in (o.buyer_id, o.seller_id):
            continue
        d = distance_km(user.area_key, o.seller.area_key)
        if d is not None and d <= radius:
            counts[o.seller.area_key] += 1
            dist[o.seller.area_key] = d
    return sorted(((a, n, dist[a]) for a, n in counts.items()), key=lambda x: (-x[1], x[2]))[:5]


def busy_hours(user, now=None, days=14):
    """The India-time hours with the most jobs near the rider over the last two weeks: [(hour, count)]."""
    now = now or utcnow()
    radius = cfg.get('radius_km')
    hours = Counter()
    from ..models import User
    rows = (db.session.query(Order.ready_at, User.area_key).join(User, User.id == Order.seller_id)
            .filter(Order.ready_at >= now - timedelta(days=days), Order.rider_id.isnot(None)).all())
    near = {}
    for at, area in rows:
        if area not in near:
            d = distance_km(user.area_key, area)
            near[area] = d is not None and d <= radius
        if near[area]:
            hours[(at + IST).hour] += 1
    return [(h, n) for h, n in hours.most_common(3) if n >= 2]


def hour_label(h):
    """6 -> '6–7 am', 12 -> '12–1 pm', 23 -> '11 pm–12 am'."""
    def one(x):
        x %= 24
        return f"{(x % 12) or 12} {'am' if x < 12 else 'pm'}"
    a, b = one(h), one(h + 1)
    if a.split()[1] == b.split()[1]:
        return f"{a.split()[0]}–{b}"
    return f'{a}–{b}'


# How they are doing

def performance(user, now=None, days=30):
    now = now or utcnow()
    since = now - timedelta(days=days)
    delivered = Order.query.filter(Order.rider_id == user.id, Order.delivered_at >= since,
                                   Order.status.in_(DONE)).count()
    not_home = Order.query.filter(Order.rider_id == user.id, Order.delivered_at >= since,
                                  Order.buyer_absent.is_(True)).count()
    handed_on = DeliveryIncident.query.filter(DeliveryIncident.from_rider_id == user.id,
                                              DeliveryIncident.created_at >= since,
                                              DeliveryIncident.to_rider_id.isnot(None),
                                              DeliveryIncident.to_rider_id != user.id).count()
    at_fault = DeliveryIncident.query.filter(DeliveryIncident.from_rider_id == user.id,
                                             DeliveryIncident.created_at >= since,
                                             DeliveryIncident.rider_at_fault.is_(True)).count()
    started = delivered + handed_on
    avg, n = user.rating('rider')
    return {
        'delivered': delivered,
        'completion': round(100 * delivered / started) if started else None,
        'handed_on': handed_on,
        'at_fault': at_fault,
        'not_home': not_home,
        'rating': avg, 'ratings': n,
        'strikes': user.rider_strikes or 0, 'strikes_max': STRIKES_MAX,
    }
