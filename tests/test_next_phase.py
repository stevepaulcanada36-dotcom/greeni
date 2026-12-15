"""ChatGPT's next-phase review, as built: food lock, address confirmation, retention, stories, windows, facets."""
import os
from datetime import timedelta

import pytest

from app.models import Complaint, Listing, OtpCode, Order, db, utcnow
from app.services import orders as flow
from app.services import retention, storage

from .test_safety import picked


# ---------- Retention ----------

def _old_complaint(p, name, days=400):
    o = picked(p)
    flow.deliver(o, p['rider'], o.delivery_otp)
    c = Complaint(order_id=o.id, buyer_id=p['buyer'].id, kind='spoiled', photo=name, requested_paise=100,
                  created_at=utcnow() - timedelta(days=days))
    db.session.add(c)
    db.session.commit()
    return c


def test_retention_deletes_old_codes_and_complaint_photos_only(app, people, tmp_path):
    app.config['UPLOAD_FOLDER'] = str(tmp_path)
    storage.put('old.jpg', b'x')
    storage.put('new.jpg', b'y')
    old = _old_complaint(people, 'old.jpg')
    new = _old_complaint(people, 'new.jpg', days=30)
    db.session.add_all([OtpCode(phone='9000000071', code_hash='h', expires_at=utcnow(), created_at=utcnow() - timedelta(days=2)),
                        OtpCode(phone='9000000072', code_hash='h', expires_at=utcnow(), created_at=utcnow())])
    db.session.commit()
    assert retention.run() == (1, 1)
    assert not os.path.exists(tmp_path / 'old.jpg') and os.path.exists(tmp_path / 'new.jpg')
    db.session.refresh(old)
    db.session.refresh(new)
    assert old.photo is None and old.order_id and new.photo == 'new.jpg'       # the record stays
    assert retention.run() == (0, 0)                                            # safe to run again


def test_retention_retries_failed_deletes_and_spares_shared_files(app, people, tmp_path, monkeypatch):
    app.config['UPLOAD_FOLDER'] = str(tmp_path)
    c = _old_complaint(people, 'gone.jpg')
    calls = []

    def broken(name):
        calls.append(name)
        raise OSError('bucket unreachable')
    monkeypatch.setattr(storage, 'delete', broken)
    assert retention.run() == (0, 0)
    db.session.refresh(c)
    assert c.photo == 'gone.jpg' and calls == ['gone.jpg']                   # kept for the next run
    monkeypatch.undo()
    app.config['UPLOAD_FOLDER'] = str(tmp_path)
    assert retention.run() == (0, 1)                                            # missing file counts as deleted
    shared = _old_complaint(people, 'shared.jpg')
    people['listing'].photo = 'shared.jpg'
    storage.put('shared.jpg', b'z')
    db.session.commit()
    retention.run()
    assert os.path.exists(tmp_path / 'shared.jpg')                              # a listing still shows it
    db.session.refresh(shared)
    assert shared.photo is None


# ---------- Delivery windows ----------

def _checkout(app, people, slot, qty=3):
    return flow.create(people['buyer'], [(people['listing'], qty)], slot, people['buyer'].area_key, '12 Main Rd')


def test_a_window_takes_only_its_capacity_and_cancelling_gives_places_back(app, people):
    from app.models import DeliveryWindow
    from app.services import settings as cfg
    from app.services import windows
    cfg.put('window_capacity', 2)
    db.session.commit()
    people['listing'].qty_available = 50
    a = _checkout(app, people, 'morning')
    b = _checkout(app, people, 'morning')
    with pytest.raises(flow.FlowError, match='full'):
        _checkout(app, people, 'morning')
    db.session.rollback()
    w = DeliveryWindow.query.one()
    assert w.booked_count == 2 and a.delivery_window_id == w.id and windows.describe(a)
    flow.cancel(b, people['buyer'], 'changed my mind')
    db.session.refresh(w)
    assert w.booked_count == 1
    assert windows.release(b) is False                     # only once
    db.session.refresh(w)
    assert w.booked_count == 1
    c = _checkout(app, people, 'morning')                   # the freed place can be booked again
    assert c.delivery_window_id == w.id
    now_order = _checkout(app, people, 'now')
    assert now_order.delivery_window_id is None


