"""The rider dashboard, after the ChatGPT comparison with Rapido, Swiggy, Zomato and Uber rider apps:
money by stage, time online, job time estimates, busy areas, earnings by period, performance, and UPI."""
from datetime import datetime, timedelta

from app.models import AdminLog, DeliveryIncident, Notification, Order, Payout, RiderShift, User, db, utcnow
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
    held = _order(people, 'disputed', fee=2500, delivered_ago=timedelta(hours=2), buyer_absent=True)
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
    assert 'ready 7 min ago' in page and 'Morning slot' in page and ' min</span>' in page and '–' in page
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
    # A usual busy hour needs 3 jobs on at least 2 different days, and weekdays and weekends are apart.
    def jobs_at(days_back, n):
        at = riders.ist_day_start(utcnow(), days_back=days_back) + timedelta(hours=6, minutes=10)  # 6:10 am India
        for _ in range(n):
            _order(people, 'settled', delivered_ago=timedelta(days=1)).ready_at = at
        db.session.commit()
        return 'weekend' if (at + riders.IST).weekday() >= 5 else 'weekday'
    kind = jobs_at(7, 3)
    assert riders.busy_hours(r)[kind] == []          # one busy day is not "usually"
    assert jobs_at(14, 1) == kind                    # the same weekday, two weeks back
    assert (6, 4) in riders.busy_hours(r)[kind]
    other = 'weekday' if kind == 'weekend' else 'weekend'
    assert riders.busy_hours(r)[other] == []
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
    # A handover after a breakdown and a buyer who was not home are not failures.
    assert (p['delivered'], p['handed_on'], p['completion'], p['jobs'], p['not_home'], p['strikes']) == (2, 1, 100, 2, 1, 1)
    # A problem support found the rider at fault in, and the rider never delivered: a failure.
    lost = _order(people, 'settled')
    db.session.add(DeliveryIncident(order_id=lost.id, kind='damaged', reported_by=r.id, from_rider_id=r.id,
                                    rider_at_fault=True, status='resolved'))
    db.session.commit()
    p = riders.performance(r)
    assert (p['completion'], p['jobs'], p['at_fault']) == (67, 3, 1)


# ---- UPI

def test_a_rider_adds_a_upi_id_once_and_it_must_match_their_name(app, people):
    r = people['rider']
    c = app.test_client()
    login(c, r.phone)
    c.post('/ride/upi', data={'upi_id': 'arun@okaxis', 'upi_name': 'Someone Else'})
    assert db.session.get(User, r.id).upi_id is None
    for typo in ('arun@', 'arun@ok.axis', '@okaxis', 'arun@1bank', 'arun.okaxis'):
        c.post('/ride/upi', data={'upi_id': typo, 'upi_name': 'Arun'})
        assert db.session.get(User, r.id).upi_id is None, typo
    c.post('/ride/upi', data={'upi_id': ' Arun@OkAxis ', 'upi_name': 'arun'})
    db.session.expire_all()
    assert db.session.get(User, r.id).upi_id == 'arun@okaxis'
    assert AdminLog.query.filter_by(action='rider_upi_set').count() == 1
    c.post('/ride/upi', data={'upi_id': 'thief@ybl', 'upi_name': 'Arun'})       # can't be changed here
    db.session.expire_all()
    assert db.session.get(User, r.id).upi_id == 'arun@okaxis'
    page = c.get('/ride/earnings').get_data(as_text=True)
    assert 'Payouts to ar***@okaxis' in page and 'arun@okaxis' not in page          # shown masked
    assert Notification.query.filter(Notification.user_id == r.id,
                                     Notification.text.contains('ar***@okaxis')).count() == 1   # told by app and SMS


def test_upi_format_and_mask():
    from app.services import upi
    assert upi.clean('98765.43210@YBL') == '98765.43210@ybl' and upi.clean('a@b') is None
    assert upi.masked('karthik@okhdfcbank') == 'ka*****@okhdfcbank' and upi.masked('ab@ybl') == 'ab***@ybl'


# ---- Fixes from the detailed review

def test_a_forgotten_or_missing_shift_restarts_when_the_rider_opens_the_app(app, people):
    r = people['rider']                          # seeded online, with no shift at all
    c = app.test_client()
    login(c, r.phone)
    c.get('/ride/')
    assert RiderShift.query.filter_by(rider_id=r.id, ended_at=None).count() == 1
    # Left online for 13 hours: the old shift is closed at 12 and a new one starts now.
    s = RiderShift.query.filter_by(rider_id=r.id, ended_at=None).one()
    s.started_at = utcnow() - timedelta(hours=13)
    db.session.commit()
    c.get('/ride/')
    db.session.expire_all()
    old = db.session.get(RiderShift, s.id)
    assert old.ended_at == old.started_at + riders.SHIFT_CAP
    fresh = RiderShift.query.filter_by(rider_id=r.id, ended_at=None).one()
    assert utcnow() - fresh.started_at < timedelta(minutes=1)
    # Going online again doesn't add a second open shift.
    riders.set_online(r, True)
    db.session.commit()
    assert RiderShift.query.filter_by(rider_id=r.id, ended_at=None).count() == 1


