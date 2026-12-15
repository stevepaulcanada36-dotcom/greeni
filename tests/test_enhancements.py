"""Product review follow-ups: skip one daily delivery, a note for the rider, the be-reachable rule before paying,
and what a mulam is."""
from datetime import date, datetime

from app.models import Order, Subscription, SubscriptionRun, db
from app.services import subscriptions as subs
from tests.test_extras import J
from tests.test_web import login

MORNING = datetime(2026, 12, 9, 3, 0)      # 8:30 am in India, before the 6 pm cut-off
EVENING = datetime(2026, 12, 9, 13, 0)     # 6:30 pm in India, after it


def _plan(people):
    s = Subscription(buyer_id=people['buyer'].id, listing_id=people['listing'].id, qty=1)
    db.session.add(s)
    db.session.commit()
    return s


def test_skipping_before_the_cut_off_moves_the_next_delivery_and_the_sweep_leaves_it(app, people):
    s = _plan(people)
    assert subs.next_delivery(s, MORNING) == date(2026, 12, 10)
    assert subs.skip_next(s, people['buyer'], MORNING) == date(2026, 12, 10)
    assert subs.next_delivery(s, MORNING) == date(2026, 12, 11)
    assert subs.make_due(EVENING) == 0 and Order.query.count() == 0        # no order for the skipped morning
    assert SubscriptionRun.query.one().status == 'skipped'


def test_skipping_after_the_order_was_made_cancels_the_unpaid_order(app, people):
    s = _plan(people)
    assert subs.make_due(EVENING) == 1
    assert subs.next_delivery(s, EVENING) == date(2026, 12, 10)            # tomorrow's order exists
    subs.skip_next(s, people['buyer'], EVENING)
    assert Order.query.one().status == 'cancelled'
    assert SubscriptionRun.query.one().status == 'cancelled'
    assert subs.next_delivery(s, EVENING) == date(2026, 12, 11)


def test_a_plan_started_after_the_cut_off_does_not_promise_tomorrow(app, people):
    s = _plan(people)
    assert subs.next_delivery(s, EVENING) == date(2026, 12, 11)


def test_skip_button_on_the_daily_flowers_page(app, people):
    _plan(people)
    c = app.test_client()
    login(c, people['buyer'].phone)
    page = c.get('/subscriptions').data.decode()
    assert 'Skip next' in page
    s = Subscription.query.one()
    page = c.post('/subscriptions', data={'id': s.id, 'action': 'skip'}, follow_redirects=True).data.decode()
    assert 'Your plan carries on after that.' in page
    assert SubscriptionRun.query.filter_by(subscription_id=s.id, status='skipped').count() == 1


def _checkout(app, people, **extra):
    c = app.test_client()
    login(c, people['buyer'].phone)
    for _ in range(9):
        c.post('/cart/add', data={'listing_id': people['listing'].id, 'op': 'inc'}, headers=J)
    page = c.get('/cart').data.decode()
    c.post('/cart', data={'slot': 'now', 'address_note': '12 Main Rd', **extra})
    return page


def test_checkout_states_the_be_reachable_rule_and_takes_a_rider_note(app, people):
    page = _checkout(app, people, drop_tip='Leave it with the security guard')
    assert 'reach you after 2 calls' in page and 'Note for the rider' in page
    assert Order.query.one().address_note == '12 Main Rd · Leave it with the security guard'


def test_a_made_up_rider_note_is_ignored(app, people):
    _checkout(app, people, drop_tip='Call 9876543210')
    assert Order.query.one().address_note == '12 Main Rd'


def test_mulam_is_explained_on_the_flower_page(app, people):
    people['listing'].unit = 'mulam'
    db.session.commit()
    c = app.test_client()
    login(c, people['buyer'].phone)
    assert 'about 45 cm (18 inches)' in c.get(f"/item/{people['listing'].id}").data.decode()


def test_a_shop_in_another_city_says_outside_your_delivery_area_not_1722_minutes(app, people):
    people['buyer'].area_key = 'che-mylapore'          # Chennai buyer, Coimbatore grower
    db.session.commit()
    c = app.test_client()
    login(c, people['buyer'].phone)
    page = c.get(f"/item/{people['listing'].id}").data.decode()
    assert 'Outside your delivery area' in page and 'about 1' not in page.split('Outside your delivery area')[0][-300:]
    c.post('/cart/add', data={'listing_id': people['listing'].id, 'op': 'inc'}, headers=J)
    page = c.get('/cart').data.decode()
    assert 'Outside your delivery area' in page and ' min to ' not in page
