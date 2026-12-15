"""Refund ledger and sender (an outbox).

queue() writes a Refund row inside the same transaction as the order change that owes it, so a refund is
never promised without a record, and never recorded for an order change that was rolled back.
process() sends queued refunds to the gateway after that transaction commits; the sweep retries what is left.

Timeouts: a timeout doesn't mean the gateway did nothing. Before sending again, process() asks the gateway
for the payment's refunds and looks for our key in their notes; if one is there, it is recorded instead of
sending a second refund.
"""
import logging
import uuid
from datetime import timedelta

from sqlalchemy import or_, update

from ..models import Event, Refund, User, db, utcnow
from . import money, payments
from .notify import notify

log = logging.getLogger(__name__)
MAX_ATTEMPTS = 6
STUCK_AFTER = timedelta(minutes=10)    # a 'sending' row this old means the process died mid-send


def queue(order, amount_paise, reason, payment_id=None):
    if amount_paise <= 0:
        return None
    r = Refund(key='gr_' + uuid.uuid4().hex[:20], order_id=order.id, payment_id=payment_id or order.payment_ref,
               amount_paise=amount_paise, reason=reason[:120])
    db.session.add(r)
    return r


def _claim(refund_id, now):
    """Take one refund to send; only one process can hold it."""
    res = db.session.execute(
        update(Refund).where(Refund.id == refund_id, or_(
            Refund.status == 'pending',
            (Refund.status == 'sending') & (Refund.updated_at < now - STUCK_AFTER)))
        .values(status='sending', attempts=Refund.attempts + 1, updated_at=now)
        .execution_options(synchronize_session=False))
    db.session.commit()
    return res.rowcount == 1


def _send(r):
    gateway = payments.provider()
    if not r.payment_id or r.payment_id.startswith('sim_') or gateway.is_test:
        return gateway.refund_payment(r.payment_id, r.amount_paise, r.reason) if gateway.is_test else None
    found = gateway.find_refund(r.payment_id, r.key)       # sent before, answer lost?
    return found or gateway.refund_payment(r.payment_id, r.amount_paise, r.reason, key=r.key)


def process(order_id=None, now=None, limit=50):
    """Send what is waiting. Returns how many refunds were sent."""
    now = now or utcnow()
    q = Refund.query.filter(or_(Refund.status == 'pending',
                                (Refund.status == 'sending') & (Refund.updated_at < now - STUCK_AFTER)))
    if order_id:
        q = q.filter(Refund.order_id == order_id)
    sent = 0
    for rid in [r.id for r in q.order_by(Refund.id).limit(limit).all()]:
        if not _claim(rid, now):
            continue
        r = db.session.get(Refund, rid)
        try:
            gid = _send(r)
            r.status, r.gateway_refund_id, r.error = 'sent', gid, None
            if gid is None:
                r.error = 'no gateway payment to refund'
                r.status = 'failed'
            sent += 1
        except payments.PaymentError as e:
            r.error = str(e)[:200]
            r.status = 'failed' if r.attempts >= MAX_ATTEMPTS else 'pending'
            log.warning('Refund %s attempt %s failed: %s', r.key, r.attempts, e)
        r.updated_at = utcnow()
        if r.status == 'failed':
            _alert(r)
        db.session.commit()
    return sent


def _alert(r):
    text = f'Refund {r.key} of {money.rupees(r.amount_paise)} FAILED ({r.error}): refund the buyer by hand'
    db.session.add(Event(order_id=r.order_id, text=text[:240]))
    for admin in User.query.filter_by(is_admin=True).all():
        notify(admin, f'Refund failed on order {r.order.code}. Check Money > Refunds.', '/admin/money')


def gateway_update(gateway_refund_id, status, key=None):
    """From the refund.processed / refund.failed webhooks. Matched by the gateway's refund id, or by our key in
    the refund's notes when the webhook beats us to saving that id (the answer to our request was slow or lost)."""
    r = Refund.query.filter_by(gateway_refund_id=gateway_refund_id).first()
    if r is None and key:
        r = Refund.query.filter_by(key=key).first()
        if r is not None:
            r.gateway_refund_id = gateway_refund_id
    if r is None:
        return None
    r.status, r.updated_at = ('processed' if status == 'processed' else 'failed'), utcnow()
    if r.status == 'failed':
        r.error = 'the gateway reported the refund failed'
        _alert(r)
    return r


def retry(refund, admin):
    """Admin: send a failed refund again (it is looked up first, so it is never doubled)."""
    if refund.status != 'failed':
        return False
    refund.status, refund.attempts, refund.error, refund.updated_at = 'pending', 0, None, utcnow()
    db.session.add(Event(order_id=refund.order_id, actor_id=admin.id, text=f'Refund {refund.key} sent again by admin'))
    db.session.commit()
    process(order_id=refund.order_id)
    return True


def mark_done_by_hand(refund, admin, reference):
    refund.status, refund.gateway_refund_id, refund.updated_at = 'processed', ('manual:' + reference)[:60], utcnow()
    db.session.add(Event(order_id=refund.order_id, actor_id=admin.id,
                         text=f'Refund {refund.key} paid by hand, reference {reference}'[:240]))
    db.session.commit()
