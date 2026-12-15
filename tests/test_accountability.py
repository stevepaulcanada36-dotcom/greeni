"""Audit phases 2 to 5: verification, staff roles, the admin log, two-person approval, money reconciliation,
support deadlines and the e-commerce pages."""
import json
from datetime import timedelta

import pytest

from app.models import AdminLog, Approval, GardenPhoto, Payout, PriceHistory, Ticket, User, db, utcnow
from app.services import orders as flow
from app.services import reconcile, support
from app.services import settings as cfg
from app.services.compliance import earlier_price, record_price

from .conftest import jpeg
from .test_safety import picked
from .test_web import login


def client_for(app, user):
    c = app.test_client()
    login(c, user.phone)
    return c


def second_admin(role='operations'):
    u = User(phone='9000000002', name='Second', area_key='cbe-rs-puram', is_admin=True, staff_role=role)
    db.session.add(u)
    db.session.commit()
    return u


def apply_form(**over):
    f = {'garden_name': 'Kavya terrace', 'garden_about': 'Jasmine and roses on my terrace, picked each morning.',
         'business_address': 'Stall 4, RS Puram flower market', 'care_phone': '', 'id_type': 'aadhaar',
         'id_last4': '1234', 'upi_id': 'kavya@ok', 'upi_name': 'Kavya', 'agree': 'yes',
         'garden_photo1': (jpeg(), 'a.jpg'), 'garden_photo2': (jpeg(), 'b.jpg')}
    f.update(over)
    return f


# Seller verification
def test_seller_applies_and_waits_for_approval(app, people):
    u = User(phone='9000000020', name='Kavya', area_key='cbe-rs-puram')
    db.session.add(u)
    db.session.commit()
    c = client_for(app, u)
    r = c.post('/sell/start', data=apply_form(garden_photo2=(jpeg(), 'b.jpg'), agree=''),
               content_type='multipart/form-data')
    assert r.status_code == 400 and b'seller agreement' in r.data
    c.post('/sell/start', data=apply_form(), content_type='multipart/form-data')
    db.session.refresh(u)
    assert u.seller_status == 'pending' and u.agreement_version and GardenPhoto.query.filter_by(user_id=u.id).count() == 2
    assert u.care_phone == u.phone and u.id_last4 == '1234'
    assert c.get('/sell/').status_code in (302, 403)        # can't list until approved

    a = client_for(app, people['admin'])
    assert b'Kavya terrace' in a.get('/admin/people').data
    r = a.post(f'/admin/user/{u.id}', data={'action': 'reject_seller'})
    db.session.refresh(u)
    assert u.seller_status == 'pending'                     # a reason is required
    a.post(f'/admin/user/{u.id}', data={'action': 'approve_seller', 'reason': 'Called, garden matches'})
    db.session.refresh(u)
    assert u.seller_status == 'active' and u.verified_name == 'Kavya' and u.seller_reviewed_by == people['admin'].id
    log = AdminLog.query.filter_by(action='approve_seller').one()
    assert json.loads(log.before)['seller_status'] == 'pending' and json.loads(log.after)['seller_status'] == 'active'


def test_verified_name_is_locked(app, people):
    c = client_for(app, people['seller'])
    c.post('/profile', data={'name': 'Someone Else', 'area_key': people['seller'].area_key})
    db.session.refresh(people['seller'])
    assert people['seller'].name == 'Lakshmi R'


def test_rider_approval_needs_all_three_checks(app, people):
    u = User(phone='9000000021', name='Ravi', area_key='cbe-rs-puram', rider_status='pending')
    db.session.add(u)
    db.session.commit()
    a = client_for(app, people['admin'])
    a.post(f'/admin/user/{u.id}', data={'action': 'approve_rider', 'id_checked': 'yes', 'trained': 'yes'})
    db.session.refresh(u)
    assert u.rider_status == 'pending'
    a.post(f'/admin/user/{u.id}', data={'action': 'approve_rider', 'id_checked': 'yes', 'licence_checked': 'yes',
                                        'trained': 'yes'})
    db.session.refresh(u)
    assert u.rider_status == 'approved' and u.rider_licence_checked and u.rider_reviewed_at


