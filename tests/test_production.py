"""Production pieces: start-up checks, headers, the scheduler endpoint, photo storage, SMS and Razorpay.
No network: the payment and SMS providers talk to a fake through services.http.send."""
import hashlib
import hmac
import io
import json
from datetime import timedelta

import pytest
from PIL import Image

from app.checks import problems
from app.models import Event, JobRun, Order, OtpCode, PaymentEvent, db, utcnow
from app.services import http, otp, photos, storage
from app.services import orders as flow

from .conftest import jpeg
from .test_web import login

KEY, SECRET, HOOK = 'rzp_test_key', 'rzp-secret-for-tests', 'hook-secret-for-tests'


# ---------- start-up checks ----------

def _cfg(**over):
    base = {'SECRET_KEY': 'x' * 32, 'PAYMENT_PROVIDER': 'simulated', 'RAZORPAY_KEY_ID': '', 'RAZORPAY_KEY_SECRET': '',
            'RAZORPAY_WEBHOOK_SECRET': '', 'STORAGE': 'local', 'S3_BUCKET': '', 'S3_ACCESS_KEY_ID': '',
            'S3_SECRET_ACCESS_KEY': '', 'OTP_DEV_MODE': False, 'SMS_PROVIDER': 'none', 'MSG91_AUTH_KEY': '',
            'MSG91_OTP_TEMPLATE_ID': '', 'ADMIN_PHONE': '', 'SWEEP_TOKEN': '', 'SQLALCHEMY_DATABASE_URI': 'sqlite://'}
    base.update(over)
    return base


def test_demo_settings_only_warn():
    errors, warnings = problems(_cfg(OTP_DEV_MODE=True))
    assert errors == [] and any('Demo mode' in w for w in warnings)


def test_real_server_needs_sms_and_real_payments():
    errors, _ = problems(_cfg())
    assert any('SMS provider' in e for e in errors) and any('PAYMENT_PROVIDER=razorpay' in e for e in errors)


def test_razorpay_needs_all_three_secrets():
    errors, _ = problems(_cfg(PAYMENT_PROVIDER='razorpay', RAZORPAY_KEY_ID=KEY))
    assert sum('needs RAZORPAY' in e for e in errors) == 2


LIVE = dict(PAYMENT_PROVIDER='razorpay', RAZORPAY_KEY_ID='rzp_live_key', RAZORPAY_KEY_SECRET=SECRET,
            RAZORPAY_WEBHOOK_SECRET=HOOK, SMS_PROVIDER='msg91', MSG91_AUTH_KEY='k', MSG91_OTP_TEMPLATE_ID='t',
            SQLALCHEMY_DATABASE_URI='postgresql://x', LEGAL_NAME='Greeni Pvt Ltd', LEGAL_ADDRESS='Chennai',
            SUPPORT_EMAIL='s@x', SUPPORT_PHONE='1', GRIEVANCE_OFFICER='A', GRIEVANCE_EMAIL='g@x')


def test_a_real_server_refuses_test_mode_razorpay_keys():
    errors, _ = problems(_cfg(**LIVE))
    assert errors == []
    errors, _ = problems(_cfg(**{**LIVE, 'RAZORPAY_KEY_ID': 'rzp_test_abc'}))
    assert any('test-mode key' in e for e in errors)
    errors, _ = problems(_cfg(**{**LIVE, 'RAZORPAY_KEY_ID': 'rzp_test_abc', 'OTP_DEV_MODE': True}))
    assert errors == []                                        # the demo may use test keys


def test_fully_configured_real_server_starts():
    errors, warnings = problems(_cfg(PAYMENT_PROVIDER='razorpay', RAZORPAY_KEY_ID='rzp_live_key', RAZORPAY_KEY_SECRET=SECRET,
                                     RAZORPAY_WEBHOOK_SECRET=HOOK, SMS_PROVIDER='msg91', MSG91_AUTH_KEY='k',
                                     MSG91_OTP_TEMPLATE_ID='t', STORAGE='s3', S3_BUCKET='b', S3_ACCESS_KEY_ID='a',
                                     S3_SECRET_ACCESS_KEY='s', ADMIN_PHONE='9876543210', SWEEP_TOKEN='tok',
                                     SQLALCHEMY_DATABASE_URI='postgresql://x', LEGAL_NAME='Greeni Pvt Ltd',
                                     LEGAL_ADDRESS='Chennai', SUPPORT_EMAIL='s@x', SUPPORT_PHONE='1',
                                     GRIEVANCE_OFFICER='A', GRIEVANCE_EMAIL='g@x', SENTRY_DSN='https://k@sentry'))
    assert errors == [] and warnings == []


