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


def _handle(kind, payload):
    if kind == 'payment.captured':
        p = payload['payment']['entity']
        order = Order.query.filter_by(gateway_order_id=p.get('order_id')).first()
        if order is None:
            return None, f"no order for {p.get('order_id')}"
        if int(p['amount']) != order.paid_paise:
            # Can't happen through Checkout (the amount is fixed on the gateway order); never place it if it does.
            db.session.add(Event(order_id=order.id, text=f"Payment {p['id']} was for {money.rupees(int(p['amount']))}, "
                                                          f"not {money.rupees(order.paid_paise)}: check it in Razorpay"))
            return order, 'amount mismatch'
        fee = p.get('fee')
        return order, flow.take_gateway_payment(order, p['id'], int(fee) if fee is not None else None)
    if kind in ('refund.processed', 'refund.failed'):
        r = payload['refund']['entity']
        ledger = refunds.gateway_update(r['id'], 'processed' if kind == 'refund.processed' else 'failed')
        order = ledger.order if ledger else Order.query.filter_by(payment_ref=r.get('payment_id')).first()
        if order is None:
            return None, 'refund for an unknown payment'
        if kind == 'refund.failed':
            text = f"Refund {r['id']} of {money.rupees(int(r['amount']))} FAILED in Razorpay: refund the buyer by hand"
        else:
            text = f"Refund of {money.rupees(int(r['amount']))} reached the buyer's bank"
        db.session.add(Event(order_id=order.id, text=text))
        return order, kind
    return None, 'ignored'
