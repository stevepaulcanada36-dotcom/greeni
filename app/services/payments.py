"""Payment providers.

simulated: records test payments and refunds so the whole order flow can be tried. Used by the demo.
razorpay:  real UPI and card payments through Razorpay Checkout, refunds through the Refunds API, and
           webhooks (payment.captured, refund.processed, refund.failed) checked with the webhook secret.

Every payment is checked on our server before an order is placed: the Checkout signature must match, and
the payment is read back from Razorpay to confirm the amount and that it was captured. There is no
fallback that accepts a payment without a valid signature.

Payouts to growers and riders are recorded as Payout rows and sent by UPI from the admin side for now.
Razorpay Route (automatic split payouts) is the next step; see docs/BLUEPRINT.md, P0.2.
"""
import hashlib
import hmac
import logging
import secrets

from flask import current_app

from . import http

log = logging.getLogger(__name__)
API = 'https://api.razorpay.com/v1'


class PaymentError(Exception):
    """The gateway refused or could not be reached. Nothing was changed on our side."""


class SimulatedPayments:
    name = 'simulated'
    is_test = True

    def charge(self, order):
        return 'sim_pay_' + secrets.token_hex(6)

    def refund(self, order, amount_paise, reason):
        log.info('Simulated refund of %s paise on order %s: %s', amount_paise, order.id, reason)
        return 'sim_ref_' + secrets.token_hex(6)

    def refund_payment(self, payment_id, amount_paise, reason, key=None):
        return 'sim_ref_' + secrets.token_hex(6)

    def find_refund(self, payment_id, key):
        return None


class RazorpayPayments:
    name = 'razorpay'
    is_test = False

    def __init__(self, cfg):
        self.key_id = cfg['RAZORPAY_KEY_ID']
        self._secret = cfg['RAZORPAY_KEY_SECRET']
        self._webhook_secret = cfg['RAZORPAY_WEBHOOK_SECRET']
        if not (self.key_id and self._secret and self._webhook_secret):
            raise RuntimeError('Razorpay keys are missing')   # also refused at start-up (checks.py)

    def _call(self, method, path, body=None):
        try:
            return http.send(method, API + path, body, basic=(self.key_id, self._secret), timeout=15)
        except http.HttpError as e:
            log.error('Razorpay %s %s failed: %s', method, path, e)
            raise PaymentError('The payment service could not be reached. Please try again.')

    # Checkout
    def create_order(self, order):
        """A Razorpay order for exactly what the buyer owes; Checkout can only pay this amount."""
        res = self._call('POST', '/orders', {'amount': order.paid_paise, 'currency': 'INR', 'receipt': order.code,
                                              'notes': {'greeni_order': str(order.id)}})
        return res['id']

    def charge(self, order):
        raise PaymentError('Razorpay payments are confirmed through Checkout, not charged directly.')

    def _sign(self, secret, message):
        return hmac.new(secret.encode(), message.encode() if isinstance(message, str) else message,
                        hashlib.sha256).hexdigest()

    def signature_ok(self, gateway_order_id, payment_id, signature):
        expected = self._sign(self._secret, f'{gateway_order_id}|{payment_id}')
        return bool(signature) and hmac.compare_digest(expected, signature)

    def webhook_ok(self, raw_body, signature):
        return bool(signature) and hmac.compare_digest(self._sign(self._webhook_secret, raw_body), signature)

    def captured_payment(self, payment_id, gateway_order_id, amount_paise):
        """Reads the payment back and captures it if it is only authorised. Returns it when it belongs to
        this order, for this amount, and is captured; otherwise raises PaymentError."""
        p = self._call('GET', f'/payments/{payment_id}')
        if p.get('order_id') != gateway_order_id or int(p.get('amount', -1)) != amount_paise \
                or p.get('currency', 'INR') != 'INR':
            log.error('Payment %s does not match order %s / %s paise', payment_id, gateway_order_id, amount_paise)
            raise PaymentError('That payment does not match this order.')
        if p.get('status') == 'authorized':
            p = self._call('POST', f'/payments/{payment_id}/capture', {'amount': amount_paise, 'currency': 'INR'})
        if p.get('status') != 'captured':
            raise PaymentError('The payment has not gone through yet.')
        return p

    @staticmethod
    def fee_of(payment):
        """The gateway's actual charge on a payment (fee includes tax), for reconciliation."""
        fee = payment.get('fee')
        return int(fee) if fee is not None else None

    # Refunds
    def refund_payment(self, payment_id, amount_paise, reason, key=None):
        notes = {'reason': reason[:200]}
        if key:
            notes['greeni_refund'] = key
        res = self._call('POST', f'/payments/{payment_id}/refund', {'amount': amount_paise, 'notes': notes})
        return res['id']

    def find_refund(self, payment_id, key):
        """Our refund on this payment, if the gateway has it (sent before, answer lost to a timeout).
        Reads every page: a payment can have more than 100 refunds."""
        skip = 0
        while True:
            res = self._call('GET', f'/payments/{payment_id}/refunds?count=100&skip={skip}')
            items = res.get('items', [])
            for item in items:
                if (item.get('notes') or {}).get('greeni_refund') == key:
                    return item['id']
            if len(items) < 100:
                return None
            skip += 100

    def refund(self, order, amount_paise, reason):
        if not order.payment_ref or order.payment_ref.startswith('sim_'):
            log.warning('Order %s has no Razorpay payment; refund of %s paise not sent', order.id, amount_paise)
            return None
        return self.refund_payment(order.payment_ref, amount_paise, reason)


def provider():
    ext = current_app.extensions
    if 'greeni_payments' not in ext:
        name = current_app.config['PAYMENT_PROVIDER']
        if name == 'simulated':
            ext['greeni_payments'] = SimulatedPayments()
        elif name == 'razorpay':
            ext['greeni_payments'] = RazorpayPayments(current_app.config)
        else:
            raise RuntimeError(f'Unknown payment provider {name!r}')
    return ext['greeni_payments']