def test_weak_secret_key_refused():
    errors, _ = problems(_cfg(OTP_DEV_MODE=True, SECRET_KEY='change-me'))
    assert any('SECRET_KEY' in e for e in errors)


# ---------- headers, health, scheduler ----------

def test_security_headers_and_health(app):
    r = app.test_client().get('/healthz')
    assert r.json == {'ok': True}
    assert r.headers['X-Content-Type-Options'] == 'nosniff' and r.headers['X-Frame-Options'] == 'DENY'


def test_signed_in_pages_are_not_cached(app, people):
    c = app.test_client()
    login(c, people['buyer'].phone)
    assert c.get('/').headers['Cache-Control'] == 'no-store'


def test_sweep_endpoint_needs_the_token(app, people):
    c = app.test_client()
    assert c.post('/internal/sweep').status_code == 404            # hidden until a token is set
    app.config['SWEEP_TOKEN'] = 'right-token'
    assert c.post('/internal/sweep', headers={'Authorization': 'Bearer wrong'}).status_code == 403
    r = c.post('/internal/sweep', headers={'Authorization': 'Bearer right-token'})
    assert r.status_code == 200 and r.json['ok']
    run = JobRun.query.one()
    assert run.trigger == 'schedule' and run.finished_at and run.error is None


def test_failed_sweep_is_recorded(app, monkeypatch):
    from app.services import jobs
    def boom(now=None):
        raise RuntimeError('database went away')
    monkeypatch.setattr(jobs.flow, 'sweep', boom)
    run = jobs.run_sweep('cli')
    assert run.error.startswith('RuntimeError') and run.finished_at


def test_admin_dashboard_shows_sweeps(app, people):
    app.config['SWEEP_TOKEN'] = 't'
    app.test_client().post('/internal/sweep', headers={'Authorization': 'Bearer t'})
    a = app.test_client()
    login(a, people['admin'].phone)
    page = a.get('/admin/').get_data(as_text=True)
    assert 'Scheduler last ran' in page


# ---------- photos ----------

def test_huge_photo_refused_before_decoding(app):
    from werkzeug.datastructures import FileStorage
    app.config['MAX_PHOTO_PIXELS'] = 100       # the 20 x 20 test photo has 400
    with pytest.raises(ValueError, match='too large'):
        photos.save(FileStorage(jpeg(), filename='big.jpg'))


def test_media_only_serves_upload_names(app, people):
    c = app.test_client()
    login(c, people['buyer'].phone)
    assert c.get('/media/..%2Fgreeni.db').status_code == 404
    assert c.get('/media/x.jpg').status_code == 404


class FakeS3:
    def __init__(self):
        self.objects = {}

    def put_object(self, Bucket, Key, Body, **kw):
        self.objects[(Bucket, Key)] = Body

    def generate_presigned_url(self, op, Params, ExpiresIn):
        return f"https://bucket.example/{Params['Key']}?expires={ExpiresIn}"


def test_s3_storage_keeps_photos_private(app, people):
    from werkzeug.datastructures import FileStorage
    s3 = storage.S3Storage.__new__(storage.S3Storage)
    s3.bucket, s3.client = 'greeni-photos', FakeS3()
    app.extensions['greeni_storage'] = s3
    name = photos.save(FileStorage(jpeg(), filename='p.jpg'))
    assert ('greeni-photos', name) in s3.client.objects
    people['listing'].photo = name
    db.session.commit()
    c = app.test_client()
    assert c.get(f'/media/{name}').status_code == 302 and 'login' in c.get(f'/media/{name}').headers['Location']
    login(c, people['buyer'].phone)
    r = c.get(f'/media/{name}')
    assert r.status_code == 302 and r.headers['Location'].startswith('https://bucket.example/' + name)


# ---------- SMS ----------

