"""Round 3: three dashboards, Poo Kadai shops with @handles, the shop menu, Tamil and English."""
from datetime import timedelta

import pytest

from app.models import Listing, Order, User, db, utcnow
from app.services import orders as flow
from app.services import shops

from .test_accountability import client_for, login


# ---------- dashboards and switching ----------

def test_each_role_gets_its_own_dashboard(app, people):
    p = people
    s = client_for(app, p['seller'])
    page = s.get('/sell/').data.decode()
    assert 'Orders waiting' in page and 'To pack' in page and 'Sold today' in page
    o = flow.create(p['buyer'], [(p['listing'], 3)], 'now', p['buyer'].area_key, '1 Main Rd')
    flow.confirm_payment(o, p['buyer'])
    page = s.get('/sell/').data.decode()
    assert '1 new order to accept' in page
    r = client_for(app, p['rider'])
    page = r.get('/ride/').data.decode()
    assert 'Earned today' in page and 'Online today' in page and 'In check window' in page


def test_the_rider_dashboard_shows_the_delivery_in_hand_instead_of_jumping_away(app, people):
    p = people
    o = flow.create(p['buyer'], [(p['listing'], 3)], 'now', p['buyer'].area_key, '1 Main Rd')
    flow.confirm_payment(o, p['buyer'])
    flow.accept(o, p['seller'])
    flow.mark_ready(o, p['seller'])
    flow.rider_accept(o, p['rider'])
    r = client_for(app, p['rider'])
    res = r.get('/ride/')
    assert res.status_code == 200 and b'Continue delivery' in res.data and o.code.encode() in res.data


def test_switching_mode_needs_the_role(app, people):
    p = people
    b = client_for(app, p['buyer'])
    assert b.post('/mode/sell').headers['Location'].endswith('/sell/start')
    assert b.post('/mode/ride').headers['Location'].endswith('/ride/start')
    db.session.refresh(p['buyer'])
    assert p['buyer'].mode == 'buy'
    s = client_for(app, p['seller'])
    assert s.post('/mode/sell').headers['Location'].endswith('/sell/')
    assert b'My shop' in s.get('/sell/').data                 # the switcher, for people with more than one role


def test_sign_in_opens_the_dashboard_last_used(app, people):
    p = people
    p['seller'].mode = 'sell'
    db.session.commit()
    c = app.test_client()
    res = login(c, p['seller'].phone)
    assert res.headers['Location'].endswith('/sell/')
    p['buyer'].mode = 'sell'                                  # not a grower: falls back to the shop
    db.session.commit()
    from app.views.auth import home_for
    assert home_for(p['buyer']) == 'buyer.home' and home_for(p['seller']) == 'seller.today'


def test_redirect_targets_stay_on_this_site():
    from app.views.auth import _safe_next
    assert _safe_next('/cart') == '/cart'
    for bad in ('//evil.com', '/\\evil.com', 'https://evil.com', '/a\\b', None, ''):
        assert _safe_next(bad) is None


# ---------- Poo Kadai: shop names and handles ----------

def test_shop_name_and_handle_rules(app, people):
    assert shops.clean_name('  Malli   Mood ') == 'Malli Mood'
    assert shops.clean_name('மல்லி கடை') == 'மல்லி கடை'          # Tamil names are fine
    for bad in ('ab', 'Greeni Official Blooms', 'Call 98765 43210', 'blooms.com', 'x' * 41, '<b>hi</b>'):
        with pytest.raises(shops.ShopError):
            shops.clean_name(bad)
    assert shops.clean_handle('@MalliMood') == 'mallimood'
    for bad in ('ab', '1malli', 'malli..mood', 'malli.', 'admin', 'greeni', 'support_', 'has space', 'a' * 21):
        with pytest.raises(shops.ShopError):
            shops.clean_handle(bad)
    people['seller'].shop_handle = 'mallimood'
    db.session.commit()
    with pytest.raises(shops.ShopError, match='taken'):
        shops.clean_handle('mallimood', people['buyer'].id)
    assert shops.clean_handle('mallimood', people['seller'].id) == 'mallimood'   # your own is fine
    assert shops.suggest_handle('Malli Mood') == 'mallimood1'


def test_buyers_see_the_shop_not_the_person_but_the_law_still_gets_the_seller(app, people):
    p = people
    s = client_for(app, p['seller'])
    s.post('/sell/shop', data={'shop_name': 'Malli Mood', 'shop_handle': 'mallimood'})
    db.session.refresh(p['seller'])
    assert p['seller'].shop_name == 'Malli Mood' and p['seller'].shop_handle == 'mallimood'
    p['seller'].verified_name = 'Lakshmi R'
    db.session.commit()
    b = client_for(app, p['buyer'])
    page = b.get('/shop/mallimood').data.decode()
    head, legal = page.split('Seller details', 1)
    assert 'Malli Mood' in head and '@mallimood' in head and 'Lakshmi' not in head
    assert 'Lakshmi R' in legal                                 # verified name in Seller details
    assert 'Malli Mood' in b.get(f"/item/{p['listing'].id}").data.decode()
    assert b.get('/shop/nobody').status_code == 404


