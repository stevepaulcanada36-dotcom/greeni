"""Money reconciliation: what Greeni owes growers and riders, what was actually sent, refunds and their state,
and the gateway's real fees against what the order split expected. A payout is only 'paid' when a staff member
records the UPI reference; a failed one stays visible until it is paid."""
import csv
import io
from datetime import datetime, time, timedelta

from sqlalchemy import func, update

from ..models import Order, Payout, Refund, User, db, utcnow
from . import audit

IST = timedelta(hours=5, minutes=30)


class ReconcileError(Exception):
    pass


def owed():
    """Grower and rider payouts not yet in a transfer, grouped by person: [(user, [payouts], total)]."""
    rows = Payout.query.filter(Payout.kind.in_(('seller', 'rider')), Payout.status.in_(('pending', 'failed')),
                               Payout.batch_id.is_(None), Payout.amount_paise > 0).order_by(Payout.user_id, Payout.id).all()
    out = {}
    for p in rows:
        out.setdefault(p.user_id, []).append(p)
    return [(db.session.get(User, uid), ps, sum(p.amount_paise for p in ps)) for uid, ps in out.items()]


def sending():
    from ..models import PayoutBatch
    return PayoutBatch.query.filter_by(status='sending').order_by(PayoutBatch.id).all()


def start_batch(payout_ids, staff):
    """Step 1, before opening the bank app: claim these payouts for one transfer. If another staff member
    has already started paying any of them, nothing is claimed."""
    from ..models import PayoutBatch
    ids = sorted(set(int(i) for i in payout_ids))
    payouts = Payout.query.filter(Payout.id.in_(ids)).all()
    if not payouts or len(payouts) != len(ids) or len({p.user_id for p in payouts}) != 1 \
            or any(p.kind not in ('seller', 'rider') for p in payouts):
        raise ReconcileError('Choose payouts for one person.')
    person = db.session.get(User, payouts[0].user_id)
    if not person.upi_id:
        raise ReconcileError(f'{person.display_name} has no UPI ID.')
    batch = PayoutBatch(user_id=person.id, amount_paise=sum(p.amount_paise for p in payouts),
                        upi_id=person.upi_id, started_by=staff.id)
    db.session.add(batch)
    db.session.flush()
    claimed = db.session.execute(update(Payout).where(
        Payout.id.in_(ids), Payout.batch_id.is_(None), Payout.status.in_(('pending', 'failed')))
        .values(batch_id=batch.id, status='sending').execution_options(synchronize_session=False)).rowcount
    if claimed != len(ids):
        db.session.rollback()
        raise ReconcileError('Someone else has started paying some of these. Refresh the page.')
    for p in payouts:
        db.session.expire(p)        # the UPDATE above changed them in the database
    audit.log(staff, 'payout_started', batch, None, {'payouts': ids, 'amount_paise': batch.amount_paise,
                                                     'upi_id': batch.upi_id})
    return batch


def _finish(batch, staff, to):
    from ..models import PayoutBatch
    won = db.session.execute(update(PayoutBatch).where(PayoutBatch.id == batch.id, PayoutBatch.status == 'sending')
                             .values(status=to, confirmed_by=staff.id, finished_at=utcnow())
                             .execution_options(synchronize_session=False)).rowcount
    if won != 1:
        db.session.rollback()
        raise ReconcileError('This transfer was already finished by someone else.')
    db.session.refresh(batch)
    return Payout.query.filter_by(batch_id=batch.id).all()


def confirm_batch(batch, staff, reference, sent_paise):
    """Step 2, after the bank app shows success: record the reference."""
    reference = (reference or '').strip()
    if len(reference) < 6:
        raise ReconcileError('Enter the UPI transaction reference from your bank app.')
    if sent_paise != batch.amount_paise:
        raise ReconcileError(f'You sent {sent_paise / 100:.2f} but this transfer is {batch.amount_paise / 100:.2f}. '
                             'If the amount differs, mark it failed and start again.')
    now = utcnow()
    for p in _finish(batch, staff, 'paid'):
        p.status, p.sent_paise, p.reference, p.paid_at, p.paid_by = 'paid', p.amount_paise, reference[:60], now, staff.id
    batch.reference = reference[:60]
    audit.log(staff, 'payout_paid', batch, {'status': 'sending'}, {'status': 'paid', 'reference': batch.reference})