@pytest.fixture
def sms_on(app, monkeypatch):
    app.config.update(OTP_DEV_MODE=False, SMS_PROVIDER='msg91', MSG91_AUTH_KEY='auth', MSG91_OTP_TEMPLATE_ID='otp-tpl',
                      MSG91_ALERT_TEMPLATE_ID='alert-tpl')
    sent = []

    def fake_send(method, url, body=None, headers=None, basic=None, timeout=10):
        sent.append((url, body, headers))
        if body['recipients'][0]['mobiles'].endswith('0000099'):
            raise http.HttpError(500, 'provider down')
        return {'type': 'success'}
    monkeypatch.setattr(http, 'send', fake_send)
    return sent


def test_code_is_texted_not_shown(app, sms_on):
    assert otp.send_code('9876543210', ip='1.2.3.4') is None
    url, body, headers = sms_on[0]
    assert 'msg91' in url and headers['authkey'] == 'auth' and body['template_id'] == 'otp-tpl'
    code = body['recipients'][0]['otp']
    assert body['recipients'][0]['mobiles'] == '919876543210' and len(code) == 6
    assert otp.check_code('9876543210', code)


def test_failed_sms_does_not_use_up_a_try(app, sms_on):
    for _ in range(4):        # failed sends don't count towards the 3-per-10-minutes limit
        with pytest.raises(ValueError, match="couldn't send"):
            otp.send_code('9800000099')
    assert all(r.superseded for r in OtpCode.query.all())    # an SMS that arrives late can't sign anyone in


def test_one_network_cannot_text_many_phones(app, sms_on):
    app.config['OTP_PER_IP_PER_HOUR'] = 2
    otp.send_code('9876543210', ip='5.5.5.5')
    otp.send_code('9876543211', ip='5.5.5.5')
    with pytest.raises(ValueError, match='this network'):
        otp.send_code('9876543212', ip='5.5.5.5')
    otp.send_code('9876543212', ip='6.6.6.6')


def test_order_alert_by_sms_never_breaks_the_order(app, people, sms_on):
    people['seller'].phone = '9800000099'          # the fake provider fails for this number
    o = flow.create(people['buyer'], [(people['listing'], 3)], 'now', people['buyer'].area_key, '')
    flow.confirm_payment(o, people['buyer'])     # texts the seller; the failure is only logged
    assert o.status == 'placed'


# ---------- Razorpay ----------

class FakeRazorpay:
    """Enough of Razorpay's API for the flows Greeni uses."""
    def __init__(self):
        self.orders, self.payments, self.refunds, self.fail_refunds = {}, {}, [], False
        self.lose_answer = False        # refund is made, but the reply is lost (a timeout)
        self.notes = {}

    def __call__(self, method, url, body=None, headers=None, basic=None, timeout=10):
        assert basic == (KEY, SECRET)
        path = url.split('/v1', 1)[1]
        if method == 'POST' and path == '/orders':
            gid = f'order_{len(self.orders) + 1}'
            self.orders[gid] = body
            return {'id': gid, 'amount': body['amount']}
        if method == 'GET' and '/refunds' in path:
            from urllib.parse import parse_qs, urlparse
            pid, q = path.split('/')[2], parse_qs(urlparse(path).query)
            count, skip = int(q.get('count', ['10'])[0]), int(q.get('skip', ['0'])[0])
            items = [{'id': rid, 'notes': n} for rid, (p, n) in self.notes.items() if p == pid]
            return {'items': items[skip:skip + count]}
        if method == 'GET' and path.startswith('/payments/'):
            return self.payments[path.split('/')[2]]
        if method == 'POST' and path.endswith('/capture'):
            p = self.payments[path.split('/')[2]]
            p['status'] = 'captured'
            return p
        if method == 'GET' and '/refunds' in path:
            pid = path.split('/')[2]
            return {'items': [{'id': rid, 'notes': n} for rid, (p, n) in self.notes.items() if p == pid]}
        if method == 'POST' and path.endswith('/refund'):
            if self.fail_refunds:
                raise http.HttpError(502, 'gateway timeout')
            self.refunds.append((path.split('/')[2], body['amount']))
            rid = f'rfnd_{len(self.refunds)}'
            self.notes[rid] = (path.split('/')[2], body.get('notes', {}))
            if self.lose_answer:
                self.lose_answer = False
                raise http.HttpError(0, 'timed out')
            return {'id': rid}
        raise AssertionError(f'unexpected call {method} {path}')

    def pay(self, gid, amount, status='captured'):
        pid = f'pay_{len(self.payments) + 1}'
        self.payments[pid] = {'id': pid, 'order_id': gid, 'amount': amount, 'status': status}
        return pid


