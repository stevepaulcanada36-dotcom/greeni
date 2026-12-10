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
    assert b'Drumstick' in r.data
    buyer.post(f"/item/{p['listing'].id}", data={'qty': '3'})
    r = buyer.post('/cart', data={'slot': 'now', 'address_note': '12 Main Rd'})
    o = Order.query.one()
    assert r.location.endswith(f'/pay/{o.id}')
    buyer.post(f'/pay/{o.id}')
    assert o.status == 'placed'

    seller.post(f'/sell/order/{o.id}', data={'action': 'accept'})
    seller.post(f'/sell/order/{o.id}', data={'action': 'ready'})
    assert b'Earn' in rider.get('/ride/').data
    rider.post(f'/ride/job/{o.id}', data={'action': 'take'})
    item_id = o.items[0].id
    rider.post(f'/ride/job/{o.id}', data={'action': 'pickup', f'w{item_id}': '3',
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
