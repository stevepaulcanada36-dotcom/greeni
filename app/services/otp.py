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

from sqlalchemy import update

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
    Raises ValueError when the phone or address has asked too often, or the SMS could not be sent.
    Every earlier unused code for the phone stops working, so a late SMS can't sign anyone in."""
    from . import ratelimit
    try:
        ratelimit.hit('otp_phone', phone)
    except ratelimit.Limited:
        db.session.commit()
        raise ValueError('Too many codes asked for. Try again in 10 minutes.')
    if ip:
        try:
            ratelimit.hit('otp_ip', ip, most=current_app.config['OTP_PER_IP_PER_HOUR'])
        except ratelimit.Limited:
            db.session.rollback()
            raise ValueError('Too many codes asked for from this network. Try again in an hour.')
    db.session.execute(update(OtpCode).where(OtpCode.phone == phone, OtpCode.used.is_(False),
                                             OtpCode.superseded.is_(False)).values(superseded=True))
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
        row.superseded = True       # never delivered: it must not work later
        ratelimit.undo('otp_phone', phone)    # a code that never arrived doesn't count against the phone
        if ip:
            ratelimit.undo('otp_ip', ip)
        db.session.commit()
        raise ValueError("We couldn't send the code just now. Please try again in a minute.")
    return None


def check_code(phone, code):
    """True for the right code, once. The try is counted and the code used up by conditional UPDATEs, so two
    requests sending the same code at the same moment can't both sign in."""
    row = OtpCode.query.filter_by(phone=phone, used=False, superseded=False).order_by(OtpCode.id.desc()).first()
    now = utcnow()
    if not row or row.expires_at < now:
        return False
    counted = db.session.execute(update(OtpCode).where(
        OtpCode.id == row.id, OtpCode.attempts < 5, OtpCode.used.is_(False), OtpCode.superseded.is_(False),
        OtpCode.expires_at > now).values(attempts=OtpCode.attempts + 1)).rowcount
    if counted != 1:
        db.session.commit()
        return False
    ok = hmac.compare_digest(row.code_hash, _hash(phone, (code or '').strip()))
    if ok:
        ok = db.session.execute(update(OtpCode).where(OtpCode.id == row.id, OtpCode.used.is_(False))
                                .values(used=True)).rowcount == 1
    db.session.commit()
    return ok
