"""Admin: approve riders, watch orders, decide complaints, ban, change fees."""
from datetime import timedelta

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import func

from ..models import Complaint, Event, Order, Payout, Rating, User, db, utcnow
from ..services import orders as flow
from ..services import settings as cfg
from .common import admin_required, to_float

bp = Blueprint('admin', __name__)


@bp.route('/')
@admin_required
def dashboard():
    today = utcnow() - timedelta(hours=24)
    sums = dict(db.session.query(Payout.kind, func.sum(Payout.amount_paise)).group_by(Payout.kind).all())
    month = utcnow() - timedelta(days=30)
    # Blueprint: more than 2 refunds a month flags a buyer for review
    flagged = db.session.query(Complaint.buyer_id, func.count(Complaint.id)).filter(
        Complaint.status == 'refunded', Complaint.created_at > month).group_by(Complaint.buyer_id) \
        .having(func.count(Complaint.id) > 2).all()
    low = []
    for u in User.query.filter_by(seller_status='active').all():
        avg, n = u.rating('seller')
        if avg is not None and n >= 5 and avg < 3.5:
            low.append((u, avg, n))
    return render_template(
        'admin/dashboard.html',
        stats={
            'Orders in 24 h': Order.query.filter(Order.paid_at > today).count(),
            'Active now': Order.query.filter(Order.status.in_(flow.ACTIVE)).count(),
            'Completed': Order.query.filter_by(status='settled').count(),
            'Cancelled': Order.query.filter_by(status='cancelled').count(),
        },
        sums=sums,
        pending_riders=User.query.filter_by(rider_status='pending').all(),
        complaints=Complaint.query.filter_by(status='open').all(),
        flagged=[(db.session.get(User, uid), n) for uid, n in flagged],
        low=low,
        recent=Order.query.filter(Order.status != 'pending_payment').order_by(Order.id.desc()).limit(15).all())


@bp.route('/users')
@admin_required
def users():
    q = (request.args.get('q') or '').strip()
    rows = User.query
    if q:
        rows = rows.filter((User.phone.contains(q)) | (User.name.ilike(f'%{q}%')))
    return render_template('admin/users.html', users=rows.order_by(User.id.desc()).limit(100).all(), q=q)


@bp.route('/user/<int:user_id>', methods=['POST'])
@admin_required
def user_action(user_id):
    u = db.session.get(User, user_id) or abort(404)
    action = request.form.get('action')
    if u.id == current_user.id and action in ('ban',):
        flash("You can't ban yourself.")
    elif action == 'approve_rider':
        u.rider_status = 'approved'
    elif action == 'suspend_rider':
        u.rider_status, u.rider_online = 'suspended', False
    elif action == 'suspend_seller':
        u.seller_status = 'suspended'
    elif action == 'restore_seller':
        u.seller_status = 'active'
    elif action == 'home_checked':
        u.home_checked = True
    elif action == 'ban':
        u.is_banned, u.seller_status, u.rider_online = True, 'suspended', False
    elif action == 'unban':
        u.is_banned = False
    db.session.commit()
    flash(f'{u.display_name}: {action.replace("_", " ")} done.')
    return redirect(request.referrer or url_for('admin.users'))


@bp.route('/orders')
@admin_required
def orders():
    status = request.args.get('status')
    q = Order.query.filter(Order.status != 'pending_payment')
    if status:
        q = q.filter_by(status=status)
    return render_template('admin/orders.html', orders=q.order_by(Order.id.desc()).limit(100).all(), status=status)


@bp.route('/order/<int:order_id>', methods=['GET', 'POST'])
@admin_required
def order(order_id):
    o = db.session.get(Order, order_id) or abort(404)
    if request.method == 'POST':
        try:
            if request.form.get('action') == 'cancel':
                flow.cancel(o, current_user, 'Cancelled by admin')
            elif request.form.get('action') == 'resolve':
                c = db.session.get(Complaint, int(request.form['complaint_id']))
                if not c or c.order_id != o.id:
                    abort(404)
                flow.resolve(c, current_user, round(to_float(request.form.get('refund'), 0) * 100))
        except flow.FlowError as e:
            flash(str(e))
        return redirect(url_for('admin.order', order_id=o.id))
    ratings = Rating.query.filter_by(order_id=o.id).all()
    payouts = Payout.query.filter_by(order_id=o.id).all()
    return render_template('admin/order.html', o=o, ratings=ratings, payouts=payouts,
                           goods_left=flow.goods_left(o))


@bp.route('/settings', methods=['GET', 'POST'])
@admin_required
def settings():
    labels = {
        'commission_pct': ('Our commission', '%'), 'delivery_fee': ('Delivery fee, to the rider', '₹'),
        'min_order': ('Minimum order', '₹'), 'radius_km': ('Delivery radius', 'km'),
        'accept_minutes': ('Seller must accept within', 'min'),
        'ready_minutes': ('Buyer may cancel if not packed after', 'min'),
        'rider_minutes': ('Cancel if no rider after', 'min'),
        'complaint_hours': ('Check window after delivery', 'hours'),
        'gateway_pct': ('Payment gateway fee', '%'), 'auto_refund_limit': ('Auto-refund first complaints up to', '₹'),
    }
    if request.method == 'POST':
        for key in labels:
            v = to_float(request.form.get(key))
            if v is not None and 0 <= v <= 10000:
                cfg.put(key, int(v))
        db.session.add(Event(actor_id=current_user.id, text='Settings changed'))
        db.session.commit()
        flash('Saved. New orders use these values.')
        return redirect(url_for('admin.settings'))
    return render_template('admin/settings.html', values=cfg.all_settings(), labels=labels)
