"""Tamil and Hindi: every key the app asks for has an entry, placeholders match, and messages built in English
are translated for the reader."""
import pathlib
import re

from app.services import freshness
from app import catalog, i18n
from app.areas import AREAS
from app.services import orders as flow

ROOT = pathlib.Path(__file__).resolve().parent.parent / 'app'
T_CALL = re.compile(r"""\bt\(\s*(?:'((?:[^'\\]|\\.)*)'|"((?:[^"\\]|\\.)*)")""")


def _template_keys():
    keys = set()
    for p in (ROOT / 'templates').rglob('*.html'):
        if p.relative_to(ROOT / 'templates').parts[0] == 'admin':
            continue
        for m in T_CALL.finditer(p.read_text(encoding='utf-8')):
            k = m.group(1) if m.group(1) is not None else m.group(2)
            keys.add(k.replace("\\'", "'").replace('\\"', '"'))
    return keys


def _label_keys():
    keys = set(flow.LABELS.values()) | set(catalog.LABEL.values()) | set(catalog.UNIT_LABEL.values())
    keys |= set(catalog.USE_LABEL.values()) | set(catalog.FLOWER_TYPE_LABEL.values()) | set(catalog.COLOUR_LABEL.values())
    keys |= set(i18n.JS_STRINGS)
    keys |= set(freshness.VERDICT_LABEL.values()) | set(freshness.PICKED_LABEL.values()) | set(freshness.KEPT_LABEL.values())
    return keys


def test_every_key_has_tamil_and_hindi(app):
    keys = _template_keys() | _label_keys()
    for lang in ('ta', 'hi'):
        cat = i18n.CATALOGUES[lang]
        missing = sorted(k for k in keys if k not in cat and k != 'Good ')
        assert not missing, (lang, missing[:20])


def test_placeholders_match_english(app):
    names = lambda s: sorted(re.findall(r'\{(\w+)\}', s))
    for lang in ('ta', 'hi'):
        bad = [k for k, v in i18n.CATALOGUES[lang].items() if names(k) != names(v)]
        assert not bad, (lang, bad)


def test_messages_built_in_english_are_translated(app):
    msg = 'Order GR00012 cancelled: Seller did not answer in time. ₹120 refunded.'
    ta = i18n.translate_any('ta', msg)
    assert 'GR00012' in ta and '₹120' in ta and 'விற்பனையாளர்' in ta and 'cancelled' not in ta
    hi = i18n.translate_any('hi', 'New order GR00003 from Rose. Accept within 10 minutes.')
    assert 'Rose' in hi and 'GR00003' in hi and '10 मिनट' in hi       # a person's name is never translated
    two = i18n.translate_any('hi', "That code doesn't match. Ask the buyer for the 4-digit code in their app. 2 tries left.")
    assert '2 प्रयास बाकी' in two


def test_area_names_have_both_scripts(app):
    for lang in ('ta', 'hi'):
        cat = i18n.CATALOGUES[lang]
        for a in AREAS.values():
            name = a[0] if isinstance(a, tuple) else a.get('name') if isinstance(a, dict) else str(a)
            for part in str(name).split(', '):
                assert part in cat, (lang, part)


def test_header_menu_offers_three_languages(app, people):
    from .test_accountability import client_for
    b = client_for(app, people['buyer'])
    page = b.get('/').data.decode()
    assert 'langmenu' in page and 'தமிழ்' in page and 'हिन्दी' in page
    b.post('/lang/hi', data={'next': '/'})
    page = b.get('/').data.decode()
    assert 'lang="hi"' in page and 'खोजें' in page
