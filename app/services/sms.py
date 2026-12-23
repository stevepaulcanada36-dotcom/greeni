"""SMS through MSG91's Flow API.

India requires DLT registration: the sender ID and every message template must be approved on a DLT portal
and then added in MSG91, which gives each template an id. Greeni uses two templates:
  MSG91_OTP_TEMPLATE_ID    with a variable named otp, e.g. "##otp## is your Greeni sign-in code. Do not share it."
  MSG91_ALERT_TEMPLATE_ID  with a variable named message, for order alerts (optional; without it, alerts stay in-app)
"""
import logging

from flask import current_app

from . import http

log = logging.getLogger(__name__)
FLOW_URL = 'https://control.msg91.com/api/v5/flow/'


class SmsError(Exception):
    pass


def enabled():
    c = current_app.config
    return c['SMS_PROVIDER'] == 'msg91' and bool(c['MSG91_AUTH_KEY'])


def alerts_on():
    return bool(current_app.config['MSG91_ALERT_TEMPLATE_ID'])


def _flow(template_id, phone, values):
    body = {'template_id': template_id, 'short_url': '0',
            'recipients': [{'mobiles': '91' + phone, **values}]}
    try:
        res = http.send('POST', FLOW_URL, body, headers={'authkey': current_app.config['MSG91_AUTH_KEY']}, timeout=8)
    except http.HttpError as e:
        raise SmsError(str(e))
    if res.get('type') == 'error':
        raise SmsError(res.get('message', 'MSG91 refused the message'))
    return res


def send_code(phone, code):
    if not enabled() or not current_app.config['MSG91_OTP_TEMPLATE_ID']:
        raise SmsError('No SMS provider configured')
    _flow(current_app.config['MSG91_OTP_TEMPLATE_ID'], phone, {'otp': code})


def send_alert(phone, text):
    """Best effort: an order alert must never break the order step that sent it."""
    template = current_app.config['MSG91_ALERT_TEMPLATE_ID']
    if not enabled() or not template:
        log.info('SMS alert not sent (no alert template) to ...%s', phone[-4:])
        return False
    try:
        _flow(template, phone, {'message': text[:120]})
        return True
    except SmsError:
        log.exception('SMS alert to ...%s failed', phone[-4:])
        return False
