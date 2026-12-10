from app.models import Order, User

from .conftest import jpeg


def login(client, phone):
    client.post('/login', data={'phone': phone})
    with client.session_transaction() as s:
        code = s['dev_code']
    return client.post('/verify', data={'code': code})


def test_login_requires_valid_phone(app):
    c = app.test_client()
    assert c.post('/login', data={'phone': '12345'}).status_code == 400
    r = login(c, '9876543210')
    assert r.status_code == 302 and '/profile' in r.location
    assert User.query.filter_by(phone='9876543210').one()


def test_wrong_code_rejected(app):
    c = app.test_client()
    c.post('/login', data={'phone': '9876543210'})
    assert c.post('/verify', data={'code': '000000x'}).status_code == 400


def test_admin_phone_becomes_admin(app):
    c = app.test_client()
    login(c, app.config['ADMIN_PHONE'])
    assert User.query.filter_by(phone=app.config['ADMIN_PHONE']).one().is_admin


def test_full_order_through_the_screens(app, people):
    p = people
    buyer, seller, rider = app.test_client(), app.test_client(), app.test_client()
    login(buyer, p['buyer'].phone); login(seller, p['seller'].phone); login(rider, p['rider'].phone)

    r = buyer.get('/')
    assert b'Marigold' in r.data
    for _ in range(9):  # 1 kg, then +0.25 kg steps up to 3 kg
        r = buyer.post('/cart/add', data={'listing_id': p['listing'].id, 'op': 'inc'},
                       headers={'Accept': 'application/json'})
    assert r.get_json()['qty'] == 3 and r.get_json()['count'] == 1
    r = buyer.post('/cart', data={'slot': 'now', 'address_note': '12 Main Rd'})
    o = Order.query.one()
    assert r.location.endswith(f'/pay/{o.id}')
    buyer.post(f'/pay/{o.id}')
    assert o.status == 'placed'

    seller.post(f'/sell/order/{o.id}', data={'action': 'accept'})
    seller.post(f'/sell/order/{o.id}', data={'action': 'ready'})
    assert b'Accept job' in rider.get('/ride/').data
    rider.post(f'/ride/job/{o.id}', data={'action': 'take'})
    item_id = o.items[0].id
    rider.post(f'/ride/job/{o.id}', data={'action': 'pickup', f'w{item_id}': '3', 'pickup_code': o.pickup_otp,
                                          'photo': (jpeg(), 's.jpg'), 'home_photo': (jpeg(), 'g.jpg')},
               content_type='multipart/form-data')
    assert o.status == 'picked'
    rider.post(f'/ride/job/{o.id}', data={'action': 'deliver', 'otp': o.delivery_otp})
    assert o.status == 'delivered'
    buyer.post(f'/order/{o.id}', data={'action': 'rate', 'seller': '5', 'rider': '5'})
    assert p['seller'].rating('seller') == (5.0, 1)


def test_others_cannot_see_an_order(app, people):
    from app.services import orders as flow
    o = flow.create(people['buyer'], [(people['listing'], 3)], 'now', people['buyer'].area_key, 'x')
    stranger = app.test_client()
    login(stranger, '9123456789')
    stranger.post('/profile', data={'name': 'Stranger', 'area_key': 'cbe-rs-puram'})
    assert stranger.get(f'/order/{o.id}').status_code == 403
    assert stranger.get('/admin/').status_code == 403


def test_cart_stepper_and_one_grower_rule(app, people):
    from app.models import Listing, User, db
    other = User(phone='9000000002', name='Murugan K', area_key='cbe-rs-puram', seller_status='active')
    db.session.add(other)
    papaya = Listing(seller=other, item='Rose', category='flower', unit='piece', price_paise=4000,
                     qty_available=2, expires_at=people['listing'].expires_at)
    db.session.add(papaya)
    db.session.commit()
    c = app.test_client()
    login(c, people['buyer'].phone)
    j = {'Accept': 'application/json'}
    c.post('/cart/add', data={'listing_id': people['listing'].id, 'op': 'inc'}, headers=j)
    r = c.post('/cart/add', data={'listing_id': papaya.id, 'op': 'inc'}, headers=j).get_json()
    assert r['conflict'] and r['seller'] == 'Lakshmi R'
    r = c.post('/cart/add', data={'listing_id': papaya.id, 'op': 'inc', 'replace': '1'}, headers=j).get_json()
    assert r['qty'] == 1 and r['count'] == 1
    c.post('/cart/add', data={'listing_id': papaya.id, 'op': 'inc'}, headers=j)
    r = c.post('/cart/add', data={'listing_id': papaya.id, 'op': 'inc'}, headers=j).get_json()
    assert r['qty'] == 2 and 'Only 2' in r['msg']  # capped at stock
    c.post('/cart/add', data={'listing_id': papaya.id, 'op': 'dec'}, headers=j)
    r = c.post('/cart/add', data={'listing_id': papaya.id, 'op': 'dec'}, headers=j).get_json()
    assert r['qty'] == 0 and r['count'] == 0


def test_pages_render(app, people):
    c = app.test_client()
    login(c, people['buyer'].phone)
    for url in ['/', '/?cat=flower', '/?f=pooja', '/subscriptions', '/search?q=mari', f"/item/{people['listing'].id}",
                f"/seller/{people['seller'].id}", '/cart', '/orders', '/profile']:
        assert c.get(url).status_code == 200, url
    assert b'Marigold' in c.get('/search?q=mari').data
    s = app.test_client()
    login(s, people['seller'].phone)
    s.post('/mode/sell')
    for url in ['/sell/', '/sell/new', '/sell/orders', '/sell/earnings']:
        assert s.get(url).status_code == 200, url
    r = app.test_client()
    login(r, people['rider'].phone)
    for url in ['/ride/', '/ride/earnings']:
        assert r.get(url).status_code == 200, url
    a = app.test_client()
    login(a, people['admin'].phone)
    for url in ['/admin/', '/admin/users', '/admin/orders', '/admin/settings']:
        assert a.get(url).status_code == 200, url
