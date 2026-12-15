"""Gateway webhooks. Razorpay signs each delivery with the webhook secret; anything unsigned is refused.

Each event is recorded once (PaymentEvent, unique on Razorpay's event id) before it is acted on. If acting
fails, the record is removed and we answer 500, so Razorpay delivers it again later.
Set up in the Razorpay dashboard: Webhooks > Add, URL https://<your-app>/webhooks/razorpay, the same secret as
RAZORPAY_WEBHOOK_SECRET, events payment.captured, refund.processed and refund.failed.
"""
import json
import logging

from flask import Blueprint, abort, current_app, request
from sqlalchemy.exc import IntegrityError

from .. import csrf
from ..models import Event, Order, PaymentEvent, db
from ..services import money
from ..services import orders as flow
from ..services import payments

bp = Blueprint('webhooks', __name__)
log = logging.getLogger(__name__)


@bp.route('/webhooks/razorpay', methods=['POST'])
@csrf.exempt
def razorpay():
    if current_app.config['PAYMENT_PROVIDER'] != 'razorpay':
        abort(404)
    gateway = payments.provider()
    raw = request.get_data()
    if not gateway.webhook_ok(raw, request.headers.get('X-Razorpay-Signature', '')):
        log.warning('Razorpay webhook with a bad signature refused')
        abort(400)
    data = json.loads(raw)
    kind = data.get('event', '')
    event_id = request.headers.get('X-Razorpay-Event-Id') or f"{kind}:{data.get('created_at')}:{_entity_id(data)}"
    rec = PaymentEvent(provider_event_id=event_id[:80], kind=kind[:40])
    db.session.add(rec)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return {'ok': True, 'duplicate': True}
    try:
        order, note = _handle(kind, data.get('payload', {}))
        rec = db.session.get(PaymentEvent, rec.id)
        rec.order_id, rec.note = (order.id if order else None), (note or '')[:200]
        db.session.commit()
    except Exception:
        db.session.rollback()
        log.exception('Razorpay webhook %s failed; asking for a retry', event_id)
        PaymentEvent.query.filter_by(provider_event_id=event_id[:80]).delete()
        db.session.commit()
        return {'ok': False}, 500
    return {'ok': True}


def _entity_id(data):
    for v in (data.get('payload') or {}).values():
        if isinstance(v, dict) and isinstance(v.get('entity'), dict):
            return v['entity'].get('id', '')
    return ''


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
        return order, flow.take_gateway_payment(order, p['id'])
    if kind in ('refund.processed', 'refund.failed'):
        r = payload['refund']['entity']
        order = Order.query.filter_by(payment_ref=r.get('payment_id')).first()
        if order is None:
            return None, 'refund for an unknown payment'
        if kind == 'refund.failed':
            text = f"Refund {r['id']} of {money.rupees(int(r['amount']))} FAILED in Razorpay: refund the buyer by hand"
        else:
            text = f"Refund of {money.rupees(int(r['amount']))} reached the buyer's bank"
        db.session.add(Event(order_id=order.id, text=text))
        return order, kind
    return None, 'ignored'
