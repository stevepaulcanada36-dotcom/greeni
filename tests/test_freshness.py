"""Live freshness checks: camera codes, photo guards, what buyers see, orders, deletion."""
import io
import os
import threading
from datetime import timedelta

import pytest
from PIL import Image, ImageFilter

from app import create_app
from app.models import FreshnessCheck, Listing, Order, OrderItem, RateCounter, User, db, india_today, utcnow
from app.services import freshness, orders as flow, vision

FLOWER = os.path.join(os.path.dirname(__file__), '..', 'app', 'static', 'photos', 'marigold.jpg')


def shot(dx=0, src=FLOWER, edit=None):
    """A camera frame; dx moves the camera a little."""
    im = Image.open(src).convert('RGB').resize((900, 700)).crop((20 + dx, 20, 820 + dx, 620))
    im = edit(im) if edit else im
    out = io.BytesIO()
    im.save(out, 'JPEG', quality=88)
    return out.getvalue()


@pytest.fixture
def shop(app, people, monkeypatch):
    """A signed-in grower, and an AI whose answer the test chooses."""
    said = {'verdict': 'fresh', 'score': -2.5, 'mixed': False}
    monkeypatch.setattr(vision, 'judge', lambda frames: dict(said) if said else None)
    return {**people, 'l': people['listing'], 'said': said, 'c': client(app, people['seller']),
            'buyer': client(app, people['buyer']), 'buyer_user': people['buyer']}


def client(app, user):
    c = app.test_client()
    with c.session_transaction() as s:
        s['_user_id'], s['_fresh'] = str(user.id), True
    return c


def start(c, l):
    return c.post(f'/sell/fresh/{l.id}/start').get_json()['token']


def send(c, l, token=None, frames=None, picked='h2', kept='shade'):
    frames = frames if frames is not None else [shot(), shot(6)]
    return c.post(f'/sell/fresh/{l.id}', content_type='multipart/form-data', data={
        'token': token or start(c, l), 'picked': picked, 'kept': kept,
        'frame': [(io.BytesIO(f), 'f.jpg') for f in frames]})


def saved():
    return FreshnessCheck.query.filter(FreshnessCheck.captured_at.isnot(None)).all()


def test_a_check_is_stamped_and_shown_to_buyers(app, shop):
    r = send(shop['c'], shop['l'])
    assert r.status_code == 200 and r.get_json()['verdict'] == 'fresh'
    c, = saved()
    assert abs((c.captured_at - utcnow()).total_seconds()) < 30 and c.item == 'Marigold'
    page = shop['buyer'].get(f"/item/{shop['l'].id}").get_data(as_text=True)
    assert 'Looks fresh' in page and 'Less than 2 hours ago' in page and 'In the shade' in page and 'it can be wrong' in page
    assert shop['buyer'].get(f'/media/{c.photo}').status_code == 200
    assert 'fr-badge' in shop['buyer'].get('/').get_data(as_text=True)
    assert shop['c'].get(f"/sell/fresh/{shop['l'].id}").status_code == 200


@pytest.mark.parametrize('verdict,words', [('tired', 'May be past its best'), ('unsure', 'Judge from the photo')])
def test_bad_news_is_shown_too_and_gets_no_badge(shop, verdict, words):
    shop['said'].update(verdict=verdict)
    assert send(shop['c'], shop['l']).status_code == 200
    assert words in shop['buyer'].get(f"/item/{shop['l'].id}").get_data(as_text=True)
    assert 'fr-badge' not in shop['buyer'].get('/').get_data(as_text=True)


def test_without_the_ai_the_photo_is_still_stamped(shop):
    shop['said'].clear()
    assert send(shop['c'], shop['l']).get_json()['verdict'] == 'photo'
    assert 'No AI opinion' in shop['buyer'].get(f"/item/{shop['l'].id}").get_data(as_text=True)


def test_leaves_get_no_ai_opinion_but_must_be_plants(shop):
    shop['l'].category = 'leaf'
    shop['said'].update(verdict='not_flower')
    db.session.commit()
    assert send(shop['c'], shop['l']).status_code == 400
    shop['said'].update(verdict='tired', mixed=True)
    assert send(shop['c'], shop['l']).get_json()['verdict'] == 'photo'
    assert saved()[0].score is None and saved()[0].mixed is False


