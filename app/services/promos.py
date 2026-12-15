"""Coupon rules. A coupon lowers what the buyer pays; Greeni's commission
covers it, so growers and riders are paid in full."""
from datetime import date

from ..models import Order, Promo, india_today
from . import money


class PromoError(Exception):
    pass


def discount_for(promo, buyer, goods_paise, fee_paise, today=None):
    """Paise off for this cart, or raise PromoError with a reason the buyer can read."""
    today = today or india_today()
    if not promo or not promo.active or (promo.expires_on and promo.expires_on < today):
        raise PromoError('This coupon is not valid.')
    if goods_paise < promo.min_order * 100:
        raise PromoError(f'Add {money.rupees(promo.min_order * 100 - goods_paise)} more to use {promo.code}.')
    paid = Order.query.filter(Order.buyer_id == buyer.id, Order.paid_at.isnot(None))
    if promo.first_order_only and paid.filter(Order.status != 'cancelled').count():
        raise PromoError(f'{promo.code} is for your first order.')
    used = paid.filter(Order.promo_code == promo.code, Order.status != 'cancelled').count()
    if used >= promo.per_user:
        raise PromoError(f"You've already used {promo.code}.")
    if promo.kind == 'delivery':
        return fee_paise
    if promo.kind == 'flat':
        return min(promo.value * 100, goods_paise)
    off = money.pct(goods_paise, promo.value)
    return min(off, promo.max_off * 100) if promo.max_off else off


def find(code):
    return Promo.query.filter_by(code=(code or '').strip().upper()).first()


def offers_for(buyer, goods_paise, fee_paise):
    """Every active coupon with either the saving or why it doesn't apply yet."""
    out = []
    for p in Promo.query.filter_by(active=True).order_by(Promo.id):
        try:
            out.append((p, discount_for(p, buyer, goods_paise, fee_paise), None))
        except PromoError as e:
            out.append((p, 0, str(e)))
    return out