# Roles
def test_support_staff_cannot_ban_or_change_settings(app, people):
    s = second_admin('support')
    c = client_for(app, s)
    assert c.get('/admin/').status_code == 200
    assert c.post(f"/admin/user/{people['buyer'].id}", data={'action': 'ban', 'reason': 'x'}).status_code == 403
    assert c.get('/admin/settings').status_code == 403
    assert c.get('/admin/staff').status_code == 403
    db.session.refresh(people['buyer'])
    assert not people['buyer'].is_banned


def test_admin_gives_a_staff_role(app, people):
    a = client_for(app, people['admin'])
    a.post('/admin/staff', data={'phone': people['rider'].phone, 'role': 'support'})
    db.session.refresh(people['rider'])
    assert people['rider'].is_admin and people['rider'].role == 'support'
    assert AdminLog.query.filter_by(action='staff_role').count() == 1


# Two-person approval
def test_large_refund_needs_a_second_person(app, people):
    p = people
    other = second_admin()
    cfg.put('dual_approval_rupees', 100)
    o = picked(p)
    flow.deliver(o, p['rider'], o.delivery_otp)
    c = flow.complain(o, p['buyer'], 'wrong_item', 'Roses, not marigold', 'c.jpg', 18000)
    db.session.commit()
    a = client_for(app, p['admin'])
    a.post(f'/admin/order/{o.id}', data={'action': 'resolve', 'complaint_id': c.id, 'refund': '150'})
    db.session.refresh(o)
    assert o.refunded_paise == 0
    ap = Approval.query.filter_by(kind='refund', status='pending').one()
    # the requester can't approve their own request
    a.post('/admin/approvals', data={'id': ap.id, 'decision': 'approve'})
    db.session.refresh(ap)
    assert ap.status == 'pending'
    b = client_for(app, other)
    b.post('/admin/approvals', data={'id': ap.id, 'decision': 'approve'})
    db.session.refresh(ap)
    db.session.refresh(o)
    assert ap.status == 'approved' and o.refunded_paise == 15000 and o.status == 'delivered'


def test_small_refund_and_single_admin_go_through(app, people):
    p = people
    cfg.put('dual_approval_rupees', 100)
    o = picked(p)
    flow.deliver(o, p['rider'], o.delivery_otp)
    c = flow.complain(o, p['buyer'], 'wrong_item', 'Roses', 'c.jpg', 18000)
    db.session.commit()
    a = client_for(app, p['admin'])          # the only admin: nobody else can approve
    a.post(f'/admin/order/{o.id}', data={'action': 'resolve', 'complaint_id': c.id, 'refund': '150'})
    db.session.refresh(o)
    assert o.refunded_paise == 15000
    assert 'single admin' in AdminLog.query.filter_by(action='resolve_complaint').one().reason


def test_money_settings_need_approval_others_save(app, people):
    second_admin()
    a = client_for(app, people['admin'])
    form = {k: v for k, v in cfg.all_settings().items()}
    form = {k: ('on' if v is True else v) for k, v in form.items() if v is not False}
    form['commission_pct'] = 25
    form['accept_minutes'] = 20
    a.post('/admin/settings', data=form)
    assert cfg.get('accept_minutes') == 20 and cfg.get('commission_pct') == 20
    assert Approval.query.filter_by(kind='settings', status='pending').count() == 1


# Money
def test_payout_needs_reference_and_exact_amount(app, people):
    p = people
    o = picked(p)
    flow.deliver(o, p['rider'], o.delivery_otp)
    flow.settle(o)
    owed = {u.id: (ps, total) for u, ps, total in reconcile.owed()}
    ps, total = owed[p['seller'].id]
    with pytest.raises(reconcile.ReconcileError, match='reference'):
        reconcile.mark_paid([x.id for x in ps], p['admin'], '', total)
    with pytest.raises(reconcile.ReconcileError, match='owed'):
        reconcile.mark_paid([x.id for x in ps], p['admin'], 'UPI123456', total - 100)
    reconcile.mark_paid([x.id for x in ps], p['admin'], 'UPI123456', total)
    db.session.commit()
    assert all(x.status == 'paid' and x.reference == 'UPI123456' for x in ps)
    assert p['seller'].id not in {u.id for u, _, _ in reconcile.owed()}
    a = client_for(app, p['admin'])
    assert a.get('/admin/money').status_code == 200
    csv = a.get('/admin/money?csv=1').data.decode()
    assert 'payout_seller' in csv and 'UPI123456' in csv


