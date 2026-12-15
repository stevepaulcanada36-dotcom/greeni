"""Two features from the Gemini (Google AI Studio) product review: 'Ask for tomorrow' on a sold-out flower,
and the grower's evening price drop."""
from datetime import datetime, time, timedelta

import pytest

from app.models import DemandRequest, Listing, Notification, PriceHistory, User, db, india_today
from app.services import demand, markdowns
from app.services import orders as flow
from app.services.compliance import earlier_price
from tests.test_web import login


def _sold_out(listing):
    listing.qty_available, listing.in_stock = 0, False
    db.session.commit()


# ---- Ask for tomorrow

def test_a_buyer_asks_for_a_sold_out_flower_and_sees_it_on_the_page(app, people):
    _sold_out(people['listing'])
    c = app.test_client()
    login(c, people['buyer'].phone)
    page = c.get(f"/item/{people['listing'].id}").get_data(as_text=True)
    assert 'Want it tomorrow morning?' in page
    c.post(f"/item/{people['listing'].id}/ask", data={'qty': '1.5'})
    r = DemandRequest.query.one()
    assert (r.qty, r.for_date, r.area_key) == (1.5, india_today() + timedelta(days=1), 'cbe-saibaba-colony')
    page = c.get(f"/item/{people['listing'].id}").get_data(as_text=True)
    assert 'for tomorrow morning' in page and 'You asked for 1.5 kg' in page
    c.post(f"/item/{people['listing'].id}/ask", data={'action': 'withdraw'})
    assert DemandRequest.query.count() == 0


def test_asking_is_refused_when_it_makes_no_sense(app, people):
    l, buyer, seller = people['listing'], people['buyer'], people['seller']
    with pytest.raises(demand.DemandError, match='on sale now'):
        demand.ask(buyer, l, 1)                                   # in stock: just buy it
    _sold_out(l)
    with pytest.raises(demand.DemandError, match='your own'):
        demand.ask(seller, l, 1)
    with pytest.raises(demand.DemandError, match='how much'):
        demand.ask(buyer, l, 0.3)                                 # kg is sold in quarter kilos
    far = User(phone='9000000020', name='Meena', area_key='che-mylapore')
    db.session.add(far)
    db.session.commit()
    with pytest.raises(demand.DemandError, match='your area'):
        demand.ask(far, l, 1)


def test_one_buyer_can_have_only_five_requests_open(app, people):
    s = people['seller']
    for i in range(6):
        db.session.add(Listing(seller=s, item=f'Rose {i}', category='flower', unit='bunch', price_paise=4000,
                               qty_available=0, in_stock=False, photo='x.jpg'))
    db.session.commit()
    rows = Listing.query.filter(Listing.item.like('Rose%')).all()
    for l in rows[:5]:
        demand.ask(people['buyer'], l, 1)
    with pytest.raises(demand.DemandError, match='up to 5'):
        demand.ask(people['buyer'], rows[5], 1)
    demand.ask(people['buyer'], rows[0], 2)                        # changing an open one is fine
    assert DemandRequest.query.count() == 5


def test_the_grower_sees_totals_and_areas_but_never_who_asked(app, people):
    _sold_out(people['listing'])
    demand.ask(people['buyer'], people['listing'], 2)
    c = app.test_client()
    login(c, people['seller'].phone)
    page = c.get('/sell/').get_data(as_text=True)
    assert 'Asked for tomorrow' in page and '1 neighbour' in page and 'Saibaba Colony' in page
    assert 'Priya' not in page and people['buyer'].phone not in page


def test_putting_it_back_on_sale_tells_each_buyer_once_and_links_the_order(app, people):
    l, buyer = people['listing'], people['buyer']
    _sold_out(l)
    demand.ask(buyer, l, 1)
    c = app.test_client()
    login(c, people['seller'].phone)
    l.qty_available = 5
    db.session.commit()
    c.post(f'/sell/toggle/{l.id}')                                 # back on sale
    texts = [n.text for n in Notification.query.filter_by(user_id=buyer.id)]
    assert texts == [f'Marigold is back at {people["seller"].shop_name}. You asked for it.']
    c.post(f'/sell/toggle/{l.id}')
    c.post(f'/sell/toggle/{l.id}')                                 # off and on again: no second alert
    assert Notification.query.filter_by(user_id=buyer.id).count() == 1
    o = flow.create(buyer, [(l, 3)], 'now', buyer.area_key, '')
    assert DemandRequest.query.one().order_id == o.id


