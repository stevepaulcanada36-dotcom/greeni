"""Sample data for trying Greeni locally. Names, numbers and prices are made up."""
import os
import uuid
from datetime import date, timedelta

from flask import current_app
from PIL import Image, ImageDraw

from .models import Listing, User, db, utcnow

SELLERS = [
    ('9000000001', 'Lakshmi R', 'cbe-rs-puram', [
        ('Drumstick', 'veg', 'bunch', 40, 12, (86, 140, 60)),
        ('Curry leaves', 'veg', 'bunch', 15, 30, (40, 110, 50)),
        ('Banana (poovan)', 'fruit', 'kg', 60, 8, (230, 190, 50)),
    ]),
    ('9000000002', 'Murugan K', 'cbe-saibaba-colony', [
        ('Papaya', 'fruit', 'kg', 45, 10, (240, 140, 50)),
        ('Guava', 'fruit', 'kg', 80, 6, (150, 190, 70)),
        ('Jasmine (malli)', 'flower', 'bunch', 60, 15, (245, 245, 235)),
    ]),
    ('9000000003', 'Fatima S', 'cbe-vadavalli', [
        ('Tomato', 'veg', 'kg', 32, 9, (210, 50, 40)),
        ('Brinjal', 'veg', 'kg', 40, 7, (90, 50, 120)),
        ('Lemon', 'fruit', 'piece', 5, 60, (240, 220, 60)),
    ]),
]


def _photo(color):
    folder = current_app.config['UPLOAD_FOLDER']
    os.makedirs(folder, exist_ok=True)
    img = Image.new('RGB', (640, 480), (232, 240, 228))
    d = ImageDraw.Draw(img)
    d.ellipse((170, 90, 470, 390), fill=color, outline=(60, 80, 60), width=6)
    d.ellipse((250, 150, 310, 200), fill=tuple(min(255, c + 50) for c in color))
    name = uuid.uuid4().hex + '.jpg'
    img.save(os.path.join(folder, name), 'JPEG', quality=80)
    return name


POSTS = [
    ('9000000001', 'ready', 'Banana bunch cut this morning. Poovan, very sweet. About 6 kg left.', 'Banana (poovan)', None, (240, 200, 60)),
    ('9000000002', 'growing', 'Guava tree full of flowers this year. First fruit in about 10 days.', None, 10, (120, 180, 70)),
    ('9000000003', 'tip', 'Tip: pinch the top of your tomato plants once they reach knee height. More side shoots, more fruit.', None, None, (220, 70, 60)),
    ('9000000002', 'ready', 'Jasmine strings for the evening. Order before 5 pm.', 'Jasmine (malli)', None, (250, 250, 240)),
]


def _seed_posts(buyer):
    from .models import Comment, Follow, Like, Post
    for phone, kind, caption, item, days, color in POSTS:
        u = User.query.filter_by(phone=phone).one()
        l = Listing.query.filter_by(seller_id=u.id, item=item).first() if item else None
        p = Post(author=u, kind=kind, caption=caption, photo=_photo(color), listing=l,
                 ready_on=date.today() + timedelta(days=days) if days else None)
        db.session.add(p)
        db.session.flush()
        db.session.add(Like(post_id=p.id, user_id=buyer.id))
    first = Post.query.order_by(Post.id).first()
    db.session.add(Comment(post=first, user_id=buyer.id, text='Can you keep 2 kg for me tomorrow?'))
    db.session.add(Follow(follower_id=buyer.id, seller_id=first.author_id))


def seed():
    if User.query.filter_by(phone='9000000001').first():
        return 'Sample data already there.'
    for phone, name, area, items in SELLERS:
        u = User(phone=phone, name=name, area_key=area, seller_status='active', mode='sell',
                 upi_id=name.split()[0].lower() + '@okbank', upi_name=name, home_checked=True)
        db.session.add(u)
        for i, (item, cat, unit, price, qty, color) in enumerate(items):
            db.session.add(Listing(seller=u, item=item, category=cat, unit=unit, price_paise=price * 100,
                                   qty_available=qty, harvest_date=date.today() - timedelta(days=i % 2),
                                   photo=_photo(color), note='Picked this morning. No pesticide sprays.',
                                   expires_at=utcnow() + timedelta(days=2)))
    db.session.add(User(phone='9000000009', name='Arun (rider)', area_key='cbe-rs-puram', rider_status='approved',
                        rider_online=True, vehicle_note='Scooter', mode='ride'))
    buyer = User(phone='9000000005', name='Priya (buyer)', area_key='cbe-rs-puram')
    db.session.add(buyer)
    db.session.flush()
    _seed_posts(buyer)
    db.session.commit()
    return ('Sample data added. Sign in as buyer 9000000005, sellers 9000000001-3, rider 9000000009, '
            'admin = ADMIN_PHONE (default 9000000000).')