def test_a_code_works_once_and_only_for_its_listing_and_owner(app, shop):
    c, l = shop['c'], shop['l']
    token = start(c, l)
    assert send(c, l, token).status_code == 200
    assert send(c, l, token, [shot(60), shot(66)]).status_code == 400
    assert send(c, l, 'made-up').status_code == 400 and len(saved()) == 1
    other = User(phone='9000000077', name='Other', area_key='cbe-rs-puram', seller_status='active', upi_id='o@ok', upi_name='O')
    second = Listing(seller=shop['seller'], item='Rose', category='flower', unit='piece', price_paise=800, qty_available=5)
    db.session.add_all([other, second])
    db.session.commit()
    assert send(c, second, start(c, l)).status_code == 400
    assert client(app, other).post(f'/sell/fresh/{l.id}/start').status_code == 404
    assert shop['buyer'].post(f'/sell/fresh/{l.id}/start').status_code in (302, 403)


def test_a_late_photo_is_refused(shop):
    token = start(shop['c'], shop['l'])
    FreshnessCheck.query.update({'issued_at': utcnow() - timedelta(minutes=4)})
    db.session.commit()
    r = send(shop['c'], shop['l'], token)
    assert r.status_code == 400 and 'took too long' in r.get_json()['error'] and not saved()