# Support
def test_complaint_opens_a_ticket_and_resolving_closes_it(app, people):
    p = people
    second_admin()
    cfg.put('dual_approval_rupees', 10000)
    o = picked(p)
    flow.deliver(o, p['rider'], o.delivery_otp)
    c = flow.complain(o, p['buyer'], 'spoiled', 'Brown petals', 'c.jpg', 2000)
    db.session.commit()
    t = Ticket.query.filter_by(complaint_id=c.id).one()
    assert t.code.startswith('GT') and t.status == 'resolved'          # first small one: refunded at once
    c2 = flow.complain(o, p['buyer'], 'short_weight', 'Lighter than ordered', 'c.jpg', 3000)
    db.session.commit()
    t2 = Ticket.query.filter_by(complaint_id=c2.id).one()
    assert t2.status == 'open' and t2.ack_due > utcnow() + timedelta(hours=47)
    flow.resolve(c2, p['admin'], 1000)
    db.session.refresh(t2)
    assert t2.status == 'resolved' and 'Refunded' in t2.resolution


def test_late_tickets_are_escalated(app, people):
    other = second_admin()
    t = support.open_ticket(people['buyer'], 'Wrong charge', 'I was charged twice')
    db.session.commit()
    assert support.escalate_overdue(utcnow() + timedelta(hours=47)) == 0
    assert support.escalate_overdue(utcnow() + timedelta(hours=49)) == 1
    assert t.escalated
    from app.models import Notification
    assert Notification.query.filter(Notification.user_id == other.id, Notification.text.contains('past its deadline')).count() == 1


def test_buyer_and_staff_talk_on_a_ticket(app, people):
    b = client_for(app, people['buyer'])
    r = b.post('/support', data={'category': 'payment', 'subject': 'Charged twice', 'body': 'Two UPI debits'})
    t = Ticket.query.one()
    assert r.status_code == 302 and t.status == 'open'
    a = client_for(app, people['admin'])
    a.post(f'/admin/ticket/{t.id}', data={'action': 'reply', 'body': 'Checking with the bank', 'internal': 'yes'})
    assert b'Checking with the bank' not in b.get(f'/support/{t.id}').data     # staff-only note
    a.post(f'/admin/ticket/{t.id}', data={'action': 'reply', 'body': 'The second debit reverses in 3 days'})
    db.session.refresh(t)
    assert t.status == 'acknowledged' and b'reverses in 3 days' in b.get(f'/support/{t.id}').data
    other = client_for(app, people['seller'])
    assert other.get(f'/support/{t.id}').status_code == 404


# E-commerce pages
def test_legal_pages_footer_and_receipt(app, people):
    c = app.test_client()
    for page in ('terms', 'privacy', 'cancellation', 'refunds', 'grievance', 'ranking', 'about', 'dark-patterns'):
        assert c.get(f'/legal/{page}').status_code == 200, page
    p = people
    p['seller'].business_address, p['seller'].care_phone = 'Stall 4, RS Puram market', '9000000099'
    o = picked(p)
    db.session.commit()
    b = client_for(app, p['buyer'])
    assert b'Grievance officer' in b.get('/').data
    page = b.get(f"/seller/{p['seller'].id}").data
    assert b'Stall 4, RS Puram market' in page and b'9000000099' in page
    r = b.get(f'/order/{o.id}/receipt').data
    assert b'Sold by' in r and b'Marketplace' in r and b'Lakshmi R' in r
    assert client_for(app, p['rider']).get(f'/order/{o.id}/receipt').status_code in (403, 404)


def test_was_price_only_when_really_charged(app, people):
    l = people['listing']
    record_price(l, people['seller'])
    db.session.commit()
    assert earlier_price(l) is None
    l.price_paise = 5000
    record_price(l, people['seller'])
    db.session.commit()
    assert earlier_price(l) == 6000
    old = PriceHistory.query.order_by(PriceHistory.id).first()
    old.created_at = utcnow() - timedelta(days=31)
    db.session.commit()
    assert earlier_price(l) is None


def test_new_admin_pages_render(app, people):
    a = client_for(app, people['admin'])
    for url in ['/admin/people', '/admin/approvals', '/admin/log', '/admin/staff', '/admin/money', '/admin/tickets']:
        assert a.get(url).status_code == 200, url
