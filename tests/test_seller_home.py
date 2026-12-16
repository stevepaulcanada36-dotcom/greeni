"""The grower's home screen: the Poo Kadai shopfront, the shelf, and sales over the last 7 days."""
from datetime import timedelta

from app.models import Listing, Order, db, utcnow
from app.services import orders as flow
from app.services import shopfront
from tests.test_accountability import client_for


def _sell(p, qty, days_ago=0):
    o = flow.create(p['buyer'], [(p['listing'], qty)], 'now', p['buyer'].area_key, '1 Main Rd')
    flow.confirm_payment(o, p['buyer'])
    o.created_at = utcnow() - timedelta(days=days_ago)
    db.session.commit()
    return o


def test_shelf_puts_what_buyers_can_order_first_and_names_the_best_seller(app, people):
    p = people
    s = p['seller']
    low = Listing(seller=s, item='Jasmine', category='flower', unit='mulam', price_paise=4000, qty_available=1,
                  expires_at=utcnow() + timedelta(days=1))
    gone = Listing(seller=s, item='Rose', category='flower', unit='piece', price_paise=1000, qty_available=0,
                   expires_at=utcnow() + timedelta(days=1))
    off = Listing(seller=s, item='Sampangi', category='flower', unit='mulam', price_paise=4500, qty_available=5,
                  in_stock=False)
    db.session.add_all([low, gone, off])
    db.session.commit()
    _sell(p, 3)
    rows = shopfront.shelf(s)
    assert [r['l'].item for r in rows] == ['Jasmine', 'Marigold', 'Rose', 'Sampangi']
    assert [r['state'] for r in rows] == ['low', 'live', 'sold_out', 'off']
    best = shopfront.best_seller(rows)
    assert best['l'].item == 'Marigold' and best['sold'] == 3
    assert best['left_pct'] == round(100 * 7 / 10)          # 3 sold, 7 left


def test_sales_compare_the_last_7_days_with_the_7_before(app, people):
    p = people
    _sell(p, 4)                      # 4 kg at ₹60 today
    _sell(p, 3, days_ago=8)          # 3 kg the week before
    cancelled = _sell(p, 3, days_ago=1)
    cancelled.status = 'cancelled'
    db.session.commit()
    s = shopfront.sales(p['seller'])
    assert s['week'] == 24000 and s['before'] == 18000 and s['change'] == 33
    assert s['days'][-1][1] == 24000 and len(s['days']) == 7


def test_home_screen_shows_the_shopfront_and_shelf(app, people):
    p = people
    p['seller'].garden_name, p['seller'].shop_handle = 'Malli Mood', 'mallimood'
    db.session.commit()
    _sell(p, 3)
    c = client_for(app, p['seller'])
    page = c.get('/sell/').data.decode()
    assert 'Malli Mood' in page and '@mallimood' in page and 'Poo Kadai' in page
    assert 'Open · 1 flower on sale' in page
    assert 'data-share="http://localhost/shop/mallimood"' in page    # a full link to send on WhatsApp
    assert 'On your shelf' in page and 'Best seller' in page and '7 kg left' in page and '3 kg sold this week' in page
    assert 'Orders waiting' in page and 'Sold today' in page and '₹180' in page
    assert 'Lakshmi' not in page                         # the shop, never the grower's own name
    p['listing'].in_stock = False
    db.session.commit()
    page = c.get('/sell/').data.decode()
    assert 'Closed: nothing on sale right now' in page and 'Put back on sale' in page


def test_amounts_read_the_way_growers_say_them(app):
    amount = app.jinja_env.globals['amount']
    with app.test_request_context():
        assert amount(50, 'g100') == '5 kg' and amount(3, 'g100') == '300 g' and amount(2.5, 'mulam').startswith('2.5 ')