@pytest.fixture
def rzp(app, monkeypatch):
    app.config.update(PAYMENT_PROVIDER='razorpay', RAZORPAY_KEY_ID=KEY, RAZORPAY_KEY_SECRET=SECRET,
                      RAZORPAY_WEBHOOK_SECRET=HOOK)
    app.extensions.pop('greeni_payments', None)
    fake = FakeRazorpay()
    monkeypatch.setattr(http, 'send', fake)
    return fake


def _sig(secret, msg):
    return hmac.new(secret.encode(), msg.encode() if isinstance(msg, str) else msg, hashlib.sha256).hexdigest()


def _order_and_pay_page(app, people):
    c = app.test_client()
    login(c, people['buyer'].phone)
    o = flow.create(people['buyer'], [(people['listing'], 3)], 'now', people['buyer'].area_key, '')
    page = c.get(f'/pay/{o.id}').get_data(as_text=True)
    db.session.refresh(o)
    return c, o, page


def _webhook(c, event, payload, event_id, secret=HOOK):
    raw = json.dumps({'event': event, 'payload': payload, 'created_at': 1}).encode()
    return c.post('/webhooks/razorpay', data=raw, content_type='application/json',
                  headers={'X-Razorpay-Signature': _sig(secret, raw), 'X-Razorpay-Event-Id': event_id})


def test_pay_page_opens_checkout_for_the_exact_amount(app, people, rzp):
    c, o, page = _order_and_pay_page(app, people)
    assert o.gateway_order_id == 'order_1' and rzp.orders['order_1']['amount'] == o.paid_paise
    assert 'checkout.razorpay.com/v1/checkout.js' in page and KEY in page and 'order_1' in page
    c.get(f'/pay/{o.id}')
    assert len(rzp.orders) == 1                   # reopening the page reuses the gateway order


def test_checkout_success_places_the_order(app, people, rzp):
    c, o, _ = _order_and_pay_page(app, people)
    pid = rzp.pay(o.gateway_order_id, o.paid_paise, status='authorized')
    r = c.post(f'/pay/{o.id}/done', data={'razorpay_payment_id': pid, 'razorpay_order_id': o.gateway_order_id,
                                          'razorpay_signature': _sig(SECRET, f'{o.gateway_order_id}|{pid}')})
    assert r.status_code == 302 and 'placed=1' in r.headers['Location']
    db.session.refresh(o)
    assert o.status == 'placed' and o.payment_ref == pid and rzp.payments[pid]['status'] == 'captured'


def test_forged_checkout_signature_refused(app, people, rzp):
    c, o, _ = _order_and_pay_page(app, people)
    pid = rzp.pay(o.gateway_order_id, o.paid_paise)
    r = c.post(f'/pay/{o.id}/done', data={'razorpay_payment_id': pid, 'razorpay_order_id': o.gateway_order_id,
                                          'razorpay_signature': _sig('guessed', f'{o.gateway_order_id}|{pid}')})
    assert r.status_code == 400
    db.session.refresh(o)
    assert o.status == 'pending_payment'


def test_payment_for_less_than_the_order_is_not_accepted(app, people, rzp):
    c, o, _ = _order_and_pay_page(app, people)
    pid = rzp.pay(o.gateway_order_id, 100)
    c.post(f'/pay/{o.id}/done', data={'razorpay_payment_id': pid, 'razorpay_order_id': o.gateway_order_id,
                                      'razorpay_signature': _sig(SECRET, f'{o.gateway_order_id}|{pid}')})
    db.session.refresh(o)
    assert o.status == 'pending_payment'


def test_webhook_places_the_order_once(app, people, rzp):
    c, o, _ = _order_and_pay_page(app, people)
    pid = rzp.pay(o.gateway_order_id, o.paid_paise)
    payload = {'payment': {'entity': rzp.payments[pid]}}
    assert _webhook(c, 'payment.captured', payload, 'evt_1').json == {'ok': True}
    assert _webhook(c, 'payment.captured', payload, 'evt_1').json['duplicate']
    assert _webhook(c, 'payment.captured', payload, 'evt_2').json == {'ok': True}   # same payment, new event id
    db.session.refresh(o)
    assert o.status == 'placed' and o.payment_ref == pid and rzp.refunds == []
    assert PaymentEvent.query.count() == 2


