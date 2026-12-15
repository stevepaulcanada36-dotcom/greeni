"""Freshness reviews of each flower in an order."""
from sqlalchemy import func

from ..models import ItemReview, db


class ReviewError(Exception):
    pass


def review_items(order, buyer, scores):
    """scores: {order_item_id: (freshness 1-5, as_described bool, note)}. Items already reviewed are skipped."""
    if buyer.id != order.buyer_id:
        raise ReviewError('Only the buyer can review these flowers.')
    if order.status not in ('delivered', 'settled', 'disputed') or order.buyer_absent:
        raise ReviewError('You can review flowers once you have them.')
    items = {it.id: it for it in order.items}
    done = {r.order_item_id for r in ItemReview.query.filter(ItemReview.order_item_id.in_(list(items))).all()}
    added = 0
    for item_id, (fresh, described, note) in scores.items():
        it = items.get(item_id)
        if not it or not it.listing_id or item_id in done:
            continue
        fresh = int(fresh)
        if not 1 <= fresh <= 5:
            raise ReviewError('Choose 1 to 5 for freshness.')
        db.session.add(ItemReview(order_item_id=item_id, listing_id=it.listing_id, buyer_id=buyer.id,
                                  freshness=fresh, as_described=bool(described), note=(note or '').strip()[:200]))
        added += 1
    return added


def summary(listing_id):
    """(average freshness, count, percent as described) or None when unreviewed."""
    avg, n, ok = db.session.query(func.avg(ItemReview.freshness), func.count(ItemReview.id),
                                  func.sum(db.case((ItemReview.as_described.is_(True), 1), else_=0))) \
        .filter(ItemReview.listing_id == listing_id).one()
    if not n:
        return None
    return round(float(avg), 1), n, round(100 * (ok or 0) / n)


def recent(listing_id, limit=5):
    return ItemReview.query.filter(ItemReview.listing_id == listing_id, ItemReview.note != '') \
        .order_by(ItemReview.id.desc()).limit(limit).all()
