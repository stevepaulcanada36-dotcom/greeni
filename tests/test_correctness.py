"""Second review, phase 1: transaction boundaries, idempotency and failure recovery."""
from datetime import timedelta

import pytest

from app.models import Event, Order, OtpCode, db, utcnow
from app.services import orders as flow
from app.services import otp

from .test_safety import picked


def test_buyer_absent_is_one_commit(app, people, monkeypatch):
    """If the commit fails, nothing is saved: never delivered without the not-home flag."""
    p = people
    o = picked(p)
    flow.report_absent(o, p['rider'], 2)
    real = db.session.commit
    calls = []

    def failing_commit():
        calls.append(1)
        raise RuntimeError('server stopped')
    monkeypatch.setattr(db.session, 'commit', failing_commit)
    with pytest.raises(RuntimeError):
        flow.mark_absent(o, p['rider'], now=utcnow() + timedelta(minutes=11))
    monkeypatch.setattr(db.session, 'commit', real)
    db.session.rollback()
    assert len(calls) == 1
    o = db.session.get(Order, o.id)
    assert o.status == 'picked' and not o.buyer_absent
    flow.mark_absent(o, p['rider'], now=utcnow() + timedelta(minutes=11))
    assert o.status == 'delivered' and o.buyer_absent


def test_a_code_signs_in_once_and_old_codes_die(app, people):
    c1 = otp.send_code('9000000077')
    c2 = otp.send_code('9000000077')
    assert not otp.check_code('9000000077', c1)            # replaced by the newer code
    assert otp.check_code('9000000077', c2)
    assert not otp.check_code('9000000077', c2)            # used up
    row = OtpCode.query.order_by(OtpCode.id.desc()).first()
    assert row.used and row.attempts == 2      # the wrong (old) code counted as a try


def test_sign_in_code_requests_are_limited(app, people):
    for _ in range(3):
        otp.send_code('9000000078')
    with pytest.raises(ValueError, match='Too many'):
        otp.send_code('9000000078')


def test_the_same_complaint_form_twice_files_one(app, people):
    from app.models import Complaint, Ticket
    p = people
    o = picked(p)
    flow.deliver(o, p['rider'], o.delivery_otp)
    a = flow.complain(o, p['buyer'], 'spoiled', 'Brown', 'c.jpg', 50000, request_key='k1')
    b = flow.complain(o, p['buyer'], 'spoiled', 'Brown', 'c.jpg', 50000, request_key='k1')
    assert a.id == b.id and Complaint.query.count() == 1 and Ticket.query.count() == 1


def test_a_crash_while_making_a_daily_order_is_made_up_next_sweep(app, people, monkeypatch):
    from datetime import datetime
    from app.models import Subscription, SubscriptionRun
    from app.services import subscriptions as subs
    s = Subscription(buyer_id=people['buyer'].id, listing_id=people['listing'].id, qty=1)
    db.session.add(s)
    db.session.commit()
    evening = datetime(2026, 12, 9, 13, 0)
    real = flow.create

    def crash(*a, **k):
        real(*a, **k)
        raise RuntimeError('server stopped')
    monkeypatch.setattr(flow, 'create', crash)
    with pytest.raises(RuntimeError):
        subs.make_due(evening)
    db.session.rollback()
    assert SubscriptionRun.query.count() == 0 and Order.query.count() == 0     # nothing half-saved
    monkeypatch.setattr(flow, 'create', real)
    assert subs.make_due(evening) == 1 and subs.make_due(evening) == 0
    run = SubscriptionRun.query.one()
    assert run.status == 'order_created' and run.order_id == Order.query.one().id


def test_out_of_stock_morning_is_skipped_once(app, people):
    from datetime import datetime
    from app.models import Notification, Subscription, SubscriptionRun
    from app.services import subscriptions as subs
    people['listing'].qty_available = 0.5
    s = Subscription(buyer_id=people['buyer'].id, listing_id=people['listing'].id, qty=1)
    db.session.add(s)
    db.session.commit()
    evening = datetime(2026, 12, 9, 13, 0)
    assert subs.make_due(evening) == 0 and subs.make_due(evening) == 0
    assert SubscriptionRun.query.one().status == 'skipped'
    assert Notification.query.filter(Notification.text.contains('No Marigold order')).count() == 1


def test_an_approval_is_carried_out_once(app, people):
    from app.models import Approval, User
    from app.services import audit
    other = User(phone='9000000002', name='Second', area_key='cbe-rs-puram', is_admin=True, staff_role='operations')
    third = User(phone='9000000003', name='Third', area_key='cbe-rs-puram', is_admin=True, staff_role='operations')
    db.session.add_all([other, third])
    a = audit.request('settings', {'commission_pct': 22}, 'raise', people['admin'])
    db.session.commit()
    stale = db.session.get(Approval, a.id)
    audit.decide(stale, other, True)
    db.session.commit()
    from sqlalchemy.orm.attributes import set_committed_value
    set_committed_value(stale, 'status', 'pending')        # the second click read the page before the first
    with pytest.raises(audit.ApprovalError, match='Already decided'):
        audit.decide(stale, third, False)
    assert db.session.get(Approval, a.id).decided_by == other.id


def test_a_reopened_ticket_gets_fresh_deadlines(app, people):
    from app.services import support
    t = support.open_ticket(people['buyer'], 'Charged twice', 'Two debits')
    db.session.commit()
    support.escalate_overdue(utcnow() + timedelta(days=31))
    support.resolve(t, people['admin'], 'The second debit was reversed')
    db.session.commit()
    support.reply(t, people['buyer'], 'It was not reversed, my bank still shows it')
    db.session.commit()
    assert t.status == 'open' and not t.escalated and t.reopened == 1
    assert t.ack_due > utcnow() + timedelta(hours=47) and t.resolve_due > utcnow() + timedelta(days=29)
    assert support.escalate_overdue(utcnow() + timedelta(hours=49)) == 1      # the new cycle is watched too


