"""Audit phase 6: photo access, rate limits, start-up checks and monitoring."""
from datetime import timedelta

from app.models import Complaint, GardenPhoto, RateCounter, User, db, utcnow
from app.services import ratelimit
from app.services import orders as flow

from .test_safety import picked
from .test_web import login


def as_user(app, user):
    c = app.test_client()
    login(c, user.phone)
    return c


def test_private_photos_only_for_people_on_the_order(app, people):
    p = people
    o = picked(p)
    o.pickup_photo = 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.jpg'
    db.session.commit()
    stranger = User(phone='9000000030', name='Stranger', area_key='cbe-rs-puram')
    db.session.add(stranger)
    db.session.commit()
    url = f'/media/{o.pickup_photo}'
    from app.services.media_access import can_see
    assert can_see(p['buyer'], o.pickup_photo) and can_see(p['seller'], o.pickup_photo)
    assert can_see(p['rider'], o.pickup_photo) and can_see(p['admin'], o.pickup_photo)
    assert not can_see(stranger, o.pickup_photo)
    assert as_user(app, stranger).get(url).status_code == 404
    db.session.add(GardenPhoto(user_id=stranger.id, photo='bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb.jpg'))
    db.session.commit()
    assert can_see(stranger, 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb.jpg')
    assert not can_see(p['buyer'], 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb.jpg')
    assert can_see(stranger, p['listing'].photo)          # listing photos are for everyone signed in


def test_rate_limit_counts_and_forgets(app, people):
    now = utcnow()
    for _ in range(5):
        ratelimit.hit('complaint', 1, now=now)
    db.session.commit()
    try:
        ratelimit.hit('complaint', 1, now=now)
        raise AssertionError('should be limited')
    except ratelimit.Limited:
        pass
    ratelimit.hit('complaint', 2, now=now)                 # someone else is not affected
    ratelimit.hit('complaint', 1, now=now + timedelta(days=1))   # the next window
    db.session.commit()
    assert RateCounter.query.count() == 3
    assert ratelimit.forget_old(now + timedelta(days=4)) == 3


def test_code_guessing_from_one_network_is_limited(app, people):
    c = app.test_client()
    c.post('/login', data={'phone': '9000000040'})
    codes = [c.post('/verify', data={'code': '000000'}).status_code for _ in range(31)]
    assert codes[-1] == 429


def test_requests_get_an_id(app, people):
    r = app.test_client().get('/healthz')
    assert len(r.headers['X-Request-Id']) >= 8
    r = app.test_client().get('/healthz', headers={'X-Request-Id': 'render-abc123'})
    assert r.headers['X-Request-Id'] == 'render-abc123'


def test_problems_panel(app, people):
    from app.models import Refund
    from app.services import monitor
    o = picked(people)
    db.session.add(Refund(key='gr_x', order_id=o.id, amount_paise=100, reason='t', status='failed'))
    db.session.commit()
    found = monitor.problems()
    assert any('refund' in x['text'].lower() for x in found)
    a = as_user(app, people['admin'])
    assert b'refund' in a.get('/admin/').data.lower()