def test_no_going_offline_in_the_middle_of_a_delivery(app, people):
    r = people['rider']
    _order(people, 'picked')
    c = app.test_client()
    login(c, r.phone)
    c.post('/ride/online')
    db.session.expire_all()
    assert db.session.get(User, r.id).rider_online is True


def _incident(people, staff, note):
    from app.services import incidents
    o = _order(people, 'incident')
    inc = DeliveryIncident(order_id=o.id, kind='damaged', note='dropped the bag', reported_by=people['rider'].id,
                           from_rider_id=people['rider'].id)
    db.session.add(inc)
    db.session.commit()
    incidents.resolve(inc, staff, 'continue', note, rider_at_fault=True)
    o.status = 'settled'                       # finished, so the rider can be given the next one
    db.session.commit()
    return o


def test_at_fault_adds_one_strike_with_its_reason_and_three_pause_the_rider(app, people):
    r, admin = people['rider'], people['admin']
    _incident(people, admin, 'Buyer showed crushed jasmine; rider admitted dropping it')
    db.session.expire_all()
    r = db.session.get(User, r.id)
    assert r.rider_strikes == 1 and r.rider_status == 'approved'
    assert Notification.query.filter(Notification.user_id == r.id, Notification.text.contains('Strike 1 of 3')).count() == 1
    c = app.test_client()
    login(c, r.phone)
    page = c.get('/ride/earnings').get_data(as_text=True)
    assert 'Your strikes' in page and 'crushed jasmine' in page and 'Appeal' in page
    # Support decided without blaming the rider: no strike.
    from app.services import incidents
    o = _order(people, 'incident')
    inc = DeliveryIncident(order_id=o.id, kind='breakdown', reported_by=r.id, from_rider_id=r.id)
    db.session.add(inc)
    db.session.commit()
    incidents.resolve(inc, admin, 'continue', 'Puncture, carried on after fixing it')
    o.status = 'settled'
    db.session.commit()
    db.session.expire_all()
    assert db.session.get(User, r.id).rider_strikes == 1
    _incident(people, admin, 'Second time: flowers left in the sun')
    _incident(people, admin, 'Third time: rude to the buyer, call recorded')
    db.session.expire_all()
    r = db.session.get(User, r.id)
    assert r.rider_strikes == 3 and r.rider_status == 'suspended' and not r.rider_online
    assert RiderShift.query.filter_by(rider_id=r.id, ended_at=None).count() == 0
    # An appeal upheld: the admin removes a strike and restores the rider.
    a = app.test_client()
    login(a, admin.phone)
    a.post(f'/admin/user/{r.id}', data={'action': 'remove_strike', 'reason': 'Video showed the buyer was rude first'})
    a.post(f'/admin/user/{r.id}', data={'action': 'restore_rider', 'reason': 'Appeal upheld'})
    db.session.expire_all()
    r = db.session.get(User, r.id)
    assert r.rider_strikes == 2 and r.rider_status == 'approved'


def test_money_is_the_same_on_every_screen_when_the_rider_was_not_paid(app, people):
    """A lost order the rider was at fault for pays them nothing: the chart and lifetime total say so too."""
    o = _order(people, 'settled', fee=3000, delivered_ago=timedelta(minutes=20))
    db.session.add(Payout(order_id=o.id, user_id=people['rider'].id, kind='rider', amount_paise=0))
    _order(people, 'settled', fee=2000, delivered_ago=timedelta(minutes=10))
    db.session.commit()
    r = people['rider']
    assert riders.lifetime(r) == 2000
    assert sum(p for _, p in riders.last_7_days(r)) == 2000
    rows = riders.deliveries(r, 'week')
    t = riders.totals(rows)
    assert t['earned'] == 2000 == t['paid'] + t['window'] + t['held'] + t['to_send'] + t['sending'] + t['failed']
    c = app.test_client()
    login(c, r.phone)
    assert 'UPI payouts received this week' in c.get('/ride/').get_data(as_text=True)


# ---- After the review: hold only what is disputed, map link, busy hours, weekly statement

