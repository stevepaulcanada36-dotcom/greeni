"""Gateway webhooks. Razorpay signs each delivery with the webhook secret; anything unsigned is refused.
Processing lives in services/gateway_events.py: an event only counts as done once its order changes are
committed, so a crash mid-way is retried instead of being acknowledged as a duplicate.

Set up in the Razorpay dashboard: Webhooks > Add, URL https://<your-app>/webhooks/razorpay, the same secret as
RAZORPAY_WEBHOOK_SECRET, events payment.captured, refund.processed and refund.failed.
"""
import json
import logging

from flask import Blueprint, abort, current_app, request

from .. import csrf
from ..services import gateway_events, payments

bp = Blueprint('webhooks', __name__)
log = logging.getLogger(__name__)


@bp.route('/webhooks/razorpay', methods=['POST'])
@csrf.exempt
def razorpay():
    if current_app.config['PAYMENT_PROVIDER'] != 'razorpay':
        abort(404)
    raw = request.get_data()
    if not payments.provider().webhook_ok(raw, request.headers.get('X-Razorpay-Signature', '')):
        log.warning('Razorpay webhook with a bad signature refused')
        abort(400)
    try:
        data = json.loads(raw)
    except ValueError:
        abort(400)
    kind = data.get('event', '')
    event_id = (request.headers.get('X-Razorpay-Event-Id') or f"{kind}:{data.get('created_at')}:{_entity_id(data)}")[:80]
    ev = gateway_events.record(event_id, kind, raw)
    result = gateway_events.process(ev.id)
    if result == 'failed':
        return {'ok': False}, 500          # Razorpay retries; the sweep also retries from the saved body
    if result == 'duplicate':
        return {'ok': True, 'duplicate': True}
    return {'ok': True}


def _entity_id(data):
    for v in (data.get('payload') or {}).values():
        if isinstance(v, dict) and isinstance(v.get('entity'), dict):
            return v['entity'].get('id', '')
    return ''
