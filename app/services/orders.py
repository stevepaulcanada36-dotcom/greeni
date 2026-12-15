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

from sqlalchemy import update
from sqlalchemy.exc import IntegrityError

from ..areas import area_name, distance_km
from ..models import Complaint, Event, Listing, Order, OrderItem, Payout, Rating, db, utcnow
from . import money, payments, strategies
from .notify import notify
from . import settings as cfg

ACTIVE = ('placed', 'accepted', 'ready', 'rider', 'picked')
LABELS = {
    'pending_payment': 'Waiting for payment',
    'placed': 'Waiting for the seller',
    'accepted': 'Seller is packing',
    'ready': 'Finding a rider',
    'rider': 'Rider on the way to the seller',
    'picked': 'Out for delivery',
    'delivered': 'Delivered',
    'disputed': 'Problem reported',
    'settled': 'Completed',
    'cancelled': 'Cancelled',
}
STEPS = ['placed', 'accepted', 'ready', 'rider', 'picked', 'delivered', 'settled']


class FlowError(Exception):
    """A step that is not allowed now; the message is shown to the user."""


def _log(order, actor, text):
    db.session.add(Event(order=order, actor_id=actor.id if actor else None, text=text))


def _need(order, *states):
    if order.status not in states:
        raise FlowError(f'This order is {LABELS.get(order.status, order.status).lower()}.')


def _move(order, from_states, to, lost='This order was just updated. Refresh and try again.', clash=None, **fields):
    """Change the status only if it is still one of from_states, checked by the database itself.
    Call it before changing anything else on the order: on failure the whole transaction is rolled back.
    clash is the message when a database rule refuses the change (a rider already on another job)."""
    if isinstance(from_states, str):
        from_states = (from_states,)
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


def _take_stock(listing, qty):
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
    db.session.expire(listing)


# 2. Browse and order
def create(buyer, lines, slot, drop_area, address_note, min_paise=None, promo_code=None):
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
    order = Order(buyer=buyer, seller=seller, slot=slot if slot in ('now', 'morning') else 'now',
                  drop_area=drop_area, address_note=(address_note or '').strip()[:200],
                  commission_pct=cfg.get('commission_pct'), gateway_pct=cfg.get('gateway_pct'),
                  delivery_fee_paise=strategies.delivery_fee_paise(seller.area_key, drop_area))
    total = 0
    for listing, qty, extra in lines:
        if not listing.is_live:
            raise FlowError(f'{listing.item} is sold out.')
        if qty <= 0 or qty > listing.qty_available:
            raise FlowError(f'Only {listing.qty_available:g} {listing.unit} of {listing.item} left.')
        price, name = listing.price_paise, listing.item
        if extra and listing.extra_name:
            price += listing.extra_paise or 0
            name = f'{listing.item} · {listing.extra_name}'[:60]
        total += round(price * qty)
        order.items.append(OrderItem(listing=listing, item=name, unit=listing.unit, price_paise=price, qty=qty))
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
    for listing, qty, _ in lines:          # held while the buyer pays; cancel() gives it back
        _take_stock(listing, qty)
    _log(order, buyer, 'Order created')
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
    notify(order.seller, f"New order {order.code} from {buyer.display_name}. Accept within {cfg.get('accept_minutes')} minutes.",
           '/sell/orders', channels=('app', 'sms'))
    db.session.commit()


def _refund(order, amount, reason):
    """Refund through the gateway; if it fails, undo this whole step so nothing says 'refunded' falsely."""
    try:
        return payments.provider().refund(order, amount, reason)
    except payments.PaymentError:
        db.session.rollback()
        raise FlowError("The refund couldn't be sent just now. Nothing was changed; please try again.")


def take_gateway_payment(order, payment_id):
    """A captured gateway payment for this order arrived (from Checkout or a webhook, in either order).
    Places the order if it is still waiting; if it was cancelled meanwhile (the payment window ran out),
    gives the money straight back. Safe to call twice for the same payment."""
    if order.status == 'pending_payment':
        try:
            confirm_payment(order, order.buyer, payment_ref=payment_id)
            return 'placed'
        except FlowError:
            db.session.rollback()
            db.session.refresh(order)
    if order.payment_ref == payment_id:
        return 'already'
    try:
        payments.provider().refund_payment(payment_id, order.paid_paise, f'{order.code} was already {order.status}')
    except payments.PaymentError:
        db.session.rollback()
        _log(order, None, f'Late payment {payment_id} could not be refunded automatically: refund it by hand')
        db.session.commit()
        return 'refund_failed'
    _log(order, None, f'Payment {payment_id} came after the order was {order.status}; '
                      f'{money.rupees(order.paid_paise)} refunded in full')
    notify(order.buyer, f'Your payment for {order.code} came after the order closed, so '
                        f'{money.rupees(order.paid_paise)} is being refunded.', f'/order/{order.id}')
    db.session.commit()
    return 'refunded'


def _restock(order):
    for it in order.items:
        if it.listing_id:
            db.session.execute(update(Listing).where(Listing.id == it.listing_id)
                               .values(qty_available=Listing.qty_available + it.qty)
                               .execution_options(synchronize_session=False))
            if it.listing:
                db.session.expire(it.listing)


