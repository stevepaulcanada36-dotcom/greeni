"""Sample data for trying Greeni locally. Names, numbers and prices are made up."""
import os
import uuid
from datetime import date, timedelta

from flask import current_app
from .models import Listing, User, db, india_today, utcnow

# Launch is flowers and pooja leaves only (no FSSAI needed). Each item:
# name, category, unit, price in rupees, quantity, colour (unused now that the seed has photos), uses.
SELLERS = [
    ('9000000001', 'Lakshmi R', 'cbe-rs-puram', [
        ('Jasmine (malli)', 'flower', 'mulam', 30, 25, (250, 250, 240), 'hair,pooja'),
        ('Marigold (samanthi)', 'flower', 'g100', 25, 40, (255, 160, 20), 'pooja,garland,decor'),
        ('Tulsi', 'leaf', 'bunch', 10, 20, (60, 130, 60), 'pooja'),
    ]),
    ('9000000002', 'Murugan K', 'cbe-saibaba-colony', [
        ('Rose (nattu)', 'flower', 'piece', 8, 40, (210, 40, 70), 'pooja,gift,decor'),
        ('Kanakambaram', 'flower', 'mulam', 40, 12, (255, 120, 60), 'hair'),
        ('Hibiscus (sembaruthi)', 'flower', 'piece', 3, 50, (220, 30, 40), 'pooja'),
    ]),
    ('9000000003', 'Fatima S', 'cbe-gandhipuram', [
        ('Chrysanthemum (sevanthi)', 'flower', 'g100', 30, 30, (250, 220, 60), 'garland,pooja'),
        ('Nandiyavattai', 'flower', 'g100', 20, 15, (252, 252, 252), 'pooja'),
        ('Vilvam leaves', 'leaf', 'bunch', 15, 10, (90, 150, 60), 'pooja'),
    ]),
    ('9000000004', 'Selvi P', 'cbe-ramanathapuram', [
        ('Mullai', 'flower', 'mulam', 35, 18, (245, 245, 230), 'hair,pooja'),
        ('Lotus', 'flower', 'piece', 15, 12, (240, 130, 170), 'pooja,decor'),
    ]),
    # Chennai
    ('9000000011', 'Kamala V', 'che-mylapore', [
        ('Jasmine (Madurai malli)', 'flower', 'mulam', 35, 30, (250, 250, 240), 'hair,pooja'),
        ('Arali', 'flower', 'g100', 20, 20, (240, 110, 150), 'pooja,garland'),
        ('Thulasi', 'leaf', 'bunch', 10, 25, (60, 130, 60), 'pooja'),
    ]),
    ('9000000012', 'Ravi S', 'che-adyar', [
        ('Marigold (orange)', 'flower', 'g100', 22, 50, (255, 140, 0), 'pooja,garland,decor'),
        ('Sampangi', 'flower', 'mulam', 45, 10, (250, 245, 200), 'hair,garland'),
    ]),
    ('9000000013', 'Banu A', 'che-anna-nagar', [
        ('Rose (paneer)', 'flower', 'piece', 10, 35, (230, 60, 110), 'pooja,gift,decor'),
        ('Lotus', 'flower', 'piece', 18, 10, (240, 130, 170), 'pooja,decor'),
    ]),
]


# Real, freely licensed photos in app/static/photos (credits.json lists each photographer).
PHOTOS = {
    'Jasmine (malli)': 'jasmine', 'Jasmine (Madurai malli)': 'jasmine', 'Mullai': 'mullai',
    'Marigold (samanthi)': 'marigold', 'Marigold (orange)': 'marigold-orange', 'Tulsi': 'tulsi', 'Thulasi': 'tulsi',
    'Rose (nattu)': 'rose-red', 'Rose (paneer)': 'rose-pink', 'Kanakambaram': 'kanakambaram',
    'Hibiscus (sembaruthi)': 'hibiscus', 'Chrysanthemum (sevanthi)': 'chrysanthemum', 'Nandiyavattai': 'nandiyavattai',
    'Vilvam leaves': 'vilvam', 'Lotus': 'lotus', 'Arali': 'arali', 'Sampangi': 'sampangi',
}


# Each sample grower's Poo Kadai: the shop buyers see, with its @handle and a line about it.
SHOPS = {
    '9000000001': ('Malli Mood', 'mallimood', 'Terrace jasmine and samanthi from RS Puram, strung by hand every morning.'),
    '9000000002': ('Kanaka Corner', 'kanakacorner', 'Kanakambaram and roses from a Saibaba Colony backyard.'),
    '9000000003': ('Sevanthi Studio', 'sevanthistudio', 'Chrysanthemum and pooja leaves, grown in pots in Gandhipuram.'),
    '9000000004': ('Thulasi Thottam', 'thulasithottam', 'Tulsi, vilvam and nandiyavattai for daily pooja.'),
    '9000000011': ('Madurai Malli Club', 'maduraimalli', 'Madurai malli and arali from a Mylapore terrace, near the temple.'),
    '9000000012': ('Adyar Blooms', 'adyarblooms', 'Marigold and hibiscus from an Adyar garden.'),
    '9000000013': ('Anna Nagar Poo Spot', 'poospot', 'Roses and sampangi, picked in the evening for the next morning.'),
}