def test_staff_cannot_set_capacity_below_bookings(app, people):
    from app.models import DeliveryWindow
    from app.services import windows
    people['listing'].qty_available = 50
    _checkout(app, people, 'evening')
    _checkout(app, people, 'evening')
    w = DeliveryWindow.query.one()
    with pytest.raises(ValueError, match='already booked'):
        windows.set_capacity(w, 1, True)
    windows.set_capacity(w, 5, False)
    db.session.commit()
    with pytest.raises(flow.FlowError, match='full'):       # closed to new bookings
        _checkout(app, people, 'evening')


def test_closed_window_cannot_be_booked_after_cutoff(app, people):
    from datetime import datetime
    from app.services import windows
    late = datetime(2026, 12, 15, 16, 31)                   # 10:01 pm in India: tomorrow morning has closed
    day = windows.next_date('morning', late)
    assert day.isoformat() == '2026-12-17'
    early = datetime(2026, 12, 15, 10, 0)                   # 3:30 pm: today's evening closed at 2 pm
    assert windows.next_date('evening', early).isoformat() == '2026-12-16'


def test_cart_shows_window_choices(app, people):
    from .test_accountability import client_for
    from flask import session  # noqa: F401
    c = client_for(app, people['buyer'])
    c.post('/cart/add', data={'listing_id': people['listing'].id})
    page = c.get('/cart').data.decode()
    assert 'value="morning|' in page and 'value="evening|' in page and '7–10 am' in page
    a = client_for(app, people['admin'])
    _checkout(app, people, 'morning')
    assert '1 of 20 booked' in a.get('/admin/windows').data.decode()


# ---------- Flower type and colour ----------

def test_buyers_filter_by_flower_and_colour_growers_set(app, people):
    from .test_accountability import client_for
    p = people
    rose = Listing(seller=p['seller'], item='Red rose', category='flower', unit='piece', price_paise=1200,
                   qty_available=5, photo='r.jpg', flower_type='rose', colour='red', uses='gift',
                   expires_at=utcnow() + timedelta(days=1))
    db.session.add(rose)
    db.session.commit()                 # the marigold listing has no type or colour (older listing)
    c = client_for(app, p['buyer'])
    mine, theirs = f'/item/{rose.id}"'.encode(), f"/item/{p['listing'].id}\"".encode()
    page = c.get('/').data
    assert mine in page and theirs in page                       # no filter: both, unset ones included
    page = c.get('/?type=rose&colour=red').data
    assert mine in page and theirs not in page
    assert theirs not in c.get('/?colour=yellow').data and mine not in c.get('/?colour=yellow').data
    assert mine in c.get('/search?type=rose').data               # browse by flower without typing
    assert mine in c.get('/collections/gifting?colour=red').data
    assert mine not in c.get('/collections/pooja?colour=red').data
    assert mine in c.get('/?type=nonsense').data                 # unknown values are ignored
    assert b'type=rose' in c.get('/?type=rose&f=gift').data      # kept in the other links


def test_growers_choose_from_the_lists_and_leaves_get_none(app, people):
    from .test_accountability import client_for, jpeg
    s = client_for(app, people['seller'])
    base = {'item': 'Tulsi', 'category': 'leaf', 'unit': 'bunch', 'price': '20', 'qty': '5', 'uses': 'pooja'}
    s.post('/sell/new', data=dict(base, flower_type='rose', colour='red', photo=(jpeg(), 't.jpg')),
           content_type='multipart/form-data')
    leaf = Listing.query.filter_by(item='Tulsi').one()
    assert leaf.flower_type is None and leaf.colour is None
    r = s.post('/sell/new', data=dict(base, item='Odd', category='flower', flower_type='tulip', photo=(jpeg(), 'o.jpg')),
               content_type='multipart/form-data')
    assert r.status_code in (200, 400) and Listing.query.filter_by(item='Odd').first() is None


