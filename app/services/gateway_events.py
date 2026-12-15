"""Gateway webhook events, processed so that none is lost.

An event is saved with its signed body as 'received', then claimed ('processing'), handled, and marked
'processed' in the same transaction as the order changes it causes. Only a 'processed' event counts as a
duplicate. An event that failed, or was left 'processing' by a crash, is handled again: by Razorpay's own
retry, or by the sweep (retry_unfinished), from the saved body.
"""
import json
import logging
from datetime import timedelta

from sqlalchemy import or_, update
from sqlalchemy.exc import IntegrityError

from ..models import Event, Order, PaymentEvent, db, utcnow
from . import money
from . import orders as flow
from . import refunds

log = logging.getLogger(__name__)
STUCK_AFTER = timedelta(minutes=5)
MAX_ATTEMPTS = 10


def record(event_id, kind, raw):
    """Save the event if new. Returns it."""
    ev = PaymentEvent.query.filter_by(provider_event_id=event_id).first()
    if ev:
        return ev
    ev = PaymentEvent(provider_event_id=event_id, kind=kind[:40], payload=raw.decode('utf-8', 'replace'))
    db.session.add(ev)
    try:
        db.session.commit()
    except IntegrityError:              # the same event arriving twice at once
        db.session.rollback()
        ev = PaymentEvent.query.filter_by(provider_event_id=event_id).one()
    return ev


def _claim(ev_id, now):
    res = db.session.execute(update(PaymentEvent).where(PaymentEvent.id == ev_id, or_(
        PaymentEvent.status.in_(('received', 'failed')),
        (PaymentEvent.status == 'processing') & (PaymentEvent.updated_at < now - STUCK_AFTER)))
        .values(status='processing', attempts=PaymentEvent.attempts + 1, updated_at=now)
        .execution_options(synchronize_session=False))
    db.session.commit()
    return res.rowcount == 1


def process(ev_id, now=None):
    """Returns 'processed', 'duplicate', 'busy' (another worker has it) or 'failed'."""
    now = now or utcnow()
    ev = db.session.get(PaymentEvent, ev_id)
    if ev.status == 'processed':
        return 'duplicate'
    if not _claim(ev_id, now):
        return 'busy'
    try:
        data = json.loads(ev.payload)
        order, note = _handle(data.get('event', ''), data.get('payload', {}))
        db.session.flush()
        ev = db.session.get(PaymentEvent, ev_id)
        ev.status, ev.updated_at = 'processed', utcnow()
        ev.order_id, ev.note = (order.id if order else None), (note or '')[:200]
        db.session.commit()
        return 'processed'
    except Exception as e:
        db.session.rollback()
        log.exception('gateway event %s failed', ev_id)
        ev = db.session.get(PaymentEvent, ev_id)
        ev.status, ev.note, ev.updated_at = 'failed', f'{type(e).__name__}: {e}'[:200], utcnow()
        db.session.commit()
        return 'failed'


def retry_unfinished(now=None):
    now = now or utcnow()
    rows = PaymentEvent.query.filter(PaymentEvent.attempts < MAX_ATTEMPTS, or_(
        PaymentEvent.status.in_(('received', 'failed')),
        (PaymentEvent.status == 'processing') & (PaymentEvent.updated_at < now - STUCK_AFTER))).limit(50).all()
    return sum(process(ev.id, now) == 'processed' for ev in rows)


def _exception(kind, detail, order=None, payment_id=None, refund_id=None, amount=None):
    """A payment problem for a person to resolve at /admin/money. One row per problem, however often the
    gateway repeats the webhook."""
    from ..models import PaymentException
    key = f'{kind}:{payment_id or ""}:{refund_id or ""}'[:100]
    if PaymentException.query.filter_by(dedupe_key=key).first():
        return
    db.session.add(PaymentException(kind=kind, detail=detail[:300], order_id=order.id if order else None,
                                    gateway_payment_id=payment_id, gateway_refund_id=refund_id,
                                    amount_paise=amount, dedupe_key=key))
    from .notify import notify
    from ..models import User
    for staff in User.query.filter_by(is_admin=True).all():
        if staff.can('refunds'):
            notify(staff, f'Payment problem: {detail[:120]}', '/admin/money')


def _handle(kind, payload):
    if kind == 'payment.captured':
        p = payload['payment']['entity']
        order = Order.query.filter_by(gateway_order_id=p.get('order_id')).first()
        amount = int(p.get('amount', 0))
        if order is None:
            # Money arrived for an order we don't know: nobody gets flowers for it. Refund it by hand.
            _exception('unknown_order', f"Payment {p['id']} of {money.rupees(amount)} is for gateway order "
                                        f"{p.get('order_id')}, which isn't in Greeni", payment_id=p['id'], amount=amount)
            return None, 'payment exception'
        if amount != order.paid_paise or p.get('currency', 'INR') != 'INR':
            # Can't happen through Checkout (the amount is fixed on the gateway order); never place it if it does.
            what = 'currency_mismatch' if p.get('currency', 'INR') != 'INR' else 'amount_mismatch'
            _exception(what, f"Payment {p['id']} on {order.code} was {p.get('currency', 'INR')} {amount / 100:.2f}, "
                             f"expected INR {order.paid_paise / 100:.2f}", order, p['id'], amount=amount)
            db.session.add(Event(order_id=order.id, text=f"Payment {p['id']} did not match this order: see Money"))
            return order, 'payment exception'
        fee = p.get('fee')
        return order, flow.take_gateway_payment(order, p['id'], int(fee) if fee is not None else None)
    if kind in ('refund.processed', 'refund.failed'):
        r = payload['refund']['entity']
        key = (r.get('notes') or {}).get('greeni_refund')
        ledger = refunds.gateway_update(r['id'], 'processed' if kind == 'refund.processed' else 'failed', key)
        order = ledger.order if ledger else Order.query.filter_by(payment_ref=r.get('payment_id')).first()
        if ledger is None:
            # A refund Greeni has no record of (made in the dashboard, or by another system): check it.
            _exception('refund_unmatched', f"Refund {r['id']} of {money.rupees(int(r['amount']))} on payment "
                                           f"{r.get('payment_id')} ({kind}) has no matching Greeni refund",
                       order, r.get('payment_id'), r['id'], int(r['amount']))
        if order is None:
            return None, 'payment exception'
        if kind == 'refund.failed':
            text = f"Refund {r['id']} of {money.rupees(int(r['amount']))} FAILED in Razorpay: refund the buyer by hand"
        else:
            text = f"Refund of {money.rupees(int(r['amount']))} reached the buyer's bank"
        db.session.add(Event(order_id=order.id, text=text))
        return order, kind
    return None, 'ignored'
