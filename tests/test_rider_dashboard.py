"""The rider dashboard, after the ChatGPT comparison with Rapido, Swiggy, Zomato and Uber rider apps:
money by stage, time online, job time estimates, busy areas, earnings by period, performance, and UPI."""
from datetime import datetime, timedelta

from app.models import AdminLog, DeliveryIncident, Order, Payout, RiderShift, User, db, utcnow
from app.services import riders
from tests.test_web import login


def _order(people, status, fee=3000, delivered_ago=None, **kw):
    now = utcnow()
    o = Order(buyer_id=people['buyer'].id, seller_id=people['seller'].id, rider_id=people['rider'].id,
              status=status, drop_area='cbe-saibaba-colony', delivery_fee_paise=fee, subtotal_paise=10000, **kw)
    if delivered_ago is not None:
        o.delivered_at = now - delivered_ago
        o.complaint_deadline = o.delivered_at + timedelta(hours=24)
    db.session.add(o)
    db.session.commit()
    return o


# ---- Time online

def test_online_time_counts_each_shift_and_caps_a_forgotten_one(app, people):
    r = people['rider']
    now = utcnow()
    today = riders.ist_day_start(now)
    riders.set_online(r, False, now)           # seeded online with no shift: nothing to close
    riders.set_online(r, True, today + timedelta(hours=1))
    riders.set_online(r, True, today + timedelta(hours=1, minutes=5))    # already on: no second shift
    riders.set_online(r, False, today + timedelta(hours=2, minutes=30))
    db.session.commit()
    assert RiderShift.query.count() == 1
    assert riders.online_minutes(r, today + timedelta(hours=3)) == 90
    # A shift from yesterday evening counts only from midnight India time.
    db.session.add(RiderShift(rider_id=r.id, started_at=today - timedelta(hours=1), ended_at=today + timedelta(minutes=30)))
    db.session.commit()
    assert riders.online_minutes(r, today + timedelta(hours=3)) == 120
    # Left online and forgotten: counted for 12 hours at most.
    db.session.add(RiderShift(rider_id=r.id, started_at=today + timedelta(hours=4)))
    db.session.commit()
    assert riders.online_minutes(r, today + timedelta(hours=23)) == 120 + 12 * 60


def test_going_online_and_an_admin_suspension_open_and_close_shifts(app, people):
    c = app.test_client()
    r = people['rider']
    r.rider_online = False
    db.session.commit()
    login(c, r.phone)
    c.post('/ride/online')
    assert RiderShift.query.filter_by(rider_id=r.id, ended_at=None).count() == 1
    a = app.test_client()
    login(a, people['admin'].phone)
    a.post(f'/admin/user/{r.id}', data={'action': 'suspend_rider', 'reason': 'test'})
    db.session.expire_all()
    assert not db.session.get(User, r.id).rider_online
    assert RiderShift.query.filter_by(rider_id=r.id, ended_at=None).count() == 0


# ---- Money

def test_money_card_splits_fees_by_where_the_money_is(app, people):
    waiting = _order(people, 'delivered', fee=3000, delivered_ago=timedelta(minutes=30))
    held = _order(people, 'disputed', fee=2500, delivered_ago=timedelta(hours=2))
    to_send = _order(people, 'settled', fee=4000, delivered_ago=timedelta(days=2))
    paid = _order(people, 'settled', fee=3500, delivered_ago=timedelta(days=3))
    db.session.add_all([
        Payout(order_id=to_send.id, user_id=people['rider'].id, kind='rider', amount_paise=4000),
        Payout(order_id=paid.id, user_id=people['rider'].id, kind='rider', amount_paise=3500, status='paid',
               paid_at=utcnow(), reference='UTR123'),
    ])
    db.session.commit()
    m = riders.money(people['rider'])
    assert m['waiting'] == 3000 and m['waiting_until'] == waiting.complaint_deadline
    assert m['held'] == 2500 and m['to_send'] == 4000 and m['paid_week'] == 3500
    assert m['no_upi'] is True
    assert m['today'] >= 3000          # the delivery half an hour ago is today's (in India) unless it was just past midnight


