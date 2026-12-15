"""'Ask for tomorrow' on a sold-out flower (from the Gemini product review, December 2026).

A buyer who finds a flower sold out can ask for it for tomorrow morning. The grower's Today page shows how
much neighbours asked for, by flower, with only neighbourhood names (never who asked), so they know how much
to pick. When the grower puts it back on sale each buyer who asked is told once. No payment is taken: it is a
signal, not an order."""
from collections import Counter
from datetime import timedelta

from ..areas import area_name, distance_km
from ..models import DemandRequest, Order, User, db, india_today, utcnow
from . import settings as cfg

MAX_OPEN = 5            # open requests per buyer, so one account can't make a grower over-pick
KEEP_DAYS = 30


class DemandError(Exception):
    pass


def _open(q):
    """Not yet answered, and for today or later."""
    return q.filter(DemandRequest.notified_at.is_(None), DemandRequest.for_date >= india_today())


def mine(buyer, listing):
    return _open(DemandRequest.query.filter_by(buyer_id=buyer.id, listing_id=listing.id)).first()


def ask(buyer, listing, qty):
    from ..catalog import on_step
    if listing.seller_id == buyer.id:
        raise DemandError("You can't ask for your own flowers.")
    if listing.is_live:
        raise DemandError('It is on sale now. Add it to your cart.')
    seller = listing.seller
    if not seller.is_seller or seller.is_banned:
        raise DemandError('This shop is not taking orders.')
    d = distance_km(seller.area_key, buyer.area_key)
    if d is None or d > cfg.get('radius_km'):
        raise DemandError('This shop does not deliver to your area.')
    if not isinstance(qty, (int, float)) or qty <= 0 or qty > 50 or not on_step(qty, listing.unit):
        raise DemandError('Choose how much you want.')
    tomorrow = india_today() + timedelta(days=1)
    row = DemandRequest.query.filter_by(buyer_id=buyer.id, listing_id=listing.id, for_date=tomorrow).first()
    if row is None or row.notified_at is not None:
        if _open(DemandRequest.query.filter_by(buyer_id=buyer.id)).count() >= MAX_OPEN:
            raise DemandError(f'You can ask for up to {MAX_OPEN} flowers at a time.')
    if row is None:
        row = DemandRequest(buyer_id=buyer.id, seller_id=seller.id, listing_id=listing.id, for_date=tomorrow,
                            qty=qty, area_key=buyer.area_key)
        db.session.add(row)
    row.qty, row.area_key, row.notified_at, row.order_id = qty, buyer.area_key, None, None
    db.session.commit()
    return row


def withdraw(buyer, listing):
    row = mine(buyer, listing)
    if row:
        db.session.delete(row)
        db.session.commit()
    return row is not None


def for_seller(seller):
    """What neighbours asked this grower for, one row per flower, most asked first. Only totals and
    neighbourhood names: the grower never sees who asked."""
    rows = _open(DemandRequest.query.filter_by(seller_id=seller.id)).all()
    if not rows:
        return []
    buyers = {r.buyer_id for r in rows}
    repeat = {b for (b,) in db.session.query(Order.buyer_id).filter(
        Order.buyer_id.in_(buyers), Order.status.in_(('delivered', 'settled'))).distinct()}
    out = {}
    for r in rows:
        g = out.setdefault(r.listing_id, {'listing': r.listing, 'qty': 0, 'buyers': set(), 'repeat': set(),
                                          'areas': Counter()})
        g['qty'] += r.qty
        g['buyers'].add(r.buyer_id)
        if r.buyer_id in repeat:
            g['repeat'].add(r.buyer_id)
        g['areas'][area_name(r.area_key).split(',')[0]] += 1
    groups = [{'listing': g['listing'], 'qty': g['qty'], 'buyers': len(g['buyers']), 'repeat': len(g['repeat']),
               'areas': [a for a, _ in g['areas'].most_common(3)]} for g in out.values()]
    return sorted(groups, key=lambda g: (-g['buyers'], -g['qty']))


def notify_back(listing):
    """The flower is on sale again (restocked, or listed afresh under the same name): tell each buyer who
    asked, once. Each request is claimed with a
    conditional UPDATE, so two saves at once can't send the same alert twice. Returns how many were told."""
    if not listing.is_live:
        return 0
    from .notify import notify
    now, told = utcnow(), 0
    from sqlalchemy import func
    from ..models import Listing
    same = DemandRequest.query.join(Listing, Listing.id == DemandRequest.listing_id).filter(
        DemandRequest.seller_id == listing.seller_id,
        (DemandRequest.listing_id == listing.id) | (func.lower(Listing.item) == listing.item.strip().lower()))
    for r in _open(same).all():                 # this listing, or a new one of the same flower from this shop
        claimed = DemandRequest.query.filter(DemandRequest.id == r.id, DemandRequest.notified_at.is_(None)) \
            .update({DemandRequest.notified_at: now}, synchronize_session=False)
        buyer = db.session.get(User, r.buyer_id)
        if claimed and buyer and not buyer.is_banned:
            notify(buyer, f'{listing.item} is back at {listing.seller.shop_name}. You asked for it.',
                   url=f'/item/{listing.id}')
            told += 1
    db.session.commit()
    return told


def mark_ordered(order):
    """Links an order to the request that brought the buyer back, for the 'asked, then bought' rate."""
    since = utcnow() - timedelta(days=1)
    for it in order.items:
        DemandRequest.query.filter(DemandRequest.buyer_id == order.buyer_id,
                                   DemandRequest.listing_id == it.listing_id,
                                   DemandRequest.notified_at >= since, DemandRequest.order_id.is_(None)) \
            .update({DemandRequest.order_id: order.id}, synchronize_session=False)


def forget_old(now=None):
    cutoff = ((now or utcnow()) + timedelta(hours=5, minutes=30)).date() - timedelta(days=KEEP_DAYS)
    return DemandRequest.query.filter(DemandRequest.for_date < cutoff).delete(synchronize_session=False)
