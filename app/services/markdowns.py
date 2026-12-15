"""The grower's evening price drop (from the Gemini product review, December 2026).

Jasmine strung in the morning is worth little by night. A grower can choose, per listing, to let what is left
of *today's picking* drop by 10-40% after the evening hour (setting 'evening_hour', India time). The sweep makes
the drop and records it in the price history, so the 'was' price buyers see is one that was really charged
today. After midnight the grower's own price comes back.

Against fake discounts: no drop if the grower raised the price in the last 48 hours, and drops and their
reversal are recorded with no actor, so they never count as the grower's own price changes."""
from datetime import timedelta

from ..models import Listing, PriceHistory, utcnow
from . import settings as cfg
from .compliance import record_price

IST = timedelta(hours=5, minutes=30)
CHOICES = (10, 20, 30, 40)


def evening_price(paise, pct):
    """Whole rupees, never under ₹1."""
    return max(100, round(paise * (100 - pct) / 10000) * 100)


def raised_recently(listing, now, hours=48):
    rows = PriceHistory.query.filter(PriceHistory.listing_id == listing.id, PriceHistory.actor_id.isnot(None)) \
        .order_by(PriceHistory.id).all()
    since = now - timedelta(hours=hours)
    return any(b.created_at >= since and b.price_paise > a.price_paise for a, b in zip(rows, rows[1:]))


def run(now=None):
    """Called by the sweep. Rows are locked (FOR UPDATE on Postgres) and re-checked, so two sweeps at once
    drop or restore a price only once. Returns how many prices changed."""
    now = now or utcnow()
    today, done = (now + IST).date(), 0
    for l in Listing.query.filter(Listing.evening_at.isnot(None)).with_for_update().all():
        if (l.evening_at + IST).date() < today:          # last night's drop ends
            l.price_paise = l.evening_from_paise or l.price_paise
            l.evening_from_paise = l.evening_at = None
            record_price(l, None)
            done += 1
    if (now + IST).hour >= cfg.get('evening_hour'):
        for l in Listing.query.filter(Listing.evening_pct.in_(CHOICES), Listing.evening_at.is_(None),
                                      Listing.harvest_date == today).with_for_update().all():
            new = evening_price(l.price_paise, l.evening_pct)
            if not l.is_live or new >= l.price_paise or raised_recently(l, now):
                continue
            l.evening_from_paise, l.evening_at, l.price_paise = l.price_paise, now, new
            record_price(l, None)
            done += 1
    return done
