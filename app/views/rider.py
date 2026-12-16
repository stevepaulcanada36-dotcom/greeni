"""Rider side: apply, go online, take a job, weigh at pickup, deliver with the code."""
from datetime import timedelta
from urllib.parse import quote_plus

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user

from ..areas import AREAS, area_name, distance_km
from ..models import Order, Rating, db, utcnow
from ..services import incidents
from ..services import orders as flow
from ..services import photos
from ..services import riders
from ..services import settings as cfg
from .common import get_order, needs_profile, rider_required, to_float

bp = Blueprint('rider', __name__)


@bp.route('/start', methods=['GET', 'POST'])
@needs_profile
def onboard():
    if request.method == 'POST' and current_user.rider_status in ('none', None):
        if request.form.get('agree') != 'yes' or not (request.form.get('vehicle') or '').strip():
            flash('Tell us your vehicle and agree to the rider rules.')
        else:
            current_user.vehicle_note = request.form['vehicle'].strip()[:80]
            current_user.rider_status = 'pending'
            db.session.commit()
            flash('Thanks. We will call you to check your ID and licence, then train you and give you the kit.')
    return render_template('rider/onboard.html')


@bp.route('/')
@rider_required
def jobs():
    """The rider's dashboard: the delivery in hand first, then money and time online, then jobs near them,
    then where it is busy."""
    current = flow.rider_busy(current_user)
    collecting = incidents.handover_for(current_user)
    radius = cfg.get('radius_km')
    now = utcnow()
    if riders.ensure_shift(current_user, now):
        db.session.commit()
    jobs = []
    if current_user.rider_online and not current and not collecting:
        for o in Order.query.filter(Order.status == 'ready', Order.ready_at <= now).order_by(Order.ready_at).all():
            if current_user.id in (o.buyer_id, o.seller_id):
                continue
            to_pickup = distance_km(current_user.area_key, o.seller.area_key)
            trip = distance_km(o.seller.area_key, o.drop_area)
            if to_pickup is not None and to_pickup <= radius:
                waited = max(0, int((now - o.ready_at).total_seconds() // 60))
                jobs.append((o, to_pickup, trip, riders.est_range((to_pickup or 0) + (trip or 0)), waited))
        jobs.sort(key=lambda j: j[1])
    mins = riders.online_minutes(current_user, now)
    m = riders.money(current_user, now)
    return render_template('rider/jobs.html', jobs=jobs, current=current, collecting=collecting, m=m,
                           online_mins=mins, per_hour=round(m['today'] * 60 / mins / 100) * 100 if mins >= 30 else None,
                           busy=riders.busy_now(current_user, now) if not jobs and not current and not collecting else [],
                           hours={k: [(riders.hour_label(h), n) for h, n in v]
                                  for k, v in riders.busy_hours(current_user, now).items() if v},
                           weekend=(now + riders.IST).weekday() >= 5,
                           rating=current_user.rating('rider'))


@bp.route('/online', methods=['POST'])
@rider_required
def online():
    if current_user.rider_online and (flow.rider_busy(current_user) or incidents.handover_for(current_user)):
        flash('Finish your delivery before going offline. If you cannot, report a problem on the job.')
        return redirect(url_for('rider.jobs'))
    riders.set_online(current_user, not current_user.rider_online)
    db.session.commit()
    return redirect(url_for('rider.jobs'))


@bp.route('/job/<int:order_id>', methods=['GET', 'POST'])
@rider_required
def job(order_id):
    collecting = incidents.handover_for(current_user)
    if collecting and collecting.order_id == order_id:
        o = db.session.get(Order, order_id)          # the rider taking over a handover: not theirs yet
    elif request.method == 'GET' or request.form.get('action') != 'take':
        o = get_order(order_id, 'rider')
    else:
        o = db.session.get(Order, order_id)
    if o is None:
        flash('That job is gone.')
        return redirect(url_for('rider.jobs'))
    if request.method == 'POST':
        action = request.form.get('action')
        try:
            if action == 'take':
                flow.rider_accept(o, current_user)
            elif action == 'pickup':
                weighed = {it.id: to_float(request.form.get(f'w{it.id}')) for it in o.items}
                photo = photos.save(request.files.get('photo'))
                home = photos.save(request.files.get('home_photo'))
                flow.pickup(o, current_user, weighed, photo, home, code=request.form.get('pickup_code'))
            elif action == 'refuse':
                flow.refuse_pickup(o, current_user, (request.form.get('reason') or 'produce not as listed')[:80])
                return redirect(url_for('rider.jobs'))
            elif action == 'deliver':
                flow.deliver(o, current_user, request.form.get('otp'))
                flash('Delivered. Your fee is paid when the order completes.')
            elif action == 'report_absent':
                flow.report_absent(o, current_user, request.form.get('calls'))
                flash('The buyer has been told you are waiting.')
            elif action == 'absent':
                flow.mark_absent(o, current_user)
            elif action == 'arrived':
                incidents.arrived(o, current_user)
            elif action == 'incident':
                incidents.report(o, current_user, request.form.get('kind'), request.form.get('note'),
                                 photos.save(request.files.get('photo')) if request.files.get('photo') else None)
                flash('Support has been told and will call you. Keep the flowers safe.')
            elif action == 'take_over':
                incidents.take_over(o, current_user, request.form.get('code'), request.form.get('condition'),
                                    photos.save(request.files.get('photo')))
                flash('The delivery is yours now.')
            elif action == 'rate':
                flow.rate(o, current_user, 'buyer', request.form.get('stars'), request.form.get('note'))
                flash('Thanks for rating.')
                return redirect(url_for('rider.jobs'))
        except (flow.FlowError, ValueError) as e:
            db.session.rollback()
            flash(str(e))
        return redirect(url_for('rider.job', order_id=o.id))
    rated = Rating.query.filter_by(order_id=o.id, from_id=current_user.id).first() is not None
    return render_template('rider/job.html', o=o, rated=rated, fee=o.delivery_fee_paise,
                           incident=incidents.open_for(o), kinds=incidents.KINDS,
                           collecting=collecting if collecting and collecting.order_id == o.id else None,
                           wait_left=flow.absent_wait_left(o), max_tries=flow.MAX_CODE_TRIES,
                           trip=distance_km(o.seller.area_key, o.drop_area), map_url=map_url(o))


def map_url(o):
    """A Google Maps link for where the rider is going next. Before pickup: the grower's neighbourhood only (the
    rider calls via Greeni for the exact spot). After pickup: the buyer's street, the same text the rider
    already sees. The link opens the rider's own maps app; Greeni sends nothing to Google itself."""
    if o.status == 'rider':
        key, street = o.seller.area_key, ''
    elif o.status == 'picked':
        key, street = o.drop_area, (o.address_note or '').rsplit(' · ', 1)[0].strip()
    else:
        return None
    a = AREAS.get(key)
    if street:
        q = f'{street}, {area_name(key)}'
    elif a:
        q = f'{a[2]},{a[3]}'
    else:
        return None
    return 'https://www.google.com/maps/search/?api=1&query=' + quote_plus(q)


@bp.route('/earnings')
@rider_required
def earnings():
    """Swiggy/Uber-style earnings: pick a period, see where each delivery's money is, then the UPI transfers."""
    from ..models import PayoutBatch
    period = request.args.get('period')
    period = period if period in riders.PERIODS else 'week'
    now = utcnow()
    rows = riders.deliveries(current_user, period, now)
    days = riders.last_7_days(current_user, now)
    transfers = (PayoutBatch.query.filter_by(user_id=current_user.id).filter(PayoutBatch.status.in_(('sending', 'paid', 'failed')))
                 .order_by(PayoutBatch.id.desc()).limit(20).all())
    total = riders.lifetime(current_user)
    return render_template('rider/earnings.html', rows=rows, sums=riders.totals(rows), period=period,
                           periods=riders.PERIODS, days=days, top=max([p for _, p in days] + [1]),
                           transfers=transfers, total=total, perf=riders.performance(current_user, now),
                           kinds=incidents.KINDS)


@bp.route('/statement')
@rider_required
def statement():
    """A week's statement, Monday to Sunday India time, to keep or show a lender. ?week=YYYY-MM-DD picks the
    week holding that date; the default is this week."""
    from datetime import date
    now = utcnow()
    today = (now + riders.IST).date()
    try:
        day = date.fromisoformat(request.args.get('week') or '')
    except ValueError:
        day = today
    monday = riders.week_start(min(day, today))
    st = riders.statement(current_user, monday, now)
    prev = monday - timedelta(days=7)
    nxt = monday + timedelta(days=7)
    return render_template('rider/statement.html', st=st, kinds=incidents.KINDS, prev=prev,
                           next=nxt if nxt <= today else None, generated=now)


@bp.route('/upi', methods=['POST'])
@rider_required
def upi():
    """A rider adds the UPI ID their fees go to. Once set it is changed only through support, so someone
    who gets into the account can't redirect the money."""
    from ..services import audit
    from .seller import _names_match
    if (current_user.upi_id or '').strip():
        flash('To change your UPI ID, contact support.')
        return redirect(url_for('rider.earnings'))
    from ..services import upi as upi_ids
    from ..services.notify import notify
    upi_id = upi_ids.clean(request.form.get('upi_id'))
    upi_name = (request.form.get('upi_name') or '').strip()[:80]
    if not upi_id or not upi_name:
        flash('Enter your UPI ID (like name@okhdfcbank) and the name it shows.')
    elif not _names_match(upi_name, current_user.name):
        flash('The UPI name must match your profile name exactly, so payouts reach the right person.')
    else:
        current_user.upi_id, current_user.upi_name = upi_id, upi_name
        audit.log(current_user, 'rider_upi_set', current_user, after={'upi_id': upi_id, 'upi_name': upi_name})
        notify(current_user, f'Your Greeni payouts will now go to {upi_ids.masked(upi_id)}. If this was not you, '
                             f'contact support now.', '/ride/earnings', channels=('app', 'sms'))
        db.session.commit()
        flash('UPI ID saved. Your fees will go there.')
    return redirect(url_for('rider.earnings'))
