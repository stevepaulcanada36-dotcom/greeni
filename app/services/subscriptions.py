"""Daily flower subscriptions (pooja flowers, jasmine for hair).

At the cut-off hour each evening (India time) every active subscription that
includes tomorrow gets an order for the morning slot, and the buyer is asked
to pay. Subscriptions have a lower minimum order than one-off orders, since
the rider batches them on a morning route."""
from sqlalchemy import or_, update
from sqlalchemy.exc import IntegrityError

from datetime import timedelta

from ..models import Subscription, db, utcnow
from . import money
from . import orders as flow
from . import settings as cfg
from .notify import notify

IST = timedelta(hours=5, minutes=30)
DAY_NAMES = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']
SUB_MIN_PAISE = 6000   # ₹60: one mulam of jasmine is enough for a daily order


def describe_days(days):
    days = sorted(days)
    if days == list(range(7)):
        return 'Every day'
    if days == list(range(6)):
        return 'Mon to Sat'
    return ', '.join(DAY_NAMES[d] for d in days)


def next_delivery(sub, now=None):
    local = (now or utcnow()) + IST
    start = local.date() + timedelta(days=1 if local.hour < cfg.get('sub_cutoff_hour') else 2)
    for i in range(8):
        d = start + timedelta(days=i)
        if d.weekday() in sub.day_list:
            return d
    return None


def make_due(now=None):
    """Make tomorrow's orders. Each morning is a SubscriptionRun row saved in the same commit as its order:
    if the server stops halfway, neither exists and the next sweep makes it; if two sweeps race, the unique
    (subscription, date) key lets only one through."""
    from ..models import SubscriptionRun
    now = now or utcnow()
    local = now + IST
    if local.hour < cfg.get('sub_cutoff_hour'):
        return 0
    tomorrow = local.date() + timedelta(days=1)
    done = {r.subscription_id for r in SubscriptionRun.query.filter_by(for_date=tomorrow)}
    made = 0
    for sub in Subscription.query.filter_by(active=True).all():
        if tomorrow.weekday() not in sub.day_list or sub.id in done:
            continue
        l = sub.listing
        run = SubscriptionRun(subscription_id=sub.id, for_date=tomorrow, status='order_created')
        try:
            db.session.add(run)
            db.session.flush()          # claims the morning; the claim is only kept if the order is too
            o = flow.create(sub.buyer, [(l, sub.qty)], 'morning', sub.buyer.area_key, sub.address_note,
                            min_paise=SUB_MIN_PAISE, subscription_id=sub.id, for_date=tomorrow, commit=False)
            run.order_id, sub.last_made = o.id, tomorrow
            notify(sub.buyer, f"Tomorrow's {l.item} from {l.seller.display_name}: {money.rupees(o.paid_paise)}. "
                              f"Pay by 9 pm to confirm.", f'/pay/{o.id}', channels=('app', 'sms'))
            db.session.commit()
            made += 1
        except IntegrityError:
            db.session.rollback()          # another sweep made this morning first
        except flow.FlowError as e:
            db.session.rollback()          # no stock, grower paused...: record the skipped morning once
            try:
                db.session.add(SubscriptionRun(subscription_id=sub.id, for_date=tomorrow, status='skipped',
                                               reason=str(e)[:200]))
                sub.last_made = tomorrow
                notify(sub.buyer, f"No {l.item} order for tomorrow: {e}", '/subscriptions')
                db.session.commit()
            except IntegrityError:
                db.session.rollback()
    return made


def stop_tomorrow(sub, buyer, reason):
    """Pausing or stopping also cancels tomorrow's order if it is still unpaid."""
    from ..models import Order, SubscriptionRun
    for run in SubscriptionRun.query.filter_by(subscription_id=sub.id, status='order_created').all():
        o = db.session.get(Order, run.order_id) if run.order_id else None
        if o is not None and o.status == 'pending_payment':
            try:
                flow.cancel(o, buyer, reason)
                run.status = 'cancelled'
                db.session.commit()
            except flow.FlowError:
                db.session.rollback()
