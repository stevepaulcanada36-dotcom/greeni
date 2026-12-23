"""Email sign-in and address checks, the trial (PILOT) rules, email alerts, and photos kept in the database.
No network: the email provider is a fake mailbox behind services.http.send."""
import re

import pytest

from app.checks import problems
from app.models import OtpCode, StoredPhoto, User, db
from app.services import http, mailer, notify, otp, storage

from .conftest import jpeg


@pytest.fixture
def mailbox(app, monkeypatch):
    """A real server that can only email: no codes on screen, no SMS."""
    app.config.update(OTP_DEV_MODE=False, EMAIL_PROVIDER='brevo', EMAIL_API_KEY='k', EMAIL_FROM='hi@greeni.test',
                      SMS_PROVIDER='none', ADMIN_EMAIL='boss@example.com')
    sent = []

    def fake(method, url, body=None, headers=None, basic=None, timeout=10):
        sent.append({'url': url, 'body': body, 'headers': headers})
        return {}
    monkeypatch.setattr(http, 'send', fake)
    mailer._alerts.update(day=None, sent=0)
    return sent


def code_in(mail):
    return re.search(r'\b(\d{6})\b', mail['body']['textContent']).group(1)


def sign_in(client, sent, email):
    r = client.post('/login', data={'email': email})
    assert r.status_code == 302, r.get_data(as_text=True)
    return client.post('/verify', data={'code': code_in(sent[-1])})


@pytest.mark.parametrize('given, kept', [
    (' Priya@Example.COM ', 'priya@example.com'), ('a.b+c@mail.co.in', 'a.b+c@mail.co.in'),
    ('nope', None), ('a@b', None), ('a@b..com', None), ('a b@c.com', None), ('a@-x.com', None),
    ('a@x.com\nBcc: z@y.com', None), ('x' * 200 + '@a.com', None), ('', None), (None, None)])
def test_addresses(given, kept):
    assert mailer.normalise(given) == kept


def test_new_person_signs_in_by_email_and_fills_in_a_phone(app, mailbox):
    c = app.test_client()
    page = c.get('/login').get_data(as_text=True)
    assert 'name="email"' in page and 'name="phone"' not in page        # no SMS here, so no phone form
    r = sign_in(c, mailbox, ' Priya@Example.com')
    assert '/profile' in r.location
    assert mailbox[0]['url'].startswith('https://api.brevo.com/') and mailbox[0]['body']['to'] == [{'email': 'priya@example.com'}]
    u = User.query.filter_by(email='priya@example.com').one()
    assert u.email_verified_at and u.phone is None and not u.is_admin
    assert '/profile' in c.get('/').location                            # nothing opens until the profile is complete
    c.post('/profile', data={'name': 'Priya', 'area_key': 'cbe-rs-puram', 'phone': '12'})
    assert u.phone is None
    c.post('/profile', data={'name': 'Priya', 'area_key': 'cbe-rs-puram', 'phone': '98765 43210'})
    assert u.phone == '9876543210' and u.phone_unchecked and 'not checked' in u.contact
    assert c.get('/').status_code == 200


def test_code_is_never_shown_or_stored_in_the_clear(app, mailbox):
    c = app.test_client()
    c.post('/login', data={'email': 'a@example.com'})
    code = code_in(mailbox[-1])
    assert code not in c.get('/verify').get_data(as_text=True)
    row = OtpCode.query.one()
    assert code not in row.code_hash
    with c.session_transaction() as s:
        assert not s.get('dev_code')


def test_wrong_old_and_reused_codes_fail(app, mailbox):
    c = app.test_client()
    c.post('/login', data={'email': 'a@example.com'})
    first = code_in(mailbox[-1])
    c.post('/login', data={'email': 'a@example.com'})
    second = code_in(mailbox[-1])
    if first != second:
        assert c.post('/verify', data={'code': first}).status_code == 400
    assert c.post('/verify', data={'code': 'abc'}).status_code == 400
    assert c.post('/verify', data={'code': second}).status_code == 302
    other = app.test_client()
    with other.session_transaction() as s:
        s['otp_email'] = 'a@example.com'
    assert other.post('/verify', data={'code': second}).status_code == 400


def test_five_wrong_guesses_kill_the_code(app, mailbox):
    c = app.test_client()
    c.post('/login', data={'email': 'a@example.com'})
    right = code_in(mailbox[-1])
    wrong = '000000' if right != '000000' else '111111'
    for _ in range(5):
        assert c.post('/verify', data={'code': wrong}).status_code == 400
    assert c.post('/verify', data={'code': right}).status_code == 400


def test_codes_are_limited_per_address_and_long_addresses_do_not_share_a_limit(app, mailbox):
    base = 'x' * 60
    for _ in range(3):
        otp.send_code(f'{base}@{"y" * 60}.com', email='a@example.com')
    with pytest.raises(ValueError):
        otp.send_code(f'{base}@{"y" * 60}.com', email='a@example.com')
    otp.send_code(f'{base}@{"y" * 60}.org', email='a@example.com')


