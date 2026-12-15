"""ChatGPT's next-phase review, as built: food lock, address confirmation, retention, stories, windows, facets."""
import os
from datetime import timedelta

import pytest

from app.models import Complaint, Listing, OtpCode, db, utcnow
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
    assert 'value="morning"' in page and 'value="evening"' in page and '7–10 am' in page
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
