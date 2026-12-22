"""The order workflow from the blueprint, as a state machine.

pending_payment -> placed -> accepted -> ready -> rider -> picked -> delivered -> settled
Any step before pickup can end in 'cancelled' (full refund). A complaint
during the check window moves 'delivered' to 'disputed' until an admin decides.
Every change writes an Event row, which is both the buyer's tracking
timeline and the audit log.

Race safety: every status change is claimed in the database with
UPDATE ... WHERE status IN (expected), so when two requests act on one order
at once (two riders accepting, a sweep running twice), exactly one wins and
the other gets a FlowError. Stock is taken the same way when the order is
created (held while the buyer pays) and given back if it is cancelled.
"""
import secrets
from datetime import timedelta

from sqlalchemy import event as sa_event
from sqlalchemy import func, update
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError

from ..areas import area_name, distance_km
from ..models import Complaint, Event, Listing, Order, OrderItem, Payout, Rating, Refund, StockMove, User, db, utcnow
from . import money, payments, refunds, strategies
from .notify import notify
from . import settings as cfg

ACTIVE = ('placed', 'accepted', 'ready', 'rider', 'picked', 'incident', 'handover')
WITH_RIDER = ('rider', 'picked', 'incident', 'handover')     # a rider holds the job (one at a time)
LABELS = {
    'pending_payment': 'Waiting for payment',
    'placed': 'Waiting for the seller',
    'accepted': 'Seller is packing',
    'ready': 'Finding a rider',
    'rider': 'Rider on the way to the seller',
    'picked': 'Out for delivery',
    'incident': 'Delivery problem: support is on it',
    'handover': 'Moving to another rider',
    'delivered': 'Delivered',
    'disputed': 'Problem reported',
    'settled': 'Completed',
    'cancelled': 'Cancelled',
}
STEPS = ['placed', 'accepted', 'ready', 'rider', 'picked', 'delivered', 'settled']


class FlowError(Exception):
    """A step that is not allowed now; the message is shown to the user."""


def _log(order, actor, text):
    """Adds a timeline line. If the order's status just changed, the line records that change too."""
    moved = order.__dict__.pop('_moved', None)
    db.session.add(Event(order=order, actor_id=actor.id if actor else None, text=text,
                         from_status=moved[0] if moved else None, to_status=moved[1] if moved else None))


def _record_unlogged_move(order):
    moved = order.__dict__.pop('_moved', None)
    if moved:
        db.session.add(Event(order_id=order.id, text=f'Status: {LABELS.get(moved[1], moved[1])}',
                             from_status=moved[0], to_status=moved[1]))


def _need(order, *states):
    if order.status not in states:
        raise FlowError(f'This order is {LABELS.get(order.status, order.status).lower()}.')


def _move(order, from_states, to, lost='This order was just updated. Refresh and try again.', clash=None, **fields):
    """Change the status only if it is still one of from_states, checked by the database itself.
    Call it before changing anything else on the order: on failure the whole transaction is rolled back.
    clash is the message when a database rule refuses the change (a rider already on another job)."""
    if isinstance(from_states, str):
        from_states = (from_states,)
    _record_unlogged_move(order)       # an earlier change that no timeline line described
    before = order.status
    values = {'status': to, **fields}
    try:
        res = db.session.execute(update(Order).where(Order.id == order.id, Order.status.in_(from_states))
                                 .values(**values).execution_options(synchronize_session=False))
    except IntegrityError:
        db.session.rollback()
        raise FlowError(clash or lost)
    if res.rowcount != 1:
        db.session.rollback()
        raise FlowError(lost)
    db.session.expire(order)   # read fresh values (and complaints) from here on
    order.__dict__['_moved'] = (before, to)


MAX_CODE_TRIES = 5   # wrong pickup or delivery codes before the order is locked for support


HOLDING = ('pending_payment', 'placed', 'accepted', 'ready', 'rider')   # stock set aside, not yet picked up


def held_qty(listing_id):
    """How much of a listing is set aside for orders that haven't been picked up."""
    return float(db.session.query(func.coalesce(func.sum(OrderItem.qty), 0)).join(Order).filter(
        OrderItem.listing_id == listing_id, Order.status.in_(HOLDING)).scalar() or 0)


def set_stock(listing, on_hand, actor):
    """The grower says how much they physically have now, including what is held for orders. Free stock
    becomes on_hand - held. Applied as a change to the current value in one statement, so an order placed
    while the grower was typing is still counted."""
    held = held_qty(listing.id)
    if on_hand < held:
        raise FlowError(f'{held:g} {listing.unit} is already promised to buyers. Enter at least that much, '
                        f'or cancel an order.')
    current = listing.qty_available
    delta = round(on_hand - held - current, 3)
    if delta:
        res = db.session.execute(update(Listing).where(Listing.id == listing.id,
                                                       Listing.qty_available + delta >= 0)
                                 .values(qty_available=Listing.qty_available + delta)
                                 .execution_options(synchronize_session=False))
        if res.rowcount != 1:
            db.session.rollback()
            raise FlowError('Someone just ordered this. Check the amount and save again.')
        db.session.add(StockMove(listing_id=listing.id, delta=delta, reason='grower_set', actor_id=actor.id))
        db.session.expire(listing)
    return held


