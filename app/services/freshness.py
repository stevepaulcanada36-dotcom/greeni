"""Live freshness checks: a photo taken in the app's own camera, stamped with the server's clock, with an AI's
opinion of how it looks and what the grower says about picking and storage.

What makes it trustworthy: the page opens the camera itself (no gallery), each check needs a one-time code that
lasts 3 minutes, two frames taken moments apart must differ a little, and a photo already used is refused.
What it can't do: prove that nobody pointed the camera at another picture, or measure temperature or scent."""
import secrets
import uuid
import io
from datetime import timedelta

from flask import g
from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import update

from ..models import FreshnessCheck, Listing, OrderItem, db, india_today, utcnow
from . import storage, vision

CODE_FOR = timedelta(minutes=3)
CURRENT_FOR = timedelta(hours=12)       # after this the badge goes: flowers change in a day
PER_DAY = 6                             # saved checks per listing per day, so nobody retakes until it says fresh
AI_CATEGORIES = ('flower', 'veg', 'fruit')      # leaves: not measured yet, so no AI opinion

PICKED = [('plant', 'Still on the plant'), ('h2', 'Less than 2 hours ago'), ('h6', '2 to 6 hours ago'),
          ('h12', '6 to 12 hours ago'), ('yesterday', 'Yesterday'), ('older', 'Before yesterday')]
KEPT = [('plant', 'Still on the plant'), ('shade', 'In the shade'), ('cloth', 'In a damp cloth'), ('water', 'In water'),
        ('fridge', 'In a fridge'), ('ice', 'In an ice box'), ('open', 'Out in the open')]
PICKED_LABEL, KEPT_LABEL = dict(PICKED), dict(KEPT)
VERDICT_LABEL = {'fresh': 'Looks fresh', 'unsure': 'Judge from the photo', 'tired': 'May be past its best',
                 'photo': 'Live photo'}


class CheckError(ValueError):
    """Shown to the grower; nothing was saved."""


def start(listing):
    """Give out a one-time code for one check of this listing."""
    from .ratelimit import hit
    hit('freshness', listing.seller_id)
    since = utcnow() - timedelta(days=1)
    done = FreshnessCheck.query.filter(FreshnessCheck.listing_id == listing.id, FreshnessCheck.sample.is_(False),
                                       FreshnessCheck.captured_at >= since).count()
    if done >= PER_DAY:
        raise CheckError(f'This listing already has {PER_DAY} checks today. Try again tomorrow.')
    c = FreshnessCheck(listing_id=listing.id, seller_id=listing.seller_id, token=secrets.token_urlsafe(24))
    db.session.add(c)
    db.session.commit()
    return c


def _open(raw, max_pixels):
    try:
        img = Image.open(io.BytesIO(raw))
        if img.size[0] * img.size[1] > max_pixels:
            raise CheckError('That photo is too large.')
        img = ImageOps.exif_transpose(img).convert('RGB')
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        raise CheckError('The camera photo did not arrive. Try again.')
    if min(img.size) < 200:
        raise CheckError('The camera photo is too small. Try again.')
    img.thumbnail((1280, 1280))
    return img


def _small(img, w, h):
    return list(ImageOps.grayscale(img).resize((w, h), Image.BILINEAR).tobytes())


def dhash(img):
    """64-bit picture fingerprint: near-identical pictures differ in only a few bits."""
    px = _small(img, 9, 8)
    bits = ''.join('1' if px[r * 9 + c] > px[r * 9 + c + 1] else '0' for r in range(8) for c in range(8))
    return f'{int(bits, 2):016x}'


def _apart(a, b):
    return bin(int(a, 16) ^ int(b, 16)).count('1')


def _quality(img):
    px = _small(img, 160, 160)
    mean = sum(px) / len(px)
    if mean < 35:
        raise CheckError('Too dark to see the flowers. Move to daylight and try again.')
    if mean > 243:
        raise CheckError('Too bright to see the flowers. Turn away from the light and try again.')
    # Sharp pictures have some strong steps between neighbouring pixels; blurred ones have none.
    steps = sorted(abs(px[i] - px[i + 1]) for i in range(len(px) - 1) if (i + 1) % 160)
    if steps[int(len(steps) * .99)] < 12:
        raise CheckError('The photo is blurred. Hold the phone steady and try again.')


def _live(a, b):
    """A real camera held in a hand never gives the same picture twice; two different scenes are not one check."""
    pa, pb = _small(a, 64, 64), _small(b, 64, 64)
    diff = sum(abs(x - y) for x, y in zip(pa, pb)) / len(pa)
    if a.tobytes() == b.tobytes() or diff == 0:
        raise CheckError('The camera picture did not move. Hold the phone in your hand and try again.')
    if diff > 45:
        raise CheckError('The camera moved too much. Keep the flowers in view and try again.')


