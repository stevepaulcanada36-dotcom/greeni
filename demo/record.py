"""Record Greeni's demo videos: the app runs in a phone frame on a 1920x1080 stage,
each scene gets an Indian English voiceover, and ffmpeg joins frames and voice.

    .venv/Scripts/python demo/record.py demo     # full walkthrough, about 4 minutes
    .venv/Scripts/python demo/record.py intro    # short intro, about 1 minute

Needs: pip install edge-tts playwright; playwright install chromium; ffmpeg on PATH.
Uses its own fresh database under demo/out, so your local data is untouched.
"""
import asyncio
import base64
import functools
import http.server
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time

from playwright.sync_api import sync_playwright

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
OUT = os.path.join(HERE, 'out')
MODEL = 'eleven_multilingual_v2'
APP_PORT, STAGE_PORT = 5055, 5056
APP = f'http://localhost:{APP_PORT}'
PUBLIC_URL = 'greeni-demo.onrender.com'
PHOTO_CREDIT = f'Flower photos: Flickr and WordPress photographers, CC0 / CC BY / CC BY-SA. Credits and licences: {PUBLIC_URL}/credits'
PY = os.path.join(ROOT, '.venv', 'Scripts', 'python.exe')


# ---------- voice ----------------------------------------------------------

def _el_key():
    from dotenv import dotenv_values
    key = os.getenv('ELEVENLABS_API_KEY') or dotenv_values(os.path.join(ROOT, '.env')).get('ELEVENLABS_API_KEY')
    if not key:
        sys.exit('Set ELEVENLABS_API_KEY in greeni/.env (or pass --free for the free Microsoft voice).')
    return key.strip()


