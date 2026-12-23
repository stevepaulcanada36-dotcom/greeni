"""The whole app in a real browser, set up as the free public trial: email sign-in, photos in the database, form
protection on, test payments. Four people on their own phones; sign-in codes are read from the emails sent.

Needs Playwright (requirements-dev.txt, then `playwright install chromium`); skipped without it.
Uses a temporary SQLite file, or TEST_DATABASE_URL when it is set."""
import io
import logging
import os
import re
import threading
from datetime import timedelta

import pytest

sync_api = pytest.importorskip('playwright.sync_api')
from PIL import Image, ImageDraw  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

from app import create_app  # noqa: E402
from app import config as app_config  # noqa: E402
from app.models import Order, Payout, Refund, StoredPhoto, User, db, utcnow  # noqa: E402
from app.services import http  # noqa: E402

logging.getLogger('werkzeug').setLevel(logging.ERROR)
BOSS = 'boss@example.com'


@pytest.fixture(scope='module')
def site(tmp_path_factory):
    folder = tmp_path_factory.mktemp('e2e')

    class E2E(app_config.TestingConfig):
        SQLALCHEMY_DATABASE_URI = os.getenv('TEST_DATABASE_URL') or f"sqlite:///{(folder / 'e2e.db').as_posix()}"
        WTF_CSRF_ENABLED = True
        OTP_DEV_MODE = False
        PILOT = True
        SMS_PROVIDER = 'none'
        EMAIL_PROVIDER, EMAIL_API_KEY, EMAIL_FROM = 'brevo', 'k', 'hello@greeni.test'
        ADMIN_EMAIL = BOSS
        STORAGE = 'db'
        SWEEP_TOKEN = 'sweep-secret'
        OTP_PER_IP_PER_HOUR = 100
    app_config.config_map['e2e'] = E2E
    mail = []
    real_send = http.send
    http.send = lambda method, url, body=None, headers=None, basic=None, timeout=10: mail.append(body) or {}
    app = create_app('e2e')
    server = make_server('127.0.0.1', 0, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    app.mail, app.url = mail, f'http://127.0.0.1:{server.server_port}'
    yield app
    server.shutdown()
    http.send = real_send
    with app.app_context():
        db.session.remove()
        db.drop_all()
        db.engine.dispose()


@pytest.fixture(scope='module')
def browser():
    with sync_api.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except sync_api.Error as e:
            if os.getenv('CI'):
                raise               # never skipped quietly where it is meant to run
            pytest.skip(f'No browser: {str(e).splitlines()[0]}')
        yield b
        b.close()


def picture(colour=(240, 200, 40)):
    img = Image.effect_noise((640, 480), 60).convert('RGB')
    ImageDraw.Draw(img).ellipse((120, 60, 520, 420), fill=colour)
    out = io.BytesIO()
    img.save(out, 'JPEG')
    return {'name': 'photo.jpg', 'mimeType': 'image/jpeg', 'buffer': out.getvalue()}


class Person:
    """One person's phone. Fails the test on a script error or a server error anywhere they go."""
    def __init__(self, browser, site, email):
        self.site, self.email, self.trouble = site, email, []
        self.page = browser.new_context(viewport={'width': 390, 'height': 844}).new_page()
        self.page.set_default_timeout(10_000)
        self.page.route(lambda u: not u.startswith(site.url), lambda r: r.abort())      # nothing outside this computer
        self.page.on('pageerror', lambda e: self.trouble.append(str(e)))
        self.page.on('response', lambda r: r.status >= 500 and self.trouble.append(f'{r.status} {r.url}'))

    def go(self, path):
        r = self.page.goto(self.site.url + path)
        assert r.status == 200, (path, r.status)
        return self.page

    def text(self):
        return self.page.inner_text('body')

    def press(self, name):
        with self.page.expect_navigation():
            self.page.get_by_role('button', name=name).first.click()

    def code(self):
        mine = [m for m in self.site.mail if m['to'][0]['email'] == self.email and re.match(r'\d{6} ', m['subject'])]
        return mine[-1]['subject'][:6]

    def sign_in(self, name=None, phone=None, area='cbe-rs-puram'):
        self.go('/login')
        self.page.evaluate("document.getElementById('intro') && (document.getElementById('intro').hidden = true)")
        self.page.fill('#email', self.email)
        self.press('Continue')
        assert self.code() not in self.text()
        self.page.fill('#code', self.code())
        self.press('Verify and continue')
        if name:
            self.page.fill('#name', name)
            self.page.fill('#phone', phone)
            self.page.select_option('#area_key', area)
            self.press('Save')
            assert 'Saved.' in self.text()
        return self

    def check(self):
        assert self.trouble == []


@pytest.fixture(scope='module')
def people(browser, site):
    """Sign up a grower, a buyer and a rider, and have the admin approve the two who need it: all in the browser."""
    boss = Person(browser, site, BOSS).sign_in('Asha Admin', '9811111111')
    grower = Person(browser, site, 'lakshmi@example.com').sign_in('Lakshmi R', '9822222222')
    buyer = Person(browser, site, 'priya@example.com').sign_in('Priya', '9833333333', 'cbe-saibaba-colony')
    rider = Person(browser, site, 'arun@example.com').sign_in('Arun', '9844444444')

    p = grower.go('/sell/start')
    p.fill('#garden_name', 'Malli Corner')
    p.fill('#garden_about', 'Jasmine and marigold grown on our terrace.')
    p.set_input_files('#garden_photo1', picture())
    p.set_input_files('[name=garden_photo2]', picture((20, 160, 60)))
    p.fill('#business_address', 'Flower stall 4, RS Puram market')
    p.check('[name=address_ok]')
    p.fill('#id_last4', '1234')
    p.fill('#upi_id', 'lakshmi@okbank')
    p.check('[name=agree]')
    grower.press('Apply to sell')
    assert 'Application received' in grower.text()

    p = rider.go('/ride/start')
    p.fill('#vehicle', 'Scooter')
    p.check('[name=agree]')
    rider.press('Apply to ride')

    p = boss.go('/admin/people')
    assert 'Malli Corner' in boss.text() and 'number not checked' in boss.text()
    boss.press('Approve grower')
    boss.go('/admin/people')
    for box in p.locator('form:has(button[value=approve_rider]) input[type=checkbox]').all():
        box.check()
    boss.press('Approve rider')

    p = grower.go('/sell/new')
    p.set_input_files('#photo', picture())
    p.fill('#item', 'Marigold (samanthi)')
    p.select_option('#unit', 'kg')
    p.fill('#price', '200')
    p.fill('#qty', '10')
    grower.press('Save and show to buyers')
    assert 'Listing saved.' in grower.text()

    rider.go('/ride/')
    if not _user(site, 'arun@example.com', 'rider_online'):
        with rider.page.expect_navigation():
            rider.page.locator('form[action$="/ride/online"] button').first.click()
    return {'boss': boss, 'grower': grower, 'buyer': buyer, 'rider': rider}


def _user(site, email, field):
    with site.app_context():
        return getattr(User.query.filter_by(email=email).one(), field)


def order_now(site, buyer):
    p = buyer.go('/')
    card = p.locator('.prod', has_text='Marigold').first
    with p.expect_response(lambda r: '/cart' in r.url and r.request.method == 'POST'):
        card.locator('button', has_text='ADD').click()
    p = buyer.go('/cart')
    if p.locator('#address_note').is_visible():
        p.fill('#address_note', '14, 2nd Street, near the temple')
    buyer.press('Proceed to pay')
    assert 'Test payments only' in buyer.text()
    p.locator('#paybtn').click()
    p.wait_for_url(re.compile(r'/order/\d+'))
    with site.app_context():
        return Order.query.order_by(Order.id.desc()).first().id


def order_field(site, oid, *fields):
    with site.app_context():
        o = db.session.get(Order, oid)
        return tuple(getattr(o, f) for f in fields)


def test_order_from_tap_to_payout(site, people):
    boss, grower, buyer, rider = (people[k] for k in ('boss', 'grower', 'buyer', 'rider'))
    oid = order_now(site, buyer)
    assert order_field(site, oid, 'status') == ('placed',)
    assert any(m['to'][0]['email'] == grower.email and m['subject'].startswith('Greeni:') for m in site.mail)

    grower.go('/sell/orders')
    grower.press('Accept order')
    grower.go('/sell/orders')
    grower.press('Packed, call a rider')

    rider.go('/ride/')
    if order_field(site, oid, 'status') == ('ready',):
        rider.page.locator(f'form[action$="/ride/job/{oid}"] button[value=take]').first.click()
        rider.page.wait_for_load_state()
    assert order_field(site, oid, 'status') == ('rider',)
    pickup = re.search(r'\b\d{4}\b', grower.go('/sell/orders').inner_text('.otp .code')).group()
    assert pickup not in rider.go(f'/ride/job/{oid}').inner_text('body')     # the grower has to tell them
    p = rider.page
    p.set_input_files('#photo', picture())
    if p.locator('#home_photo').count():
        p.set_input_files('#home_photo', picture((20, 160, 60)))
    p.fill('#pickup_code', '0000' if pickup != '0000' else '1111')
    rider.press('Picked up')
    assert order_field(site, oid, 'status') == ('rider',)                    # a wrong code changes nothing
    p.set_input_files('#photo', picture())
    if p.locator('#home_photo').count():
        p.set_input_files('#home_photo', picture((20, 160, 60)))
    p.fill('#pickup_code', pickup)
    rider.press('Picked up')
    assert order_field(site, oid, 'status') == ('picked',)

    door = order_field(site, oid, 'delivery_otp')[0]
    assert door in buyer.go(f'/order/{oid}').inner_text('body')
    assert door not in rider.go(f'/ride/job/{oid}').inner_text('body')
    p.fill('#otp', door)
    rider.press('Complete delivery')
    assert order_field(site, oid, 'status') == ('delivered',)

    with site.app_context():                 # the buyer's check window passes
        o = db.session.get(Order, oid)
        o.complaint_deadline = utcnow() - timedelta(minutes=1)
        db.session.commit()
    r = boss.page.request.post(site.url + '/internal/sweep', headers={'Authorization': 'Bearer sweep-secret'})
    assert r.ok and order_field(site, oid, 'status') == ('settled',)
    with site.app_context():
        owed = {p.kind: p.amount_paise for p in Payout.query.filter_by(order_id=oid)}
        assert owed['seller'] == 16000 and owed['rider'] == 3800             # 80% of 200, and the whole delivery fee
    boss.go('/admin/money')
    for who in people.values():
        who.check()


def test_buyer_cancels_and_gets_everything_back(site, people):
    buyer = people['buyer']
    oid = order_now(site, buyer)
    buyer.page.on('dialog', lambda d: d.accept())
    buyer.go(f'/order/{oid}')
    buyer.press('Cancel order')
    status, paid = order_field(site, oid, 'status', 'paid_paise')
    with site.app_context():
        assert status == 'cancelled' and sum(r.amount_paise for r in Refund.query.filter_by(order_id=oid)) == paid
    buyer.check()


def test_photos_come_from_the_database(site, people):
    with site.app_context():
        assert StoredPhoto.query.count() >= 3
    p = people['buyer'].go('/')
    img = p.locator('.prod img').first
    img.scroll_into_view_if_needed()
    p.wait_for_function('() => document.querySelector(".prod img").naturalWidth > 0')


def test_strangers_and_wrong_people_are_kept_out(browser, site, people):
    stranger = Person(browser, site, 'x@example.com')
    for path in ('/', '/cart', '/orders', '/sell/', '/ride/', '/admin/', '/order/1'):
        assert '/login' in stranger.go(path).url
    buyer = people['buyer'].page
    assert buyer.request.get(site.url + '/admin/', max_redirects=0).status in (302, 403, 404)
    assert buyer.request.post(site.url + '/logout').status == 400            # no form token: refused
    assert buyer.request.post(site.url + '/internal/sweep').status == 403


def test_returning_person_goes_straight_in_and_blocked_one_does_not(browser, site, people):
    again = Person(browser, site, 'priya@example.com').sign_in()
    assert again.page.url.rstrip('/') == site.url
    with site.app_context():
        db.session.add(User(email='bad@example.com', name='B', is_banned=True))
        db.session.commit()
    bad = Person(browser, site, 'bad@example.com').sign_in()
    assert '/login' in bad.page.url and 'blocked' in bad.text()


@pytest.mark.parametrize('lang, word', [('ta', 'மின்னஞ்சல்'), ('hi', 'ईमेल')])
def test_sign_in_and_email_in_each_language(browser, site, lang, word):
    who = Person(browser, site, f'{lang}@example.com')
    who.page.context.add_cookies([{'name': 'lang', 'value': lang, 'url': site.url}])
    who.go('/login')
    assert word in who.text()
    who.page.evaluate("document.getElementById('intro') && (document.getElementById('intro').hidden = true)")
    who.page.fill('#email', who.email)
    with who.page.expect_navigation():
        who.page.locator('form.card button').click()
    assert 'Greeni' in site.mail[-1]['subject'] and 'is your' not in site.mail[-1]['subject']


def test_main_pages_fit_a_small_phone_and_say_trial(site, people):
    paths = {'buyer': ('/', '/search', '/cart', '/orders', '/profile', '/support'), 'grower': ('/sell/', '/sell/flowers', '/sell/earnings'),
             'rider': ('/ride/', '/ride/earnings'), 'boss': ('/admin/', '/admin/people', '/admin/users')}
    for who, urls in paths.items():
        p = people[who].page
        p.set_viewport_size({'width': 360, 'height': 740})
        for u in urls:
            people[who].go(u)
            assert 'Trial version' in people[who].text(), u
            if who != 'boss':
                assert p.evaluate('document.documentElement.scrollWidth') <= 361, u
        people[who].check()
