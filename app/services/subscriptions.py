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
    now = now or utcnow()
    local = now + IST
    if local.hour < cfg.get('sub_cutoff_hour'):
        return 0
    tomorrow = local.date() + timedelta(days=1)
    made = 0
    for sub in Subscription.query.filter_by(active=True).all():
        if tomorrow.weekday() not in sub.day_list or sub.last_made == tomorrow:
            continue
        # Claim this subscription's morning in the database: if two sweeps run at once, only one gets it.
        # (A unique index on order(subscription_id, for_date) backs this up.)
        res = db.session.execute(update(Subscription).where(
            Subscription.id == sub.id, or_(Subscription.last_made.is_(None), Subscription.last_made < tomorrow))
            .values(last_made=tomorrow).execution_options(synchronize_session=False))
        db.session.commit()
        if res.rowcount != 1:
            continue
        db.session.refresh(sub)
        l = sub.listing
        try:
            o = flow.create(sub.buyer, [(l, sub.qty)], 'morning', sub.buyer.area_key, sub.address_note,
                            min_paise=SUB_MIN_PAISE, subscription_id=sub.id, for_date=tomorrow)
            notify(sub.buyer, f"Tomorrow's {l.item} from {l.seller.display_name}: {money.rupees(o.paid_paise)}. "
                              f"Pay by 9 pm to confirm.", f'/pay/{o.id}', channels=('app', 'sms'))
            made += 1
        except IntegrityError:
            db.session.rollback()          # another sweep made this morning's order first
            continue
        except flow.FlowError as e:
            db.session.rollback()          # drop the half-made order; the day stays claimed so it isn't retried
            notify(sub.buyer, f"No {l.item} order for tomorrow: {e}", '/subscriptions')
        db.session.commit()
    return made
