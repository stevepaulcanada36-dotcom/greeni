"""Records the Consumer Protection (E-Commerce) rules ask a marketplace to keep. See docs/COMPLIANCE.md."""
from datetime import timedelta

from ..models import PriceHistory, db, utcnow


def record_price(listing, actor):
    db.session.add(PriceHistory(listing_id=listing.id, price_paise=listing.price_paise,
                                actor_id=actor.id if actor else None))


def earlier_price(listing, days=30):
    """The highest price in the last `days` days before the current one, for an honest 'was' price.
    None if the price hasn't been reduced."""
    since = utcnow() - timedelta(days=days)
    rows = PriceHistory.query.filter(PriceHistory.listing_id == listing.id, PriceHistory.created_at >= since) \
        .order_by(PriceHistory.id.desc()).all()
    older = [r.price_paise for r in rows[1:]]   # rows[0] is the current price
    top = max(older) if older else None
    return top if top and top > listing.price_paise else None