def _commit_and_refund(order):
    """Commit the order step, then send any refunds it queued. A refund that can't go out now stays queued
    (the sweep retries it); it never undoes the order step."""
    db.session.commit()
    try:
        refunds.process(order_id=order.id)
    except Exception:
        db.session.rollback()
        import logging
        logging.getLogger(__name__).exception('refund sending failed for order %s; the sweep will retry', order.id)


def _alert_admins(text, url):
    for admin in User.query.filter_by(is_admin=True).all():
        notify(admin, text, url)


def _take_stock(listing, qty, order=None):
    """Subtract qty only if that much is still there, in one statement, so two buyers can't both get it."""
    res = db.session.execute(update(Listing).where(Listing.id == listing.id, Listing.qty_available >= qty)
                             .values(qty_available=Listing.qty_available - qty)
                             .execution_options(synchronize_session=False))
    if res.rowcount != 1:
        db.session.rollback()
        db.session.refresh(listing)
        left = max(listing.qty_available, 0)
        raise FlowError(f'{listing.item} just sold out.' if left <= 0 else
                        f'Only {left:g} {listing.unit} of {listing.item} left.')
    db.session.add(StockMove(listing_id=listing.id, delta=-qty, reason='order_hold', order_id=order.id if order else None))
    db.session.expire(listing)


# 2. Browse and order
def create(buyer, lines, slot, drop_area, address_note, min_paise=None, promo_code=None,
           subscription_id=None, for_date=None, commit=True, window_date=None):
    """lines: [(listing, qty)] or [(listing, qty, with_extra)] from one seller."""
    if not lines:
        raise FlowError('Your cart is empty.')
    lines = [tuple(x) + (False,) * (3 - len(x)) for x in lines]
    sellers = {x[0].seller_id for x in lines}
    if len(sellers) != 1:
        raise FlowError('One seller per order for now.')
    seller = lines[0][0].seller
    if seller.id == buyer.id:
        raise FlowError("You can't buy your own produce.")
    if not seller.is_seller or seller.is_banned:
        raise FlowError('This seller is not taking orders.')
    if not drop_area:
        raise FlowError('Choose your area first.')
    dist = distance_km(seller.area_key, drop_area)
    if dist is None or dist > cfg.get('radius_km'):
        raise FlowError(f"This seller is outside {cfg.get('radius_km')} km of {area_name(drop_area)}.")
    order = Order(buyer=buyer, seller=seller, slot=slot if slot in ('now', 'morning', 'evening') else 'now',
                  drop_area=drop_area, address_note=(address_note or '').strip()[:200],
                  commission_pct=cfg.get('commission_pct'), gateway_pct=cfg.get('gateway_pct'),
                  delivery_fee_paise=strategies.delivery_fee_paise(seller.area_key, drop_area),
                  subscription_id=subscription_id, for_date=for_date)
    total = 0
    for listing, qty, extra in lines:
        if not listing.is_live:
            raise FlowError(f'{listing.item} is sold out.')
        from ..catalog import on_step, unit_step
        from . import freshness
        if not isinstance(qty, (int, float)) or not on_step(qty, listing.unit):
            raise FlowError(f'{listing.item} is sold in steps of {unit_step(listing.unit):g} {listing.unit}.')
        if qty <= 0 or qty > listing.qty_available:
            raise FlowError(f'Only {listing.qty_available:g} {listing.unit} of {listing.item} left.')
        price, name = listing.price_paise, listing.item
        if extra and listing.extra_name:
            price += listing.extra_paise or 0
            name = f'{listing.item} · {listing.extra_name}'[:60]
        total += round(price * qty)
        order.items.append(OrderItem(listing=listing, item=name, unit=listing.unit, price_paise=price, qty=qty,
                                     freshness_check=freshness.current(listing)))
    floor = cfg.get('min_order') * 100 if min_paise is None else min_paise
    if total < floor:
        raise FlowError(f"Minimum order is {money.rupees(floor)} before delivery.")
    order.subtotal_paise = total
    if promo_code:
        from . import promos
        try:
            order.discount_paise = promos.discount_for(promos.find(promo_code), buyer, total,
                                                       order.delivery_fee_paise)
            order.promo_code = promos.find(promo_code).code
        except promos.PromoError as e:
            raise FlowError(str(e))
    db.session.add(order)
    db.session.flush()                     # an id for the stock record
    for listing, qty, _ in lines:          # held while the buyer pays; cancel() gives it back
        _take_stock(listing, qty, order)
    if order.slot != 'now':                # a place in that delivery window, in this same transaction
        from . import windows
        try:
            windows.reserve(order, order.slot, drop_area, for_date=for_date, chosen=window_date)
        except windows.WindowFull as e:
            raise FlowError(str(e))
    _log(order, buyer, 'Order created')
    from .demand import mark_ordered
    mark_ordered(order)                    # came back after asking for a sold-out flower?
    if commit:
        db.session.commit()
    return order


