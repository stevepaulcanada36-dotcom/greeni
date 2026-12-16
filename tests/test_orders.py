from datetime import timedelta

import pytest

from app.models import Order, Payout, utcnow
from app.services import orders as flow


def make_paid(p, qty=3):
    o = flow.create(p['buyer'], [(p['listing'], qty)], 'now', p['buyer'].area_key, '12 Main Rd')
    flow.confirm_payment(o, p['buyer'])
    return o


def test_happy_path_with_short_weight(people):
    p = people
    o = make_paid(p)
    assert o.status == 'placed' and o.paid_paise == 18000 + 3800
    assert p['listing'].qty_available == 7
    flow.accept(o, p['seller'])
    flow.mark_ready(o, p['seller'])
    flow.rider_accept(o, p['rider'])
    with pytest.raises(flow.FlowError):  # first order needs the garden photo
        flow.pickup(o, p['rider'], {o.items[0].id: 2.5}, 'scale.jpg', code=o.pickup_otp)
    flow.pickup(o, p['rider'], {o.items[0].id: 2.5}, 'scale.jpg', 'garden.jpg', code=o.pickup_otp)
    assert o.final_subtotal_paise == 15000 and o.refunded_paise == 3000
    assert p['seller'].home_checked
    with pytest.raises(flow.FlowError):
        flow.deliver(o, p['rider'], '0000' if o.delivery_otp != '0000' else '1111')
    flow.deliver(o, p['rider'], o.delivery_otp)
    assert o.status == 'delivered'
    assert flow.sweep() == 0  # window still open
    assert flow.sweep(utcnow() + timedelta(hours=4)) == 1
    assert o.status == 'settled'
    pay = {x.kind: x.amount_paise for x in Payout.query.filter_by(order_id=o.id)}
    assert pay['seller'] == 12000 and pay['rider'] == 3800


def test_weight_never_raises_the_bill(people):
    p = people
    o = make_paid(p)
    flow.accept(o, p['seller']); flow.mark_ready(o, p['seller']); flow.rider_accept(o, p['rider'])
    flow.pickup(o, p['rider'], {o.items[0].id: 9}, 's.jpg', 'g.jpg', code=o.pickup_otp)
    assert o.final_subtotal_paise == o.subtotal_paise and o.refunded_paise == 0


def test_minimum_order_and_radius(people):
    p = people
    with pytest.raises(flow.FlowError, match='Minimum'):
        flow.create(p['buyer'], [(p['listing'], 1)], 'now', p['buyer'].area_key, '')
    with pytest.raises(flow.FlowError, match='outside'):
        flow.create(p['buyer'], [(p['listing'], 3)], 'now', 'che-adyar', '')


def test_seller_timeout_refunds_and_restocks(people):
    p = people
    o = make_paid(p)
    flow.sweep(utcnow() + timedelta(minutes=11))
    assert o.status == 'cancelled' and o.refunded_paise == o.paid_paise
    assert p['listing'].qty_available == 10


def test_no_rider_cancels(people):
    p = people
    o = make_paid(p)
    flow.accept(o, p['seller']); flow.mark_ready(o, p['seller'])
    flow.sweep(utcnow() + timedelta(minutes=11))
    assert o.status == 'cancelled'


def test_wrong_people_cannot_act(people):
    p = people
    o = make_paid(p)
    with pytest.raises(flow.FlowError):
        flow.rider_accept(o, p['rider'])  # not ready yet
    flow.accept(o, p['seller']); flow.mark_ready(o, p['seller'])
    with pytest.raises(flow.FlowError):
        flow.rider_accept(o, p['seller'])  # seller is no rider
    with pytest.raises(flow.FlowError):
        flow.rate(o, p['buyer'], 'seller', 5)  # not delivered


def _delivered(p):
    o = make_paid(p)
    flow.accept(o, p['seller']); flow.mark_ready(o, p['seller']); flow.rider_accept(o, p['rider'])
    flow.pickup(o, p['rider'], {o.items[0].id: 3}, 's.jpg', 'g.jpg', code=o.pickup_otp)
    flow.deliver(o, p['rider'], o.delivery_otp)
    return o


def test_first_small_complaint_auto_refunds(people):
    o = _delivered(people)
    c = flow.complain(o, people['buyer'], 'spoiled', 'soft', 'c.jpg', 5000)
    assert c.status == 'refunded' and o.status == 'delivered' and o.refunded_paise == 5000
    flow.sweep(utcnow() + timedelta(hours=4))
    pay = {x.kind: x.amount_paise for x in Payout.query.filter_by(order_id=o.id)}
    assert pay['seller'] == 10400  # (180 - 50) * 80%


def test_big_complaint_goes_to_admin(people):
    p = people
    o = _delivered(p)
    c = flow.complain(o, p['buyer'], 'spoiled', '', 'c.jpg', 15000)
    assert c.status == 'open' and o.status == 'disputed'
    # The grower's share waits for the decision; the rider's fee doesn't, since a flower complaint never touches it.
    assert flow.sweep(utcnow() + timedelta(hours=4)) == 1
    assert o.status == 'disputed'
    assert {x.kind for x in Payout.query.filter_by(order_id=o.id)} == {'rider'}
    assert flow.sweep(utcnow() + timedelta(hours=5)) == 0      # released once
    flow.resolve(c, p['admin'], 0)
    assert c.status == 'rejected'
    flow.sweep(utcnow() + timedelta(hours=4))
    assert o.status == 'settled'
    pays = Payout.query.filter_by(order_id=o.id).all()
    assert sorted(x.kind for x in pays) == ['gateway', 'platform', 'rider', 'seller']
    assert sum(x.amount_paise for x in pays) == o.paid_paise - o.refunded_paise


def test_ratings_once_each_way(people):
    p = people
    o = _delivered(p)
    flow.rate(o, p['buyer'], 'seller', 5)
    flow.rate(o, p['buyer'], 'rider', 4)
    flow.rate(o, p['rider'], 'buyer', 5)
    with pytest.raises(flow.FlowError):
        flow.rate(o, p['buyer'], 'seller', 5)
    with pytest.raises(flow.FlowError):
        flow.rate(o, p['seller'], 'rider', 1)
    assert p['seller'].rating('seller') == (5.0, 1)
    assert p['seller'].seller_badge() == 'New, home checked'


def test_refused_pickup_strikes_seller(people):
    p = people
    o = make_paid(p)
    flow.accept(o, p['seller']); flow.mark_ready(o, p['seller']); flow.rider_accept(o, p['rider'])
    flow.refuse_pickup(o, p['rider'], 'spoiled')
    assert o.status == 'cancelled' and p['seller'].seller_strikes == 1
    assert Order.query.count() == 1
