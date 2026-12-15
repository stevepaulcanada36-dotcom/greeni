"""Flowers-first launch, stories instead of a feed, and daily flower subscriptions."""
from datetime import datetime, timedelta

from app.models import Listing, Notification, Order, Post, Subscription, User, db, utcnow
from app.services import settings as cfg
from app.services import subscriptions as subs
from tests.test_web import login


def test_vegetables_and_fruit_are_off_until_fssai(app, people):
    veg = Listing(seller=people['seller'], item='Brinjal', category='veg', unit='kg', price_paise=4000,
                  qty_available=5, photo='x.jpg', expires_at=people['listing'].expires_at)
    db.session.add(veg)
    db.session.commit()
    assert not veg.is_live and people['listing'].is_live
    c = app.test_client()
    login(c, people['buyer'].phone)
    home = c.get('/').data
    assert b'Brinjal' not in home and b'Soon' in home
    s = app.test_client()
    login(s, people['seller'].phone)
    r = s.get('/sell/new').data
    assert b'value="veg"' not in r and b'FSSAI' in r
    cfg.put('sell_veg', 1)            # a setting alone is not enough
    db.session.commit()
    assert not veg.is_live and b'Brinjal' not in c.get('/').data
    assert c.get(f'/item/{veg.id}').status_code == 404
    assert cfg.validate('sell_veg', '1')[1]            # and the admin form refuses it
    app.config['FSSAI_LICENCE'] = '12345678901234'     # after FSSAI registration
    assert veg.is_live
    assert b'Brinjal' in c.get('/').data


def test_no_feed_stories_open_in_shop(app, people):
    p = Post(author_id=people['seller'].id, kind='ready', caption='Buds picked at 6', photo='x.jpg',
             listing_id=people['listing'].id)
    old = Post(author_id=people['seller'].id, kind='tip', caption='Old tip', photo='y.jpg',
               created_at=utcnow() - timedelta(days=2))
    db.session.add_all([p, old])
    db.session.commit()
    c = app.test_client()
    login(c, people['buyer'].phone)
    assert c.get('/feed').status_code == 302          # feed is gone
    home = c.get('/').data
    assert b'id="story"' in home and b'Buds picked at 6' in home
    assert b'Old tip' not in home                     # older than 24 h: profile only
    prof = c.get(f"/seller/{people['seller'].id}?tab=posts").data
    assert b'/post/' not in prof and b'Garden posts' not in prof        # no public archive of posts
    r = c.get(f'/post/{p.id}')                                          # a live story opens in the shop pop-up
    assert r.status_code == 302 and f'story={p.id}' in r.headers['Location']
    r = c.get(f'/post/{old.id}')                                        # an old one leads to the grower's shop
    assert r.status_code == 302 and f"/seller/{people['seller'].id}" in r.headers['Location']
    s = app.test_client()
    login(s, people['seller'].phone)
    assert s.get(f'/post/{old.id}').status_code == 200                  # the grower still sees their own
    assert c.post(f'/post/{p.id}/like').status_code in (404, 405)


def test_flowers_come_off_sale_at_9pm(app, people):
    from app.views.seller import expiry_for
    exp = expiry_for('flower') + timedelta(hours=5, minutes=30)   # back to India time
    assert exp.hour == 21 and exp.minute == 0
    assert expiry_for('fruit') - utcnow() > timedelta(days=3)


def test_daily_flowers_make_tomorrows_order(app, people):
    c = app.test_client()
    login(c, people['buyer'].phone)
    l = people['listing']
    r = c.post(f'/subscribe/{l.id}', data={'qty': '1', 'days': [str(d) for d in range(7)],
                                          'address_note': '12 Main Rd'})
    assert r.status_code == 302
    s = Subscription.query.one()
    # Before the cut-off nothing happens; after it, one order for tomorrow morning
    morning = datetime(2026, 12, 9, 3, 0)         # 8:30 am India time
    evening = datetime(2026, 12, 9, 13, 0)        # 6:30 pm India time
    assert subs.make_due(morning) == 0
    assert subs.make_due(evening) == 1
    assert subs.make_due(evening) == 0            # only once per day
    o = Order.query.one()
    assert o.subscription_id == s.id and o.slot == 'morning' and o.status == 'pending_payment'
    assert o.subtotal_paise == 6000               # below the ₹150 one-off minimum, allowed for daily
    assert any('Pay by 9 pm' in n.text for n in Notification.query.filter_by(user_id=people['buyer'].id))
    assert b'Pay for tomorrow' in c.get('/subscriptions').data
    c.post('/subscriptions', data={'id': s.id, 'action': 'pause'})
    assert not db.session.get(Subscription, s.id).active
    db.session.refresh(o)
    assert o.status == 'cancelled'                # pausing also drops tomorrow's unpaid order
    assert b'Pay for tomorrow' not in c.get('/subscriptions').data


def test_daily_only_on_chosen_days(app, people):
    s = Subscription(buyer_id=people['buyer'].id, listing_id=people['listing'].id, qty=1, days='4')  # Fridays
    db.session.add(s)
    db.session.commit()
    wed_evening = datetime(2026, 12, 9, 13, 0)    # Wed; tomorrow is Thursday
    thu_evening = datetime(2026, 12, 10, 13, 0)   # tomorrow is Friday
    assert subs.make_due(wed_evening) == 0
    assert subs.make_due(thu_evening) == 1


def test_seller_posts_and_admin_pages(app, people):
    s = app.test_client()
    login(s, people['seller'].phone)
    assert s.get('/sell/posts').status_code == 200
    assert s.get('/sell/post/new').status_code == 200
    assert s.get('/notifications').status_code == 200
    a = app.test_client()
    login(a, people['admin'].phone)
    for url in ['/admin/insights?days=7', '/admin/moderation', '/admin/settings']:
        assert a.get(url).status_code == 200, url
    assert b'FSSAI' in a.get('/admin/settings').data


def test_pickup_code_needed(app, people):
    import pytest
    from app.services import orders as flow
    from tests.test_orders import make_paid
    p = people
    o = make_paid(p)
    flow.accept(o, p['seller']); flow.mark_ready(o, p['seller']); flow.rider_accept(o, p['rider'])
    assert any(o.pickup_otp in n.text for n in Notification.query.filter_by(user_id=p['seller'].id))
    with pytest.raises(flow.FlowError):
        flow.pickup(o, p['rider'], {o.items[0].id: 2}, 's.jpg', 'g.jpg', code='x')
    flow.pickup(o, p['rider'], {o.items[0].id: 2}, 's.jpg', 'g.jpg', code=o.pickup_otp)
    assert o.status == 'picked'
