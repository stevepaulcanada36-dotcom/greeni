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
