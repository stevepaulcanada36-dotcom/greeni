"""Money split for one order, in paise.

The buyer pays goods + delivery fee. After the 3-hour check window:
  goods kept = goods after weighing - complaint refunds
  seller     = goods kept minus our commission
  rider      = the whole delivery fee
  us         = commission minus the payment gateway fee (we pay the gateway)
"""


def pct(amount, percent):
    """Percent of an integer amount, rounded half up."""
    return (amount * percent + 50) // 100


def split(goods_paise, delivery_fee_paise, paid_paise, commission_pct, gateway_pct, complaint_refund_paise=0,
          discount_paise=0):
    """A coupon discount is paid out of our commission (it can make our share negative)."""
    goods = max(goods_paise - complaint_refund_paise, 0)
    commission = pct(goods, commission_pct)
    gateway = pct(paid_paise, gateway_pct)
    return {
        'goods': goods,
        'seller': goods - commission,
        'rider': delivery_fee_paise,
        'commission': commission,
        'gateway': gateway,
        'discount': discount_paise,
        'platform': commission - gateway - discount_paise,
    }


def rupees(paise):
    """Display: 21800 -> '₹218', 1850 -> '₹18.50'."""
    sign = '-' if paise < 0 else ''
    paise = abs(int(paise))
    r, p = divmod(paise, 100)
    whole = f'{r:,}'
    return f'{sign}₹{whole}' if p == 0 else f'{sign}₹{whole}.{p:02d}'