def test_the_back_in_stock_alert_reads_in_tamil(app, people):
    from app import i18n
    text = f'Marigold is back at {people["seller"].shop_name}. You asked for it.'
    out = i18n.translate_any('ta', text)
    assert out != text and 'Marigold' in out and people['seller'].shop_name in out


# ---- Evening price drop

def _ist(day, hour):
    """A UTC time that is `hour`:00 in India on `day`."""
    return datetime.combine(day, time(hour)) - timedelta(hours=5, minutes=30)


@pytest.fixture
def evening(people):
    l = people['listing']
    l.harvest_date, l.evening_pct = india_today(), 20
    db.session.add(PriceHistory(listing_id=l.id, price_paise=6000, actor_id=people['seller'].id,
                                created_at=datetime.now() - timedelta(days=5)))
    db.session.commit()
    return l


def test_the_drop_happens_after_the_evening_hour_once_and_ends_after_midnight(app, evening):
    l, day = evening, india_today()
    assert markdowns.run(_ist(day, 16)) == 0 and l.price_paise == 6000          # not yet
    assert markdowns.run(_ist(day, 18)) == 1
    assert (l.price_paise, l.evening_from_paise) == (4800, 6000)
    assert earlier_price(l) == 6000                                             # an honest 'was' price
    assert markdowns.run(_ist(day, 19)) == 0                                    # only once
    assert markdowns.run(_ist(day, 23) + timedelta(hours=2)) == 1               # 1 am next day
    assert (l.price_paise, l.evening_at, l.evening_from_paise) == (6000, None, None)
    assert earlier_price(l) is None


def test_no_drop_on_old_picking_or_after_a_recent_price_rise(app, people, evening):
    l, day = evening, india_today()
    l.harvest_date = day - timedelta(days=1)
    db.session.commit()
    assert markdowns.run(_ist(day, 18)) == 0
    l.harvest_date = day
    db.session.add(PriceHistory(listing_id=l.id, price_paise=7500, actor_id=people['seller'].id))
    db.session.commit()                         # raised today: a 20% 'drop' would only undo the rise
    assert markdowns.run(_ist(day, 18)) == 0


def test_the_buyer_sees_the_evening_price_tag(app, people, evening):
    markdowns.run(_ist(india_today(), 18))
    c = app.test_client()
    login(c, people['buyer'].phone)
    page = c.get(f'/item/{evening.id}').get_data(as_text=True)
    assert 'Evening price' in page and '₹48' in page and '₹60' in page


def test_the_grower_turns_it_on_in_the_listing_form_and_a_new_price_ends_tonights_drop(app, people, evening):
    markdowns.run(_ist(india_today(), 18))
    c = app.test_client()
    login(c, people['seller'].phone)
    page = c.get(f'/sell/edit/{evening.id}').get_data(as_text=True)
    assert 'Evening price drop' in page and 'back to ₹60 after midnight' in page
    data = {'item': 'Marigold', 'category': 'flower', 'unit': 'kg', 'price': '55', 'qty': '10',
            'harvest_date': '', 'note': '', 'evening_pct': '30'}
    c.post(f'/sell/edit/{evening.id}', data=data)
    db.session.expire_all()
    assert (evening.price_paise, evening.evening_pct, evening.evening_at) == (5500, 30, None)
    c.post(f'/sell/edit/{evening.id}', data={**data, 'evening_pct': '55'})      # not one of the choices
    db.session.expire_all()
    assert evening.evening_pct is None


def test_a_fresh_listing_of_the_same_flower_also_answers_the_request(app, people):
    _sold_out(people['listing'])
    demand.ask(people['buyer'], people['listing'], 1)
    new = Listing(seller=people['seller'], item='marigold ', category='flower', unit='kg', price_paise=6000,
                  qty_available=4, photo='x.jpg')
    db.session.add(new)
    db.session.commit()
    assert demand.notify_back(new) == 1
    assert Notification.query.filter_by(user_id=people['buyer'].id).one().url == f'/item/{new.id}'