# Sample flowers' type and colour, as a grower would pick them in the listing form.
FACETS = {
    'Jasmine (malli)': ('jasmine', 'white'), 'Jasmine (Madurai malli)': ('jasmine', 'white'), 'Mullai': ('mullai', 'white'),
    'Marigold (samanthi)': ('marigold', 'yellow'), 'Marigold (orange)': ('marigold', 'orange'),
    'Rose (nattu)': ('rose', 'red'), 'Rose (paneer)': ('rose', 'pink'), 'Kanakambaram': ('kanakambaram', 'orange'),
    'Hibiscus (sembaruthi)': ('hibiscus', 'red'), 'Chrysanthemum (sevanthi)': ('chrysanthemum', 'yellow'),
    'Lotus': ('lotus', 'pink'), 'Arali': ('arali', 'pink'), 'Sampangi': ('sampangi', 'yellow'),
    'Nandiyavattai': ('other', 'white'),
}

FALLBACK_PHOTO = 'hero-evening'   # a basket of mixed flowers, for items added without their own photo


def _photo(key):
    """Copy a sample photo into the upload folder, as if the grower had uploaded it.
    A missing photo falls back to a general one, so a new sample item never breaks the deploy's seed step."""
    photos = os.path.join(current_app.static_folder, 'photos')
    src = os.path.join(photos, f'{key}.jpg')
    if not os.path.exists(src):
        current_app.logger.warning('seed: no photo %r, using %s', key, FALLBACK_PHOTO)
        src = os.path.join(photos, FALLBACK_PHOTO + '.jpg')
        if not os.path.exists(src):
            return None
    from .services import storage
    name = uuid.uuid4().hex + '.jpg'
    with open(src, 'rb') as fh:
        storage.put(name, fh.read())
    return name


POSTS = [  # phone, kind, caption, linked item, ready in days, photo
    ('9000000001', 'ready', 'Jasmine buds picked at 6 am. 25 mulam ready, they open by evening.', 'Jasmine (malli)', None, 'jasmine'),
    ('9000000002', 'growing', 'Kanakambaram plants full of buds. More strings in about 3 days.', None, 3, 'kanakambaram'),
    ('9000000003', 'ready', 'Sevanthi for Friday pooja. Fresh and bright.', 'Chrysanthemum (sevanthi)', None, 'chrysanthemum'),
    ('9000000011', 'ready', 'Madurai malli from our Mylapore terrace, picked at 5:30 am for temple mornings.', 'Jasmine (Madurai malli)', None, 'jasmine'),
    ('9000000004', 'tip', 'Tip: keep jasmine strings in a damp cloth in a cool place, not the fridge door.', None, None, 'hero-evening'),
]


def _seed_posts(buyer):
    from .models import Follow, Post
    for phone, kind, caption, item, days, pic in POSTS:
        u = User.query.filter_by(phone=phone).one()
        l = Listing.query.filter_by(seller_id=u.id, item=item).first() if item else None
        db.session.add(Post(author=u, kind=kind, caption=caption, photo=_photo(pic), listing=l,
                            ready_on=date.today() + timedelta(days=days) if days else None))
    first = User.query.filter_by(phone='9000000001').one()
    db.session.add(Follow(follower_id=buyer.id, seller_id=first.id))


# What the AI said about these sample photos (vision.VERSION, December 2026), so the demo can show the feature
# without pretending anyone took a live photo: buyers see "Demo sample, not a live photo".
SAMPLE_CHECKS = {'Jasmine (malli)': (-3.54, 'h2', 'cloth'), 'Marigold (samanthi)': (-2.31, 'h6', 'shade'),
                 'Rose (nattu)': (-2.2, 'h6', 'water'), 'Hibiscus (sembaruthi)': (-3.89, 'plant', 'plant'),
                 'Chrysanthemum (sevanthi)': (-3.59, 'h6', 'shade'), 'Mullai': (-4.8, 'h2', 'cloth'),
                 'Jasmine (Madurai malli)': (-3.54, 'h2', 'cloth'), 'Marigold (orange)': (-4.08, 'h12', 'shade'),
                 'Rose (paneer)': (-1.97, 'h6', 'water')}


def _seed_checks():
    from .models import FreshnessCheck
    from .services.vision import VERSION
    for item, (score, picked, kept) in SAMPLE_CHECKS.items():
        l = Listing.query.filter_by(item=item).first()
        db.session.add(FreshnessCheck(listing_id=l.id, seller_id=l.seller_id, token=uuid.uuid4().hex, item=item,
                                      captured_at=utcnow(), photo=l.photo, picked=picked, kept=kept,
                                      verdict='fresh', score=score, model=VERSION, sample=True))