# 3. Pay: the gateway holds the money
def confirm_payment(order, buyer, payment_ref=None):
    """payment_ref: a gateway payment already checked by the caller (take_gateway_payment).
    Without one, the provider charges directly (only the simulated provider can)."""
    _need(order, 'pending_payment')
    _move(order, 'pending_payment', 'placed', paid_at=utcnow(),
          lost='This order is no longer waiting for payment.')   # stock was already held at create()
    if payment_ref is None:
        try:
            payment_ref = payments.provider().charge(order)
        except payments.PaymentError as e:
            db.session.rollback()
            raise FlowError(str(e))
    order.payment_ref = payment_ref
    order.delivery_otp = f'{secrets.randbelow(10**4):04d}'
    order.pickup_otp = f'{secrets.randbelow(10**4):04d}'
    _log(order, buyer, f'Paid {money.rupees(order.paid_paise)}; money held until the check window ends')
    from . import windows
    if order.delivery_window is None:
        when = f"within {cfg.get('accept_minutes')} minutes"
    else:
        when = f"by {windows.local_time(windows.accept_by(order, cfg.get('accept_minutes')))} for {windows.describe(order)}"
    notify(order.seller, f"New order {order.code} from {buyer.display_name}. Accept {when}.",
           '/sell/orders', channels=('app', 'sms'))
    db.session.commit()


def _refund(order, amount, reason):
    """Record the refund in the ledger, in this step's transaction; _commit_and_refund sends it."""
    return refunds.queue(order, amount, reason)


def take_gateway_payment(order, payment_id, fee_paise=None):
    """A captured gateway payment for this order arrived (from Checkout or a webhook, in either order).
    Places the order if it is still waiting; if it was cancelled meanwhile (the payment window ran out),
    gives the money straight back. Safe to call twice for the same payment."""
    if order.status == 'pending_payment':
        try:
            confirm_payment(order, order.buyer, payment_ref=payment_id)
            if fee_paise is not None:
                order.gateway_fee_paise = fee_paise
                db.session.commit()
            return 'placed'
        except FlowError:
            db.session.rollback()
            db.session.refresh(order)
    if order.payment_ref == payment_id:
        if fee_paise is not None and order.gateway_fee_paise is None:
            order.gateway_fee_paise = fee_paise
            db.session.commit()
        return 'already'
    # Paid after the order closed: refund in full, once. The key is fixed per payment, so a second report of
    # the same payment (Checkout and the webhook both arriving) can't queue a second refund.
    key = 'late_' + payment_id[:34]
    if Refund.query.filter_by(key=key).first() is None:
        r = refunds.queue(order, order.paid_paise, f'{order.code} was already {order.status}', payment_id=payment_id)
        r.key = key
        _log(order, None, f'Payment {payment_id} came after the order was {order.status}; '
                          f'{money.rupees(order.paid_paise)} refunded in full')
        notify(order.buyer, f'Your payment for {order.code} came after the order closed, so '
                            f'{money.rupees(order.paid_paise)} is being refunded.', f'/order/{order.id}')
        try:
            db.session.commit()
        except IntegrityError:          # the other report queued it first
            db.session.rollback()
            return 'refunded'
    refunds.process(order_id=order.id)
    return 'refunded'


def _restock(order):
    for it in order.items:
        if it.listing_id:
            db.session.execute(update(Listing).where(Listing.id == it.listing_id)
                               .values(qty_available=Listing.qty_available + it.qty)
                               .execution_options(synchronize_session=False))
            db.session.add(StockMove(listing_id=it.listing_id, delta=it.qty, reason='order_cancel', order_id=order.id))
            if it.listing:
                db.session.expire(it.listing)


