"""Delivery windows: "tomorrow 7–10 am" or "5–8 pm" with a limited number of places per area.

Windows are not set up by hand each day: the first booking for an area and window creates its row with the
capacity from Settings (window_capacity). Staff can then raise, lower (never below what is booked) or close a
window at /admin/windows. A place is taken with one conditional UPDATE in the order's own transaction, so two
checkouts can't both take the last one, and given back exactly once when the order is cancelled.
"""
import os
from datetime import datetime, time, timedelta

from sqlalchemy import update
from sqlalchemy.exc import IntegrityError

from ..models import DeliveryWindow, Order, db, utcnow
from . import settings as cfg

IST = timedelta(hours=5, minutes=30)
WINDOWS = {   # code: (label, start hour, end hour, booking closes this many hours before the start)
    'morning': ('7–10 am', 7, 10, 9),       # closes 10 pm the night before: growers pick at dawn
    'evening': ('5–8 pm', 17, 20, 3),       # closes 2 pm the same day
}


class WindowFull(Exception):
    pass


def _utc(day, hour):
    return datetime.combine(day, time(hour, 0)) - IST


def next_date(code, now=None, for_date=None):
    """The delivery date this window would be for, if booked now: the first one still open for booking."""
    now = now or utcnow()
    _, start, _, closes = WINDOWS[code]
    if for_date:
        return for_date
    day = (now + IST).date()
    for d in (day, day + timedelta(days=1), day + timedelta(days=2)):
        if _utc(d, start) - timedelta(hours=closes) > now:
            return d
    return None


def _row(area, code, day, now):
    w = DeliveryWindow.query.filter_by(area_key=area, service_date=day, code=code).first()
    if w is None:
        _, start, end, closes = WINDOWS[code]
        try:
            with db.session.begin_nested():
                w = DeliveryWindow(area_key=area, service_date=day, code=code, starts_at=_utc(day, start),
                                   ends_at=_utc(day, end), cutoff_at=_utc(day, start) - timedelta(hours=closes),
                                   capacity=cfg.get('window_capacity'))
                db.session.add(w)
        except IntegrityError:          # another checkout created it a moment ago
            w = DeliveryWindow.query.filter_by(area_key=area, service_date=day, code=code).one()
    return w


LOOKAHEAD_DAYS = 3   # how far the cart looks for a free day when the first one is full or closed


def choices(area, now=None):
    """For the cart: [(code, day, label, places left)], one per window: the first day still open for booking
    that has a place. If the next few days are all full, the first day with 0 (shown as full).
    Reads only: days nobody has booked yet have no row and count as the capacity from Settings."""
    now = now or utcnow()
    out = []
    for code, (label, *_rest) in WINDOWS.items():
        first = next_date(code, now)
        if first is None:
            continue
        days = [first + timedelta(days=i) for i in range(LOOKAHEAD_DAYS)]
        rows = {w.service_date: w for w in DeliveryWindow.query.filter(
            DeliveryWindow.area_key == area, DeliveryWindow.code == code, DeliveryWindow.service_date.in_(days))}
        pick = (first, 0)
        for d in days:
            w = rows.get(d)
            left = cfg.get('window_capacity') if w is None else (w.capacity - w.booked_count if w.active else 0)
            if left > 0:
                pick = (d, left)
                break
        out.append((code, pick[0], label, max(pick[1], 0)))
    return out


def bookable(code, day, now=None):
    """Can a buyer still book this window on this day? (Its cut-off hasn't passed.)"""
    now = now or utcnow()
    if code not in WINDOWS or day is None:
        return False
    _, start, _, closes = WINDOWS[code]
    return _utc(day, start) - timedelta(hours=closes) > now and day <= (now + IST).date() + timedelta(days=7)


def reserve(order, code, area, for_date=None, now=None, chosen=None):
    """Take one place for this order, inside the caller's transaction. Raises WindowFull.
    for_date: orders Greeni makes itself (daily flowers) on their own schedule (sub_cutoff_hour), so the buyer
    booking cut-off doesn't apply to them; capacity and closed windows still do."""
    now = now or utcnow()
    if chosen is not None:                 # the buyer's own pick: that day or nothing, never quietly moved
        if not bookable(code, chosen, now):
            raise WindowFull('That delivery time has just closed. Choose another.')
        day = chosen
    else:
        day = next_date(code, now, for_date)
    if day is None:
        raise WindowFull('That delivery time is no longer open. Choose another.')
    w = _row(area, code, day, now)
    open_ = [DeliveryWindow.id == w.id, DeliveryWindow.active.is_(True),
             DeliveryWindow.booked_count < DeliveryWindow.capacity]
    if for_date is None:
        open_.append(DeliveryWindow.cutoff_at > now)
    took = db.session.execute(update(DeliveryWindow).where(*open_)
        .values(booked_count=DeliveryWindow.booked_count + 1).execution_options(synchronize_session=False)).rowcount
    if took != 1:
        raise WindowFull(f'{WINDOWS[code][0]} on {day.strftime("%a %d %b")} is full. Choose another time.')
    order.delivery_window_id = w.id
    return w


def release(order):
    """Give the place back when the order is cancelled. Safe to call twice: only the first call counts."""
    if not order.delivery_window_id:
        return False
    first = db.session.execute(update(Order).where(Order.id == order.id, Order.window_released_at.is_(None))
                               .values(window_released_at=utcnow())
                               .execution_options(synchronize_session=False)).rowcount
    if first != 1:
        return False
    db.session.execute(update(DeliveryWindow).where(DeliveryWindow.id == order.delivery_window_id,
                                                    DeliveryWindow.booked_count > 0)
                       .values(booked_count=DeliveryWindow.booked_count - 1)
                       .execution_options(synchronize_session=False))
    return True


def set_capacity(window, capacity, active):
    capacity = int(capacity)
    if capacity < 1:
        raise ValueError('Capacity must be at least 1.')
    if capacity < window.booked_count:
        raise ValueError(f'{window.booked_count} places are already booked; capacity can\'t go below that.')
    window.capacity, window.active = capacity, bool(active)


def upcoming(now=None):
    today = ((now or utcnow()) + IST).date()
    return DeliveryWindow.query.filter(DeliveryWindow.service_date >= today).order_by(
        DeliveryWindow.service_date, DeliveryWindow.code, DeliveryWindow.area_key).all()


RIDER_LEAD = timedelta(hours=1)
ACCEPT_LEAD = timedelta(hours=3)  # growers confirm a window order by 4 am (morning) or 2 pm (evening)


def accept_by(order, minutes):
    """When the seller must have accepted: within `minutes` of payment for 'now' orders; for a window order
    booked ahead, up to 3 hours before its window (a 9:55 pm booking isn't lost because the grower is asleep)."""
    base = (order.paid_at or utcnow()) + timedelta(minutes=minutes)
    w = order.delivery_window
    return base if w is None else max(base, w.starts_at - ACCEPT_LEAD)


def local_time(dt):
    return (dt + IST).strftime('%-I:%M %p' if os.name != 'nt' else '%#I:%M %p').lower() if dt else ''
   # riders see a window order this long before the window starts


def dispatch_from(order):
    """When riders may take this order: at once for 'now' orders, else an hour before its window.
    Packing early is fine; the flowers wait with the grower instead of reaching the buyer a day early."""
    w = order.delivery_window
    return None if w is None else w.starts_at - RIDER_LEAD


def describe(order):
    w = order.delivery_window
    if w is None:
        return None
    return f'{w.service_date.strftime("%a %d %b")}, {WINDOWS.get(w.code, (w.code,))[0]}'