def test_a_flower_complaint_does_not_hold_the_rider_fee_but_a_not_home_dispute_does(app, people):
    from app.services import orders as flow
    from tests.test_orders import _delivered
    r = people['rider']
    flowers = _delivered(people)
    flow.complain(flowers, people['buyer'], 'spoiled', 'soft', 'c.jpg', 15000)
    absent = _delivered(people)
    absent.buyer_absent = True
    db.session.commit()
    flow.complain(absent, people['buyer'], 'other', 'I was home all evening', None, 0)
    assert flowers.status == absent.status == 'disputed'
    told = Notification.query.filter_by(user_id=r.id).filter(Notification.text.like('%says they were home%')).one()
    assert '/support?order=' in told.url and len(told.text) <= 200
    m = riders.money(r)
    assert m['held'] == absent.delivery_fee_paise                  # only the not-home dispute
    assert m['waiting'] == flowers.delivery_fee_paise              # the flower one waits for the window as usual
    rows = {x['order'].id: x for x in riders.deliveries(r, 'week')}
    assert rows[flowers.id]['stage'] == 'window'
    assert rows[absent.id]['stage'] == 'held' and rows[absent.id]['info']['why'] == 'The buyer says they were home'
    # The window ends: the rider is paid for the flower complaint; the grower's share still waits for support.
    flow.sweep(utcnow() + timedelta(hours=30))
    db.session.expire_all()
    assert Payout.query.filter_by(order_id=flowers.id, kind='rider').one().amount_paise == flowers.delivery_fee_paise
    assert Payout.query.filter_by(order_id=flowers.id, kind='seller').count() == 0
    assert Payout.query.filter_by(order_id=absent.id).count() == 0
    assert riders.money(r)['to_send'] == flowers.delivery_fee_paise
    c = app.test_client()
    login(c, r.phone)
    page = c.get('/ride/earnings').get_data(as_text=True)
    assert 'The buyer says they were home' in page and 'Support decides by' in page
    assert f'/support?order={absent.id}&amp;about=appeal' in page
    help_page = c.get(f'/support?order={absent.id}&about=appeal').get_data(as_text=True)
    assert f'<option value="{absent.id}" selected' in help_page and '<option value="appeal" selected' in help_page


def test_map_link_shows_the_area_before_pickup_and_the_street_after(app, people):
    from app.services import orders as flow
    from tests.test_orders import make_paid
    p = people
    o = make_paid(p)
    o.address_note = '14, 2nd Street · Call on arrival'
    db.session.commit()
    flow.accept(o, p['seller']); flow.mark_ready(o, p['seller']); flow.rider_accept(o, p['rider'])
    c = app.test_client()
    login(c, p['rider'].phone)
    page = c.get(f'/ride/job/{o.id}').get_data(as_text=True)
    assert 'Map to the area' in page and '2nd+Street' not in page and 'maps/search/?api=1&amp;query=11.' in page
    flow.pickup(o, p['rider'], {o.items[0].id: 3}, 's.jpg', 'g.jpg', code=o.pickup_otp)
    page = c.get(f'/ride/job/{o.id}').get_data(as_text=True)
    assert 'Map to the buyer' in page and 'query=14%2C+2nd+Street%2C+Saibaba+Colony' in page
    assert 'Call+on+arrival' not in page and 'rel="noopener noreferrer"' in page


def test_estimate_is_a_range():
    assert riders.est_range(0) == (5, 10)
    lo, hi = riders.est_range(5)                 # about 25 minutes
    assert lo < riders.est_minutes(5) < hi and lo % 5 == 0 and hi % 5 == 0


def test_weekly_statement_adds_up_and_pages_by_week(app, people):
    from app.models import PayoutBatch
    r = people['rider']
    now = utcnow()
    monday = riders.week_start((now + riders.IST).date())
    start = datetime.combine(monday, datetime.min.time()) - riders.IST
    a = _order(people, 'settled', fee=3000)
    b = _order(people, 'delivered', fee=2000)
    old = _order(people, 'settled', fee=9900)
    a.delivered_at, b.delivered_at, old.delivered_at = start + timedelta(minutes=5), start + timedelta(minutes=10), start - timedelta(hours=1)
    b.complaint_deadline = now + timedelta(hours=5)
    batch = PayoutBatch(user_id=r.id, amount_paise=3000, status='paid', upi_id='karthik@okaxis', reference='UTR777',
                        started_by=people['admin'].id, finished_at=start + timedelta(minutes=20))
    db.session.add(batch)
    db.session.flush()
    db.session.add(Payout(order_id=a.id, user_id=r.id, kind='rider', amount_paise=3000, status='paid',
                          batch_id=batch.id, reference='UTR777', paid_at=batch.finished_at))
    db.session.add(RiderShift(rider_id=r.id, started_at=start, ended_at=start + timedelta(hours=1)))
    db.session.commit()
    st = riders.statement(r, monday, max(now, start + timedelta(hours=2)))
    assert st['sums']['earned'] == 5000 and st['sums']['count'] == 2          # last week's delivery is not in it
    assert st['sums']['paid'] + st['sums']['window'] == 5000
    assert st['received'] == 3000 and st['online_mins'] == 60 and st['per_hour'] == 5000
    assert sum(p for _, p in st['days']) == 5000
    c = app.test_client()
    login(c, r.phone)
    page = c.get('/ride/statement').get_data(as_text=True)
    assert 'Weekly statement' in page and '₹50' in page and 'UTR777' in page and 'ka****' in page
    assert 'Week after' not in page                                          # no future weeks
    page = c.get(f'/ride/statement?week={(monday - timedelta(days=7)).isoformat()}').get_data(as_text=True)
    assert '₹99' in page and 'Week after' in page
    assert c.get('/ride/statement?week=nonsense').status_code == 200
    assert 'Weekly statement' in c.get('/ride/earnings').get_data(as_text=True)