def cancel(order, actor, reason):
    """Full refund of what was paid. Only before pickup. Held or sold stock goes back on sale."""
    _need(order, 'pending_payment', *ACTIVE[:-1])
    was = order.status
    _move(order, was, 'cancelled', cancelled_at=utcnow(), cancel_reason=reason)
    _restock(order)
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
    db.session.commit()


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
    notify(order.buyer, f'{seller.display_name} accepted your order and is packing it.', f'/order/{order.id}')
    db.session.commit()


def decline(order, seller):
    cancel(order, seller, 'Seller could not take the order')


def mark_ready(order, seller):
    _need(order, 'accepted')
    _move(order, 'accepted', 'ready', ready_at=utcnow())
    _log(order, seller, 'Packed and ready; looking for a rider')
    for r in strategies.match_riders(order):
        notify(r, f'New job near you: earn {money.rupees(order.delivery_fee_paise)}.', '/ride/')
    db.session.commit()


# 6. Rider accepts
def rider_busy(rider):
    return Order.query.filter(Order.rider_id == rider.id, Order.status.in_(('rider', 'picked'))).first()


def rider_accept(order, rider):
    _need(order, 'ready')
    if not rider.is_rider or not rider.rider_online:
        raise FlowError('Go online as a rider first.')
    if rider.id in (order.buyer_id, order.seller_id):
        raise FlowError("You can't deliver your own order.")
    if rider_busy(rider):
        raise FlowError('Finish your current delivery first.')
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
    if (code or '').strip() != order.pickup_otp:
        raise FlowError("Pickup code doesn't match. Ask the seller for the code in their app.")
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
    db.session.commit()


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
    if (otp or '').strip() != order.delivery_otp:
        raise FlowError("That code doesn't match. Ask the buyer for the 4-digit code in their app.")
    _delivered(order, rider, 'Delivered; code confirmed')


def mark_absent(order, rider):
    _need(order, 'picked')
    if order.rider_id != rider.id:
        raise FlowError('This is not your delivery.')
    _delivered(order, rider, 'Buyer not reachable after calls and a 10-minute wait; no refund')
    order.buyer_absent = True
    db.session.commit()


def _delivered(order, actor, text):
    now = utcnow()
    _move(order, 'picked', 'delivered', delivered_at=now,
          complaint_deadline=now + timedelta(hours=cfg.get('complaint_hours')))
    _log(order, actor, text)
    notify(order.buyer, f'Order {order.code} delivered. How was it? Rate {order.seller.display_name}.', f'/order/{order.id}')
    db.session.commit()


# 9. Check window
def goods_left(order):
    base = order.final_subtotal_paise if order.final_subtotal_paise is not None else order.subtotal_paise
    taken = sum(c.refund_paise for c in order.complaints)
    return max(min(base - taken, order.refundable_paise), 0)


def complain(order, buyer, kind, note, photo, requested_paise):
    _need(order, 'delivered')
    if order.buyer_id != buyer.id:
        raise FlowError('Not your order.')
    if order.buyer_absent:
        raise FlowError('You were marked not home for this delivery.')
    if utcnow() > order.complaint_deadline:
        raise FlowError('The check window has closed.')
    if not photo:
        raise FlowError('Add a photo of the problem.')
    # Lock the order against a payout running at the same moment: settle() can't move it until this commits.
    _move(order, 'delivered', 'delivered', lost='This order was just paid out; the check window has closed.')
    requested = max(0, min(int(requested_paise), goods_left(order)))
    earlier = Complaint.query.filter_by(buyer_id=buyer.id).count()
    c = Complaint(order=order, buyer_id=buyer.id, kind=kind, note=(note or '')[:300], photo=photo,
                  requested_paise=requested)
    db.session.add(c)
    if earlier == 0 and 0 < requested <= cfg.get('auto_refund_limit') * 100:
        _refund_complaint(order, c, requested, buyer, 'Refunded automatically (first small complaint)')
    else:
        _move(order, 'delivered', 'disputed')
        _log(order, buyer, 'Problem reported; an admin will decide within 24 hours')
    db.session.commit()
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
    db.session.commit()


# 10. Pay out
def settle(order, commit=True):
    _need(order, 'delivered')
    _move(order, 'delivered', 'settled', settled_at=utcnow(), lost='This order was already paid out.')
    goods = order.final_subtotal_paise if order.final_subtotal_paise is not None else order.subtotal_paise
    complaint_refunds = sum(c.refund_paise for c in order.complaints)
    s = money.split(goods, order.delivery_fee_paise, order.paid_paise,
                    order.commission_pct, order.gateway_pct, complaint_refunds, order.discount_paise or 0)
    for kind, user_id in (('seller', order.seller_id), ('rider', order.rider_id),
                          ('platform', None), ('gateway', None)):
        db.session.add(Payout(order_id=order.id, user_id=user_id, kind=kind, amount_paise=s[kind]))
    _log(order, None, f"Paid out: seller {money.rupees(s['seller'])}, rider {money.rupees(s['rider'])}")
    notify(order.seller, f"{money.rupees(s['seller'])} for {order.code} is on its way to your UPI.", '/sell/earnings')
    notify(order.rider, f"{money.rupees(s['rider'])} delivery fee for {order.code} paid.", '/ride/earnings')
    if commit:
        db.session.commit()
    return s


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
    for o in Order.query.filter(Order.status == 'placed', Order.paid_at < accept_by).all():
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
    for o in Order.query.filter(Order.status == 'delivered', Order.complaint_deadline < now).all():
        done += _try(settle, o)
    return done
