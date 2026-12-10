"""Payment provider. Only 'simulated' exists: it records test payments and
refunds so the whole order flow can be tried. A real gateway must hold the
buyer's money and split payouts (for example Razorpay Route) before launch."""
import logging
import secrets

from flask import current_app

log = logging.getLogger(__name__)


class SimulatedPayments:
    name = 'simulated'
    is_test = True

    def charge(self, order):
        return 'sim_pay_' + secrets.token_hex(6)

    def refund(self, order, amount_paise, reason):
        log.info('Simulated refund of %s paise on order %s: %s', amount_paise, order.id, reason)
        return 'sim_ref_' + secrets.token_hex(6)

    def payout(self, payout):
        return 'sim_out_' + secrets.token_hex(6)


def provider():
    name = current_app.config['PAYMENT_PROVIDER']
    if name != 'simulated':
        raise RuntimeError(f'Payment provider {name!r} is not implemented yet')
    return SimulatedPayments()
