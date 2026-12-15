"""Strategies from the Swiggy/Zomato low-level designs:
which riders get a job first, and how the delivery fee is worked out."""
from ..areas import distance_km
from ..models import Order, User
from . import settings as cfg


def _free_riders():
    busy = {o.rider_id for o in Order.query.filter(Order.status.in_(('rider', 'picked', 'incident', 'handover')))}
    return [u for u in User.query.filter_by(rider_status='approved', rider_online=True, is_banned=False)
            if u.id not in busy]


class NearestRiders:
    name = 'nearest'

    def match(self, order, riders):
        scored = [(distance_km(r.area_key, order.seller.area_key), r) for r in riders]
        return [r for d, r in sorted((x for x in scored if x[0] is not None), key=lambda x: x[0])
                if d <= cfg.get('radius_km')]


class TopRatedRiders(NearestRiders):
    """zomato-app's rule: buyers rated 4.8+ get the best-rated nearby riders first."""
    name = 'top_rated'

    def match(self, order, riders):
        near = super().match(order, riders)
        return sorted(near, key=lambda r: -(r.rating('rider')[0] or 0))


def matcher_for(order):
    avg, n = order.buyer.rating('buyer')
    return TopRatedRiders() if avg and n >= 5 and avg >= 4.8 else NearestRiders()


def match_riders(order, limit=3):
    riders = [r for r in _free_riders() if r.id not in (order.buyer_id, order.seller_id)]
    return matcher_for(order).match(order, riders)[:limit]


def delivery_fee_paise(seller_area, drop_area):
    """Flat fee, plus an optional per-km part (admin setting, 0 = flat)."""
    base = cfg.get('delivery_fee') * 100
    per_km = cfg.get('delivery_per_km') * 100
    d = distance_km(seller_area, drop_area) or 0
    return base + round(per_km * max(d - 2, 0))  # first 2 km included
