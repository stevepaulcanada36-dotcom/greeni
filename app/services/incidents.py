"""Problems after pickup, and moving the goods to another rider.

picked --report--> incident --continue--> picked (same rider, maybe a corrected address)
                            --reassign--> handover --new rider enters the code--> picked (new rider)
                            --delivered--> delivered (support confirmed with the buyer by phone: the buyer
                                           couldn't show the code, or the app failed at the door)
                            --refund--> settled (goods lost or ruined: buyer refunded in full, grower still
                                        paid; the rider is paid unless support records them at fault)
"""
import hmac
import secrets

from sqlalchemy import update

from ..models import DeliveryIncident, Order, Payout, db, utcnow
from . import money, ratelimit
from . import orders as flow
from .notify import notify

KINDS = {
    'breakdown': 'Vehicle broke down',
    'accident': 'Accident or injury',
    'damaged': 'Flowers damaged on the way',
    'address': "Can't find the address",
    'no_code': "Buyer is here but can't show the code",
    'unsafe': 'Unsafe to continue',
    'other': 'Something else',
}
RESOLUTIONS = ('continue', 'reassign', 'delivered', 'refund')


def open_for(order):
    return DeliveryIncident.query.filter(DeliveryIncident.order_id == order.id,
                                         DeliveryIncident.status.in_(('open', 'handover'))).first()


def handover_for(rider):
    """The handover waiting for this rider to collect, if any."""
    return DeliveryIncident.query.filter_by(to_rider_id=rider.id, status='handover').first()


def arrived(order, rider):
    """The rider says they are at the grower's (before pickup) or the buyer's door (after). Kept as proof of
    arrival times for disputes about waiting and lateness."""
    if order.rider_id != rider.id:
        raise flow.FlowError('This is not your delivery.')
    field = {'rider': 'rider_at_seller_at', 'picked': 'rider_at_buyer_at'}.get(order.status)
    if field is None:
        raise flow.FlowError('Not now.')
    col = getattr(Order, field)
    db.session.execute(update(Order).where(Order.id == order.id, Order.status == order.status, col.is_(None))
                       .values({field: utcnow()}).execution_options(synchronize_session=False))
    who = order.seller if field == 'rider_at_seller_at' else order.buyer
    flow._log(order, rider, 'Rider arrived at the grower' if field == 'rider_at_seller_at' else 'Rider arrived at the door')
    notify(who, f'Your rider {rider.display_name} has arrived for {order.code}.', f'/order/{order.id}'
           if who is order.buyer else f'/sell/order/{order.id}')
    db.session.commit()
    db.session.expire(order)


def report(order, rider, kind, note, photo=None):
    """The rider can't finish normally. The order stops (no delivery code, no not-home timer) until support
    decides; the rider keeps the goods safe meanwhile."""
    if order.rider_id != rider.id:
        raise flow.FlowError('This is not your delivery.')
    if kind not in KINDS:
        raise flow.FlowError('Choose what happened.')
    note = (note or '').strip()
    if kind in ('other', 'damaged', 'accident') and len(note) < 5:
        raise flow.FlowError('Say briefly what happened.')
    flow._need(order, 'picked')
    flow._move(order, 'picked', 'incident')
    inc = DeliveryIncident(order_id=order.id, kind=kind, note=note[:300], photo=photo, reported_by=rider.id,
                           from_rider_id=rider.id)
    db.session.add(inc)
    flow._log(order, rider, f'Rider reported a problem: {KINDS[kind]}' + (f' ({note[:80]})' if note else ''))
    notify(order.buyer, f'Your rider reported a problem with {order.code}: {KINDS[kind].lower()}. Support is on it '
                        f'and will call you if needed.', f'/order/{order.id}', channels=('app', 'sms'))
    flow._alert_admins(f'Delivery problem on {order.code}: {KINDS[kind]}', f'/admin/order/{order.id}')
    db.session.commit()
    return inc


def _claim(inc, frm, to, **values):
    won = db.session.execute(update(DeliveryIncident).where(DeliveryIncident.id == inc.id,
                                                            DeliveryIncident.status == frm)
                             .values(status=to, **values).execution_options(synchronize_session=False)).rowcount
    if won != 1:
        db.session.rollback()
        raise flow.FlowError('Someone else already handled this. Refresh the page.')
    db.session.refresh(inc)


