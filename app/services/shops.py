"""A grower's shop name and @handle: what buyers see instead of the person's own name.

Name: 3–40 characters, letters (Tamil or English), digits, spaces and & ' . - ; no phone numbers, links or
words that pretend to be Greeni. Handle: 3–20 of a–z 0–9 . _ , starts with a letter, no double dots, not a
reserved word, unique ignoring case. The verified legal name and address stay in the shop's Seller details.
"""
import re

from ..models import User

RESERVED = {'admin', 'greeni', 'support', 'help', 'official', 'staff', 'team', 'shop', 'shops', 'api', 'login',
            'sell', 'ride', 'rider', 'buyer', 'seller', 'grievance', 'legal', 'about', 'root', 'system', 'null',
            'none', 'undefined', 'test', 'demo', 'razorpay', 'upi', 'paytm', 'gpay', 'phonepe'}
_NAME = re.compile(r"^[\w\u0B80-\u0BFF &'.\-]+$", re.UNICODE)   # Tamil vowel signs are marks, not \w
_HANDLE = re.compile(r'^[a-z][a-z0-9._]{2,19}$')


class ShopError(ValueError):
    pass


def clean_name(raw):
    name = ' '.join((raw or '').split())
    if not 3 <= len(name) <= 40 or not _NAME.match(name):
        raise ShopError("Shop name: 3 to 40 letters, numbers, spaces or & ' . -")
    low = name.lower()
    if 'greeni' in low or 'official' in low:
        raise ShopError('The shop name can’t say Greeni or official.')
    if sum(ch.isdigit() for ch in name) > 4 or re.search(r'(https?|www\.|\.com|\.in)\b', low):
        raise ShopError('No phone numbers or links in the shop name.')
    return name


def clean_handle(raw, user_id=None):
    h = (raw or '').strip().lstrip('@').lower()
    if not _HANDLE.match(h) or '..' in h or h.endswith('.'):
        raise ShopError('Handle: 3 to 20 small letters, numbers, dots or underscores, starting with a letter.')
    if h in RESERVED or h.strip('._') in RESERVED:
        raise ShopError('That handle is reserved. Try another.')
    taken = User.query.filter(User.shop_handle == h, User.id != (user_id or 0)).first()
    if taken:
        raise ShopError('That handle is taken. Try another.')
    return h


def suggest_handle(name):
    base = re.sub(r'[^a-z0-9]+', '', (name or '').lower())[:16] or 'blooms'
    if not base[0].isalpha():
        base = 'b' + base
    base = base.ljust(3, '0')
    for i in range(0, 50):
        h = base if i == 0 else f'{base}{i}'
        if h not in RESERVED and not User.query.filter_by(shop_handle=h).first():
            return h
    return None
