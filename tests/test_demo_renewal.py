"""The demo's sample flowers come back by themselves; real growers' listings never do."""
from datetime import timedelta

from app.models import Listing, User, db, india_today, utcnow
from app.seed import renew_samples, seed
from app.services import jobs


def _expire_all():
    Listing.query.update({'expires_at': utcnow() - timedelta(hours=1)})
    db.session.commit()


def test_expired_samples_go_back_on_sale_in_the_sweep(app):
    seed()
    _expire_all()
    n = Listing.query.count()
    l = Listing.query.filter_by(item='Jasmine (malli)').one()
    l.qty_available, l.in_stock, l.price_paise = 0, False, 2100
    l.evening_from_paise, l.evening_at = 3000, utcnow() - timedelta(days=2)
    db.session.commit()
    assert not any(x.is_live for x in Listing.query.all())
    assert jobs.run_sweep('request').error is None
    db.session.expire_all()
    assert Listing.query.count() == n and all(x.is_live for x in Listing.query.all())
    l = Listing.query.filter_by(item='Jasmine (malli)').one()
    assert (l.qty_available, l.price_paise, l.harvest_date) == (25, 3000, india_today())
    assert l.evening_at is None and l.evening_from_paise is None
    assert renew_samples() == 0         # nothing left to renew


def test_samples_still_on_sale_are_left_alone(app):
    seed()
    l = Listing.query.filter_by(item='Tulsi').one()
    l.qty_available, l.price_paise = 3, 1200
    db.session.commit()
    assert renew_samples() == 0
    db.session.refresh(l)
    assert (l.qty_available, l.price_paise) == (3, 1200)


def test_other_listings_stay_expired(app):
    seed()
    lakshmi = User.query.filter_by(phone='9000000001').one()
    other = User(phone='9876500077', name='Real', area_key='cbe-rs-puram', seller_status='active')
    db.session.add(other)
    for who, item in ((other, 'Tulsi'), (lakshmi, 'My own rose')):     # same name elsewhere; own item by a sample grower
        db.session.add(Listing(seller=who, item=item, category='leaf', unit='bunch', price_paise=1000, qty_available=5))
    db.session.commit()
    _expire_all()
    renew_samples()
    db.session.expire_all()
    assert not Listing.query.filter_by(seller_id=other.id).one().is_live
    assert not Listing.query.filter_by(item='My own rose').one().is_live


def test_a_real_server_never_renews(app):
    seed()
    _expire_all()
    app.config['OTP_DEV_MODE'] = False
    try:
        assert renew_samples() == 0
        assert not any(x.is_live for x in Listing.query.all())
    finally:
        app.config['OTP_DEV_MODE'] = True