def cancel(order, actor, reason):
    """Full refund of what was paid. Only before pickup. Held or sold stock goes back on sale."""
    _need(order, 'pending_payment', *ACTIVE[:-1])
    was = order.status
    _move(order, was, 'cancelled', cancelled_at=utcnow(), cancel_reason=reason)
    _restock(order)
    from . import windows
    windows.release(order)                 # its delivery-window place goes back, once
    if was != 'pending_payment':
        refund = order.paid_paise - order.refunded_paise
        if refund > 0:
            _refund(order, refund, reason)
        order.refunded_paise += refund
        _log(order, actor, f'Cancelled: {reason}. {money.rupees(refund)} refunded')
        notify(order.buyer, f'Order {order.code} cancelled: {reason}. {money.rupees(refund)} refunded.', f'/order/{order.id}')
        if actor is None or actor.id != order.seller_id:
            notify(order.seller, f'Order {order.code} cancelled: {reason}.', '/sell/orders')
    else:
        _log(order, actor, f'Cancelled: {reason}')
    _commit_and_refund(order)


def buyer_can_cancel(order, now=None):
    now = now or utcnow()
    if order.status in ('pending_payment', 'placed'):
        return True
    return order.status == 'accepted' and order.accepted_at and \
        now > order.accepted_at + timedelta(minutes=cfg.get('ready_minutes'))


# 4. Seller accepts, 5. Pack
def accept(order, seller):
    _need(order, 'placed')
    _move(order, 'placed', 'accepted', accepted_at=utcnow())
    _log(order, seller, 'Seller accepted')
    notify(order.buyer, f'{seller.shop_name} accepted your order and is packing it.', f'/order/{order.id}')
    db.session.commit()


def decline(order, seller):
    cancel(order, seller, 'Seller could not take the order')


def mark_ready(order, seller):
    """ready_at is when riders may take it: now, or for a delivery-window order an hour before its window
    (so it isn't delivered early, and the no-rider timer only starts then)."""
    _need(order, 'accepted')
    from . import windows
    now = utcnow()
    opens = windows.dispatch_from(order)
    later = opens is not None and opens > now
    _move(order, 'accepted', 'ready', ready_at=opens if later else now, riders_told_at=None if later else now)
    if later:
        _log(order, seller, f'Packed; riders can take it from {windows.describe(order)} (an hour before)')
    else:
        _log(order, seller, 'Packed and ready; looking for a rider')
        _tell_riders(order)
    db.session.commit()


def _tell_riders(order):
    for r in strategies.match_riders(order):
        notify(r, f'New job near you: earn {money.rupees(order.delivery_fee_paise)}.', '/ride/')


def tell_riders_due(now=None):
    """Window orders packed early: tell riders when their pickup time comes (once, claimed atomically)."""
    now = now or utcnow()
    n = 0
    for o in Order.query.filter(Order.status == 'ready', Order.riders_told_at.is_(None), Order.ready_at <= now).all():
        took = db.session.execute(update(Order).where(Order.id == o.id, Order.riders_told_at.is_(None))
                                  .values(riders_told_at=now).execution_options(synchronize_session=False)).rowcount
        if took:
            _tell_riders(o)
            n += 1
    db.session.commit()
    return n


# 6. Rider accepts
def rider_busy(rider):
    return Order.query.filter(Order.rider_id == rider.id, Order.status.in_(WITH_RIDER)).first()


def rider_accept(order, rider):
    _need(order, 'ready')
    if order.ready_at and order.ready_at > utcnow():
        raise FlowError('This order is for a later delivery window. It opens for riders an hour before.')
    if not rider.is_rider or not rider.rider_online:
        raise FlowError('Go online as a rider first.')
    if rider.id in (order.buyer_id, order.seller_id):
        raise FlowError("You can't deliver your own order.")
    if rider_busy(rider):
        raise FlowError('Finish your current delivery first.')
    to_pickup = distance_km(rider.area_key, order.seller.area_key)
    if to_pickup is None or to_pickup > cfg.get('radius_km'):
        raise FlowError(f"This pickup is outside {cfg.get('radius_km')} km of your area.")
    _move(order, 'ready', 'rider', rider_id=rider.id, rider_at=utcnow(), lost='Another rider took this job.',
          clash='Finish your current delivery first.')
    _log(order, rider, f'{rider.display_name} is coming to pick up')
    notify(order.buyer, f'{rider.display_name} is on the way to collect your order.', f'/order/{order.id}')
    notify(order.seller, f'{rider.display_name} is coming for {order.code}. Your pickup code is {order.pickup_otp}.',
           '/sell/orders', channels=('app', 'sms'))
    db.session.commit()


