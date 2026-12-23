"""Email through a provider's HTTPS API: Brevo or Resend.

Not SMTP: Render's free plan blocks the mail ports (25, 465, 587), but HTTPS always works.
Set EMAIL_PROVIDER (brevo | resend), EMAIL_API_KEY and EMAIL_FROM (an address the provider has verified).

Sign-in codes are sent straight away, and a failure is reported to the person waiting. Order alerts are queued
in the database transaction and sent after it commits, so a cancelled change never emails anyone and a mail
problem never breaks an order.
"""
import logging
import re
import threading
from html import escape

from flask import current_app
from sqlalchemy import event
from sqlalchemy.orm import Session

from ..models import db, utcnow
from . import http

log = logging.getLogger(__name__)
ADDRESS_RE = re.compile(r"^[a-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+$")
PROVIDERS = ('brevo', 'resend')
_alerts = {'day': None, 'sent': 0}      # per process: keeps most of the free daily allowance for sign-in codes
_lock = threading.Lock()


class MailError(Exception):
    pass


def normalise(address):
    """The address in one form (lower case, no spaces), or None if it can't be one."""
    a = (address or '').strip().lower()
    return a if len(a) <= 200 and '..' not in a and ADDRESS_RE.match(a) else None


def masked(address):
    """For logs: p***@example.com"""
    name, _, host = (address or '').partition('@')
    return f'{name[:1]}***@{host}'


def enabled():
    c = current_app.config
    return c['EMAIL_PROVIDER'] in PROVIDERS and bool(c['EMAIL_API_KEY'] and c['EMAIL_FROM'])


def _request(cfg, to, subject, text, html):
    """(url, body, headers) for the configured provider."""
    name, sender = 'Greeni', cfg['EMAIL_FROM']
    if cfg['EMAIL_PROVIDER'] == 'brevo':
        return ('https://api.brevo.com/v3/smtp/email',
                {'sender': {'name': name, 'email': sender}, 'to': [{'email': to}], 'subject': subject,
                 'textContent': text, 'htmlContent': html},
                {'api-key': cfg['EMAIL_API_KEY'], 'Accept': 'application/json'})
    return ('https://api.resend.com/emails',
            {'from': f'{name} <{sender}>', 'to': [to], 'subject': subject, 'text': text, 'html': html},
            {'Authorization': f"Bearer {cfg['EMAIL_API_KEY']}"})


def _page(body):
    return ('<!doctype html><html><body style="margin:0;background:#f4f6f4;font-family:Arial,sans-serif;color:#1c2b21">'
            '<div style="max-width:480px;margin:24px auto;background:#fff;border-radius:14px;padding:28px">'
            '<div style="font-size:22px;font-weight:700;color:#12823f;margin-bottom:16px">Greeni</div>'
            f'{body}</div></body></html>')


def _send(cfg, to, subject, text, html):
    url, body, headers = _request(cfg, to, subject, text, html)
    try:
        http.send('POST', url, body, headers=headers, timeout=10)
    except http.HttpError as e:
        raise MailError(str(e))


def send_code(to, code):
    """A sign-in or address-check code, in the reader's language. Raises MailError."""
    from ..i18n import t
    if not enabled():
        raise MailError('No email provider configured')
    line = t('Your Greeni code is {code}. It works for 5 minutes.', code=code)
    warn = t("Never share this code. Greeni will never ask you for it. If you didn't ask for it, ignore this email.")
    html = _page(f'<p style="font-size:16px">{escape(t("Your code"))}</p>'
                 f'<p style="font-size:34px;font-weight:700;letter-spacing:8px;margin:8px 0 16px">{code}</p>'
                 f'<p style="font-size:14px">{escape(line)}</p>'
                 f'<p style="font-size:13px;color:#5b6b60">{escape(warn)}</p>')
    _send(current_app.config, to, t('{code} is your Greeni code', code=code), f'{line}\n\n{warn}\n', html)


def queue(to, text, url='/'):
    """Best effort: send an alert once the current transaction commits."""
    if to and enabled():
        db.session.info.setdefault('greeni_mail', []).append((to, text[:300], url))


def _within_allowance(most):
    with _lock:
        today = utcnow().date()
        if _alerts['day'] != today:
            _alerts.update(day=today, sent=0)
        if _alerts['sent'] >= most:
            return False
        _alerts['sent'] += 1
        return True


def _deliver(cfg, items):
    for to, text, url in items:
        if not _within_allowance(cfg['EMAIL_ALERTS_PER_DAY']):
            log.warning('Email alert not sent: today\'s allowance for alerts is used up')
            continue
        link = (cfg['WEBSITE'] or '').rstrip('/') + url if (cfg['WEBSITE'] or '').startswith('https://') else ''
        button = (f'<p><a href="{escape(link)}" style="display:inline-block;background:#12823f;color:#fff;padding:12px 22px;'
                  f'border-radius:10px;text-decoration:none">Greeni</a></p>') if link else ''
        try:
            _send(cfg, to, 'Greeni: ' + ' '.join(text.split())[:80], text + (f'\n\n{link}' if link else ''),
                  _page(f'<p style="font-size:16px">{escape(text)}</p>{button}'))
        except Exception:  # noqa: BLE001 - an email problem never breaks an order
            log.exception('Email alert to %s failed', masked(to))


@event.listens_for(Session, 'after_commit')
def _flush_queue(session):
    items = session.info.pop('greeni_mail', None)
    if not items:
        return
    cfg = {k: current_app.config[k] for k in ('EMAIL_PROVIDER', 'EMAIL_API_KEY', 'EMAIL_FROM', 'WEBSITE',
                                              'EMAIL_ALERTS_PER_DAY')}
    if current_app.testing:
        _deliver(cfg, items)
    else:       # no database use in there, so the page doesn't wait for the mail provider
        threading.Thread(target=_deliver, args=(cfg, items), daemon=True).start()


@event.listens_for(Session, 'after_rollback')
def _drop_queue(session):
    session.info.pop('greeni_mail', None)
