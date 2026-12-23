"""English, Tamil and Hindi. A plain catalogue, not gettext: a few hundred strings in Python dicts that a
translator can read and edit directly (app/i18n_ta.py, app/i18n_hi.py).

    {{ t('View cart') }}                 -> "கார்ட்டைப் பார்க்கவும்" / "कार्ट देखें"
    {{ t('{n} min', n=eta) }}            -> placeholders are filled after translating

Register: polite and standard, the way banking, UPI and delivery apps write. Tamil is written Tamil (உங்கள்,
பார்க்கவும்), not spoken Chennai Tamil; Hindi uses आप. Words people already say in English stay English
in the local script (ऑर्डर, டெலிவரி, UPI).

The choice is stored on the account when signed in (User.lang) and in a cookie before sign-in, so the login
page can already be translated. Anything missing from a catalogue stays in English rather than showing a gap;
tests/test_i18n.py fails when a template or message has no Tamil or Hindi entry.
Numbers and prices stay in Western digits (₹30): that is what shops and UPI apps show.

Notifications are translated into the recipient's language when they are made (for_user), not the language
of whoever caused them. SMS stays English: DLT-registered templates are fixed text.
"""
import re

from flask import request
from flask_login import current_user

LANGS = {'en': 'English', 'ta': 'தமிழ்', 'hi': 'हिन्दी'}
SHORT = {'en': 'EN', 'ta': 'த', 'hi': 'हि'}
COOKIE = 'lang'

# Text app.js shows; base.html hands the translations to the script.
JS_STRINGS = ('One less', 'One more', 'ADD', '1 item', '{n} items', 'View cart', 'From {shop}',
              'Your cart has items from {old}. Start a new cart with {new}? One grower per order keeps it to one pickup.',
              'Auto', 'On', 'Off', 'Get started', 'Next', 'Alerts blocked in browser settings', 'Phone alerts on',
              'Could not turn on alerts', 'Link copied', 'Copy your shop link')

CATALOGUES = {'ta': {}, 'hi': {}}   # filled by load() from i18n_ta.py and i18n_hi.py


def current_lang():
    try:
        if current_user and current_user.is_authenticated and current_user.lang in LANGS:
            return current_user.lang
        c = request.cookies.get(COOKIE)
    except RuntimeError:          # outside a request (jobs, SMS): English
        return 'en'
    return c if c in LANGS else 'en'


def translate(lang, text, **kw):
    text = CATALOGUES.get(lang, {}).get(text, text)
    return text.format(**kw) if kw else text


def t(text, **kw):
    return translate(current_lang(), text, **kw)


_PATTERNS = {}   # lang -> [(regex, translated template, names)], built on first use


def _patterns(lang):
    if lang not in _PATTERNS:
        out = []
        for key, val in CATALOGUES.get(lang, {}).items():
            names = re.findall(r'\{(\w+)\}', key)
            if not names:
                continue
            rx = '^' + re.sub(r'\\\{(\w+)\\\}', lambda m: f'(?P<{m.group(1)}>.+?)', re.escape(key)) + '$'
            try:
                out.append((re.compile(rx, re.S), val))
            except re.error:      # a placeholder used twice: exact lookups still work
                continue
        out.sort(key=lambda p: -len(p[0].pattern))     # the most specific pattern first
        _PATTERNS[lang] = out
    return _PATTERNS[lang]


# Values inside a message that are app phrases (a date, a window, an area, a status) and so get translated.
# Everything else (names, shop names, codes, amounts, what a grower typed) is left exactly as written.
_PHRASE_VALUES = {'date', 'window', 'when', 'time', 'area', 'unit', 'label', 'status', 'reason', 'kind'}


def _value(lang, cat, name, v):
    """A value inside a message. App phrases ('Mylapore, Chennai', 'Tue 16 Dec', 'Seller did not answer in
    time') are translated, whole or part by part; names, codes and amounts stay as they are."""
    if name not in _PHRASE_VALUES:
        return v
    if v in cat:
        return cat[v]
    if v[:1].islower() and v[:1].upper() + v[1:] in cat:      # 'cancelled' inside a sentence
        return cat[v[:1].upper() + v[1:]]
    whole = translate_any(lang, v)
    if whole != v:
        return whole
    return ', '.join(' '.join(cat.get(w, w) for w in part.split(' ')) for part in v.split(', '))


def translate_any(lang, text):
    """Text that was already filled in, in English ('Order GR00012 cancelled: ...'): find the catalogue entry it
    came from and fill the translation with the same values. For messages from the order flow, errors and
    notifications, which are built in English before anyone knows who reads them."""
    if lang == 'en' or not text:
        return text
    text = str(text)
    cat = CATALOGUES.get(lang, {})
    if text in cat:
        return cat[text]
    for rx, val in _patterns(lang):
        m = rx.match(text)
        if m:
            vals = {k: _value(lang, cat, k, v) for k, v in m.groupdict().items()}
            return val.format(**vals)
    # Two sentences joined ('Wrong code. 2 tries left.'): translate each on its own.
    parts = re.split(r'(?<=[.?!])\s+(?=[A-Z₹0-9])', text)
    if len(parts) > 1:
        done = [translate_any(lang, p) for p in parts]
        if done != parts:
            return ' '.join(done)
    return text


def tx(text):
    """translate_any in the visitor's language (template filter |tx)."""
    return translate_any(current_lang(), text)


def for_user(user, text, **kw):
    """The text in the language that user chose, from anywhere (a job, another person's request)."""
    lang = getattr(user, 'lang', None)
    lang = lang if lang in LANGS else 'en'
    return translate(lang, text, **kw) if kw else translate_any(lang, text)


class Labels(dict):
    """A label table (status, category...) that answers in the visitor's language: labels[key], labels.get(key)."""
    def __getitem__(self, key):
        return t(dict.__getitem__(self, key))

    def get(self, key, default=None):
        return t(dict.__getitem__(self, key)) if key in self else default


def load():
    from .i18n_hi import STRINGS as HI
    from .i18n_ta import STRINGS as TA
    CATALOGUES['ta'].clear()
    CATALOGUES['ta'].update(TA)
    CATALOGUES['hi'].clear()
    CATALOGUES['hi'].update(HI)
    _PATTERNS.clear()
