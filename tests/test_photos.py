import json
import os

from app.models import Listing, Post
from app.seed import PHOTOS, SELLERS, seed


def test_every_seed_item_has_a_credited_photo(app):
    folder = os.path.join(app.static_folder, 'photos')
    credits = json.load(open(os.path.join(folder, 'credits.json'), encoding='utf-8'))
    for _, _, _, items in SELLERS:
        for item, *_ in items:
            key = PHOTOS[item]
            assert os.path.exists(os.path.join(folder, key + '.jpg'))
            assert credits[key]['license'] and credits[key]['source'].startswith('http')
            assert credits[key]['license_url'].startswith('https://creativecommons.org/')
    for part in ('morning', 'afternoon', 'evening'):
        assert 'hero-' + part in credits


def test_seed_copies_real_photos_into_uploads(app):
    seed()
    for row in Listing.query.all() + Post.query.all():
        path = os.path.join(app.config['UPLOAD_FOLDER'], row.photo)
        assert os.path.getsize(path) > 20_000      # a real photo, not a drawn placeholder


def test_credits_page_lists_photographers(app):
    r = app.test_client().get('/credits')
    assert r.status_code == 200
    assert b'Dinesh Valke' in r.data and b'CC0' in r.data
    assert b'href="https://creativecommons.org/licenses/by-sa/2.0/"' in r.data   # licence linked, as CC BY needs


def test_greeting_follows_india_time(app, monkeypatch):
    from datetime import datetime
    import app as app_module
    part = app.jinja_env.globals['day_part']
    for utc_hour, utc_min, want in ((20, 0, 'evening'),    # 1:30 am IST
                                    (22, 30, 'morning'),   # 4:00 am IST
                                    (6, 30, 'afternoon'),  # noon IST
                                    (11, 30, 'evening'),   # 5 pm IST
                                    (18, 0, 'evening')):   # 11:30 pm IST
        monkeypatch.setattr(app_module, 'utcnow', lambda h=utc_hour, m=utc_min: datetime(2026, 12, 14, h, m))
        assert part() == want, (utc_hour, utc_min)


def test_seed_photo_falls_back_for_unknown_items(app):
    from app.seed import _photo
    name = _photo('no-such-flower')
    assert name and os.path.getsize(os.path.join(app.config['UPLOAD_FOLDER'], name)) > 20_000