def test_webhook_with_a_bad_signature_is_refused(app, people, rzp):
    c, o, _ = _order_and_pay_page(app, people)
    pid = rzp.pay(o.gateway_order_id, o.paid_paise)
    r = _webhook(c, 'payment.captured', {'payment': {'entity': rzp.payments[pid]}}, 'evt_x', secret='wrong')
    assert r.status_code == 400 and PaymentEvent.query.count() == 0


def test_payment_after_the_window_closed_is_refunded(app, people, rzp):
    c, o, _ = _order_and_pay_page(app, people)
    flow.sweep(utcnow() + timedelta(minutes=16))          # payment window ran out
    assert o.status == 'cancelled'
    pid = rzp.pay(o.gateway_order_id, o.paid_paise)
    _webhook(c, 'payment.captured', {'payment': {'entity': rzp.payments[pid]}}, 'evt_late')
    db.session.refresh(o)
    assert o.status == 'cancelled' and rzp.refunds == [(pid, o.paid_paise)]
    assert any('refunded in full' in e.text for e in o.events)


def test_cancel_refunds_through_razorpay(app, people, rzp):
    c, o, _ = _order_and_pay_page(app, people)
    pid = rzp.pay(o.gateway_order_id, o.paid_paise)
    flow.take_gateway_payment(o, pid)
    flow.cancel(o, people['buyer'], 'Changed my mind')
    assert rzp.refunds == [(pid, o.paid_paise)] and o.refunded_paise == o.paid_paise
    assert rzp.notes['rfnd_1'][1]['greeni_refund'].startswith('gr_')    # our key travels with the refund


def test_failed_refund_stays_queued_and_is_retried(app, people, rzp):
    from app.models import Refund
    c, o, _ = _order_and_pay_page(app, people)
    pid = rzp.pay(o.gateway_order_id, o.paid_paise)
    flow.take_gateway_payment(o, pid)
    rzp.fail_refunds = True
    flow.cancel(o, people['buyer'], 'Changed my mind')     # the cancel stands; the refund waits
    r = Refund.query.one()
    assert o.status == 'cancelled' and r.status == 'pending' and r.attempts == 1 and rzp.refunds == []
    rzp.fail_refunds = False
    flow.sweep()
    db.session.refresh(r)
    assert r.status == 'sent' and rzp.refunds == [(pid, o.paid_paise)]


def test_refund_answer_lost_is_found_not_sent_twice(app, people, rzp):
    from app.models import Refund
    c, o, _ = _order_and_pay_page(app, people)
    pid = rzp.pay(o.gateway_order_id, o.paid_paise)
    flow.take_gateway_payment(o, pid)
    rzp.lose_answer = True
    flow.cancel(o, people['buyer'], 'Changed my mind')     # Razorpay made it, but we never heard back
    assert Refund.query.one().status == 'pending'
    flow.sweep()                                           # looks it up by our key instead of sending again
    r = Refund.query.one()
    assert r.status == 'sent' and r.gateway_refund_id == 'rfnd_1' and len(rzp.refunds) == 1


def test_webhook_cut_off_by_a_crash_is_processed_on_retry(app, people, rzp, monkeypatch):
    from app.services import gateway_events
    c, o, _ = _order_and_pay_page(app, people)
    pid = rzp.pay(o.gateway_order_id, o.paid_paise)
    payload = {'payment': {'entity': rzp.payments[pid]}}
    real = flow.take_gateway_payment
    monkeypatch.setattr(flow, 'take_gateway_payment', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('crash')))
    assert _webhook(c, 'payment.captured', payload, 'evt_c').status_code == 500
    assert PaymentEvent.query.one().status == 'failed'
    monkeypatch.setattr(flow, 'take_gateway_payment', real)
    r = _webhook(c, 'payment.captured', payload, 'evt_c')        # Razorpay's retry: not a "duplicate"
    assert r.json == {'ok': True}
    db.session.refresh(o)
    assert o.status == 'placed' and PaymentEvent.query.one().status == 'processed'


def test_sweep_finishes_an_event_left_processing(app, people, rzp):
    from app.services import gateway_events
    c, o, _ = _order_and_pay_page(app, people)
    pid = rzp.pay(o.gateway_order_id, o.paid_paise)
    raw = json.dumps({'event': 'payment.captured', 'payload': {'payment': {'entity': rzp.payments[pid]}}}).encode()
    ev = gateway_events.record('evt_s', 'payment.captured', raw)
    ev.status, ev.updated_at = 'processing', utcnow() - timedelta(minutes=10)   # the worker died here
    db.session.commit()
    flow.sweep()
    db.session.refresh(o)
    assert o.status == 'placed' and db.session.get(PaymentEvent, ev.id).status == 'processed'


