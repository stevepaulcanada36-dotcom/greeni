"""Two requests acting on the same order or stock at once.

Each test plays the slower request by giving it a stale copy: the object still says what that request read
before the faster one committed (set_committed_value changes what Python sees without touching the
database). The database's conditional UPDATE must then refuse the second change.
"""
from datetime import timedelta

import pytest
from sqlalchemy.orm.attributes import set_committed_value

from app.models import Listing, Order, Payout, User, db, utcnow
from app.services import orders as flow


def _stale(obj, **values):
    for k, v in values.items():
        set_committed_value(obj, k, v)


def make_paid(p, qty=3):
    o = flow.create(p['buyer'], [(p['listing'], qty)], 'now', p['buyer'].area_key, '12 Main Rd')
    flow.confirm_payment(o, p['buyer'])
    return o


def ready_order(p):
    o = make_paid(p)
    flow.accept(o, p['seller'])
    flow.mark_ready(o, p['seller'])
    return o


def second_rider(p, phone='9000000010'):
    r = User(phone=phone, name='Bala', area_key='cbe-rs-puram', rider_status='approved', rider_online=True)
    db.session.add(r)
    db.session.commit()
    return r


def other_buyer():
    b = User(phone='9000000006', name='Kavya', area_key='cbe-saibaba-colony')
    db.session.add(b)
    db.session.commit()
    return b


def test_stock_is_held_when_the_order_is_made_and_freed_if_unpaid(people):
    p = people
    o = flow.create(p['buyer'], [(p['listing'], 4)], 'now', p['buyer'].area_key, '')
    assert p['listing'].qty_available == 6          # held while paying
    flow.sweep(utcnow() + timedelta(minutes=16))     # payment window (15 min) ran out
    assert o.status == 'cancelled' and o.refunded_paise == 0
    assert p['listing'].qty_available == 10


def test_paying_does_not_take_stock_twice(people):
    p = people
    make_paid(p, 3)
    assert p['listing'].qty_available == 7


def test_two_buyers_cannot_both_get_the_last_flowers(people):
    p = people
    first = flow.create(p['buyer'], [(p['listing'], 6)], 'now', p['buyer'].area_key, '')
    _stale(p['listing'], qty_available=10)          # the second request read 10 before the first committed
    with pytest.raises(flow.FlowError, match='Only 4 kg of Marigold left'):
        flow.create(other_buyer(), [(p['listing'], 5)], 'now', 'cbe-saibaba-colony', '')
    db.session.expire_all()
    assert p['listing'].qty_available == 4
    assert Order.query.count() == 1 and first.status == 'pending_payment'


def test_two_riders_cannot_take_the_same_job(people):
    p = people
    o = ready_order(p)
    bala = second_rider(p)
    flow.rider_accept(o, p['rider'])
    _stale(o, status='ready', rider_id=None)
    with pytest.raises(flow.FlowError, match='Another rider took this job'):
        flow.rider_accept(o, bala)
    db.session.expire_all()
    assert o.rider_id == p['rider'].id and o.status == 'rider'


def test_a_rider_cannot_hold_two_jobs_even_if_the_check_is_raced(people, monkeypatch):
    p = people
    a, b = ready_order(p), ready_order(p)
    flow.rider_accept(a, p['rider'])
    monkeypatch.setattr(flow, 'rider_busy', lambda r: None)   # as if both accepts passed the check at once
    with pytest.raises(flow.FlowError, match='Finish your current delivery first'):
        flow.rider_accept(b, p['rider'])
    db.session.expire_all()
    assert b.status == 'ready' and b.rider_id is None


def test_payout_happens_once_when_the_sweep_runs_twice(people):
    p = people
    o = ready_order(p)
    flow.rider_accept(o, p['rider'])
    flow.pickup(o, p['rider'], {o.items[0].id: 3}, 's.jpg', 'g.jpg', code=o.pickup_otp)
    flow.deliver(o, p['rider'], o.delivery_otp)
    later = utcnow() + timedelta(hours=4)
    assert flow.sweep(later) == 1
    _stale(o, status='delivered')                     # a second sweep that loaded the order earlier
    with pytest.raises(flow.FlowError, match='already paid out'):
        flow.settle(o)
    assert flow.sweep(later) == 0
    assert Payout.query.filter_by(order_id=o.id).count() == 4


def test_seller_cannot_accept_an_order_the_sweep_just_cancelled(people):
    p = people
    o = make_paid(p)
    flow.sweep(utcnow() + timedelta(minutes=11))      # seller too late: cancelled and refunded
    _stale(o, status='placed')
    with pytest.raises(flow.FlowError):
        flow.accept(o, p['seller'])
    db.session.expire_all()
    assert o.status == 'cancelled' and p['listing'].qty_available == 10


def test_cancel_twice_refunds_and_restocks_once(people):
    p = people
    o = make_paid(p)
    flow.cancel(o, p['buyer'], 'Changed my mind')
    _stale(o, status='placed')
    with pytest.raises(flow.FlowError):
        flow.cancel(o, p['buyer'], 'Changed my mind')
    db.session.expire_all()
    assert o.refunded_paise == o.paid_paise and p['listing'].qty_available == 10


def test_complaint_and_payout_at_the_same_moment(people):
    p = people
    o = ready_order(p)
    flow.rider_accept(o, p['rider'])
    flow.pickup(o, p['rider'], {o.items[0].id: 3}, 's.jpg', 'g.jpg', code=o.pickup_otp)
    flow.deliver(o, p['rider'], o.delivery_otp)
    flow.settle(o)                                     # payout won the race
    _stale(o, status='delivered')
    with pytest.raises(flow.FlowError, match='paid out'):
        flow.complain(o, p['buyer'], 'wilted', 'Brown edges', 'c.jpg', 5000)
    db.session.expire_all()
    assert o.status == 'settled' and o.complaints == []


def test_two_admins_cannot_both_refund_one_complaint(people):
    p = people
    o = ready_order(p)
    flow.rider_accept(o, p['rider'])
    flow.pickup(o, p['rider'], {o.items[0].id: 3}, 's.jpg', 'g.jpg', code=o.pickup_otp)
    flow.deliver(o, p['rider'], o.delivery_otp)
    c = flow.complain(o, p['buyer'], 'wilted', 'Brown edges', 'c.jpg', 15000)   # too big to auto-refund
    assert o.status == 'disputed'
    flow.resolve(c, p['admin'], 5000)
    _stale(c, status='open')
    with pytest.raises(flow.FlowError, match='Already decided'):
        flow.resolve(c, p['admin'], 5000)
    db.session.expire_all()
    assert o.refunded_paise == 5000 and o.status == 'delivered'


def test_missing_weight_leaves_the_order_waiting_for_pickup(people):
    p = people
    o = ready_order(p)
    flow.rider_accept(o, p['rider'])
    with pytest.raises(flow.FlowError, match='Enter the weight'):
        flow.pickup(o, p['rider'], {}, 's.jpg', 'g.jpg', code=o.pickup_otp)
    db.session.expire_all()
    assert o.status == 'rider'