def test_provider_failure_is_told_and_not_counted(app, mailbox, monkeypatch):
    def down(*a, **kw):
        raise http.HttpError(401, 'bad key')
    monkeypatch.setattr(http, 'send', down)
    c = app.test_client()
    for _ in range(4):
        r = c.post('/login', data={'email': 'a@example.com'})
        assert r.status_code == 429 and 'send the code just now' in r.get_data(as_text=True)


def test_resend_request_shape(app, mailbox):
    app.config['EMAIL_PROVIDER'] = 'resend'
    mailer.send_code('a@example.com', '123456')
    m = mailbox[-1]
    assert m['url'] == 'https://api.resend.com/emails' and m['headers'] == {'Authorization': 'Bearer k'}
    assert m['body']['to'] == ['a@example.com'] and '123456' in m['body']['text'] and '123456' in m['body']['html']


def test_only_the_checked_admin_address_becomes_admin(app, mailbox):
    app.config['ADMIN_PHONE'] = '9000000000'
    sign_in(app.test_client(), mailbox, 'boss@example.com')
    assert User.query.filter_by(email='boss@example.com').one().is_admin
    c = app.test_client()                    # typing the admin's phone number gives nothing
    sign_in(c, mailbox, 'eve@example.com')
    c.post('/profile', data={'name': 'Eve', 'area_key': 'cbe-rs-puram', 'phone': '9000000000'})
    c.post('/logout')
    sign_in(c, mailbox, 'eve@example.com')
    eve = User.query.filter_by(email='eve@example.com').one()
    assert eve.phone == '9000000000' and not eve.is_admin
    assert c.get('/admin/').status_code in (302, 403, 404)


def test_phone_already_in_use(app, mailbox, people):
    c = app.test_client()
    sign_in(c, mailbox, 'new@example.com')
    r = c.post('/profile', data={'name': 'New', 'area_key': 'cbe-rs-puram', 'phone': people['buyer'].phone},
               follow_redirects=True)
    assert 'already has a Greeni account' in r.get_data(as_text=True)
    assert User.query.filter_by(email='new@example.com').one().phone is None


def dev_login(c, **who):
    c.post('/login', data=who)
    with c.session_transaction() as s:
        code = s['dev_code']
    return c.post('/verify', data={'code': code})


def test_phone_code_never_opens_an_account_that_only_typed_the_number(app):
    squatter = User(email='s@example.com', phone='9876543210', name='S', area_key='cbe-rs-puram')
    db.session.add(squatter)
    db.session.commit()
    c = app.test_client()
    r = dev_login(c, phone='9876543210')
    assert '/phone-taken' in r.location and c.get('/profile').status_code == 302    # not signed in
    assert c.get('/phone-taken').status_code == 200
    c.post('/phone-taken')
    db.session.expire_all()
    owner = User.query.filter_by(phone='9876543210').one()
    assert owner.id != squatter.id and owner.phone_verified_at and squatter.phone is None


def test_same_person_links_phone_by_signing_in_with_email(app):
    me = User(email='me@example.com', phone='9876543210', name='Me', area_key='cbe-rs-puram')
    db.session.add(me)
    db.session.commit()
    c = app.test_client()
    dev_login(c, phone='9876543210')
    dev_login(c, email='me@example.com')
    db.session.expire_all()
    assert me.phone_verified_at and not me.phone_unchecked and User.query.count() == 1


def test_phone_taken_needs_a_proven_phone(app):
    c = app.test_client()
    assert '/login' in c.post('/phone-taken').location and User.query.count() == 0


def link(c, email):
    r = c.post('/profile/email', data={'email': email})
    if '/verify' not in r.location:
        return r
    with c.session_transaction() as s:
        code = s['link_code']
    return c.post('/profile/email/verify', data={'code': code}, follow_redirects=True)


def test_phone_account_adds_an_email_then_signs_in_with_it(app, people):
    c = app.test_client()
    dev_login(c, phone=people['buyer'].phone)
    c.post('/profile/email', data={'email': 'priya@example.com'})
    assert people['buyer'].email is None                    # nothing saved before the code
    assert c.post('/profile/email/verify', data={'code': 'x'}).status_code == 400
    assert 'checked and saved' in link(c, 'priya@example.com').get_data(as_text=True)
    other = app.test_client()
    dev_login(other, email='priya@example.com')
    with other.session_transaction() as s:
        assert s['_user_id'] == str(people['buyer'].id)


def test_email_of_another_account_is_refused_only_after_its_code(app, people):
    people['seller'].email = 'l@example.com'
    db.session.commit()
    c = app.test_client()
    dev_login(c, phone=people['buyer'].phone)
    assert '/verify' in c.post('/profile/email', data={'email': 'l@example.com'}).location   # gives nothing away
    assert 'already has its own' in link(c, 'l@example.com').get_data(as_text=True)
    assert people['buyer'].email is None


def test_link_code_cannot_sign_anyone_in(app, people):
    c = app.test_client()
    dev_login(c, phone=people['buyer'].phone)
    c.post('/profile/email', data={'email': 'priya@example.com'})
    with c.session_transaction() as s:
        code = s['link_code']
    assert not otp.check_code('priya@example.com', code)


