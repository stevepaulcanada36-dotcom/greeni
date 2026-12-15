"""Real races on PostgreSQL: two threads, two connections, released at the same moment.
Runs only when TEST_DATABASE_URL points at PostgreSQL (CI does this); SQLite serialises writers anyway."""
import os
import threading

import pytest

from app.models import Listing, Order, Payout, User, db
from app.services import orders as flow

pytestmark = pytest.mark.skipif(not (os.getenv('TEST_DATABASE_URL') or '').startswith('postgres'),
                                reason='needs TEST_DATABASE_URL=postgresql://...')


def race(app, *jobs):
    """Run each job(…) in its own thread and app context, starting together. Returns results or exceptions."""
    gate = threading.Barrier(len(jobs))
    out = [None] * len(jobs)

    def run(i, job):
        with app.app_context():
            try:
                gate.wait()
                out[i] = job()
            except Exception as e:  # noqa: BLE001 - the test inspects what each side got
                db.session.rollback()
                out[i] = e
            finally:
                db.session.remove()

    threads = [threading.Thread(target=run, args=(i, j)) for i, j in enumerate(jobs)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    return out


def ids(p):
    return {k: v.id for k, v in p.items()}


def test_two_buyers_cannot_both_take_the_last_stock(app, people):
    p = people
    second = User(phone='9000000006', name='Divya', area_key=p['buyer'].area_key)
    db.session.add(second)
    p['listing'].qty_available = 3
    db.session.commit()
    i, sid = ids(p), second.id
    db.session.remove()

    def buy(uid):
        def job():
            u, l = db.session.get(User, uid), db.session.get(Listing, i['listing'])
            return flow.create(u, [(l, 3)], 'now', u.area_key, '').id
        return job

    res = race(app, buy(i['buyer']), buy(sid))
    won = [r for r in res if isinstance(r, int)]
    assert len(won) == 1, res
    assert db.session.get(Listing, i['listing']).qty_available == 0


def test_two_riders_cannot_take_the_same_job(app, people):
    p = people
    r2 = User(phone='9000000010', name='Bala', area_key=p['rider'].area_key, rider_status='approved', rider_online=True)
    db.session.add(r2)
    o = flow.create(p['buyer'], [(p['listing'], 3)], 'now', p['buyer'].area_key, '')
    flow.confirm_payment(o, p['buyer'])
    flow.accept(o, p['seller'])
    flow.mark_ready(o, p['seller'])
    oid, rids = o.id, (p['rider'].id, r2.id)
    db.session.remove()

    def take(rid):
        return lambda: flow.rider_accept(db.session.get(Order, oid), db.session.get(User, rid)) or rid

    res = race(app, take(rids[0]), take(rids[1]))
    assert sum(1 for r in res if isinstance(r, flow.FlowError)) == 1, res
    assert db.session.get(Order, oid).rider_id in rids


def test_settling_twice_at_once_pays_once(app, people):
    p = people
    o = flow.create(p['buyer'], [(p['listing'], 3)], 'now', p['buyer'].area_key, '')
    flow.confirm_payment(o, p['buyer'])
    flow.accept(o, p['seller'])
    flow.mark_ready(o, p['seller'])
    flow.rider_accept(o, p['rider'])
    flow.pickup(o, p['rider'], {o.items[0].id: 3}, 's.jpg', 'g.jpg', code=o.pickup_otp)
    flow.deliver(o, p['rider'], o.delivery_otp)
    oid = o.id
    db.session.remove()
    res = race(app, lambda: flow.settle(db.session.get(Order, oid)), lambda: flow.settle(db.session.get(Order, oid)))
    assert sum(1 for r in res if isinstance(r, Exception)) == 1, res
    assert Payout.query.filter_by(order_id=oid, kind='seller').count() == 1