def test_window_orders_reach_riders_only_an_hour_before_the_window(app, people):
    from app.services import windows
    from app.models import Notification
    p = people
    o = _checkout(app, p, 'morning')
    flow.confirm_payment(o, p['buyer'])
    flow.accept(o, p['seller'])
    flow.mark_ready(o, p['seller'])                        # packed the evening before
    opens = windows.dispatch_from(o)
    assert o.status == 'ready' and o.ready_at == opens and o.riders_told_at is None
    with pytest.raises(flow.FlowError, match='later delivery window'):
        flow.rider_accept(o, p['rider'])
    from .test_accountability import client_for
    assert f'/ride/job/{o.id}'.encode() not in client_for(app, p['rider']).get('/ride/').data
    flow.sweep(opens - timedelta(minutes=5))               # the no-rider timer hasn't started
    db.session.refresh(o)
    assert o.status == 'ready' and o.riders_told_at is None
    told = Notification.query.filter_by(user_id=p['rider'].id).count()
    assert flow.tell_riders_due(opens + timedelta(minutes=1)) == 1
    assert flow.tell_riders_due(opens + timedelta(minutes=2)) == 0     # only once
    assert Notification.query.filter_by(user_id=p['rider'].id).count() == told + 1
    db.session.refresh(o)
    o.ready_at = utcnow() - timedelta(minutes=1)           # the window's hour has come
    db.session.commit()
    flow.rider_accept(o, p['rider'])
    assert o.status == 'rider'


def test_now_orders_still_go_to_riders_at_once(app, people):
    p = people
    o = _checkout(app, p, 'now')
    flow.confirm_payment(o, p['buyer'])
    flow.accept(o, p['seller'])
    flow.mark_ready(o, p['seller'])
    assert o.riders_told_at is not None
    flow.rider_accept(o, p['rider'])
    assert o.status == 'rider'


def test_checkout_keeps_the_day_the_buyer_chose_or_refuses(app, people):
    from datetime import datetime
    from app.services import windows
    from app.models import DeliveryWindow
    p = people
    before = datetime(2026, 12, 15, 8, 29)                 # 1:59 pm in India: today's evening still open
    day = windows.next_date('evening', before)
    assert day.isoformat() == '2026-12-15' and windows.bookable('evening', day, before)
    after = datetime(2026, 12, 15, 8, 31)                  # 2:01 pm: it closed while the buyer was paying
    with pytest.raises(windows.WindowFull, match='just closed'):
        o = Order(buyer=p['buyer'], seller=p['seller'], drop_area=p['buyer'].area_key, slot='evening')
        windows.reserve(o, 'evening', p['buyer'].area_key, now=after, chosen=day)
    db.session.rollback()
    assert DeliveryWindow.query.count() == 0               # nothing was booked for tomorrow instead


def test_cart_posts_the_chosen_day(app, people):
    from .test_accountability import client_for
    from app.services import windows
    p = people
    c = client_for(app, p['buyer'])
    for _ in range(9):
        c.post('/cart/add', data={'listing_id': p['listing'].id, 'op': 'inc'}, headers={'Accept': 'application/json'})
    day = windows.next_date('morning')
    assert f'value="morning|{day.isoformat()}"'.encode() in c.get('/cart').data
    c.post('/cart', data={'slot': f'morning|{day.isoformat()}', 'address_note': '12 Main Rd'})
    o = Order.query.order_by(Order.id.desc()).first()
    assert o and o.delivery_window.service_date == day
    for _ in range(9):
        c.post('/cart/add', data={'listing_id': p['listing'].id, 'op': 'inc'}, headers={'Accept': 'application/json'})
    n = Order.query.count()
    c.post('/cart', data={'slot': 'morning', 'address_note': '12 Main Rd'})   # an old page without a day
    assert Order.query.count() == n


def test_subscription_form_offers_only_an_address_in_the_buyers_area(app, people):
    from .test_accountability import client_for
    p = people
    other = _checkout(app, p, 'now')
    other.drop_area, other.address_note = 'cbe-peelamedu', '5 Far St, Peelamedu'
    db.session.commit()
    page = client_for(app, p['buyer']).get(f"/subscribe/{p['listing'].id}").data
    assert b'5 Far St' not in page