def test_phone_form_refused_when_only_email_works(app, mailbox):
    r = app.test_client().post('/login', data={'phone': '9876543210'})
    assert r.status_code == 400 and not mailbox


def test_alerts_go_by_email_after_commit_only(app, mailbox, people):
    u = people['buyer']
    u.email = 'priya@example.com'
    db.session.commit()
    notify.notify(u, 'Your flowers are <b>here</b>.', '/order/1', channels=('app', 'sms'))
    db.session.rollback()
    db.session.commit()
    assert not mailbox
    notify.notify(u, 'Your flowers are <b>here</b>.', '/order/1', channels=('app', 'sms'))
    assert not mailbox
    db.session.commit()
    assert len(mailbox) == 1 and '<b>here' not in mailbox[0]['body']['htmlContent']


def test_alert_allowance_keeps_room_for_codes(app, mailbox):
    app.config['EMAIL_ALERTS_PER_DAY'] = 2
    for _ in range(4):
        mailer.queue('a@example.com', 'Hello')
    db.session.commit()
    assert len(mailbox) == 2
    otp.send_code('a@example.com', email='a@example.com')
    assert len(mailbox) == 3


def test_photos_in_the_database(app, people):
    app.config['STORAGE'] = 'db'
    app.extensions.pop('greeni_storage', None)
    from app.services import photos
    from werkzeug.datastructures import FileStorage
    name = photos.save(FileStorage(jpeg(), filename='a.jpg'))
    people['listing'].photo = name
    db.session.commit()
    c = app.test_client()
    assert c.get(f'/media/{name}').status_code == 302           # signed-in people only
    dev_login(c, phone=people['buyer'].phone)
    r = c.get(f'/media/{name}')
    assert r.status_code == 200 and r.mimetype == 'image/jpeg' and r.data[:2] == b'\xff\xd8'
    storage.put('gone.jpg', b'x')
    db.session.rollback()                                       # the record was not saved, so neither is the photo
    assert StoredPhoto.query.count() == 1
    storage.delete(name)
    db.session.commit()
    assert c.get(f'/media/{name}').status_code == 404


FREE = dict(OTP_DEV_MODE=False, PILOT=True, EMAIL_PROVIDER='brevo', EMAIL_API_KEY='k', EMAIL_FROM='a@b.com',
            ADMIN_EMAIL='a@b.com', STORAGE='db', SMS_PROVIDER='none', PAYMENT_PROVIDER='simulated',
            SECRET_KEY='a-long-enough-secret-value', SQLALCHEMY_DATABASE_URI='postgresql://x/y', SWEEP_TOKEN='')


def cfg(app, **kw):
    return {**app.config, **FREE, **kw}


def test_free_trial_setup_is_accepted(app):
    errors, warnings = problems(cfg(app))
    assert errors == [] and any('PILOT' in w for w in warnings)


@pytest.mark.parametrize('change, says', [
    ({'EMAIL_PROVIDER': 'none'}, 'email or SMS provider'), ({'EMAIL_API_KEY': ''}, 'EMAIL_API_KEY'),
    ({'EMAIL_FROM': ''}, 'EMAIL_FROM'), ({'EMAIL_PROVIDER': 'gmail'}, 'EMAIL_PROVIDER must'),
    ({'PILOT': False}, 'test payments would hand out'),
    ({'SQLALCHEMY_DATABASE_URI': 'sqlite:///x'}, 'PostgreSQL'),
    ({'PAYMENT_PROVIDER': 'razorpay', 'RAZORPAY_KEY_ID': 'rzp_live_x', 'RAZORPAY_KEY_SECRET': 's',
      'RAZORPAY_WEBHOOK_SECRET': 'w'}, 'PILOT=true tells people')])
def test_unsafe_setups_are_refused(app, change, says):
    errors, _ = problems(cfg(app, **change))
    assert any(says in e for e in errors), errors


def test_every_page_says_it_is_a_trial(app, people):
    c = app.test_client()
    assert 'Trial version' not in c.get('/login').get_data(as_text=True)
    app.config['PILOT'] = True
    assert 'Trial version' in c.get('/login').get_data(as_text=True)


def test_make_admin_by_email(app):
    db.session.add(User(email='x@example.com'))
    db.session.commit()
    assert app.test_cli_runner().invoke(args=['make-admin', 'X@example.com']).exit_code == 0
    assert User.query.one().is_admin


def test_staff_role_not_given_through_an_unchecked_number(app, people):
    db.session.add(User(email='e@example.com', phone='9876500000', name='E'))
    db.session.commit()
    c = app.test_client()
    dev_login(c, phone=people['admin'].phone)
    c.post('/admin/staff', data={'phone': '9876500000', 'role': 'support'})
    e = User.query.filter_by(email='e@example.com').one()
    assert not e.is_admin
    c.post('/admin/staff', data={'phone': 'e@example.com', 'role': 'support'})
    assert e.is_admin and e.staff_role == 'support'
