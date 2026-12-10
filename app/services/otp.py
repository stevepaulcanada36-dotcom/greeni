"""Phone sign-in codes. Codes are stored hashed, expire in 5 minutes,
allow 5 tries, and a phone can ask for 3 codes per 10 minutes."""
import hashlib
import hmac
import logging
import re
import secrets
from datetime import timedelta

from flask import current_app

from ..models import OtpCode, db, utcnow

log = logging.getLogger(__name__)
PHONE_RE = re.compile(r'^[6-9]\d{9}$')  # Indian mobile numbers


def normalise(phone):
    digits = re.sub(r'\D', '', phone or '')
    if len(digits) == 12 and digits.startswith('91'):
        digits = digits[2:]
    return digits if PHONE_RE.match(digits) else None


def _hash(phone, code):
    key = current_app.config['SECRET_KEY'].encode()
    return hmac.new(key, f'{phone}:{code}'.encode(), hashlib.sha256).hexdigest()


def send_code(phone):
    """Returns the code only in dev mode (to show on screen), else None.
    Raises ValueError when the phone has asked too often."""
    since = utcnow() - timedelta(minutes=10)
    if OtpCode.query.filter(OtpCode.phone == phone, OtpCode.created_at > since).count() >= 3:
        raise ValueError('Too many codes asked for. Try again in 10 minutes.')
    code = f'{secrets.randbelow(10**6):06d}'
    db.session.add(OtpCode(phone=phone, code_hash=_hash(phone, code),
                           expires_at=utcnow() + timedelta(minutes=5)))
    db.session.commit()
    if current_app.config['OTP_DEV_MODE']:
        return code
    # TODO: connect an SMS provider (MSG91, Twilio...) before launch.
    log.warning('No SMS provider configured; code for %s not delivered', phone[-4:])
    return None


def check_code(phone, code):
    row = OtpCode.query.filter_by(phone=phone, used=False).order_by(OtpCode.id.desc()).first()
    if not row or row.expires_at < utcnow() or row.attempts >= 5:
        return False
    row.attempts += 1
    ok = hmac.compare_digest(row.code_hash, _hash(phone, (code or '').strip()))
    if ok:
        row.used = True
    db.session.commit()
    return ok
