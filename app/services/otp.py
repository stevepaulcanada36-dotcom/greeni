"""Phone sign-in codes. Codes are stored hashed, expire in 5 minutes,
allow 5 tries, a phone can ask for 3 codes per 10 minutes, and one internet
address for OTP_PER_IP_PER_HOUR codes an hour (stops one script texting many phones)."""
import hashlib
import hmac
import logging
import re
import secrets
from datetime import timedelta

from flask import current_app

from ..models import OtpCode, db, utcnow
from . import sms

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


def send_code(phone, ip=None):
    """Returns the code only in dev mode (to show on screen), else None after texting it.
    Raises ValueError when the phone or address has asked too often, or the SMS could not be sent."""
    since = utcnow() - timedelta(minutes=10)
    if OtpCode.query.filter(OtpCode.phone == phone, OtpCode.created_at > since).count() >= 3:
        raise ValueError('Too many codes asked for. Try again in 10 minutes.')
    if ip and OtpCode.query.filter(OtpCode.ip == ip, OtpCode.created_at > utcnow() - timedelta(hours=1)).count() \
            >= current_app.config['OTP_PER_IP_PER_HOUR']:
        raise ValueError('Too many codes asked for from this network. Try again in an hour.')
    code = f'{secrets.randbelow(10**6):06d}'
    row = OtpCode(phone=phone, code_hash=_hash(phone, code), ip=ip, expires_at=utcnow() + timedelta(minutes=5))
    db.session.add(row)
    db.session.commit()
    if current_app.config['OTP_DEV_MODE']:
        return code
    try:
        sms.send_code(phone, code)
    except sms.SmsError:
        log.exception('Sign-in code for ...%s not sent', phone[-4:])
        db.session.delete(row)      # a code that never arrived doesn't count against the phone
        db.session.commit()
        raise ValueError("We couldn't send the code just now. Please try again in a minute.")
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