# 7. Weigh at pickup: the bill follows the rider's scale, never above what was ordered
def pickup(order, rider, weighed, photo, home_photo=None, code=None):
    _need(order, 'rider')
    if order.rider_id != rider.id:
        raise FlowError('This is not your pickup.')
    _check_code(order, 'pickup', code, order.pickup_otp, rider,
                "Pickup code doesn't match. Ask the seller for the code in their app.")
    if not photo:
        raise FlowError('Take a photo of the scale reading.')
    first_check = not order.seller.home_checked
    if first_check and not home_photo:
        raise FlowError("First order from this seller: also photograph their garden or tree.")
    for it in order.items:
        w = weighed.get(it.id)
        if w is None or w < 0:
            raise FlowError(f'Enter the weight for {it.item}.')
    _move(order, 'rider', 'picked', picked_at=utcnow())
    final = 0
    for it in order.items:
        it.weighed_qty = min(weighed[it.id], it.qty)
        final += round(it.price_paise * it.weighed_qty)
    order.final_subtotal_paise = final
    order.pickup_photo, order.home_photo = photo, home_photo
    short = min(order.subtotal_paise - final, order.refundable_paise)
    if short > 0:
        _refund(order, short, 'short weight at pickup')
        order.refunded_paise += short
        _log(order, rider, f'Weighed at pickup: {money.rupees(short)} refunded for short weight')
    else:
        _log(order, rider, 'Weighed at pickup: weight matches the order')
    if first_check:
        order.seller.home_checked = True
        _log(order, rider, "Seller's garden checked on first pickup")
    notify(order.buyer, f'Out for delivery with {rider.display_name}. Your code is {order.delivery_otp}.', f'/order/{order.id}')
    _commit_and_refund(order)


def _check_code(order, which, given, expected, actor, wrong_text):
    """Pickup and delivery codes are 4 digits: allow MAX_CODE_TRIES wrong tries, then lock the order for
    support. Wrong tries are saved even though the step fails."""
    col = Order.pickup_code_tries if which == 'pickup' else Order.delivery_code_tries
    tries = (order.pickup_code_tries if which == 'pickup' else order.delivery_code_tries) or 0
    if tries >= MAX_CODE_TRIES:
        raise FlowError(f'Too many wrong {which} codes. Call Greeni support to finish this order.')
    if (given or '').strip() == expected:
        return
    db.session.execute(update(Order).where(Order.id == order.id).values({col: func.coalesce(col, 0) + 1})
                       .execution_options(synchronize_session=False))
    _log(order, actor, f'Wrong {which} code entered ({tries + 1} of {MAX_CODE_TRIES})')
    if tries + 1 >= MAX_CODE_TRIES:
        _alert_admins(f'Order {order.code} locked after {MAX_CODE_TRIES} wrong {which} codes.', f'/admin/order/{order.id}')
    db.session.commit()
    db.session.expire(order)
    left = MAX_CODE_TRIES - tries - 1
    raise FlowError(wrong_text + (f' {left} tries left.' if left else ' The order is now locked: call Greeni support.'))


def refuse_pickup(order, rider, reason):
    _need(order, 'rider')
    if order.rider_id != rider.id:
        raise FlowError('This is not your pickup.')
    order.seller.seller_strikes += 1
    cancel(order, rider, f'Rider refused pickup: {reason}')


# 8. Deliver with the buyer's code
def deliver(order, rider, otp):
    _need(order, 'picked')
    if order.rider_id != rider.id:
        raise FlowError('This is not your delivery.')
    _check_code(order, 'delivery', otp, order.delivery_otp, rider,
                "That code doesn't match. Ask the buyer for the 4-digit code in their app.")
    _delivered(order, rider, 'Delivered; code confirmed')


def report_absent(order, rider, calls):
    """Step 1 when the buyer doesn't answer: the rider says how many times they called. The buyer is told at
    once (app and SMS) and the wait starts. The rider can only mark them absent after the wait (mark_absent)."""
    _need(order, 'picked')
    if order.rider_id != rider.id:
        raise FlowError('This is not your delivery.')
    if order.absent_reported_at:
        raise FlowError('Already reported; wait for the timer.')
    if not order.rider_at_buyer_at:
        db.session.execute(update(Order).where(Order.id == order.id, Order.rider_at_buyer_at.is_(None))
                           .values(rider_at_buyer_at=utcnow()).execution_options(synchronize_session=False))
    calls = int(calls or 0)
    if calls < 2:
        raise FlowError('Call the buyer at least twice first.')
    res = db.session.execute(update(Order).where(Order.id == order.id, Order.absent_reported_at.is_(None))
                             .values(absent_reported_at=utcnow(), absent_calls=calls)
                             .execution_options(synchronize_session=False))
    if res.rowcount != 1:
        db.session.rollback()
        raise FlowError('Already reported; wait for the timer.')
    wait = cfg.get('absent_wait_minutes')
    _log(order, rider, f'Rider at the door; buyer not answering after {calls} calls. Waiting {wait} minutes')
    notify(order.buyer, f'Your rider {rider.display_name} is at your door with {order.code} and has called you {calls} '
                        f'times. They will wait {wait} minutes. Your code is {order.delivery_otp}.',
           f'/order/{order.id}', channels=('app', 'sms'))
    db.session.commit()
    db.session.expire(order)


