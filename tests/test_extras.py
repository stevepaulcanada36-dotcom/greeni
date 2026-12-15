"""Coupons, flower extras, saved addresses, favourites, sorting (ideas from the Uber Eats clone)."""
from app.models import Address, Favourite, Order, Payout, Promo, db
from app.services import money
from app.services import orders as flow
from tests.test_web import login

J = {'Accept': 'application/json'}


def _promo(**kw):
    p = Promo(**{'code': 'FIRSTBLOOM', 'title': '20% off', 'kind': 'pct', 'value': 20, 'max_off': 50,
                 'first_order_only': True, **kw})
    db.session.add(p)
    db.session.commit()
    return p


def test_coupon_paid_by_greeni_not_grower(people):
    p = people
    _promo()
    o = flow.create(p['buyer'], [(p['listing'], 3)], 'now', p['buyer'].area_key, '12 Main Rd', promo_code='firstbloom')
    assert o.discount_paise == 3600 and o.paid_paise == 18000 + o.delivery_fee_paise - 3600
    flow.confirm_payment(o, p['buyer'])
    flow.accept(o, p['seller']); flow.mark_ready(o, p['seller']); flow.rider_accept(o, p['rider'])
    flow.pickup(o, p['rider'], {o.items[0].id: 3}, 's.jpg', 'g.jpg', code=o.pickup_otp)
    flow.deliver(o, p['rider'], o.delivery_otp)
    flow.settle(o)
    pay = {x.kind: x.amount_paise for x in Payout.query.filter_by(order_id=o.id)}
    assert pay['seller'] == 18000 - money.pct(18000, 20)      # grower paid in full
    assert pay['rider'] == o.delivery_fee_paise
    assert pay['platform'] == money.pct(18000, 20) - money.pct(o.paid_paise, 2) - 3600


def test_coupon_rules(people):
    import pytest
    p = people
    _promo()
    db.session.add(Promo(code='POOJA30', title='30 off', kind='flat', value=30, min_order=200))
    db.session.commit()
    with pytest.raises(flow.FlowError, match='Add'):
        flow.create(p['buyer'], [(p['listing'], 3)], 'now', p['buyer'].area_key, 'x', promo_code='POOJA30')
    o = flow.create(p['buyer'], [(p['listing'], 3)], 'now', p['buyer'].area_key, 'x', promo_code='FIRSTBLOOM')
    flow.confirm_payment(o, p['buyer'])
    with pytest.raises(flow.FlowError, match='first order'):
        flow.create(p['buyer'], [(p['listing'], 3)], 'now', p['buyer'].area_key, 'x', promo_code='FIRSTBLOOM')
    with pytest.raises(flow.FlowError, match='not valid'):
        flow.create(p['buyer'], [(p['listing'], 3)], 'now', p['buyer'].area_key, 'x', promo_code='NOPE')


def test_short_weight_refund_never_exceeds_what_was_paid(people):
    p = people
    db.session.add(Promo(code='BIG', title='big', kind='flat', value=150))
    db.session.commit()
    o = flow.create(p['buyer'], [(p['listing'], 3)], 'now', p['buyer'].area_key, 'x', promo_code='BIG')
    flow.confirm_payment(o, p['buyer'])
    flow.accept(o, p['seller']); flow.mark_ready(o, p['seller']); flow.rider_accept(o, p['rider'])
    flow.pickup(o, p['rider'], {o.items[0].id: 0.5}, 's.jpg', 'g.jpg', code=o.pickup_otp)
    assert o.refunded_paise <= o.paid_paise


def test_extra_adds_to_price_and_name(app, people):
    l = people['listing']
    l.extra_name, l.extra_paise = 'Strung into a garland', 2000
    db.session.commit()
    c = app.test_client()
    login(c, people['buyer'].phone)
    for _ in range(9):
        c.post('/cart/add', data={'listing_id': l.id, 'op': 'inc'}, headers=J)
    c.post('/cart/extra', data={'listing_id': l.id})
    page = c.get('/cart').data
    assert b'Strung into a garland' in page and '₹240'.encode() in page   # 3 kg x (60 + 20)
    c.post('/cart', data={'slot': 'now', 'address_note': '12 Main Rd', 'save_address': '1', 'label': 'Home'})
    o = Order.query.one()
    assert o.items[0].price_paise == 8000 and 'garland' in o.items[0].item
    assert Address.query.filter_by(user_id=people['buyer'].id).count() == 1   # saved for next time


def test_coupon_page_and_cart(app, people):
    _promo()
    c = app.test_client()
    login(c, people['buyer'].phone)
    for _ in range(9):
        c.post('/cart/add', data={'listing_id': people['listing'].id, 'op': 'inc'}, headers=J)
    assert b'FIRSTBLOOM' in c.get('/cart').data             # best offer suggested
    assert b'You save' in c.get('/cart/coupons').data
    c.post('/cart/coupons', data={'code': 'firstbloom'})
    page = c.get('/cart').data
    assert b'Coupon FIRSTBLOOM' in page


def test_saved_address_used_at_checkout(app, people):
    c = app.test_client()
    login(c, people['buyer'].phone)
    c.post('/addresses', data={'action': 'add', 'label': 'Temple', 'area_key': people['buyer'].area_key,
                               'note': 'Near the big temple gate'})
    a = Address.query.one()
    assert a.is_default
    for _ in range(9):
        c.post('/cart/add', data={'listing_id': people['listing'].id, 'op': 'inc'}, headers=J)
    c.post('/cart', data={'slot': 'now', 'address_id': a.id})
    assert Order.query.one().address_note == 'Near the big temple gate'


def test_favourites_and_sorting(app, people):
    from app.models import Listing
    c = app.test_client()
    login(c, people['buyer'].phone)
    r = c.post(f"/favourite/{people['listing'].id}", headers=J).get_json()
    assert r == {'saved': True}
    assert b'Marigold' in c.get('/favourites').data
    rose = Listing(seller=people['seller'], item='Rose', category='flower', unit='piece', price_paise=800,
                   qty_available=10, photo='x.jpg', expires_at=people['listing'].expires_at)
    db.session.add(rose)
    db.session.commit()
    page = c.get('/?s=price').data
    assert page.index(f'/item/{rose.id}"'.encode()) < page.index(f"/item/{people['listing'].id}\"".encode())
    page = c.get('/?s=price_desc').data
    assert page.index(f"/item/{people['listing'].id}\"".encode()) < page.index(f'/item/{rose.id}"'.encode())
    for url in ['/?s=fast', '/?s=fresh', '/?s=rated', '/?s=popular', '/addresses']:
        assert c.get(url).status_code == 200, url


def test_admin_coupons(app, people):
    a = app.test_client()
    login(a, people['admin'].phone)
    a.post('/admin/promos', data={'code': 'pooja30', 'kind': 'flat', 'value': '30', 'max_off': '0',
                                  'min_order': '200', 'per_user': '2', 'title': '30 off'})
    p = Promo.query.one()
    assert p.code == 'POOJA30' and p.per_user == 2
    a.post('/admin/promos', data={'toggle': p.id})
    assert not db.session.get(Promo, p.id).active
    assert b'POOJA30' in a.get('/admin/promos').data