def resolve(inc, staff, resolution, note, new_rider=None, new_address=None, rider_at_fault=False):
    order = inc.order
    note = (note or '').strip()
    if resolution not in RESOLUTIONS:
        raise flow.FlowError('Choose what to do.')
    if len(note) < 5:
        raise flow.FlowError('Write what you checked or agreed (who you called, what they said).')
    if resolution == 'refund' and not staff.can('refunds'):
        raise flow.FlowError('Only operations staff can refund a lost order.')
    common = dict(resolution=resolution, resolution_note=note[:300], resolved_by=staff.id,
                  rider_at_fault=bool(rider_at_fault))

    if resolution == 'continue':
        _claim(inc, 'open', 'resolved', resolved_at=utcnow(), **common)
        fields = {'address_note': new_address.strip()[:200]} if new_address and new_address.strip() else {}
        flow._move(order, 'incident', 'picked', **fields)
        flow._log(order, staff, 'Support: carry on with the delivery' + (' to the corrected address' if fields else ''))
        notify(order.rider, f'Support: carry on with {order.code}. {note[:120]}', f'/ride/job/{order.id}')

    elif resolution == 'reassign':
        if new_rider is None or new_rider.id == order.rider_id or new_rider.rider_status != 'approved' \
                or new_rider.is_banned:
            raise flow.FlowError('Choose another approved rider.')
        if flow.rider_busy(new_rider) or handover_for(new_rider):
            raise flow.FlowError(f'{new_rider.display_name} is on another delivery.')
        code = f'{secrets.randbelow(10000):04d}'
        _claim(inc, 'open', 'handover', to_rider_id=new_rider.id, handover_code=code, **common)
        flow._move(order, 'incident', 'handover')
        flow._log(order, staff, f'Support: {new_rider.display_name} will collect the flowers from '
                                f'{order.rider.display_name}')
        notify(order.rider, f'{new_rider.display_name} ({new_rider.phone}) will collect {order.code} from you. '
                            f'Give them the flowers and the handover code {code}.', f'/ride/job/{order.id}',
               channels=('app', 'sms'))
        notify(new_rider, f'Collect {order.code} from rider {order.rider.display_name} ({order.rider.phone}) '
                          f'and deliver it. Ask them for the handover code.', f'/ride/job/{order.id}',
               channels=('app', 'sms'))

    elif resolution == 'delivered':
        # Support spoke to the buyer, who confirmed they have the flowers (they couldn't show the code).
        _claim(inc, 'open', 'resolved', resolved_at=utcnow(), **common)
        flow._delivered(order, staff, f'Delivered; confirmed by support with the buyer by phone ({note[:80]})',
                        commit=False, from_states='incident', rider_at_buyer_at=order.rider_at_buyer_at or utcnow())

    else:   # refund: goods lost or ruined after pickup; not the grower's fault, not the buyer's
        _claim(inc, 'open', 'resolved', resolved_at=utcnow(), **common)
        flow._lock(order)
        amount = order.refundable_paise
        flow._move(order, 'incident', 'settled', settled_at=utcnow(), refunded_paise=(order.refunded_paise or 0) + amount)
        if amount:
            flow._refund(order, amount, 'lost in delivery')
        _pay_out_lost(order, amount, rider_paid=not rider_at_fault)
        flow._log(order, staff, f'Lost in delivery: buyer refunded {money.rupees(amount)}; grower paid' +
                  ('; rider not paid (at fault)' if rider_at_fault else ''))
        notify(order.buyer, f'Sorry, {order.code} could not be delivered. {money.rupees(amount)} is refunded in full.',
               f'/order/{order.id}', channels=('app', 'sms'))
        notify(order.seller, f'{order.code} was lost on the way. You are still paid for it.', '/sell/earnings')

    if rider_at_fault:
        from .riders import add_strike
        add_strike(inc, staff)      # one incident, one strike: an incident is resolved once
    flow._commit_and_refund(order)


def _pay_out_lost(order, refunded, rider_paid):
    goods = order.final_subtotal_paise if order.final_subtotal_paise is not None else order.subtotal_paise
    s = money.split(goods, order.delivery_fee_paise, order.paid_paise, order.commission_pct, order.gateway_pct,
                    0, order.discount_paise or 0)
    rider = s['rider'] if rider_paid else 0
    # Payouts always add up to the cash Greeni kept. The buyer's payment went back, so Greeni carries the loss.
    platform = (order.paid_paise - refunded) - s['seller'] - rider - s['gateway']
    for kind, user_id, amount in (('seller', order.seller_id, s['seller']), ('rider', order.rider_id, rider),
                                  ('platform', None, platform), ('gateway', None, s['gateway'])):
        db.session.add(Payout(order_id=order.id, user_id=user_id, kind=kind, amount_paise=amount))


def take_over(order, rider, code, condition, photo):
    """The new rider has the flowers in hand: they enter the old rider's code and say what state they are in.
    From here the order is theirs (delivery code, fee)."""
    inc = DeliveryIncident.query.filter_by(order_id=order.id, status='handover', to_rider_id=rider.id).first()
    if inc is None:
        raise flow.FlowError('This handover is not for you.')
    try:
        ratelimit.hit('handover', rider.id)
    except ratelimit.Limited:
        raise flow.FlowError('Too many wrong codes. Call support.')
    if not hmac.compare_digest((code or '').strip(), inc.handover_code or ''):
        db.session.commit()      # keep the counted try
        raise flow.FlowError("That code doesn't match. Ask the other rider for the 4-digit handover code.")
    condition = (condition or '').strip()
    if len(condition) < 3:
        raise flow.FlowError('Say what state the flowers are in.')
    if not photo:
        raise flow.FlowError('Take a photo of the flowers as you receive them.')
    old = inc.from_rider
    _claim(inc, 'handover', 'resolved', handover_condition=condition[:200], handover_photo=photo,
           handed_over_at=utcnow(), resolved_at=utcnow())
    flow._move(order, 'handover', 'picked', rider_id=rider.id, rider_at_buyer_at=None, absent_reported_at=None,
               clash=f'{rider.display_name} already has another delivery.')
    flow._log(order, rider, f'{rider.display_name} took over from {old.display_name}; condition: {condition[:80]}')
    notify(order.buyer, f'{rider.display_name} has your order {order.code} now and is on the way.', f'/order/{order.id}')
    notify(old, f'Handover of {order.code} done. Thank you.', '/ride')
    db.session.commit()


def staff_riders():
    """Riders support can hand a delivery to: approved, online and free."""
    from .strategies import _free_riders
    return sorted(_free_riders(), key=lambda u: u.display_name)


def unresolved():
    return DeliveryIncident.query.filter(DeliveryIncident.status.in_(('open', 'handover'))) \
        .order_by(DeliveryIncident.id).all()