def test_failed_refund_webhook_is_flagged_on_the_order(app, people, rzp):
    c, o, _ = _order_and_pay_page(app, people)
    pid = rzp.pay(o.gateway_order_id, o.paid_paise)
    flow.take_gateway_payment(o, pid)
    _webhook(c, 'refund.failed', {'refund': {'entity': {'id': 'rfnd_9', 'payment_id': pid, 'amount': 500}}}, 'evt_r')
    assert Event.query.filter(Event.order_id == o.id, Event.text.contains('FAILED')).count() == 1


def test_real_server_needs_postgres_and_legal_identity():
    errors, _ = problems(_cfg())
    assert any('PostgreSQL' in e for e in errors) and any('LEGAL_NAME' in e for e in errors)


# ---------- Payment problems (second review) ----------

def _placed(app, people, rzp):
    c, o, _ = _order_and_pay_page(app, people)
    pid = rzp.pay(o.gateway_order_id, o.paid_paise)
    _webhook(c, 'payment.captured', {'payment': {'entity': rzp.payments[pid]}}, 'ev_paid')
    db.session.refresh(o)
    return c, o, pid


def test_wrong_amount_or_unknown_payment_goes_to_the_exception_queue(app, people, rzp):
    from app.models import PaymentException
    c, o, _ = _order_and_pay_page(app, people)
    pid = rzp.pay(o.gateway_order_id, o.paid_paise - 100)
    for i in range(2):        # the gateway repeats webhooks
        _webhook(c, 'payment.captured', {'payment': {'entity': rzp.payments[pid]}}, f'ev_amt{i}')
    db.session.refresh(o)
    assert o.status == 'pending_payment'
    ex = PaymentException.query.one()
    assert ex.kind == 'amount_mismatch' and ex.order_id == o.id
    _webhook(c, 'payment.captured', {'payment': {'entity': {'id': 'pay_x', 'order_id': 'order_zz', 'amount': 500,
                                                            'currency': 'INR'}}}, 'ev_unknown')
    assert PaymentException.query.filter_by(kind='unknown_order').count() == 1
    a = app.test_client()
    login(a, people['admin'].phone)
    assert b'Payment problems (2)' in a.get('/admin/money').data
    a.post('/admin/money', data={'action': 'resolve_exception', 'exception': ex.id, 'resolution': 'Refunded by hand rfnd_9'})
    db.session.refresh(ex)
    assert ex.status == 'resolved' and ex.resolved_by == people['admin'].id


def test_refund_webhook_before_we_saved_the_id_is_matched_by_key(app, people, rzp):
    from app.models import PaymentException, Refund
    c, o, pid = _placed(app, people, rzp)
    rzp.lose_answer = True          # Razorpay makes the refund but our request times out
    flow.cancel(o, people['admin'], 'Out of stock')
    r = Refund.query.one()
    assert r.gateway_refund_id is None and r.status != 'sent'
    rid, (_, notes) = next(iter(rzp.notes.items()))
    _webhook(c, 'refund.processed', {'refund': {'entity': {'id': rid, 'payment_id': pid, 'amount': r.amount_paise,
                                                           'notes': notes}}}, 'ev_rf')
    db.session.refresh(r)
    assert r.gateway_refund_id == rid and r.status == 'processed'
    assert PaymentException.query.count() == 0
    _webhook(c, 'refund.processed', {'refund': {'entity': {'id': 'rfnd_dash', 'payment_id': pid, 'amount': 100,
                                                           'notes': {}}}}, 'ev_rf2')
    assert PaymentException.query.filter_by(kind='refund_unmatched').count() == 1


def test_refund_lookup_reads_past_the_first_hundred(app, people, rzp):
    from app.services import payments
    for i in range(150):
        rzp.notes[f'rfnd_old{i}'] = ('pay_many', {'greeni_refund': f'k{i}'})
    assert payments.provider().find_refund('pay_many', 'k140') == 'rfnd_old140'
    assert payments.provider().find_refund('pay_many', 'nope') is None
