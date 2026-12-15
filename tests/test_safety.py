"""Phase 1 of the production audit: delivery, distance, stock edits, daily orders and settings."""
from datetime import timedelta

import pytest

from app.models import Order, StockMove, Subscription, db, utcnow
from app.services import orders as flow
from app.services import settings as cfg
from app.services import subscriptions

from .test_web import login


def ready(p, qty=3):
    o = flow.create(p['buyer'], [(p['listing'], qty)], 'now', p['buyer'].area_key, '')
    flow.confirm_payment(o, p['buyer'])
    flow.accept(o, p['seller'])
    flow.mark_ready(o, p['seller'])
    return o


def picked(p):
    o = ready(p)
    flow.rider_accept(o, p['rider'])
    flow.pickup(o, p['rider'], {o.items[0].id: 3}, 's.jpg', 'g.jpg', code=o.pickup_otp)
    return o


# Buyer not home
def test_rider_cannot_mark_absent_without_reporting_and_waiting(people):
    p = people
    o = picked(p)
    with pytest.raises(flow.FlowError, match='First tell us'):
        flow.mark_absent(o, p['rider'])
    with pytest.raises(flow.FlowError, match='at least twice'):
        flow.report_absent(o, p['rider'], 1)
    flow.report_absent(o, p['rider'], 3)
    with pytest.raises(flow.FlowError, match='wait 10 more minutes'):
        flow.mark_absent(o, p['rider'])
    with pytest.raises(flow.FlowError, match='wait 1 more minute'):
        flow.mark_absent(o, p['rider'], now=utcnow() + timedelta(minutes=9, seconds=30))
    flow.mark_absent(o, p['rider'], now=utcnow() + timedelta(minutes=10, seconds=5))
    assert o.status == 'delivered' and o.buyer_absent and o.absent_calls == 3
    texts = [n.text for n in p['buyer'].notifications] if hasattr(p['buyer'], 'notifications') else []
    from app.models import Notification
    assert Notification.query.filter(Notification.user_id == p['buyer'].id,
                                     Notification.text.contains('at your door')).count() == 1


def test_buyer_marked_absent_can_dispute_and_admin_decides(people):
    p = people
    o = picked(p)
    flow.report_absent(o, p['rider'], 2)
    flow.mark_absent(o, p['rider'], now=utcnow() + timedelta(minutes=11))
    c = flow.complain(o, p['buyer'], 'not_absent', 'I was home, the bell never rang', None, 99999)
    assert o.status == 'disputed' and c.refund_paise == 0       # never automatic
    flow.resolve(c, p['admin'], o.subtotal_paise)
    assert o.refunded_paise == o.subtotal_paise


# Code guessing
def test_delivery_code_locks_after_five_wrong_tries(people):
    p = people
    o = picked(p)
    wrong = '0000' if o.delivery_otp != '0000' else '1111'
    for i in range(4):
        with pytest.raises(flow.FlowError, match=f'{4 - i} tries left'):
            flow.deliver(o, p['rider'], wrong)
    with pytest.raises(flow.FlowError, match='now locked'):
        flow.deliver(o, p['rider'], wrong)
    with pytest.raises(flow.FlowError, match='Too many wrong delivery codes'):
        flow.deliver(o, p['rider'], o.delivery_otp)            # even the right code: support must finish it
    db.session.expire_all()
    assert o.delivery_code_tries == 5 and o.status == 'picked'


def test_wrong_pickup_codes_are_counted(people):
    p = people
    o = ready(p)
    flow.rider_accept(o, p['rider'])
    wrong = '0000' if o.pickup_otp != '0000' else '1111'
    with pytest.raises(flow.FlowError, match='4 tries left'):
        flow.pickup(o, p['rider'], {o.items[0].id: 3}, 's.jpg', 'g.jpg', code=wrong)
    db.session.expire_all()
    assert o.pickup_code_tries == 1


# Distance
def test_rider_outside_the_radius_cannot_take_the_job(people):
    p = people
    o = ready(p)
    p['rider'].area_key = 'che-adyar'           # Chennai rider, Coimbatore pickup
    db.session.commit()
    with pytest.raises(flow.FlowError, match='outside'):
        flow.rider_accept(o, p['rider'])
    assert o.status == 'ready'


# Stock edits
def test_grower_edit_keeps_reserved_stock_aside(app, people):
    p = people
    l = p['listing']
    o = flow.create(p['buyer'], [(l, 5)], 'now', p['buyer'].area_key, '')     # 10 -> 5 free, 5 held
    flow.set_stock(l, 3 + 5, p['seller'])        # grower now has 8 in hand, 5 of them promised
    db.session.commit()
    assert l.qty_available == 3
    flow.cancel(o, p['buyer'], 'Changed my mind')
    assert l.qty_available == 8                  # never more than the grower actually has
    with pytest.raises(flow.FlowError, match='already promised'):
        o2 = flow.create(p['buyer'], [(l, 4)], 'now', p['buyer'].area_key, '')
        flow.set_stock(l, 2, p['seller'])
    reasons = [m.reason for m in StockMove.query.order_by(StockMove.id)]
    assert reasons[:3] == ['order_hold', 'grower_set', 'order_cancel']


def test_listing_form_counts_held_stock(app, people):
    from .conftest import jpeg
    p = people
    flow.create(p['buyer'], [(p['listing'], 4)], 'now', p['buyer'].area_key, '')
    c = app.test_client()
    login(c, p['seller'].phone)
    page = c.get(f"/sell/edit/{p['listing'].id}").get_data(as_text=True)
    assert 'value="10.0"' in page and 'already promised' in page
    data = {'item': 'Marigold', 'category': 'flower', 'unit': 'kg', 'price': '60', 'qty': '9',
            'harvest_date': '', 'note': ''}
    c.post(f"/sell/edit/{p['listing'].id}", data=data)
    db.session.expire_all()
    assert p['listing'].qty_available == 5


# Daily flowers
def test_daily_order_made_once_even_if_the_sweep_runs_twice(people, monkeypatch):
    p = people
    sub = Subscription(buyer_id=p['buyer'].id, listing_id=p['listing'].id, qty=3)
    db.session.add(sub)
    db.session.commit()
    evening = utcnow().replace(hour=14, minute=0)          # 7:30 pm in India
    assert subscriptions.make_due(evening) == 1
    sub.last_made = None                                    # as if a second sweep read it before the first saved
    db.session.commit()
    assert subscriptions.make_due(evening) == 0            # the unique (subscription, day) index refuses
    assert Order.query.filter_by(subscription_id=sub.id).count() == 1


# Settings
def test_settings_have_their_own_limits(app, people):
    a = app.test_client()
    login(a, people['admin'].phone)
    r = a.post('/admin/settings', data={'commission_pct': '900', 'radius_km': '5'})
    assert r.status_code == 400 and 'between 0 and 40' in r.get_data(as_text=True)
    assert cfg.get('commission_pct') == 20 and cfg.validate('pay_minutes', '0')[1]
    a.post('/admin/settings', data={'commission_pct': '25'})
    assert cfg.get('commission_pct') == 25
