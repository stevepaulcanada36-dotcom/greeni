from app.models import Comment, Like, Notification, Post, db
from app.services import orders as flow


from tests.test_web import login


def test_follow_post_like_comment_notify(app, people):
    client = app.test_client()
    p = people
    with app.app_context():
        from app.models import Follow
        db.session.add(Follow(follower_id=p['buyer'].id, seller_id=p['seller'].id))
        post = Post(author_id=p['seller'].id, kind='ready', caption='Bananas ready', photo='x.jpg')
        db.session.add(post)
        db.session.commit()
        pid = post.id
    login(client, p['buyer'].phone)
    r = client.get('/feed?tab=following')
    assert b'Bananas ready' in r.data
    r = client.post(f'/post/{pid}/like', headers={'Accept': 'application/json'})
    assert r.get_json() == {'liked': True, 'count': 1}
    assert client.post(f'/post/{pid}/like', headers={'Accept': 'application/json'}).get_json()['liked'] is False
    client.post(f'/post/{pid}', data={'text': 'Keep 2 kg for me'})
    assert b'Keep 2 kg for me' in client.get(f'/post/{pid}').data
    with app.app_context():
        n = Notification.query.filter_by(user_id=p['seller'].id).all()
        assert any('commented' in x.text for x in n)
        c = Comment.query.one()
    client.post(f'/comment/{c.id}/report')
    with app.app_context():
        assert db.session.get(Comment, c.id).reported


def test_order_steps_send_notifications_and_need_pickup_code(app, people):
    from tests.test_orders import make_paid
    p = people
    o = make_paid(p)
    flow.accept(o, p['seller']); flow.mark_ready(o, p['seller']); flow.rider_accept(o, p['rider'])
    texts = [n.text for n in Notification.query.filter_by(user_id=p['seller'].id)]
    assert any('New order' in t for t in texts)
    assert any(o.pickup_otp in t for t in texts)
    import pytest
    with pytest.raises(flow.FlowError):
        flow.pickup(o, p['rider'], {o.items[0].id: 2}, 's.jpg', 'g.jpg', code='9999' if o.pickup_otp != '9999' else '0000')
    flow.pickup(o, p['rider'], {o.items[0].id: 2}, 's.jpg', 'g.jpg', code=o.pickup_otp)
    assert o.status == 'picked'
    assert Notification.query.filter_by(user_id=p['buyer'].id).count() >= 3


def test_partner_and_admin_social_pages(app, people):
    client = app.test_client()
    p = people
    login(client, p['seller'].phone)
    assert client.get('/sell/posts').status_code == 200
    assert client.get('/sell/post/new').status_code == 200
    assert client.get('/notifications').status_code == 200


def test_admin_insights_and_moderation(app, people):
    from tests.test_orders import _delivered
    p = people
    _delivered(p)
    client = app.test_client()
    login(client, p['admin'].phone)
    for days in (7, 30):
        r = client.get(f'/admin/insights?days={days}')
        assert r.status_code == 200 and b'Paid orders per day' in r.data
    assert client.get('/admin/moderation').status_code == 200