def test_a_failed_transfer_that_may_have_gone_stays_reserved(app, people):
    from app.models import Payout
    from app.services import reconcile
    p = people
    p['seller'].upi_id = 'meena@ok'
    o = _checkout(app, p, 'now')
    pay = Payout(order_id=o.id, user_id=p['seller'].id, kind='seller', amount_paise=5000, status='pending')
    db.session.add(pay)
    db.session.commit()
    b = reconcile.start_batch([pay.id], p['admin'])
    db.session.commit()
    reconcile.fail_batch(b, p['admin'], 'Bank app showed an error', sent=True)
    db.session.commit()
    assert pay.batch_id == b.id and b.status == 'sending' and 'Check the bank' in b.note
    assert all(pay.id not in [x.id for x in ps] for _, ps, _ in reconcile.owed())   # not offered again
    reconcile.confirm_batch(b, p['admin'], 'UPI123456', 5000)                        # the bank shows it went
    db.session.commit()
    assert pay.status == 'paid'
    assert all(pay.id not in [x.id for x in ps] for _, ps, _ in reconcile.owed())


def test_growers_get_until_three_hours_before_the_window_to_accept(app, people):
    from app.services import windows
    p = people
    o = _checkout(app, p, 'morning')
    flow.confirm_payment(o, p['buyer'])
    deadline = windows.accept_by(o, 10)
    assert deadline == o.delivery_window.starts_at - timedelta(hours=3)
    flow.sweep(o.paid_at + timedelta(minutes=30))           # 10 minutes have long passed: still waiting
    db.session.refresh(o)
    assert o.status == 'placed'
    flow.sweep(deadline + timedelta(minutes=1))
    db.session.refresh(o)
    assert o.status == 'cancelled'
    now_order = _checkout(app, p, 'now')
    flow.confirm_payment(now_order, p['buyer'])
    assert windows.accept_by(now_order, 10) == now_order.paid_at + timedelta(minutes=10)


def test_a_full_window_offers_the_next_day_with_space(app, people):
    from datetime import datetime
    from app.models import DeliveryWindow
    from app.services import windows
    area = people['buyer'].area_key
    now = datetime(2026, 12, 15, 4, 0)                      # 9:30 am in India
    first = windows.next_date('morning', now)               # tomorrow morning
    full = windows._row(area, 'morning', first, now)
    full.capacity, full.booked_count = 2, 2
    db.session.commit()
    before = DeliveryWindow.query.count()
    morning = {c: (d, left) for c, d, _, left in windows.choices(area, now)}['morning']
    assert morning == (first + timedelta(days=1), 20)       # the day after, with the default places
    assert DeliveryWindow.query.count() == before           # looking doesn't create rows
    nxt = windows._row(area, 'morning', first + timedelta(days=1), now)
    nxt.active = False                                      # closed by staff: skip it too
    db.session.commit()
    morning = {c: (d, left) for c, d, _, left in windows.choices(area, now)}['morning']
    assert morning[0] == first + timedelta(days=2)
    for i in range(1, 3):                                   # every day ahead full: shown as full
        w = windows._row(area, 'morning', first + timedelta(days=i), now)
        w.active, w.capacity, w.booked_count = True, 1, 1
    db.session.commit()
    morning = {c: (d, left) for c, d, _, left in windows.choices(area, now)}['morning']
    assert morning == (first, 0)
    o = Order(buyer=people['buyer'], seller=people['seller'], drop_area=area, slot='morning')
    with pytest.raises(windows.WindowFull):                 # and it really can't be booked
        windows.reserve(o, 'morning', area, now=now, chosen=first)
    db.session.rollback()


def test_pages_cannot_be_framed_unless_a_local_demo_recording_asks(app, monkeypatch):
    from app.config import DevelopmentConfig, ProductionConfig, TestingConfig
    assert app.test_client().get('/login').headers.get('X-Frame-Options') == 'DENY'
    monkeypatch.setenv('GREENI_ALLOW_FRAMING', '1')
    # the switch exists only on the development config: production and tests can't turn it on
    assert not hasattr(ProductionConfig, 'ALLOW_FRAMING') and not hasattr(TestingConfig, 'ALLOW_FRAMING')
    assert hasattr(DevelopmentConfig, 'ALLOW_FRAMING')