@pytest.mark.parametrize('frames,words', [
    (lambda: [shot(), shot()], 'did not move'),
    (lambda: [shot(), shot(edit=lambda i: Image.effect_noise(i.size, 200).convert('RGB').point(lambda v: 255 - v // 3))], 'moved too much'),
    (lambda: [shot()], 'did not arrive'),
    (lambda: [b'not a photo', shot()], 'did not arrive'),
    (lambda: [shot(edit=lambda i: i.point(lambda v: v // 12)), shot(6)], 'Too dark'),
    (lambda: [shot(edit=lambda i: i.point(lambda v: 250 + v // 60)), shot(6)], 'Too bright'),
    (lambda: [shot(edit=lambda i: i.filter(ImageFilter.GaussianBlur(40))), shot(6)], 'blurred'),
    (lambda: [shot(edit=lambda i: i.resize((120, 90))), shot(6)], 'too small'),
])
def test_bad_photos_are_refused_and_nothing_is_saved(app, shop, frames, words):
    before = set(os.listdir(app.config['UPLOAD_FOLDER']))
    r = send(shop['c'], shop['l'], frames=frames())
    assert r.status_code == 400 and words in r.get_json()['error'], r.get_json()
    assert not saved() and set(os.listdir(app.config['UPLOAD_FOLDER'])) == before


def test_not_a_flower_is_refused(shop):
    shop['said'].update(verdict='not_flower')
    r = send(shop['c'], shop['l'])
    assert r.status_code == 400 and "couldn't see flowers" in r.get_json()['error'] and not saved()


def test_the_same_picture_cannot_be_used_again_tomorrow(shop):
    assert send(shop['c'], shop['l']).status_code == 200
    FreshnessCheck.query.update({'captured_at': utcnow() - timedelta(days=1)})
    db.session.commit()
    r = send(shop['c'], shop['l'])
    assert r.status_code == 400 and 'earlier photo' in r.get_json()['error']


def test_answers_must_make_sense(shop):
    assert send(shop['c'], shop['l'], picked='').status_code == 400
    assert send(shop['c'], shop['l'], kept='space').status_code == 400
    assert send(shop['c'], shop['l'], picked='plant', kept='fridge').status_code == 400
    assert send(shop['c'], shop['l'], picked='plant', kept='plant').status_code == 200


def test_picked_yesterday_ends_the_picked_today_tag(shop):
    shop['l'].harvest_date = india_today()
    db.session.commit()
    send(shop['c'], shop['l'], picked='yesterday')
    db.session.expire_all()
    assert shop['l'].harvest_date == india_today() - timedelta(days=1)


def test_old_renamed_and_newly_picked_listings_lose_the_check(app, shop):
    from flask import g
    send(shop['c'], shop['l'])
    l, c = shop['l'], saved()[0]

    def now_shown():
        g.pop('fresh_checks', None)
        return freshness.current(l)
    assert now_shown().id == c.id
    l.item = 'Rose'
    assert now_shown() is None
    l.item, c.captured_at, l.harvest_date = 'Marigold', utcnow() - timedelta(hours=11), india_today() + timedelta(days=1)
    assert now_shown() is None                      # picked again after the photo
    l.harvest_date = None
    assert now_shown() is not None
    c.captured_at = utcnow() - timedelta(hours=13)
    db.session.flush()
    assert now_shown() is None


def test_daily_limit_and_newest_wins(shop):
    from flask import g
    for i in range(freshness.PER_DAY):
        db.session.add(FreshnessCheck(listing_id=shop['l'].id, seller_id=shop['seller'].id, token=f't{i}', item='Marigold',
                                      photo=f'{i}.jpg', captured_at=utcnow() - timedelta(minutes=60 - i), picked='h2', kept='shade',
                                      verdict='tired' if i == freshness.PER_DAY - 1 else 'fresh'))
    db.session.commit()
    g.pop('fresh_checks', None)
    assert freshness.current(shop['l']).verdict == 'tired'       # a later bad result replaces an earlier good one
    r = shop['c'].post(f"/sell/fresh/{shop['l'].id}/start")
    assert r.status_code == 400 and 'Try again tomorrow' in r.get_json()['error']


def test_an_order_keeps_the_check_the_buyer_saw(app, shop):
    from flask import g
    send(shop['c'], shop['l'])
    first = saved()[0]
    g.pop('fresh_checks', None)
    o = flow.create(shop['buyer_user'], [(shop['l'], 3)], 'now', 'cbe-rs-puram', '')
    db.session.commit()
    assert o.items[0].freshness_check_id == first.id
    assert 'Live photo you ordered from' in shop['buyer'].get(f'/order/{o.id}').get_data(as_text=True)
    assert 'Looks fresh' in client(app, shop['admin']).get(f'/admin/order/{o.id}').get_data(as_text=True)


def test_photos_are_deleted_on_time(app, shop):
    from app.services import retention
    folder, now = app.config['UPLOAD_FOLDER'], utcnow()
    rows = {}
    for name, days, ordered in (('new', 5, False), ('old', 31, False), ('kept', 31, True), ('ancient', 366, True)):
        open(os.path.join(folder, name + '.jpg'), 'wb').close()
        c = FreshnessCheck(listing_id=shop['l'].id, seller_id=shop['seller'].id, token=name, photo=name + '.jpg',
                           captured_at=now - timedelta(days=days), issued_at=now - timedelta(days=days))
        db.session.add(c)
        db.session.flush()
        if ordered:
            o = Order(buyer_id=1, seller_id=shop['seller'].id, status='settled')
            o.items.append(OrderItem(item='Marigold', freshness_check_id=c.id))
            db.session.add(o)
        rows[name] = c
    db.session.add(FreshnessCheck(listing_id=shop['l'].id, seller_id=shop['seller'].id, token='unused', issued_at=now - timedelta(days=2)))
    db.session.commit()
    retention.run(now)
    left = {f for f in os.listdir(folder)}
    assert {'new.jpg', 'kept.jpg'} <= left and not {'old.jpg', 'ancient.jpg'} & left
    assert rows['old'].photo is None and rows['kept'].photo and not FreshnessCheck.query.filter_by(token='unused').count()


def test_demo_samples_say_they_are_samples(app):
    from app.seed import seed
    seed()
    l = Listing.query.filter_by(item='Jasmine (malli)').one()
    page = client(app, User.query.filter_by(phone='9000000005').one()).get(f'/item/{l.id}').get_data(as_text=True)
    assert 'Demo sample, not a live photo' in page and "by Greeni's clock" not in page


def test_two_copies_of_one_check_save_once(app, shop):
    if db.engine.dialect.name != 'postgresql':
        pytest.skip('needs PostgreSQL: in-memory SQLite is one connection')
    token, gate, got = start(shop['c'], shop['l']), threading.Barrier(2), []
    lid, real = shop['l'].id, vision.judge

    def slow(frames):
        gate.wait(10)
        return {'verdict': 'fresh', 'score': -2.0, 'mixed': False}
    vision.judge = slow

    def go():
        with app.app_context():
            try:
                freshness.finish(db.session.get(Listing, lid), token, [shot(), shot(6)], 'h2', 'shade', 10**8)
                got.append('ok')
            except freshness.CheckError:
                got.append('no')
            finally:
                db.session.remove()
    ts = [threading.Thread(target=go) for _ in range(2)]
    [t.start() for t in ts], [t.join(20) for t in ts]
    vision.judge = real
    assert sorted(got) == ['no', 'ok'] and len(saved()) == 1


def test_the_real_model_on_real_photos(app):
    """Runs where the model file is installed (`flask init-db`)."""
    app.config['FRESHNESS_AI'] = True
    if not vision.available():
        pytest.skip('model not installed')
    im = Image.open(FLOWER.replace('marigold', 'mullai')).convert('RGB')
    frames = [im, im.crop((4, 4, *im.size))]
    assert vision.judge(frames)['verdict'] == 'fresh'
    page = Image.new('RGB', (800, 600), 'white')
    from PIL import ImageDraw
    for y in range(20, 580, 24):
        ImageDraw.Draw(page).text((20, y), 'Invoice number 4471, total due in thirty days ' * 2, fill='black')
    assert vision.judge([page, page])['verdict'] == 'not_flower'


def test_a_tampered_model_download_is_thrown_away(app, tmp_path, monkeypatch):
    app.config['MODEL_DIR'] = str(tmp_path / 'm')
    monkeypatch.setattr(vision.urllib.request, 'urlopen', lambda *a, **k: io.BytesIO(b'something else'))
    assert vision.fetch() is False and os.listdir(tmp_path / 'm') == []
