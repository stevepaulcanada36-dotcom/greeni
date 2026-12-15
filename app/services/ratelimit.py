"""Simple database-backed rate limits (work across several server processes, unlike in-memory counters)."""
from datetime import timedelta

from ..models import RateHit, db, utcnow

# name: (most allowed, window in minutes)
LIMITS = {
    'verify_ip': (30, 60),          # wrong or right code entries from one network
    'complaint': (5, 24 * 60),      # complaints per buyer per day
    'ticket': (10, 24 * 60),        # support requests per person per day
    'upload': (60, 60),             # photos per person per hour
    'order': (20, 60),              # orders placed per buyer per hour
    'apply': (5, 24 * 60),          # seller applications per person per day
}


class Limited(ValueError):
    pass


def hit(name, who, record=True):
    """Count one action by `who` (user id or IP). Raises Limited when over the limit."""
    most, minutes = LIMITS[name]
    key = f'{name}:{who}'
    since = utcnow() - timedelta(minutes=minutes)
    if RateHit.query.filter(RateHit.key == key, RateHit.created_at > since).count() >= most:
        raise Limited('Too many tries. Please wait a while and try again.')
    if record:
        db.session.add(RateHit(key=key))


def forget_old(now=None):
    """Called by the sweep: drop counts older than the longest window."""
    cutoff = (now or utcnow()) - timedelta(minutes=max(m for _, m in LIMITS.values()))
    return RateHit.query.filter(RateHit.created_at < cutoff).delete(synchronize_session=False)
