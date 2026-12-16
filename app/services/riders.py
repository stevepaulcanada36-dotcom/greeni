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
DECIDE_IN = timedelta(hours=24)     # support decides a complaint within a day (orders.complain)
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


def est_range(km):
    """The estimate as a range, rounded to 5 minutes, so it doesn't look more exact than it is: traffic, a
    grower still tying strings or a buyer on the third floor can each add minutes."""
    m = est_minutes(km)
    lo = max(5, 5 * int(m * 0.8 // 5))
    hi = max(lo + 5, 5 * -int(-m * 1.3 // 5))
    return lo, hi


# Going online and offline

def set_online(user, on, now=None):
    """Switch a rider on or off and keep their shifts in step. The caller commits."""
    now = now or utcnow()
    user.rider_online = bool(on)
    if on:
        ensure_shift(user, now)
    else:
        for s in RiderShift.query.filter_by(rider_id=user.id, ended_at=None).all():
            s.ended_at = min(now, s.started_at + SHIFT_CAP)


def ensure_shift(user, now=None):
    """An online rider always has one open shift that is younger than the cap. A shift left open past the cap
    (the rider forgot to go offline) is closed at the cap and a new one starts now; a rider marked online with
    no shift at all (from before shifts existed) gets one from now. Returns True if anything changed; the
    caller commits."""
    if not user.rider_online:
        return False
    now = now or utcnow()
    changed = False
    open_shifts = RiderShift.query.filter_by(rider_id=user.id, ended_at=None).order_by(RiderShift.id).all()
    live = None
    for s in open_shifts:
        if s.started_at + SHIFT_CAP <= now or live is not None:
            s.ended_at = min(now, s.started_at + SHIFT_CAP)
            changed = True
        else:
            live = s
    if live is None:
        db.session.add(RiderShift(rider_id=user.id, started_at=now))
        changed = True
    return changed


def online_minutes(user, now=None, start=None):
    """Minutes online from `start` (default: midnight India time) to `now`, counting each shift at most 12 hours."""
    now = now or utcnow()
    start = start or ist_day_start(now)
    total = timedelta()
    for s in RiderShift.query.filter(RiderShift.rider_id == user.id, RiderShift.started_at < now,
                                     (RiderShift.ended_at.is_(None)) | (RiderShift.ended_at > start)).all():
        end = s.ended_at or min(now, s.started_at + SHIFT_CAP)
        span = min(end, now) - max(s.started_at, start)
        if span > timedelta():
            total += span
    return int(total.total_seconds() // 60)


# Money

def _fee(o, payout):
    return payout.amount_paise if payout is not None else (o.delivery_fee_paise or 0)


def is_held(o, payout):
    """Only a dispute about the delivery itself holds the rider's fee: the buyer says they were home when the
    rider marked them not home. A complaint about the flowers (spoiled, short weight, wrong item) never changes
    the fee, so it is paid when the check window ends as usual (orders.release_rider_fee)."""
    return payout is None and o.status == 'disputed' and bool(o.buyer_absent)


def hold_reason(o):
    """What the rider is told about a hold: why, and when support will have decided."""
    from ..models import Complaint
    c = (Complaint.query.filter(Complaint.order_id == o.id, Complaint.status.in_(('open', 'deciding')))
         .order_by(Complaint.id).first())
    return {'why': 'The buyer says they were home', 'by': (c.created_at if c else o.delivered_at) + DECIDE_IN}


def stage(o, payout):
    """Where this delivery's money is: ('window', until) | ('held', {why, by}) | ('sending', None) |
    ('to_send', None) | ('failed', None) | ('paid', reference)."""
    if is_held(o, payout):
        return 'held', hold_reason(o)
    if payout is None and o.status in ('delivered', 'disputed'):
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


def _earned(user):
    """(fee, ...) per finished delivery, the same amount everywhere: the rider payout once there is one (support
    may have found the rider at fault: nothing), otherwise the delivery fee."""
    fee = func.coalesce(Payout.amount_paise, Order.delivery_fee_paise, 0)
    return (db.session.query(fee)
            .select_from(Order)
            .outerjoin(Payout, (Payout.order_id == Order.id) & (Payout.kind == 'rider'))
            .filter(Order.rider_id == user.id, Order.status.in_(DONE)))


def lifetime(user):
    return sum(fee or 0 for (fee,) in _earned(user).all())


def money(user, now=None):
    """The money card on the rider's home page."""
    now = now or utcnow()
    today = ist_day_start(now)
    week = period_start('week', now)
    done_today = Order.query.filter(Order.rider_id == user.id, Order.delivered_at >= today,
                                    Order.status.in_(DONE)).all()
    pays = _payouts([o.id for o in done_today])
    open_ = Order.query.filter(Order.rider_id == user.id, Order.status.in_(('delivered', 'disputed'))).all()
    open_pays = _payouts([o.id for o in open_])
    waiting = [o for o in open_ if o.id not in open_pays and not is_held(o, None)]
    held = sum(o.delivery_fee_paise or 0 for o in open_ if is_held(o, open_pays.get(o.id)))
    to_send = db.session.query(func.coalesce(func.sum(Payout.amount_paise), 0)).filter(
        Payout.user_id == user.id, Payout.kind == 'rider', Payout.status.in_(('pending', 'failed'))).scalar()
    paid_week = received_between(user, week)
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


def received_between(user, start, end=None):
    """Rider payouts that reached their UPI in this time, by the payout's paid time: the one meaning of "paid"
    on the home page and the weekly statement."""
    q = db.session.query(func.coalesce(func.sum(func.coalesce(Payout.sent_paise, Payout.amount_paise)), 0)).filter(
        Payout.user_id == user.id, Payout.kind == 'rider', Payout.status == 'paid', Payout.paid_at >= start)
    if end is not None:
        q = q.filter(Payout.paid_at < end)
    return q.scalar()


def deliveries(user, period, now=None, start=None, end=None):
    """One row per delivery in the period (or from start to end), newest first, with where its money is."""
    now = now or utcnow()
    q = Order.query.filter(Order.rider_id == user.id, Order.delivered_at >= (start or period_start(period, now)),
                           Order.status.in_(DONE))
    if end is not None:
        q = q.filter(Order.delivered_at < end)
    orders = q.order_by(Order.delivered_at.desc()).limit(500).all()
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
    for fee, at in _earned(user).add_columns(Order.delivered_at).filter(Order.delivered_at >= start).all():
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


def busy_hours(user, now=None, days=28):
    """The India-time hours with the most jobs near the rider over the last four weeks, split into weekdays
    and weekends (Sunday mornings for temples and weddings are not Tuesday mornings): {'weekday': [(hour,
    count)], 'weekend': [...]}, busiest first. An hour is shown only with at least 3 jobs on at least 2
    different days, so one big order day doesn't make a 'usual' busy hour."""
    now = now or utcnow()
    radius = cfg.get('radius_km')
    from ..models import User
    rows = (db.session.query(Order.ready_at, User.area_key).join(User, User.id == Order.seller_id)
            .filter(Order.ready_at >= now - timedelta(days=days), Order.rider_id.isnot(None)).all())
    near, counts, dates = {}, {'weekday': Counter(), 'weekend': Counter()}, {}
    for at, area in rows:
        if area not in near:
            d = distance_km(user.area_key, area)
            near[area] = d is not None and d <= radius
        if not near[area]:
            continue
        local = at + IST
        kind = 'weekend' if local.weekday() >= 5 else 'weekday'
        counts[kind][local.hour] += 1
        dates.setdefault((kind, local.hour), set()).add(local.date())
    return {kind: [(h, n) for h, n in c.most_common() if n >= 3 and len(dates[(kind, h)]) >= 2][:3]
            for kind, c in counts.items()}


def hour_label(h):
    """6 -> '6–7 am', 12 -> '12–1 pm', 23 -> '11 pm–12 am'."""
    def one(x):
        x %= 24
        return f"{(x % 12) or 12} {'am' if x < 12 else 'pm'}"
    a, b = one(h), one(h + 1)
    if a.split()[1] == b.split()[1]:
        return f"{a.split()[0]}–{b}"
    return f'{a}–{b}'


# Strikes

def add_strike(inc, staff):
    """Support found the rider at fault in a delivery problem: one strike for that incident, with the reason
    told to the rider. At STRIKES_MAX the rider is paused (not removed) until a person reviews it. The caller
    commits."""
    from .notify import notify
    from .orders import _alert_admins
    rider = inc.from_rider
    rider.rider_strikes = (rider.rider_strikes or 0) + 1
    why = (inc.resolution_note or '')[:80]
    notify(rider, f'Strike {rider.rider_strikes} of {STRIKES_MAX} on {inc.order.code}: support found you at fault '
                  f'({why}). Think it is wrong? Appeal from Help.', '/ride/earnings', channels=('app', 'sms'))
    if rider.rider_strikes >= STRIKES_MAX and rider.rider_status == 'approved':
        rider.rider_status = 'suspended'
        rider.rider_review_note = f'{STRIKES_MAX} strikes: paused until a review'
        set_online(rider, False)
        notify(rider, f'You have {STRIKES_MAX} strikes, so your rider account is paused until someone from Greeni '
                      f'reviews it with you.', '/support', channels=('app', 'sms'))
        _alert_admins(f'{rider.display_name} reached {STRIKES_MAX} strikes and is paused. Review them.',
                      '/admin/users')


def strike_list(user, limit=10):
    """The incidents support found this rider at fault in, newest first: what the rider sees as each strike's reason."""
    return (DeliveryIncident.query.filter(DeliveryIncident.from_rider_id == user.id,
                                          DeliveryIncident.rider_at_fault.is_(True))
            .order_by(DeliveryIncident.resolved_at.desc(), DeliveryIncident.id.desc()).limit(limit).all())


# How they are doing

def performance(user, now=None, days=30):
    """Completion counts only failures the rider caused: a delivery problem support found them at fault in,
    where they did not go on to deliver. Buyer not home, a grower's flowers refused at pickup, a handover after
    a breakdown or accident, and cancellations are not counted against them."""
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
                                             DeliveryIncident.rider_at_fault.is_(True)).all()
    failed = sum(1 for i in at_fault if not (i.order.rider_id == user.id and i.order.delivered_at))   # a lost order settles undelivered
    jobs = delivered + failed
    avg, n = user.rating('rider')
    return {
        'delivered': delivered,
        'completion': round(100 * delivered / jobs) if jobs else None,
        'jobs': jobs,
        'handed_on': handed_on,
        'at_fault': len(at_fault),
        'not_home': not_home,
        'rating': avg, 'ratings': n,
        'strikes': user.rider_strikes or 0, 'strikes_max': STRIKES_MAX,
        'strike_list': strike_list(user),
    }


# Weekly statement

def week_start(day):
    """The Monday of the week holding this India date."""
    return day - timedelta(days=day.weekday())


def statement(user, monday, now=None):
    """One India week, Monday to Sunday: every delivery and where its money is, time online, transfers and
    strikes. What a rider shows a lender or keeps for their own accounts."""
    from ..models import PayoutBatch
    now = now or utcnow()
    start = datetime.combine(monday, datetime.min.time()) - IST
    end = start + timedelta(days=7)
    rows = deliveries(user, None, now, start=start, end=end)
    mins = online_minutes(user, min(now, end), start=start) if start < now else 0
    sums = totals(rows)
    transfers = (PayoutBatch.query.filter(PayoutBatch.user_id == user.id, PayoutBatch.status == 'paid',
                                          PayoutBatch.finished_at >= start, PayoutBatch.finished_at < end)
                 .order_by(PayoutBatch.finished_at).all())
    strikes = [i for i in strike_list(user, limit=50) if i.resolved_at and start <= i.resolved_at < end]
    by_day = Counter()
    for r in rows:
        by_day[(r['order'].delivered_at + IST).date()] += r['fee']
    return {
        'monday': monday, 'sunday': monday + timedelta(days=6), 'rows': rows, 'sums': sums,
        'days': [(monday + timedelta(days=i), by_day[monday + timedelta(days=i)]) for i in range(7)],
        'online_mins': mins,
        'per_hour': round(sums['earned'] * 60 / mins / 100) * 100 if mins >= 30 else None,
        'transfers': transfers, 'received': received_between(user, start, end),
        'strikes': strikes, 'km': round(sum(r['km'] or 0 for r in rows), 1),
    }