def fail_batch(batch, staff, note, sent=False):
    """sent=True: the bank app showed an error but money may have left. Nothing is released: the transfer stays
    reserved under "Being sent now" with the note, until staff check the bank and record it as paid (with the
    reference) or as not sent. Only "not sent" (sent=False) makes the payouts owed again, so a transfer that
    actually went through can't be paid a second time."""
    note = (note or '').strip()
    if not note:
        raise ReconcileError('Say what happened.')
    if sent:
        if batch.status != 'sending':
            raise ReconcileError('This transfer is already finished.')
        batch.note = ('Check the bank: ' + note)[:200]
        audit.log(staff, 'payout_uncertain', batch, {'status': 'sending'}, {'status': 'sending'}, note)
        return
    for p in _finish(batch, staff, 'cancelled'):
        p.batch_id, p.status, p.note = None, 'failed' if sent else 'pending', note[:200]
    batch.note = note[:200]
    audit.log(staff, 'payout_failed' if sent else 'payout_cancelled', batch, {'status': 'sending'},
              {'status': batch.status}, note)


def fee_gaps(limit=100):
    """Orders whose actual gateway fee differs from the fee the split set aside."""
    rows = db.session.query(Order, Payout.amount_paise).join(Payout, (Payout.order_id == Order.id) & (Payout.kind == 'gateway')) \
        .filter(Order.gateway_fee_paise.isnot(None)).order_by(Order.id.desc()).limit(limit).all()
    return [(o, expected, o.gateway_fee_paise - expected) for o, expected in rows if o.gateway_fee_paise != expected]


def day_bounds(day):
    start = datetime.combine(day, time()) - IST
    return start, start + timedelta(days=1)


def daily(day):
    """Totals for one India day, to compare with the Razorpay settlement report and the bank statement."""
    a, b = day_bounds(day)
    collected = db.session.query(func.coalesce(func.sum(Order.subtotal_paise + Order.delivery_fee_paise
                                                        - func.coalesce(Order.discount_paise, 0)), 0)) \
        .filter(Order.paid_at >= a, Order.paid_at < b).scalar()
    fees = db.session.query(func.coalesce(func.sum(Order.gateway_fee_paise), 0)).filter(
        Order.paid_at >= a, Order.paid_at < b).scalar()
    refunded = db.session.query(func.coalesce(func.sum(Refund.amount_paise), 0)).filter(
        Refund.created_at >= a, Refund.created_at < b, Refund.status.in_(('sent', 'processed'))).scalar()
    refunds_open = Refund.query.filter(Refund.created_at >= a, Refund.created_at < b,
                                       Refund.status.in_(('pending', 'sending', 'failed'))).count()
    paid_out = db.session.query(func.coalesce(func.sum(Payout.sent_paise), 0)).filter(
        Payout.paid_at >= a, Payout.paid_at < b).scalar()
    return {'collected': collected, 'gateway_fees': fees, 'refunded': refunded, 'refunds_open': refunds_open,
            'paid_out': paid_out, 'orders': Order.query.filter(Order.paid_at >= a, Order.paid_at < b).count()}


def csv_for(day):
    """Every money movement of the day, one row each."""
    a, b = day_bounds(day)
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(['time_utc', 'type', 'order', 'person', 'amount_rupees', 'status', 'reference'])
    for o in Order.query.filter(Order.paid_at >= a, Order.paid_at < b).order_by(Order.paid_at):
        w.writerow([o.paid_at, 'payment', o.code, (o.buyer.phone or '')[-4:], f'{o.paid_paise / 100:.2f}', o.status, o.payment_ref])
    for r in Refund.query.filter(Refund.created_at >= a, Refund.created_at < b).order_by(Refund.id):
        w.writerow([r.created_at, 'refund', r.order.code, '', f'{-r.amount_paise / 100:.2f}', r.status, r.gateway_refund_id or r.key])
    for p in Payout.query.filter(Payout.paid_at >= a, Payout.paid_at < b).order_by(Payout.id):
        w.writerow([p.paid_at, f'payout_{p.kind}', f'GR{p.order_id:05d}', (db.session.get(User, p.user_id).phone or '')[-4:],
                    f'{-(p.sent_paise or 0) / 100:.2f}', p.status, p.reference])
    return out.getvalue()