def test_dashboard_shows_money_time_estimates_and_safety(app, people):
    o = Order(buyer_id=people['buyer'].id, seller_id=people['seller'].id, status='ready', slot='morning',
              ready_at=utcnow() - timedelta(minutes=7), drop_area='cbe-saibaba-colony', delivery_fee_paise=3000)
    db.session.add(o)
    db.session.commit()
    c = app.test_client()
    login(c, people['rider'].phone)
    page = c.get('/ride/').get_data(as_text=True)
    assert 'tel:112' in page and 'Earned today' in page and 'Online today' in page
    assert 'ready 7 min ago' in page and 'Morning slot' in page and 'about ' in page
    assert 'Add your UPI ID' in page
    assert 'Priya' not in page                   # no buyer name before the job is taken


def test_busy_areas_count_jobs_by_neighbourhood_only(app, people):
    r = people['rider']
    for _ in range(2):
        db.session.add(Order(buyer_id=people['buyer'].id, seller_id=people['seller'].id, status='ready',
                             ready_at=utcnow() - timedelta(minutes=1), drop_area='cbe-saibaba-colony'))
    db.session.commit()
    busy = riders.busy_now(r)
    assert busy == [('cbe-rs-puram', 2, busy[0][2])]
    # Busy hours need at least two jobs in the same India hour.
    at = riders.ist_day_start(utcnow(), days_back=1) + timedelta(hours=6, minutes=10)   # 6:10 am India
    for _ in range(3):
        _order(people, 'settled', delivered_ago=timedelta(days=1)).ready_at = at
    db.session.commit()
    assert (6, 3) in riders.busy_hours(r)
    assert riders.hour_label(6) == '6–7 am' and riders.hour_label(11) == '11 am–12 pm' and riders.hour_label(23) == '11 pm–12 am'


# ---- Earnings page

def test_earnings_page_has_periods_stages_and_7_days(app, people):
    _order(people, 'delivered', fee=3000, delivered_ago=timedelta(minutes=5))
    paid = _order(people, 'settled', fee=3500, delivered_ago=timedelta(minutes=10))
    db.session.add(Payout(order_id=paid.id, user_id=people['rider'].id, kind='rider', amount_paise=3500,
                          status='paid', paid_at=utcnow(), reference='UTR777'))
    _order(people, 'settled', fee=9900, delivered_ago=timedelta(days=40))
    db.session.commit()
    c = app.test_client()
    login(c, people['rider'].phone)
    page = c.get('/ride/earnings?period=month').get_data(as_text=True)
    assert 'Check window until' in page and 'UTR777' in page and '₹99' not in page.split('Earned since')[0]
    assert page.count('class="bars"') == 1 and 'This week' in page
    assert c.get('/ride/earnings?period=bogus').status_code == 200          # falls back to this week


# ---- Performance

def test_performance_counts_handovers_and_not_home_fairly(app, people):
    r = people['rider']
    _order(people, 'settled', delivered_ago=timedelta(days=1))
    _order(people, 'delivered', delivered_ago=timedelta(hours=1), buyer_absent=True)
    other = User(phone='9000000019', name='Ravi', area_key='cbe-rs-puram', rider_status='approved')
    db.session.add(other)
    db.session.commit()
    moved = _order(people, 'picked')
    db.session.add(DeliveryIncident(order_id=moved.id, kind='breakdown', reported_by=r.id, from_rider_id=r.id,
                                    to_rider_id=other.id))
    r.rider_strikes = 1
    db.session.commit()
    p = riders.performance(r)
    assert (p['delivered'], p['handed_on'], p['completion'], p['not_home'], p['strikes']) == (2, 1, 67, 1, 1)


# ---- UPI

def test_a_rider_adds_a_upi_id_once_and_it_must_match_their_name(app, people):
    r = people['rider']
    c = app.test_client()
    login(c, r.phone)
    c.post('/ride/upi', data={'upi_id': 'arun@okaxis', 'upi_name': 'Someone Else'})
    assert db.session.get(User, r.id).upi_id is None
    c.post('/ride/upi', data={'upi_id': 'arun@okaxis', 'upi_name': 'arun'})
    db.session.expire_all()
    assert db.session.get(User, r.id).upi_id == 'arun@okaxis'
    assert AdminLog.query.filter_by(action='rider_upi_set').count() == 1
    c.post('/ride/upi', data={'upi_id': 'thief@ybl', 'upi_name': 'Arun'})       # can't be changed here
    db.session.expire_all()
    assert db.session.get(User, r.id).upi_id == 'arun@okaxis'
    assert 'Payouts to arun@okaxis' in c.get('/ride/earnings').get_data(as_text=True)
