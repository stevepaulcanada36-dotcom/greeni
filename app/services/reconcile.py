"""Money reconciliation: what Greeni owes growers and riders, what was actually sent, refunds and their state,
and the gateway's real fees against what the order split expected. A payout is only 'paid' when a staff member
records the UPI reference; a failed one stays visible until it is paid."""
import csv
import io
from datetime import datetime, time, timedelta

from sqlalchemy import func

from ..models import Order, Payout, Refund, User, db, utcnow
from . import audit

IST = timedelta(hours=5, minutes=30)


class ReconcileError(Exception):
    pass


def owed():
    """Pending and failed grower and rider payouts, grouped by person: [(user, [payouts], total)]."""
    rows = Payout.query.filter(Payout.kind.in_(('seller', 'rider')), Payout.status.in_(('pending', 'failed')),
                               Payout.amount_paise > 0).order_by(Payout.user_id, Payout.id).all()
    out = {}
    for p in rows:
        out.setdefault(p.user_id, []).append(p)
    return [(db.session.get(User, uid), ps, sum(p.amount_paise for p in ps)) for uid, ps in out.items()]


def mark_paid(payout_ids, staff, reference, sent_paise):
    """One UPI transfer can cover several payouts to the same person."""
    payouts = Payout.query.filter(Payout.id.in_(payout_ids)).all()
    if not payouts or len({p.user_id for p in payouts}) != 1:
        raise ReconcileError('Choose payouts for one person.')
    if any(p.status == 'paid' for p in payouts):
        raise ReconcileError('Some of these are already paid.')
    reference = (reference or '').strip()
    if len(reference) < 6:
        raise ReconcileError('Enter the UPI transaction reference from your bank app.')
    owed_total = sum(p.amount_paise for p in payouts)
    if sent_paise != owed_total:
        raise ReconcileError(f'You sent {sent_paise / 100:.2f} but {owed_total / 100:.2f} is owed. '
                             'Send the exact amount, or pay the payouts separately.')
    now = utcnow()
    for p in payouts:
        before = {'status': p.status}
        p.status, p.sent_paise, p.reference, p.paid_at, p.paid_by = 'paid', p.amount_paise, reference[:60], now, staff.id
        audit.log(staff, 'payout_paid', p, before, {'status': 'paid', 'reference': p.reference, 'sent_paise': p.sent_paise})


def mark_failed(payout_ids, staff, note):
    if not (note or '').strip():
        raise ReconcileError('Say what went wrong.')
    for p in Payout.query.filter(Payout.id.in_(payout_ids), Payout.status != 'paid').all():
        p.status, p.note = 'failed', note.strip()[:200]
        audit.log(staff, 'payout_failed', p, None, None, note)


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
        w.writerow([o.paid_at, 'payment', o.code, o.buyer.phone[-4:], f'{o.paid_paise / 100:.2f}', o.status, o.payment_ref])
    for r in Refund.query.filter(Refund.created_at >= a, Refund.created_at < b).order_by(Refund.id):
        w.writerow([r.created_at, 'refund', r.order.code, '', f'{-r.amount_paise / 100:.2f}', r.status, r.gateway_refund_id or r.key])
    for p in Payout.query.filter(Payout.paid_at >= a, Payout.paid_at < b).order_by(Payout.id):
        w.writerow([p.paid_at, f'payout_{p.kind}', f'GR{p.order_id:05d}', db.session.get(User, p.user_id).phone[-4:],
                    f'{-(p.sent_paise or 0) / 100:.2f}', p.status, p.reference])
    return out.getvalue()
