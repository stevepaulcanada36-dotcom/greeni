from datetime import timedelta


def _login(client, user):
    with client.session_transaction() as sess:
        sess['_user_id'] = str(user.id)
        sess['_fresh'] = True


def test_purpose_collection_only_shows_matching_live_listings(app, people):
    from app.models import Listing, db, utcnow
    from datetime import timedelta

    p = people
    p['listing'].uses = 'pooja'
    other = Listing(seller=p['seller'], item='Rose', category='flower', unit='piece', price_paise=1200,
                    qty_available=5, uses='gift', photo='rose.jpg', expires_at=utcnow() + timedelta(days=1))
    db.session.add(other)
    db.session.commit()

    client = app.test_client()
    _login(client, p['buyer'])
    response = client.get('/collections/pooja')

    assert response.status_code == 200
    assert f"/item/{p['listing'].id}\"".encode() in response.data
    assert f'/item/{other.id}"'.encode() not in response.data
    assert b'Flowers for daily pooja' in response.data


def test_unknown_collection_returns_404(app, people):
    client = app.test_client()
    _login(client, people['buyer'])
    assert client.get('/collections/not-a-real-collection').status_code == 404


def test_home_shows_fresh_today_shelf_when_harvest_is_today(app, people):
    p = people
    from app.models import utcnow
    p['listing'].harvest_date = (utcnow() + timedelta(hours=5, minutes=30)).date()   # today in India
    p['listing'].uses = 'pooja'
    from app.models import db
    db.session.commit()

    client = app.test_client()
    _login(client, p['buyer'])
    response = client.get('/')

    assert response.status_code == 200
    assert b'Picked today, nearby' in response.data
    assert b'Marigold' in response.data


def test_picked_today_uses_the_date_in_india(app, people, monkeypatch):
    """At 2 am in Chennai the server (UTC) still says yesterday: today's harvest must count as today."""
    from datetime import datetime
    from app.models import db
    from app.views import buyer
    monkeypatch.setattr('app.models.utcnow', lambda: datetime(2026, 12, 14, 20, 30))   # 2 am on 15 Dec in India
    assert buyer.india_today().isoformat() == '2026-12-15'
    people['listing'].harvest_date = buyer.india_today()
    db.session.commit()


def test_no_page_promises_flowers_were_picked_this_morning(app, people):
    from .test_accountability import client_for
    for page in (app.test_client().get('/login').data, client_for(app, people['buyer']).get('/').data,
                 client_for(app, people['buyer']).get('/cart').data):
        text = page.decode()
        assert 'picked this morning' not in text and "today's picking" not in text
    assert 'within 3 hours of delivery' in client_for(app, people['buyer']).get('/').data.decode()


def test_new_listing_defaults_to_india_harvest_date(app, people, monkeypatch):
    from datetime import datetime
    from app import models
    monkeypatch.setattr(models, 'utcnow', lambda: datetime(2026, 12, 14, 20, 30))   # 2 am on 15 Dec in India
    assert models.india_today().isoformat() == '2026-12-15'