def absent_wait_left(order, now=None):
    """Minutes the rider must still wait, or None if the buyer hasn't been reported unreachable."""
    if not order.absent_reported_at:
        return None
    ready = order.absent_reported_at + timedelta(minutes=cfg.get('absent_wait_minutes'))
    return max(0, int(((ready - (now or utcnow())).total_seconds() + 59) // 60))


def mark_absent(order, rider, now=None):
    """Step 2: only after the wait. The buyer can still dispute it in the check window; an admin decides."""
    _need(order, 'picked')
    if order.rider_id != rider.id:
        raise FlowError('This is not your delivery.')
    left = absent_wait_left(order, now)
    if left is None:
        raise FlowError('First tell us you are at the door and how many times you called.')
    if left > 0:
        raise FlowError(f'Please wait {left} more minute{"s" if left != 1 else ""} for the buyer.')
    # Status, the not-home flag, the timeline line and the messages are saved in one commit: a crash can't
    # leave an order "delivered" without the flag.
    _delivered(order, rider, f'Buyer not reachable after {order.absent_calls} calls and a '
                             f"{cfg.get('absent_wait_minutes')}-minute wait; no refund unless an admin decides otherwise",
               commit=False, buyer_absent=True)
    notify(order.buyer, f'{order.code} was marked as not delivered because no one answered. If you were home, '
                        f'report it on the order page within {cfg.get("complaint_hours")} hours.', f'/order/{order.id}',
           channels=('app', 'sms'))
    db.session.commit()


def _delivered(order, actor, text, commit=True, from_states='picked', **fields):
    now = utcnow()
    _move(order, from_states, 'delivered', delivered_at=now,
          complaint_deadline=now + timedelta(hours=cfg.get('complaint_hours')), **fields)
    _log(order, actor, text)
    if not order.buyer_absent:
        notify(order.buyer, f'Order {order.code} delivered. How was it? Rate {order.seller.shop_name}.', f'/order/{order.id}')
    if commit:
        db.session.commit()


# 9. Check window
def goods_left(order):
    base = order.final_subtotal_paise if order.final_subtotal_paise is not None else order.subtotal_paise
    taken = sum(c.refund_paise for c in order.complaints)
    return max(min(base - taken, order.refundable_paise), 0)


def _lock(order):
    """Hold the order's row until this transaction ends (an UPDATE takes the write lock on PostgreSQL and
    SQLite alike), then read it fresh: anything that adds up refunds on it must call this first."""
    db.session.execute(update(Order).where(Order.id == order.id).values(id=Order.id)
                       .execution_options(synchronize_session=False))
    db.session.refresh(order)
    db.session.expire(order, ['complaints'])


def complain(order, buyer, kind, note, photo, requested_paise, request_key=None):
    """Report a problem. The same form sent twice (double tap, retry) files one complaint: request_key is unique."""
    key = (request_key or '').strip()[:40] or None
    if key:
        same = Complaint.query.filter_by(request_key=key).first()
        if same and same.order_id == order.id and same.buyer_id == buyer.id:
            return same
    if Complaint.query.filter(Complaint.order_id == order.id, Complaint.kind == kind,
                              Complaint.status.in_(('open', 'deciding'))).first():
        raise FlowError('You already reported this problem. We will reply on the order page.')
    _need(order, 'delivered')
    if order.buyer_id != buyer.id:
        raise FlowError('Not your order.')
    if utcnow() > order.complaint_deadline:
        raise FlowError('The check window has closed.')
    if not photo and not order.buyer_absent:
        raise FlowError('Add a photo of the problem.')
    if order.buyer_absent and not (note or '').strip():
        raise FlowError('Tell us what happened.')
    # Lock the order against a payout running at the same moment: settle() can't move it until this commits.
    _move(order, 'delivered', 'delivered', lost='This order was just paid out; the check window has closed.')
    requested = max(0, min(int(requested_paise), goods_left(order)))
    earlier = Complaint.query.filter_by(buyer_id=buyer.id).count()
    c = Complaint(order=order, buyer_id=buyer.id, kind=kind, note=(note or '')[:300], photo=photo,
                  requested_paise=requested, request_key=key)
    db.session.add(c)
    try:
        db.session.flush()
    except IntegrityError:          # the same form, sent twice at the same moment: the other one won
        db.session.rollback()
        same = Complaint.query.filter_by(request_key=key).first()
        if same and same.buyer_id == buyer.id:
            return same
        raise FlowError('Please send the report again.')
    from . import support
    ticket = support.open_ticket(buyer, f"{kind.replace('_', ' ').capitalize()} on {order.code}",
                                 note or kind.replace('_', ' '), 'order_problem', order.id, c.id)
    if order.buyer_absent:
        # The rider said no one answered; the buyer says otherwise. Never automatic: an admin reviews the calls.
        _move(order, 'delivered', 'disputed')
        _log(order, buyer, 'Buyer disputes being marked not home; an admin will review')
        notify(order.rider, f'The buyer of {order.code} says they were home. Your {money.rupees(order.delivery_fee_paise or 0)} '
                            f'fee is held until support decides, within 24 hours. Tell support your side from Help.',
               f'/support?order={order.id}', channels=('app', 'sms'))
    elif earlier == 0 and 0 < requested <= cfg.get('auto_refund_limit') * 100:
        _refund_complaint(order, c, requested, buyer, 'Refunded automatically (first small complaint)')
        ticket.status, ticket.acknowledged_at, ticket.resolved_at = 'resolved', utcnow(), utcnow()
        ticket.resolution = f'Refunded {money.rupees(requested)} automatically.'
    else:
        _move(order, 'delivered', 'disputed')
        _log(order, buyer, 'Problem reported; an admin will decide within 24 hours')
    _commit_and_refund(order)
    return c


def _refund_complaint(order, c, amount, actor, text):
    if amount:
        _refund(order, amount, 'complaint')
    c.refund_paise, c.status, c.resolved_at = amount, 'refunded' if amount else 'rejected', utcnow()
    order.refunded_paise += amount
    _log(order, actor, f'{text}: {money.rupees(amount)}' if amount else text)


def resolve(complaint, admin, refund_paise):
    order = complaint.order
    if complaint.status != 'open':
        raise FlowError('Already decided.')
    # Claim the decision, so two admins can't both refund the same complaint.
    res = db.session.execute(update(Complaint).where(Complaint.id == complaint.id, Complaint.status == 'open')
                             .values(status='deciding').execution_options(synchronize_session=False))
    if res.rowcount != 1:
        db.session.rollback()
        raise FlowError('Already decided.')
    db.session.expire(complaint)
    _lock(order)     # two complaints decided at once must not both spend the same refundable balance
    amount = max(0, min(int(refund_paise), goods_left(order)))
    _refund_complaint(order, complaint, amount, admin,
                      'Admin refunded the complaint' if amount else 'Admin rejected the complaint')
    notify(order.buyer, f'Your report on {order.code}: ' + (f'{money.rupees(amount)} refunded.' if amount else 'not refunded after review.'),
           f'/order/{order.id}')
    db.session.flush()
    db.session.expire(order, ['complaints'])
    if order.status == 'disputed' and not any(c.status in ('open', 'deciding') for c in order.complaints):
        _move(order, 'disputed', 'delivered')
        if utcnow() > order.complaint_deadline:
            settle(order, commit=False)
    from ..models import Ticket
    from . import support
    for t in Ticket.query.filter_by(complaint_id=complaint.id).all():
        if t.status != 'resolved':
            support.resolve(t, admin, f'Refunded {money.rupees(amount)}.' if amount else 'Reviewed: no refund.')
    _commit_and_refund(order)


# 10. Pay out
def settle(order, commit=True):
    _need(order, 'delivered')
    _move(order, 'delivered', 'settled', settled_at=utcnow(), lost='This order was already paid out.')
    goods = order.final_subtotal_paise if order.final_subtotal_paise is not None else order.subtotal_paise
    complaint_refunds = sum(c.refund_paise for c in order.complaints)
    s = money.split(goods, order.delivery_fee_paise, order.paid_paise,
                    order.commission_pct, order.gateway_pct, complaint_refunds, order.discount_paise or 0)
    rider_done = Payout.query.filter_by(order_id=order.id, kind='rider').first() is not None   # released early
    for kind, user_id in (('seller', order.seller_id), ('rider', order.rider_id),
                          ('platform', None), ('gateway', None)):
        if kind == 'rider' and rider_done:
            continue
        db.session.add(Payout(order_id=order.id, user_id=user_id, kind=kind, amount_paise=s[kind]))
    _log(order, None, f"Paid out: seller {money.rupees(s['seller'])}, rider {money.rupees(s['rider'])}")
    notify(order.seller, f"{money.rupees(s['seller'])} for {order.code} is on its way to your UPI.", '/sell/earnings')
    if not rider_done:
        notify(order.rider, f"{money.rupees(s['rider'])} delivery fee for {order.code} paid.", '/ride/earnings')
    if commit:
        db.session.commit()
    return s


def release_rider_fee(order, commit=True):
    """A buyer's complaint about the flowers (spoiled, short weight, wrong item...) is refunded from the goods,
    never from the delivery fee. So when the check window ends the rider is paid as usual, even while support
    is still deciding the complaint. Only a dispute about the delivery itself (the buyer says they were home)
    keeps the fee held. settle() later pays everyone else and skips the rider."""
    if order.rider_id is None or order.buyer_absent:
        return False
    _lock(order)
    if order.status != 'disputed' or order.buyer_absent or \
            Payout.query.filter_by(order_id=order.id, kind='rider').first() is not None:
        return False
    fee = order.delivery_fee_paise or 0
    db.session.add(Payout(order_id=order.id, user_id=order.rider_id, kind='rider', amount_paise=fee))
    _log(order, None, f'Rider fee {money.rupees(fee)} released: the complaint is about the flowers, not the delivery')
    notify(order.rider, f'{money.rupees(fee)} delivery fee for {order.code} paid. The buyer\'s complaint is about '
                        f'the flowers, not your delivery.', '/ride/earnings')
    if commit:
        db.session.commit()
    return True


# 11. Rate both ways
def rate(order, rater, target_role, stars, note=''):
    if order.status not in ('delivered', 'settled', 'disputed'):
        raise FlowError('You can rate once the order is delivered.')
    allowed = {
        order.buyer_id: {'seller': order.seller_id, 'rider': order.rider_id},
        order.seller_id: {'buyer': order.buyer_id},
        order.rider_id: {'buyer': order.buyer_id},
    }.get(rater.id, {})
    to_id = allowed.get(target_role)
    if not to_id:
        raise FlowError('You cannot rate that here.')
    if Rating.query.filter_by(order_id=order.id, from_id=rater.id, target_role=target_role).first():
        raise FlowError('Already rated.')
    stars = int(stars)
    if not 1 <= stars <= 5:
        raise FlowError('Choose 1 to 5 stars.')
    db.session.add(Rating(order_id=order.id, from_id=rater.id, to_id=to_id,
                          target_role=target_role, stars=stars, note=(note or '')[:200]))
    db.session.commit()


# Timers. Run on requests (no background worker on Render's free tier,
# like tcp_platform) and by `flask sweep` from a cron job.
def _try(step, *args):
    """Run one sweep step; if a user or another sweep changed the order first, skip it."""
    try:
        step(*args)
        return 1
    except FlowError:
        db.session.rollback()
        return 0


def sweep(now=None):
    now = now or utcnow()
    done = 0
    accept_by = now - timedelta(minutes=cfg.get('accept_minutes'))
    from . import windows
    for o in Order.query.filter(Order.status == 'placed', Order.paid_at < accept_by).all():
        if windows.accept_by(o, cfg.get('accept_minutes')) > now:
            continue                       # a window order booked ahead: the grower has until 3 hours before
        done += _try(cancel, o, None, 'Seller did not answer in time')
    rider_by = now - timedelta(minutes=cfg.get('rider_minutes'))
    for o in Order.query.filter(Order.status == 'ready', Order.ready_at < rider_by).all():
        done += _try(cancel, o, None, 'No rider was free')
    stale = now - timedelta(minutes=cfg.get('pay_minutes'))   # unpaid orders give their held stock back
    stale_sub = now - timedelta(hours=3)   # daily-flower orders: until about 9 pm to pay
    for o in Order.query.filter(Order.status == 'pending_payment', Order.created_at < stale).all():
        if o.subscription_id and o.created_at >= stale_sub:
            continue
        done += _try(cancel, o, None, 'Payment not completed')
    from .subscriptions import make_due
    done += make_due(now)
    done += tell_riders_due(now)
    for o in Order.query.filter(Order.status == 'delivered', Order.complaint_deadline < now).all():
        done += _try(settle, o)
    rider_paid = Payout.query.filter(Payout.order_id == Order.id, Payout.kind == 'rider').exists()
    for o in Order.query.filter(Order.status == 'disputed', Order.complaint_deadline < now,
                                Order.buyer_absent.isnot(True), Order.rider_id.isnot(None), ~rider_paid).all():
        done += 1 if release_rider_fee(o) else 0
    done += refunds.process(now=now)       # retries refunds that couldn't go out at once
    from .support import escalate_overdue
    done += escalate_overdue(now)          # support requests past their 48-hour or one-month deadline
    from .ratelimit import forget_old
    forget_old(now)
    from . import retention
    retention.run(now)                     # the deletion periods the privacy page promises
    from . import demand, markdowns
    done += markdowns.run(now)             # growers' evening price drops, and last night's ending
    demand.forget_old(now)
    db.session.commit()
    from .gateway_events import retry_unfinished
    done += retry_unfinished(now)          # webhook events that failed or were cut off by a crash
    return done


@sa_event.listens_for(Session, 'before_commit')
def _log_status_changes_nobody_described(session):
    """Every status change ends up in the order's history with from/to, even when no timeline line was written."""
    for obj in list(session.identity_map.values()):
        if isinstance(obj, Order) and '_moved' in obj.__dict__:
            _record_unlogged_move(obj)