def _seed_extras(buyer):
    from .models import Address, Promo
    for code, title, kind, value, max_off, min_order, first in (
            ('FIRSTBLOOM', '20% off your first order', 'pct', 20, 50, 0, True),
            ('POOJA30', '₹30 off for Friday pooja', 'flat', 30, 0, 200, False),
            ('FREEDEL', 'Free delivery on orders above ₹250', 'delivery', 0, 0, 250, False)):
        db.session.add(Promo(code=code, title=title, kind=kind, value=value, max_off=max_off,
                             min_order=min_order, first_order_only=first))
    jasmine = Listing.query.filter_by(item='Jasmine (malli)').first()
    jasmine.extra_name, jasmine.extra_paise = 'Tied into a garland', 1500
    marigold = Listing.query.filter_by(item='Marigold (samanthi)').first()
    marigold.extra_name, marigold.extra_paise = 'Strung into a garland', 2000
    db.session.add(Address(user_id=buyer.id, label='Home', area_key=buyer.area_key,
                           note='14, 2nd Street, near the Ayyappan temple', is_default=True))


def _name_sample_shops():
    """Give sample growers seeded before Poo Kadai shops existed their shop name and @handle; never overwrites."""
    named = 0
    for phone, (name, handle, about) in SHOPS.items():
        u = User.query.filter_by(phone=phone).first()
        if u is None or u.shop_handle or User.query.filter_by(shop_handle=handle).first():
            continue
        u.garden_name = u.garden_name or name
        u.garden_about = u.garden_about or about
        u.shop_handle = handle
        named += 1
    if named:
        db.session.commit()
    return named


LIVE_FOR = timedelta(days=2)


def renew_samples(now=None):
    """Demo only: put expired sample flowers back on sale, as seeded, so the demo never looks empty.
    Touches only the sample growers' own sample items; a real server (codes sent by SMS) does nothing.
    Each row is claimed by its old expiry, so two sweeps at once renew it once."""
    if not current_app.config['OTP_DEV_MODE']:
        return 0
    now, today, renewed = now or utcnow(), india_today(), 0
    for phone, _name, _area, items in SELLERS:
        for i, (item, _cat, unit, price, qty, _colour, _uses) in enumerate(items):
            renewed += Listing.query.filter(
                Listing.seller_id.in_(db.select(User.id).where(User.phone == phone)),
                Listing.item == item, Listing.unit == unit, Listing.expires_at <= now,
            ).update({'in_stock': True, 'qty_available': qty, 'price_paise': price * 100,
                      'harvest_date': today - timedelta(days=i % 2), 'expires_at': now + LIVE_FOR,
                      'evening_from_paise': None, 'evening_at': None}, synchronize_session=False)
    db.session.commit()
    return renewed


def seed():
    if User.query.filter_by(phone='9000000001').first():
        named = _name_sample_shops()
        return f'Sample data already there; named {named} sample shop(s).' if named else 'Sample data already there.'
    for phone, name, area, items in SELLERS:
        u = User(phone=phone, name=name, area_key=area, seller_status='active', mode='sell',
                 upi_id=name.split()[0].lower() + '@okbank', upi_name=name, home_checked=True)
        shop = SHOPS.get(phone)
        if shop:
            u.garden_name, u.shop_handle, u.garden_about = shop
        u.verified_name = name
        db.session.add(u)
        for i, (item, cat, unit, price, qty, _colour, uses) in enumerate(items):
            db.session.add(Listing(seller=u, item=item, category=cat, unit=unit, price_paise=price * 100,
                                   qty_available=qty, harvest_date=date.today() - timedelta(days=i % 2),
                                   photo=_photo(PHOTOS.get(item, FALLBACK_PHOTO)), note='Picked at 6 am. No sprays.', uses=uses,
                                   flower_type=FACETS.get(item, (None, None))[0] if cat == 'flower' else None,
                                   colour=FACETS.get(item, (None, None))[1] if cat == 'flower' else None,
                                   expires_at=utcnow() + LIVE_FOR))
    db.session.add(User(phone='9000000009', name='Arun (rider)', area_key='cbe-rs-puram', rider_status='approved',
                        rider_online=True, vehicle_note='Scooter', mode='ride'))
    db.session.add(User(phone='9000000019', name='Karthik (rider)', area_key='che-mylapore', rider_status='approved',
                        rider_online=True, vehicle_note='Scooter', mode='ride'))
    buyer = User(phone='9000000005', name='Priya (buyer)', area_key='cbe-rs-puram')
    chennai = User(phone='9000000015', name='Meena (buyer)', area_key='che-mylapore')
    db.session.add_all([buyer, chennai])
    db.session.flush()
    from .models import Address
    db.session.add(Address(user_id=chennai.id, label='Home', area_key='che-mylapore',
                           note='7, Kutchery Road, near Kapaleeshwarar temple', is_default=True))
    _seed_posts(buyer)
    _seed_extras(buyer)
    _seed_checks()
    db.session.commit()
    return ('Sample data added. Coimbatore: buyer 9000000005, growers 9000000001-4, rider 9000000009. '
            'Chennai: buyer 9000000015, growers 9000000011-13, rider 9000000019. '
            'Admin = ADMIN_PHONE (default 9000000000).')
