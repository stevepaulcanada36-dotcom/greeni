"""Rider side: apply, go online, take a job, weigh at pickup, deliver with the code."""
from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import func

from ..areas import distance_km
from ..models import Order, Payout, Rating, db, utcnow
from ..services import incidents
from ..services import orders as flow
from ..services import photos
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
    """The rider's dashboard: the delivery in hand first, then jobs near them, then today's earnings."""
    from datetime import datetime, timedelta
    from ..models import india_today
    current = flow.rider_busy(current_user)
    collecting = incidents.handover_for(current_user)
    radius = cfg.get('radius_km')
    jobs = []
    start = datetime.combine(india_today(), datetime.min.time()) - timedelta(hours=5, minutes=30)
    done_today = Order.query.filter(Order.rider_id == current_user.id, Order.delivered_at >= start).all()
    earned_today = sum(o.delivery_fee_paise or 0 for o in done_today)
    if current_user.rider_online and not current and not collecting:
        for o in Order.query.filter(Order.status == 'ready', Order.ready_at <= utcnow()).order_by(Order.ready_at).all():
            if current_user.id in (o.buyer_id, o.seller_id):
                continue
            to_pickup = distance_km(current_user.area_key, o.seller.area_key)
            trip = distance_km(o.seller.area_key, o.drop_area)
            if to_pickup is not None and to_pickup <= radius:
                jobs.append((o, to_pickup, trip))
        jobs.sort(key=lambda j: j[1])
    return render_template('rider/jobs.html', jobs=jobs, current=current, collecting=collecting,
                           done_today=len(done_today), earned_today=earned_today,
                           rating=current_user.rating('rider'))


@bp.route('/online', methods=['POST'])
@rider_required
def online():
    current_user.rider_online = not current_user.rider_online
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
    rated =Rating.query.filter_by(order_id=o.id, from_id=current_user.id).first() is not None
    return render_template('rider/job.html', o=o, rated=rated, fee=o.delivery_fee_paise,
                           incident=incidents.open_for(o), kinds=incidents.KINDS,
                           collecting=collecting if collecting and collecting.order_id == o.id else None,
                           wait_left=flow.absent_wait_left(o), max_tries=flow.MAX_CODE_TRIES,
                           trip=distance_km(o.seller.area_key, o.drop_area))


@bp.route('/earnings')
@rider_required
def earnings():
    rows = Payout.query.filter_by(user_id=current_user.id, kind='rider').order_by(Payout.id.desc()).limit(50).all()
    total = db.session.query(func.coalesce(func.sum(Payout.amount_paise), 0)).filter_by(
        user_id=current_user.id, kind='rider').scalar()
    return render_template('rider/earnings.html', rows=rows, total=total, rating=current_user.rating('rider'))