def _el(method, path, key, body=None, raw=False):
    import urllib.request, urllib.error
    req = urllib.request.Request('https://api.elevenlabs.io' + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={'xi-api-key': key, 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            data = r.read()
    except urllib.error.HTTPError as e:
        sys.exit(f'ElevenLabs {method} {path.split("?")[0]} failed ({e.code}): {e.read()[:400].decode(errors="replace")}')
    return data if raw else json.loads(data)


GEORGE = 'JBFqnCBsd6RMkjVDRZzb'  # ElevenLabs built-in voice: warm, clear male narrator


def el_voice(key):
    """GREENI_VOICE_ID if set, else ElevenLabs' built-in George voice (no voice permissions needed)."""
    want = os.getenv('GREENI_VOICE_ID') or GEORGE
    return want, 'George (ElevenLabs)' if want == GEORGE else want


VOICE_SETTINGS = {'stability': 0.45, 'similarity_boost': 0.8, 'style': 0.15, 'use_speaker_boost': True}
_OLD_SETTINGS = {'stability': 0.45, 'similarity_boost': 0.8, 'style': 0.15, 'use_speaker_boost': True}


def make_voice(lines, paths, free=False):
    if free:
        import edge_tts
        for text, path in zip(lines, paths):
            asyncio.run(edge_tts.Communicate(text, 'en-IN-PrabhatNeural', rate='+4%').save(path))
        return 'Microsoft Prabhat (free)'
    import hashlib
    key = _el_key()
    vid, name = el_voice(key)
    cache = os.path.join(OUT, 'voice-cache')
    os.makedirs(cache, exist_ok=True)
    for i, (text, path) in enumerate(zip(lines, paths)):
        body = {'text': text, 'model_id': MODEL, 'voice_settings': VOICE_SETTINGS,
                'previous_text': lines[i - 1] if i else None,
                'next_text': lines[i + 1] if i + 1 < len(lines) else None}
        # Everything that shapes the audio is in the key, so changing a setting or a neighbouring line re-voices it.
        h = hashlib.sha1(json.dumps([vid, body], sort_keys=True).encode()).hexdigest()[:16]
        hit = os.path.join(cache, h + '.mp3')
        old = os.path.join(cache, hashlib.sha1(f'{vid}|{MODEL}|{text}'.encode()).hexdigest()[:16] + '.mp3')
        if not os.path.exists(hit) and os.path.exists(old) and VOICE_SETTINGS == _OLD_SETTINGS:
            os.replace(old, hit)     # one-time move from the old cache naming, made with these same settings
        if not os.path.exists(hit):
            audio = _el('POST', f'/v1/text-to-speech/{vid}?output_format=mp3_44100_128', key, body, raw=True)
            with open(hit, 'wb') as fh:
                fh.write(audio)
        shutil.copy(hit, path)
    return name


def duration(path):
    out = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', path],
                         capture_output=True, text=True).stdout
    return float(out.strip())


# ---------- app and stage servers -----------------------------------------

def start_app(work):
    db = os.path.join(work, 'demo.db')
    env = dict(os.environ, DATABASE_URL='sqlite:///' + db.replace('\\', '/'),
               UPLOAD_FOLDER=os.path.join(work, 'uploads'), FLASK_ENV='development',
               OTP_DEV_MODE='true', PYTHONIOENCODING='utf-8',
               GREENI_ALLOW_FRAMING='1')   # this local copy only: shown inside the stage's phone frame
    subprocess.run([PY, '-m', 'flask', '--app', 'run', 'seed-demo'], cwd=ROOT, env=env, check=True,
                   capture_output=True)
    proc = subprocess.Popen([PY, '-m', 'flask', '--app', 'run', 'run', '--port', str(APP_PORT), '--no-reload'],
                            cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    import urllib.request, urllib.error
    for _ in range(60):
        try:
            urllib.request.urlopen(APP + '/login', timeout=1)
            return proc, db
        except Exception:
            if proc.poll() is not None:
                break
            time.sleep(0.5)
    proc.terminate()
    sys.exit(f'The app did not start on port {APP_PORT}. Is another copy (an earlier recording) still running?')


def start_stage():
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=HERE)
    handler.log_message = lambda *a: None
    srv = http.server.ThreadingHTTPServer(('localhost', STAGE_PORT), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


# ---------- recorder -------------------------------------------------------

class Rec:
    def __init__(self, page, cdp, frames_dir, db):
        self.page, self.cdp, self.frames_dir, self.db = page, cdp, frames_dir, db
        self.frames = []          # (timestamp, file)
        self.clips = []           # (start, audio file, text)
        cdp.on('Page.screencastFrame', self._frame)
        cdp.send('Page.startScreencast', {'format': 'jpeg', 'quality': 90, 'maxWidth': 1920, 'maxHeight': 1080})
        self.t0 = time.time()

    def _frame(self, e):
        f = os.path.join(self.frames_dir, f'{len(self.frames):06d}.jpg')
        with open(f, 'wb') as fh:
            fh.write(base64.b64decode(e['data']))
        self.frames.append((e['metadata']['timestamp'], f))
        try:
            self.cdp.send('Page.screencastFrameAck', {'sessionId': e['sessionId']})
        except Exception:
            pass

    @property
    def app(self):
        return self.page.frame_locator('#app')

    def wait(self, s):
        self.page.wait_for_timeout(int(s * 1000))

    def scene(self, audio, text, chip, head, sub, step, total):
        """Start a scene: change the side text and start its voice line now."""
        self.page.evaluate('([c,h,s,i,n]) => setScene(c,h,s,i,n)', [chip, head, sub, step, total])
        start = time.time()
        self.clips.append((start, audio, text))
        return start + duration(audio)

    def until(self, end, pad=0.7):
        left = end + pad - time.time()
        if left > 0:
            self.wait(left)

    def go(self, path):
        self.page.evaluate('u => setUrl(u)', PUBLIC_URL + path.split('?')[0])
        self.page.frame('app').goto(APP + path)
        self.wait(0.8)

    def tap(self, loc, pause=0.9):
        loc.scroll_into_view_if_needed()
        self.wait(0.25)
        b = loc.bounding_box()
        if b:
            self.page.evaluate('([x,y]) => tap(x,y)', [b['x'] + b['width'] / 2, b['y'] + b['height'] / 2])
        self.wait(0.3)
        loc.click()
        self.wait(pause)

    def type(self, loc, text):
        self.tap(loc, 0.2)
        loc.press_sequentially(text, delay=110)
        self.wait(0.4)

    def scroll(self, dy, steps=12, each=0.05):
        fr = self.page.frame('app')
        for _ in range(steps):
            fr.evaluate(f'window.scrollBy(0, {dy / steps})')
            self.wait(each)

    def scroll_top(self):
        self.page.frame('app').evaluate('window.scrollTo({top:0, behavior:"smooth"})')
        self.wait(0.6)

    def login(self, phone):
        """Switch accounts off-screen: the sign-in flow is shown once, in the demo's own scene."""
        import re
        req = self.page.context.request
        self.page.context.clear_cookies()
        tok = lambda html: re.search(r'name="csrf_token"[^>]*value="([^"]+)"', html).group(1)
        r = req.get(APP + '/login')
        r = req.post(APP + '/login', form={'csrf_token': tok(r.text()), 'phone': phone})
        html = r.text()
        code = re.search(r'Your code is (\d{6})', html).group(1)
        req.post(r.url, form={'csrf_token': tok(html), 'code': code})

    def sql(self, q, *a):
        con = sqlite3.connect(self.db)
        try:
            return con.execute(q, a).fetchone()
        finally:
            con.close()

    def card(self, title, text, tag='', credit=''):
        self.page.evaluate('([a,b,c,d]) => showCard(a,b,c,d)', [title, text, tag, credit])

    def uncard(self):
        self.page.evaluate('hideCard()')


# ---------- scripts --------------------------------------------------------

def demo_scenes():
    """(chip, headline, side text, narration, action)"""
    def welcome(r):
        r.page.context.clear_cookies()
        r.go('/login')
        r.page.frame('app').evaluate("localStorage.removeItem('introSeen')")
        r.go('/login')
        r.wait(2.5)
        for _ in range(2):
            r.tap(r.app.get_by_role('button', name='Next'), 2.2)

    def signin(r):
        r.tap(r.app.get_by_role('button', name='Get started'), 1.0)
        r.type(r.app.locator('#phone'), '9000000005')
        r.tap(r.app.get_by_role('button', name='Continue'), 1.4)
        code = r.app.locator('.test').inner_text().split('is ')[-1].strip(' .')
        r.type(r.app.locator('#code'), code)
        r.tap(r.app.locator('form', has=r.app.locator('#code')).locator('button[type=submit], button:not([formaction])').first, 1.5)

    def home(r):
        r.wait(2.5)
        r.scroll(330, 16, 0.06)
        r.wait(2.5)
        r.scroll(500, 18, 0.06)
        r.wait(2)
        r.scroll_top()

    def chennai(r):
        r.login('9000000015')
        r.go('/')
        r.wait(2.5)
        r.scroll(330, 14, 0.06)
        r.wait(2)
        r.scroll(520, 16, 0.06)
        r.wait(2.5)

    def stories(r):
        r.login('9000000005')
        r.go('/')
        r.wait(0.8)
        r.tap(r.app.locator('a.story').first, 4.5)
        r.page.frame('app').evaluate("document.getElementById('story').close()")
        r.wait(0.6)

    def sort(r):
        r.tap(r.app.get_by_role('button', name='Sort'), 1.5)
        r.tap(r.app.locator('#sortsheet label', has_text='Price: low to high'), 1.0)
        r.tap(r.app.locator('#sortsheet label', has_text='For pooja'), 1.0)
        r.tap(r.app.locator('#sortsheet button', has_text='Show results'), 1.5)
        r.scroll(350, 14, 0.06)
        r.wait(1.5)

    def facets(r):
        r.go('/')
        r.wait(0.8)
        r.page.frame('app').evaluate("document.querySelector('.facets').scrollIntoView({block:'center'})")
        r.wait(1.2)
        r.app.locator('.facets select[name=colour]').select_option('red')
        r.wait(2.5)
        r.page.frame('app').evaluate("document.querySelector('.facets').scrollIntoView({block:'start'})")
        r.wait(1)
        r.scroll(300, 12, 0.06)
        r.wait(2)
        r.go('/')
        r.wait(0.5)

    jas = {}

    def item(r):
        jas['id'] = r.sql("select id from listing where item like 'Jasmine%'")[0]
        r.go(f"/item/{jas['id']}")
        r.wait(1.5)
        r.tap(r.app.locator('.fav button').first, 1.2)
        r.scroll(300, 12, 0.06)
        r.wait(1.5)
        r.scroll_top()
        r.tap(r.app.locator('.add.big .addbtn'), 1.0)
        for _ in range(5):
            r.tap(r.app.get_by_role('button', name='One more').first, 0.45)
        r.wait(1)

    def subscribe(r):
        r.go(f"/subscribe/{jas['id']}")
        r.wait(3)
        r.scroll(350, 14, 0.06)
        r.wait(3)

    def cart(r):
        r.go('/cart')
        r.wait(1.5)
        r.tap(r.app.locator('button.extra').first, 1.5)
        r.tap(r.app.locator('a.coupon'), 1.6)
        r.tap(r.app.locator('form', has=r.app.locator('input[value="FIRSTBLOOM"]')).get_by_role('button'), 1.5)
        r.scroll(420, 16, 0.06)
        r.wait(1.5)
        r.tap(r.app.locator('label', has=r.app.locator('input[name=slot][value^="morning|"]')), 2.0)
        r.tap(r.app.locator('label', has=r.app.locator('input[name=slot][value^="evening|"]')), 2.0)
        r.tap(r.app.locator('label', has=r.app.locator('input[name=slot][value="now"]')), 1.5)

    def pay(r):
        r.tap(r.app.get_by_role('button', name='Proceed to pay'), 1.6)
        r.tap(r.app.locator('.paybar button'), 3.5)
        r.page.frame('app').evaluate("document.querySelector('.placed') && document.querySelector('.placed').remove()")
        r.wait(1)
        r.scroll(250, 10, 0.06)
        r.wait(2)

    def grower(r):
        r.login('9000000001')
        r.go('/sell/orders')
        r.wait(2)
        r.tap(r.app.get_by_role('button', name='Accept order').first, 1.6)
        r.tap(r.app.get_by_role('button', name='Packed, call a rider').first, 1.6)

    def rider(r):
        r.login('9000000009')
        r.go('/ride/')
        if r.app.get_by_role('button', name='Go online').count():
            r.tap(r.app.get_by_role('button', name='Go online'), 1.2)
        r.wait(1)
        r.tap(r.app.get_by_role('button', name='Accept job').first, 1.6)
        r.scroll(260, 10, 0.06)
        photo = os.path.join(OUT, 'scale.jpg')
        for inp in r.app.locator('input[type=file]').all():
            inp.set_input_files(photo)
        r.wait(0.6)
        code = r.sql('select pickup_otp from "order" order by id desc limit 1')[0]
        r.type(r.app.locator('#pickup_code'), code)
        r.tap(r.app.get_by_role('button', name='Seller agreed · Picked up'), 1.8)

    def deliver(r):
        code = r.sql('select delivery_otp from "order" order by id desc limit 1')[0]
        r.wait(1.5)
        r.type(r.app.locator('#otp'), code)
        r.tap(r.app.get_by_role('button', name='Complete delivery'), 2.5)

    def ride_money(r):
        r.go('/ride/earnings')
        r.wait(2.5)
        r.scroll(380, 14, 0.06)
        r.wait(2.5)
        r.tap(r.app.locator('a[href*="/ride/statement"]'), 2.5)
        r.scroll(320, 12, 0.06)
        r.wait(2)

    def shopfront(r):
        r.login('9000000001')
        r.go('/sell/')
        r.wait(3)
        r.page.frame('app').evaluate("document.querySelector('.kd-flow').scrollIntoView({block:'start'}); window.scrollBy(0,-70)")
        r.wait(2.5)
        r.page.frame('app').evaluate("document.querySelector('.kd-shelf').scrollIntoView({block:'center'})")
        r.wait(1.5)
        r.page.frame('app').evaluate("document.querySelector('.kd-shelf').scrollBy({left: 200, behavior: 'smooth'})")
        r.wait(2)
        r.go('/sell/earnings')
        r.wait(2.5)
        r.scroll(300, 12, 0.06)
        r.wait(1.5)

    def tamil(r):
        r.login('9000000005')
        r.go('/')
        r.wait(1)
        r.tap(r.app.locator('details.langmenu summary').first, 1.0)
        r.tap(r.app.locator('details.langmenu button[lang=ta]').first, 2.5)
        r.scroll(420, 14, 0.06)
        r.wait(2)
        r.tap(r.app.locator('details.langmenu summary').first, 0.8)
        r.tap(r.app.locator('details.langmenu button[lang=en]').first, 1.0)

    def admin(r):
        r.login('9000000000')
        r.go('/admin/')
        r.wait(3)
        r.scroll(400, 14, 0.06)
        r.wait(2)
        r.go('/admin/promos')
        r.wait(3.5)
        r.go('/admin/settings')
        r.scroll(900, 20, 0.06)
        r.wait(2.5)

    def dark(r):
        r.go('/profile')
        r.wait(1)
        r.tap(r.app.locator('.js-theme'), 1.0)
        r.go('/')
        r.wait(1.2)
        r.scroll(500, 14, 0.05)

    return [
        ('Welcome', 'Three quick screens, then you are in',
         'New users see what Greeni is about before they sign up.',
         "New users see three short welcome screens. Flowers from the gardens next door, at your door in about "
         "thirty minutes, and a way for growers to earn from what they pick.", welcome),
        ('Sign in', 'Just a mobile number and a code',
         'One account can buy, sell what you grow, or ride and earn.',
         "Signing in takes a mobile number and a one-time code. The same account can buy, sell what you grow, "
         "or ride and earn.", signin),
        ('Buyer', "Today's flowers from the gardens next door",
         'Jasmine, marigold, roses and pooja leaves from neighbours within 5 km. Vegetables and fruit come after FSSAI.',
         "Home is all about the products. Jasmine, marigold, roses and pooja leaves from "
         "neighbours within five kilometres, each showing the day it was picked. Vegetables and fruit are marked coming soon, because they need "
         "FSSAI approval. Flowers don't, so we launch with flowers.", home),
        ('Chennai', 'Chennai too: Mylapore, Adyar, Anna Nagar',
         'The same app in both launch cities. Each buyer sees gardens within 5 km of home.',
         "Greeni launches in Chennai and Coimbatore together. Here is Meena in Mylapore, Chennai. She sees "
         "Madurai malli, arali and thulasi from her neighbours, and marigold from a garden in Adyar.", chennai),
        ('Buyer', 'Garden stories, right in the shop',
         'Growers post a quick update. It pops up and links to the flower. No feed, no likes.',
         "Growers can post a quick garden story. It pops up right in the shop and links to the flower. "
         "There is no social feed: the products come first.", stories),
        ('Buyer', 'Sort and filter in one sheet',
         'Nearest, fastest, freshest or cheapest. Filter by use: pooja, hair, garlands, gifting.',
         "One sheet sorts by nearest, fastest, freshest or price, and filters by what the flowers are for: "
         "pooja, hair, garlands, decoration or gifting.", sort),
        ('Buyer', 'Filter by flower and colour',
         'Growers pick the flower and its colour when they list it, so the filters only show what they really chose.',
         "Buyers can also narrow it down by flower and colour. Here, red: nattu roses and sembaruthi. Growers choose "
         "the flower and colour themselves when they list, so nothing is guessed.", facets),
        ('Buyer', 'Every flower, sold the local way',
         'Jasmine by the mulam, roses by the piece. Listings expire at 9 pm, so it is always today\'s.',
         "Every flower is sold the local way: jasmine by the mulam, roses by the piece. Listings expire at "
         "nine at night, so nothing from yesterday is left on sale. Tap the heart to save a favourite, then add to cart.", item),
        ('Buyer', 'Daily pooja flowers on subscription',
         'Pick the days and the amount. Delivered every morning, paid the night before.',
         "Many homes need pooja flowers every single morning. Buyers can subscribe to daily flowers from a grower "
         "they like, and they arrive in the morning slot.", subscribe),
        ('Checkout', 'Garland extras, coupons, a delivery time',
         'Coupons come out of Greeni\'s share, never the grower\'s. Morning and evening windows have limited places per area.',
         "In the cart, the grower offers an extra: tie the jasmine into a garland. Greeni suggests the best coupon, "
         "paid from Greeni's commission, never the grower's or the rider's. Buyers can have it now, or book a "
         "morning or evening delivery window. Each area has a limited number of places, so riders can keep the promise.", cart),
        ('Checkout', 'Order placed, with a code for the door',
         'Payment is simulated in this demo. The buyer shares the code only when the flowers are in hand.',
         "Payment is simulated for this demo. The order is placed, and the buyer gets a four-digit code to share "
         "with the rider only when the flowers are in their hands.", pay),
        ('Grower', 'Accept, pack, call a rider',
         'The order reaches Malli Mood, a terrace garden in RS Puram. Buyers only ever see the shop name.',
         "Now the grower's side. The order reaches Malli Mood, a terrace garden shop in R S Puram. Buyers only "
         "see the shop's name, never the grower's. They accept it, pack the jasmine in a paper bag, and tap to "
         "call a rider.", grower),
        ('Rider', 'Weigh or count at pickup',
         'The rider checks the flowers, takes a photo and enters the grower\'s pickup code. The buyer pays only for what is there.',
         "A nearby rider accepts the job. At pickup, they weigh or count the flowers, take a photo, and enter "
         "the pickup code from the grower's app. The buyer pays only for what is actually there.", rider),
        ('Rider', 'Delivered with the buyer\'s code',
         'The rider keeps the whole delivery fee.',
         "At the door, the buyer reads out their code and the delivery is complete. The rider keeps the "
         "whole delivery fee.", deliver),
        ('Rider', 'Earnings, busy hours and a weekly statement',
         'Riders see what is paid, what is waiting and why. A fee is held only if the buyer says no one came, and riders can appeal.',
         "Riders see what they have been paid and what is still waiting. A fee is held only if the buyer says "
         "nobody came, and the rider can appeal. The app shows the busiest hours, and a weekly statement they "
         "can print.", ride_money),
        ('Grower', 'My Poo Kadai: the shop at a glance',
         'The grower home is their shop: open or closed, orders at each step, this week\'s sales and what is left on the shelf.',
         "The grower's home screen is their own Poo Kadai. It shows whether the shop is open, each order step, "
         "sales against last week, and what is left on the shelf, with the best seller marked. One tap shares "
         "the shop link. Earnings are paid to UPI after delivery, after Greeni's twenty percent commission.", shopfront),
        ('Admin', 'Run the city from one screen',
         'Orders, money, growers to approve, coupons and their cost, and the FSSAI switches for vegetables and fruit.',
         "Admins run the city from one place: orders and money, growers and riders to approve, coupons and "
         "what they cost, and the switches that turn on vegetables and fruit once FSSAI registration is done.", admin),
        ('Everyone', 'In Tamil, Hindi or English',
         'Every screen is translated. Switch from the globe button at any time.',
         "Every screen works in Tamil, Hindi or English. Switch at any time from the globe button.", tamil),
        ('Everyone', 'And it works in dark mode',
         'It follows the phone, or switch it on the Account page.',
         "And for late evening orders, the whole app works in dark mode.", dark),
    ]


def intro_scenes():
    def home(r):
        r.wait(2)
        r.scroll(330, 16, 0.06)
        r.wait(2)
        r.scroll(500, 18, 0.06)
        r.wait(1.5)
        r.scroll_top()

    def buy(r):
        jid = r.sql("select id from listing where item like 'Jasmine%'")[0]
        r.go(f'/item/{jid}')
        r.wait(1.2)
        r.tap(r.app.locator('.add.big .addbtn'), 0.8)
        for _ in range(4):
            r.tap(r.app.get_by_role('button', name='One more').first, 0.35)
        r.go('/cart')
        r.wait(1.2)
        r.tap(r.app.locator('button.extra').first, 1.0)
        r.tap(r.app.get_by_role('button', name='Proceed to pay'), 1.2)
        r.tap(r.app.locator('.paybar button'), 3.0)

    def grower(r):
        r.login('9000000001')
        r.go('/sell/orders')
        r.wait(1.5)
        r.tap(r.app.get_by_role('button', name='Accept order').first, 1.2)
        r.tap(r.app.get_by_role('button', name='Packed, call a rider').first, 1.2)
        r.go('/sell/')
        r.wait(2)

    def rider(r):
        r.login('9000000009')
        r.go('/ride/')
        if r.app.get_by_role('button', name='Go online').count():
            r.tap(r.app.get_by_role('button', name='Go online'), 1.0)
        r.tap(r.app.get_by_role('button', name='Accept job').first, 1.5)
        r.scroll(260, 10, 0.06)
        r.wait(2)

    return [
        ('The idea', 'Home gardens are full of flowers',
         'In Chennai and Coimbatore, families grow jasmine, marigold and roses. Most of it never leaves the garden.',
         "In Chennai and Coimbatore, families grow jasmine, marigold and roses at home. Most of it is never sold. "
         "Meanwhile, their neighbours buy flowers for pooja every single morning.", home),
        ('Buy', 'From the garden next door, in about 30 minutes',
         'Buyers order from gardens within 5 km. Add a garland, pay, done.',
         "Greeni connects them. Buyers order flowers from gardens within five kilometres, "
         "and get them in about thirty minutes.", buy),
        ('Sell', 'Growers earn from what they pick',
         'List in a minute. Greeni brings the rider and pays UPI after delivery.',
         "Growers list what they picked in a minute. Greeni sends a rider and pays them by UPI after delivery.", grower),
        ('Ride', 'Local riders, honest weights',
         'Riders weigh or count at pickup, so buyers pay only for what is there.',
         "Local riders earn the whole delivery fee, and weigh or count every order at pickup, so buyers pay only "
         "for what is really there.", rider),
    ]


def run(kind):
    if kind not in ('demo', 'intro'):
        sys.exit(f'Unknown video {kind!r}. Use: python demo/record.py demo | intro [--free]')
    work = os.path.join(OUT, kind)
    shutil.rmtree(work, ignore_errors=True)
    frames_dir = os.path.join(work, 'frames')
    os.makedirs(frames_dir)
    _scale_photo()

    scenes = demo_scenes() if kind == 'demo' else intro_scenes()
    if kind == 'demo':
        open_text = ("This is Greeni. Families in Chennai and Coimbatore grow jasmine, marigold and roses at home. "
                     "Greeni lets them sell what they pick to neighbours nearby, delivered by a local rider.")
        open_card = ('Greeni', 'Home-grown flowers from the gardens next door, delivered in about 30 minutes.',
                     'App walkthrough · Chennai and Coimbatore')
        close_text = ("That's Greeni, launching in Chennai and Coimbatore. Try the demo yourself at "
                      "greeni demo dot on render dot com.")
        close_card = ('Greeni', 'Launching in Chennai and Coimbatore.', PUBLIC_URL, PHOTO_CREDIT)
    else:
        open_text = "Meet Greeni. Fresh flowers from the gardens next door."
        open_card = ('Greeni', 'Fresh flowers from the gardens next door.', 'Launching in Chennai and Coimbatore')
        close_text = ("Flowers first, because they need no FSSAI approval. Vegetables and fruit come next. "
                      "Greeni. Now in Chennai and Coimbatore.")
        close_card = ('Greeni', 'Flowers first. Vegetables and fruit next.', 'Chennai and Coimbatore · ' + PUBLIC_URL,
                      PHOTO_CREDIT)

    print('voice...')
    lines = [open_text] + [s[3] for s in scenes] + [close_text]
    audio = [os.path.join(work, f'v{i:02d}.mp3') for i in range(len(lines))]
    print('  voice:', make_voice(lines, audio, free='--free' in sys.argv))

    print('app...')
    app_proc, db = start_app(work)
    stage = None
    try:
        stage = start_stage()
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            ctx = browser.new_context(viewport={'width': 1920, 'height': 1080}, device_scale_factor=1)
            page = ctx.new_page()
            page.goto(f'http://localhost:{STAGE_PORT}/stage.html')
            page.evaluate('([a,b,c]) => showCard(a,b,c)', list(open_card))
            page.wait_for_timeout(500)
            cdp = ctx.new_cdp_session(page)
            r = Rec(page, cdp, frames_dir, db)

            # opening card
            r.wait(0.8)
            end = r.scene(audio[0], open_text, '', '', '', -1, len(scenes))
            if kind == 'intro':
                r.login('9000000005')
                r.go('/')
            else:
                r.go('/login')
            r.until(end, 0.8)
            r.uncard()
            r.wait(0.8)

            for i, (chip, head, sub, text, act) in enumerate(scenes):
                print(f'  scene {i + 1}/{len(scenes)}: {head}')
                end = r.scene(audio[i + 1], text, chip, head, sub, i, len(scenes))
                r.wait(0.4)
                act(r)
                r.until(end)

            r.card(*close_card)
            r.wait(0.6)
            end = r.scene(audio[-1], close_text, '', '', '', len(scenes), len(scenes))
            r.until(end, 1.8)
            cdp.send('Page.stopScreencast')
            r.wait(0.3)
            t_end = time.time()
            frames, clips, t0 = r.frames, r.clips, r.frames[0][0]
            browser.close()
    finally:
        app_proc.terminate()
        if stage:
            stage.shutdown()

    print(f'{len(frames)} frames, assembling...')
    _assemble(kind, work, frames, clips, t0, t_end)
    meta = [('', open_card[0], open_card[1])] + [(c, h, d) for c, h, d, _, _ in scenes] + [('', 'Where Greeni goes next', close_card[1])]
    chapters = [{'t': round(start - t0, 1), 'who': who, 'title': title, 'd': d}
                for (start, _, _), (who, title, d) in zip(clips, meta)]
    with open(os.path.join(OUT, f'greeni-{kind}.chapters.json'), 'w', encoding='utf-8') as fh:
        json.dump(chapters, fh, ensure_ascii=False, indent=1)


def _scale_photo():
    p = os.path.join(OUT, 'scale.jpg')
    if os.path.exists(p):
        return
    from PIL import Image, ImageDraw
    os.makedirs(OUT, exist_ok=True)
    im = Image.new('RGB', (640, 480), (235, 240, 232))
    d = ImageDraw.Draw(im)
    d.rectangle((120, 260, 520, 420), fill=(60, 60, 60))
    d.rectangle((220, 300, 420, 360), fill=(150, 220, 150))
    d.text((265, 320), '0.48 kg', fill=(10, 40, 10))
    for x in range(180, 470, 36):
        d.ellipse((x, 180, x + 30, 210), fill=(250, 250, 245), outline=(200, 200, 190))
    im.save(p, quality=85)


def _ts(s):
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f'{int(h):02d}:{int(m):02d}:{sec:06.3f}'.replace('.', ',')


def _assemble(kind, work, frames, clips, t0, t_end):
    # video: each frame shown until the next one arrives
    lst = os.path.join(work, 'frames.txt')
    with open(lst, 'w') as fh:
        for i, (ts, f) in enumerate(frames):
            nxt = frames[i + 1][0] if i + 1 < len(frames) else t_end
            fh.write(f"file '{f.replace(os.sep, '/')}'\nduration {max(nxt - ts, 0.001):.4f}\n")
        fh.write(f"file '{frames[-1][1].replace(os.sep, '/')}'\n")
    total = t_end - t0

    # voice: each line placed where its scene started
    inputs, filters = [], []
    for i, (start, path, _) in enumerate(clips):
        inputs += ['-i', path]
        ms = max(int((start - t0) * 1000), 0)
        filters.append(f'[{i + 1}:a]adelay={ms}|{ms},aresample=48000[a{i}]')
    mix = ''.join(f'[a{i}]' for i in range(len(clips)))
    filters.insert(0, '[0:v]fps=30,format=yuv420p[vout]')
    filters.append(f'{mix}amix=inputs={len(clips)}:normalize=0,apad,atrim=0:{total:.3f},'
                   'pan=stereo|c0=c0|c1=c0,loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000[aout]')   # stereo, normal loudness: some players stay silent or very quiet on mono

    out = os.path.join(OUT, f'greeni-{kind}.mp4')
    cmd = ['ffmpeg', '-y', '-loglevel', 'error', '-f', 'concat', '-safe', '0', '-i', lst, *inputs,
           '-filter_complex', ';'.join(filters), '-map', '[vout]', '-map', '[aout]',
           '-c:v', 'libx264', '-preset', 'medium', '-crf', '18',
           '-c:a', 'aac', '-b:a', '192k', '-ac', '2', '-movflags', '+faststart', '-t', f'{total:.3f}', out]
    subprocess.run(cmd, check=True)

    # captions file to upload alongside the video
    with open(os.path.join(OUT, f'greeni-{kind}.srt'), 'w', encoding='utf-8') as fh:
        for i, (start, path, text) in enumerate(clips):
            a = start - t0
            fh.write(f'{i + 1}\n{_ts(a)} --> {_ts(a + duration(path))}\n{text}\n\n')
    print('wrote', out, f'({total:.0f} s)')


if __name__ == '__main__':
    run(sys.argv[1] if len(sys.argv) > 1 else 'demo')