def test_nonsense_numbers_are_refused(app, people):
    from app.services import settings as cfg
    from app.views.common import to_float
    assert to_float('nan') is None and to_float('inf') is None and to_float('1e400') is None
    assert to_float('2.5') == 2.5
    assert cfg.validate('commission_pct', 'nan')[1] and cfg.validate('commission_pct', 'inf')[1]
    with pytest.raises(flow.FlowError, match='steps of 0.25'):
        flow.create(people['buyer'], [(people['listing'], 0.3)], 'now', people['buyer'].area_key, '')
    with pytest.raises(flow.FlowError):
        flow.create(people['buyer'], [(people['listing'], float('nan'))], 'now', people['buyer'].area_key, '')


# ---------- Delivery problems after pickup ----------

def _second_rider():
    from app.models import User
    r = User(phone='9000000019', name='Bala', area_key='cbe-rs-puram', rider_status='approved', rider_online=True)
    db.session.add(r)
    db.session.commit()
    return r


def test_breakdown_handover_to_another_rider(app, people):
    from app.models import DeliveryIncident
    from app.services import incidents
    p = people
    o = picked(p)
    incidents.arrived(o, p['rider'])
    assert o.rider_at_buyer_at is not None
    incidents.report(o, p['rider'], 'breakdown', 'Puncture on the flyover')
    assert o.status == 'incident'
    assert flow.rider_busy(p['rider'])                      # still holds the flowers
    with pytest.raises(flow.FlowError):
        flow.deliver(o, p['rider'], o.delivery_otp)         # stopped until support decides
    bala = _second_rider()
    inc = DeliveryIncident.query.one()
    incidents.resolve(inc, p['admin'], 'reassign', 'Called Arun, Bala is 2 km away', new_rider=bala)
    assert o.status == 'handover' and inc.handover_code
    with pytest.raises(flow.FlowError, match="doesn't match"):
        incidents.take_over(o, bala, '0000' if inc.handover_code != '0000' else '1111', 'Fresh', 'h.jpg')
    with pytest.raises(flow.FlowError, match='not for you'):
        incidents.take_over(o, p['rider'], inc.handover_code, 'Fresh', 'h.jpg')
    incidents.take_over(o, bala, inc.handover_code, 'Fresh, one string crushed', 'h.jpg')
    db.session.refresh(o)
    assert o.status == 'picked' and o.rider_id == bala.id and inc.status == 'resolved'
    assert inc.handover_condition.startswith('Fresh') and inc.from_rider_id == p['rider'].id
    assert not flow.rider_busy(p['rider'])
    flow.deliver(o, bala, o.delivery_otp)
    flow.settle(o)
    from app.models import Payout
    assert Payout.query.filter_by(order_id=o.id, kind='rider').one().user_id == bala.id


def test_buyer_without_the_code_confirmed_by_support(app, people):
    from app.models import DeliveryIncident
    from app.services import incidents
    p = people
    o = picked(p)
    incidents.report(o, p['rider'], 'no_code', 'Phone is dead')
    inc = DeliveryIncident.query.one()
    with pytest.raises(flow.FlowError, match='Write what you checked'):
        incidents.resolve(inc, p['admin'], 'delivered', '')
    incidents.resolve(inc, p['admin'], 'delivered', 'Called Priya on her landline, she has the flowers')
    assert o.status == 'delivered' and o.rider_at_buyer_at is not None and o.complaint_deadline


def test_lost_flowers_refund_the_buyer_and_still_pay_the_grower(app, people):
    from app.models import DeliveryIncident, Payout, Refund
    from app.services import incidents
    p = people
    o = picked(p)
    paid = o.paid_paise
    incidents.report(o, p['rider'], 'accident', 'Fell off the bike, flowers crushed')
    inc = DeliveryIncident.query.one()
    incidents.resolve(inc, p['admin'], 'refund', 'Rider is fine; flowers ruined', rider_at_fault=True)
    db.session.refresh(o)
    assert o.status == 'settled' and o.refunded_paise == paid
    assert Refund.query.one().amount_paise == paid
    pays = {x.kind: x.amount_paise for x in Payout.query.filter_by(order_id=o.id)}
    assert pays['seller'] > 0 and pays['rider'] == 0
    assert sum(pays.values()) == 0          # the cash Greeni kept (none) covers every payout: Greeni carries the loss
    with pytest.raises(flow.FlowError, match='already handled'):
        incidents.resolve(inc, p['admin'], 'continue', 'second click on a stale page')


def test_staff_page_decides_a_delivery_problem(app, people):
    from app.services import incidents
    from .test_accountability import client_for
    p = people
    o = picked(p)
    incidents.report(o, p['rider'], 'address', 'Gate 3 is locked')
    a = client_for(app, p['admin'])
    page = a.get(f'/admin/order/{o.id}').data
    assert b"Can&#39;t find the address" in page and b'Carry on' in page
    a.post(f'/admin/order/{o.id}', data={'action': 'incident', 'resolution': 'continue', 'note': 'Buyer says use gate 1',
                                         'new_address': 'Gate 1, 12 Main Rd'})
    db.session.refresh(o)
    assert o.status == 'picked' and o.address_note == 'Gate 1, 12 Main Rd'
    r = client_for(app, p['rider'])
    assert r.get(f'/ride/job/{o.id}').status_code == 200