# ---------- the shop menu ----------

def _flower(p, item, qty=5, **kw):
    l = Listing(seller=p['seller'], item=item, category='flower', unit='piece', price_paise=20000, qty_available=qty,
                photo='x.jpg', expires_at=utcnow() + timedelta(days=1), **kw)
    db.session.add(l)
    db.session.commit()
    return l


def test_menu_search_sold_out_and_bestsellers(app, people):
    from app.views.buyer import shop_menu
    p = people
    rose = _flower(p, 'Nattu rose', flower_type='rose', colour='red')
    gone = _flower(p, 'Sampangi', qty=0)
    hidden = _flower(p, 'Old lotus')
    hidden.in_stock = False
    db.session.commit()
    groups, best, q = shop_menu(p['seller'])
    flowers = groups['flower']
    assert gone in flowers and flowers[-1] is gone          # sold out: shown, after what's on sale
    assert hidden not in flowers                            # hidden by the grower: not shown
    groups, _, _ = shop_menu(p['seller'], 'red')            # search by colour
    assert groups['flower'] == [rose]
    groups, _, _ = shop_menu(p['seller'], 'tulip')
    assert groups == {}
    assert best == []                                       # no bestsellers without real sales
    for _ in range(3):
        o = flow.create(p['buyer'], [(rose, 1)], 'now', p['buyer'].area_key, '1 Main Rd')
        o.status, o.settled_at = 'settled', utcnow()
    db.session.commit()
    _, best, _ = shop_menu(p['seller'])
    assert best == [rose]
    page = client_for(app, p['buyer']).get(f"/seller/{p['seller'].id}").data.decode()
    assert 'Bestsellers' in page and 'Sold out' in page and 'cat-flower' in page


# ---------- Tamil and English ----------

def test_language_switch_before_and_after_sign_in(app, people):
    c = app.test_client()
    assert 'lang="en"' in c.get('/login').data.decode()
    c.post('/lang/ta', data={'next': '/login'})
    page = c.get('/login').data.decode()
    assert 'lang="ta"' in page and 'மொபைல் எண்' in page        # "Mobile number" before signing in
    login(c, people['buyer'].phone)
    db.session.refresh(people['buyer'])
    page = c.get('/').data.decode()
    assert 'முகப்பு' in page                                      # the Home tab
    b2 = client_for(app, people['buyer'])                        # a new device, no cookie
    b2.post('/lang/ta', data={'next': '/'})
    db.session.refresh(people['buyer'])
    assert people['buyer'].lang == 'ta'
    b3 = client_for(app, people['buyer'])                        # the account remembers it
    assert 'முகப்பு' in b3.get('/').data.decode()
    b3.post('/lang/en', data={'next': '/'})
    assert 'முகப்பு' not in b3.get('/').data.decode()
    assert c.post('/lang/xx', data={'next': '//evil.com'}).headers['Location'].endswith('/')


def test_grower_text_is_never_translated_and_statuses_are(app, people):
    from app.i18n import CATALOGUES, Labels
    TA = CATALOGUES['ta']
    from app.services.orders import LABELS
    people['buyer'].lang = 'ta'
    db.session.commit()
    b = client_for(app, people['buyer'])
    page = b.get(f"/seller/{people['seller'].id}").data.decode()
    assert 'Marigold' in page                                    # the grower's own item name stays as written
    assert all(v in TA for v in LABELS.values()), [v for v in LABELS.values() if v not in TA]
    assert isinstance(Labels(LABELS), dict)


def test_reseeding_names_old_sample_shops_without_overwriting(app):
    from app.seed import seed
    seed()
    u = User.query.filter_by(phone='9000000001').first()
    assert u.shop_name == 'Malli Mood' and u.shop_handle == 'mallimood'
    u.shop_handle, u.garden_name = None, None                     # as on a demo seeded before this round
    other = User.query.filter_by(phone='9000000002').first()
    other.garden_name = 'My own name'
    other.shop_handle = None
    db.session.commit()
    assert 'named 2' in seed()
    assert u.shop_handle == 'mallimood' and u.shop_name == 'Malli Mood'
    assert other.shop_name == 'My own name'                      # a grower's own choice is kept
    assert seed() == 'Sample data already there.'
