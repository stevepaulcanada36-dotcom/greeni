"""Tamil and English. A plain catalogue, not gettext: the app has one Tamil translator (the owner) and a few
hundred strings, so a Python dict that reviewers can read beats .po tooling.

    {{ t('View cart') }}                 -> "கார்ட் பார்க்க" when the visitor chose Tamil
    {{ t('{n} min', n=eta) }}            -> placeholders are filled after translating

The choice is stored on the account when signed in (User.lang) and in a cookie before sign-in, so the login
page can already be in Tamil. Anything not in the catalogue stays in English rather than showing a gap.
Numbers and prices stay in Western digits (₹30): that is what Tamil Nadu shops and UPI apps show.
"""
from flask import request
from flask_login import current_user

LANGS = {'en': 'English', 'ta': 'தமிழ்'}
COOKIE = 'lang'

TA = {}   # filled from i18n_ta.py, kept separate so translators edit one file


def current_lang():
    try:
        if current_user.is_authenticated and current_user.lang in LANGS:
            return current_user.lang
        c = request.cookies.get(COOKIE)
    except RuntimeError:          # outside a request (jobs, SMS): English
        return 'en'
    return c if c in LANGS else 'en'


def t(text, **kw):
    if current_lang() == 'ta':
        text = TA.get(text, text)
    return text.format(**kw) if kw else text


class Labels(dict):
    """A label table (status, category...) that answers in the visitor's language: labels[key], labels.get(key)."""
    def __getitem__(self, key):
        return t(dict.__getitem__(self, key))

    def get(self, key, default=None):
        return t(dict.__getitem__(self, key)) if key in self else default


def load():
    from .i18n_ta import STRINGS
    TA.clear()
    TA.update(STRINGS)
