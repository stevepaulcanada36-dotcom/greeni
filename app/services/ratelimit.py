"""Rate limits counted in the database, in fixed time windows (works across server processes).

Each count is one conditional UPDATE (`count = count + 1 WHERE count < limit`), so two requests at the same
moment can't both slip under the limit, unlike counting rows and then inserting one. A fixed window lets
someone use up to twice the limit across a window boundary; the limits are set with that in mind."""
from datetime import datetime, timedelta

from sqlalchemy import update
from sqlalchemy.exc import IntegrityError

from ..models import RateCounter, db, utcnow

# name: (most allowed, window in minutes)
LIMITS = {
    'otp_phone': (3, 10),           # sign-in codes per phone or email address
    'otp_ip': (20, 60),             # sign-in codes per network (overridden by OTP_PER_IP_PER_HOUR)
    'verify_ip': (30, 60),          # code entries from one network
    'complaint': (5, 24 * 60),      # complaints per buyer per day
    'ticket': (10, 24 * 60),        # support requests per person per day
    'upload': (60, 60),             # photos per person per hour
    'freshness': (30, 60),          # live freshness checks started per grower per hour
    'order': (20, 60),              # orders placed per buyer per hour
    'apply': (5, 24 * 60),          # seller applications per person per day
    'chat': (30, 10),               # chat messages per person per 10 minutes
    'handover': (5, 60),            # handover code tries per rider per hour
}
EPOCH = datetime(2020, 1, 1)


class Limited(ValueError):
    pass


def _window(minutes, now=None):
    now = now or utcnow()
    n = int((now - EPOCH).total_seconds() // (minutes * 60))
    return EPOCH + timedelta(minutes=minutes * n)


def hit(name, who, most=None, now=None):
    """Count one action by `who` (user id, phone or IP). Raises Limited when over the limit.
    The count is part of the current transaction."""
    limit, minutes = LIMITS[name]
    most = most or limit
    key, start = f'{name}:{who}'[:80], _window(minutes, now)
    raised = db.session.execute(update(RateCounter).where(
        RateCounter.key == key, RateCounter.window_start == start, RateCounter.count < most)
        .values(count=RateCounter.count + 1)).rowcount
    if raised == 1:
        return
    if RateCounter.query.filter_by(key=key, window_start=start).first() is None:
        try:
            with db.session.begin_nested():
                db.session.add(RateCounter(key=key, window_start=start, count=1))
            return
        except IntegrityError:          # another request made the row first: count against it
            if db.session.execute(update(RateCounter).where(
                    RateCounter.key == key, RateCounter.window_start == start, RateCounter.count < most)
                    .values(count=RateCounter.count + 1)).rowcount == 1:
                return
    raise Limited('Too many tries. Please wait a while and try again.')


def undo(name, who, now=None):
    _, minutes = LIMITS[name]
    db.session.execute(update(RateCounter).where(
        RateCounter.key == f'{name}:{who}'[:80], RateCounter.window_start == _window(minutes, now),
        RateCounter.count > 0).values(count=RateCounter.count - 1))


def forget_old(now=None):
    """Called by the sweep: drop windows that have ended."""
    cutoff = (now or utcnow()) - timedelta(minutes=2 * max(m for _, m in LIMITS.values()))
    return RateCounter.query.filter(RateCounter.window_start < cutoff).delete(synchronize_session=False)
