import io
from datetime import timedelta

import pytest
from flask import g
from PIL import Image

from app import create_app
from app.models import Listing, User, db, utcnow


@pytest.fixture
def app(tmp_path):
    app = create_app('testing')
    app.config['UPLOAD_FOLDER'] = str(tmp_path)
    # Tests run inside one long app context, which requests reuse; drop the
    # cached user so each test client is seen as its own person.
    @app.before_request
    def _forget_user():
        g.pop('_login_user', None)
    with app.app_context():
        yield app
        db.session.remove()
        db.drop_all()


@pytest.fixture
def people(app):
    seller = User(phone='9000000001', name='Lakshmi R', area_key='cbe-rs-puram', seller_status='active',
                  upi_id='l@ok', upi_name='Lakshmi R')
    buyer = User(phone='9000000005', name='Priya', area_key='cbe-saibaba-colony')
    rider = User(phone='9000000009', name='Arun', area_key='cbe-rs-puram', rider_status='approved', rider_online=True)
    admin = User(phone='9000000000', name='Admin', area_key='cbe-rs-puram', is_admin=True)
    listing = Listing(seller=seller, item='Marigold', category='flower', unit='kg', price_paise=6000,
                      qty_available=10, photo='x.jpg', expires_at=utcnow() + timedelta(days=1))
    db.session.add_all([seller, buyer, rider, admin, listing])
    db.session.commit()
    return {'seller': seller, 'buyer': buyer, 'rider': rider, 'admin': admin, 'listing': listing}


def jpeg():
    buf = io.BytesIO()
    Image.new('RGB', (20, 20), (0, 128, 0)).save(buf, 'JPEG')
    buf.seek(0)
    return buf