def finish(listing, token, raws, picked, kept, max_pixels):
    """Check, judge and save. Returns the saved check, or raises CheckError with nothing saved."""
    now = utcnow()
    c = FreshnessCheck.query.filter_by(token=token or '', listing_id=listing.id, seller_id=listing.seller_id).first()
    if c is None or c.captured_at is not None:
        raise CheckError('This check was already used. Start a new one.')
    if c.issued_at < now - CODE_FOR:
        raise CheckError('That took too long, so the time could not be trusted. Start again.')
    if picked not in PICKED_LABEL or kept not in KEPT_LABEL:
        raise CheckError('Say when you picked them and how you kept them.')
    if (picked == 'plant') != (kept == 'plant'):
        raise CheckError('Flowers still on the plant are not stored yet. Check both answers.')
    if len(raws) != 2:
        raise CheckError('The camera photo did not arrive. Try again.')
    frames = [_open(r, max_pixels) for r in raws]
    _quality(frames[0])
    _live(*frames)
    mark = dhash(frames[0])
    recent = db.session.query(FreshnessCheck.photo_hash).filter(
        FreshnessCheck.seller_id == listing.seller_id, FreshnessCheck.photo_hash.isnot(None),
        FreshnessCheck.sample.is_(False), FreshnessCheck.captured_at >= now - timedelta(days=30)).all()
    if any(_apart(mark, h) <= 1 for (h,) in recent):
        raise CheckError('This looks the same as an earlier photo. Take a new one from another angle.')
    cid, item, category = c.id, listing.item, listing.category
    db.session.commit()                 # the AI takes a moment: hold no database connection meanwhile

    found = vision.judge(frames)
    if found and found['verdict'] == 'not_flower':
        raise CheckError("We couldn't see flowers or produce in that photo. Fill the frame with them and try again.")
    if category not in AI_CATEGORIES:
        found = None                    # it is a plant, but we give no opinion on how fresh
    name = uuid.uuid4().hex + '.jpg'
    out = io.BytesIO()
    frames[0].save(out, 'JPEG', quality=85)      # no EXIF: the grower's location never leaves the phone
    # One statement claims the code, so the same check sent twice is saved once.
    claimed = db.session.execute(update(FreshnessCheck).where(
        FreshnessCheck.id == cid, FreshnessCheck.captured_at.is_(None)).values(
        captured_at=now, photo=name, photo_hash=mark, item=item, picked=picked, kept=kept,
        verdict=found['verdict'] if found else 'photo', score=found['score'] if found else None,
        mixed=bool(found and found['mixed']), model=vision.VERSION if found else None)
        .execution_options(synchronize_session=False)).rowcount
    if not claimed:
        db.session.rollback()
        raise CheckError('This check was already used. Start a new one.')
    storage.put(name, out.getvalue())
    # "Picked today" elsewhere in the shop must not contradict what the grower just said.
    limit = {'yesterday': india_today() - timedelta(days=1), 'older': india_today() - timedelta(days=2)}.get(picked)
    fresh_listing = db.session.get(Listing, listing.id)
    if limit and (fresh_listing.harvest_date is None or fresh_listing.harvest_date > limit):
        fresh_listing.harvest_date = limit
    db.session.commit()
    g.pop('fresh_checks', None)
    return db.session.get(FreshnessCheck, cid)


def _still_true(c, listing):
    """The check is about what is on sale now: same flower, and not picked again since."""
    from datetime import timedelta as td
    if c.item != listing.item:
        return False
    day = (c.captured_at + td(hours=5, minutes=30)).date()
    return c.sample or listing.harvest_date is None or listing.harvest_date <= day


def current(listing):
    """The newest check buyers should see for this listing, or None. Loaded once per page for all listings."""
    if 'fresh_checks' not in g:
        rows = FreshnessCheck.query.filter(FreshnessCheck.photo.isnot(None),
                                           (FreshnessCheck.captured_at >= utcnow() - CURRENT_FOR)
                                           | FreshnessCheck.sample.is_(True)) \
            .order_by(FreshnessCheck.sample.desc(), FreshnessCheck.captured_at, FreshnessCheck.id).all()
        g.fresh_checks = {c.listing_id: c for c in rows}        # later rows win: newest, and real before sample
    c = g.fresh_checks.get(listing.id)
    return c if c is not None and _still_true(c, listing) else None


def clean_up(now, limit=200):
    """Unused codes go after a day. Photos go after 30 days, or a year when an order was placed on them."""
    FreshnessCheck.query.filter(FreshnessCheck.captured_at.is_(None),
                                FreshnessCheck.issued_at < now - timedelta(days=1)).delete(synchronize_session=False)
    ordered = db.select(OrderItem.freshness_check_id).where(OrderItem.freshness_check_id.isnot(None))
    old = FreshnessCheck.query.filter(
        FreshnessCheck.photo.isnot(None), FreshnessCheck.sample.is_(False),
        (FreshnessCheck.captured_at < now - timedelta(days=365))
        | ((FreshnessCheck.captured_at < now - timedelta(days=30)) & FreshnessCheck.id.not_in(ordered))).limit(limit).all()
    return old
