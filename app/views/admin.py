"""Admin: approve riders, watch orders, decide complaints, ban, change fees."""
from datetime import timedelta

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import func

from ..models import Complaint, Event, Listing, Order, OrderItem, Payout, Post, Rating, User, db, utcnow
from ..areas import area_name
from ..services import jobs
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
    scheduled = jobs.last_scheduled()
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
        sweeps=jobs.last_runs(),
        scheduled=scheduled,
        scheduler_late=bool(scheduled and scheduled.started_at < utcnow() - timedelta(minutes=20)),
        scheduler_on=bool(current_app.config['SWEEP_TOKEN']),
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
            db.session.rollback()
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
        'delivery_per_km': ('Extra delivery fee per km after 2 km (0 = flat)', '₹'),
        'sell_veg': ('Sell vegetables (1 = on, only after FSSAI registration)', ''),
        'sell_fruit': ('Sell fruit (1 = on, only after FSSAI registration)', ''),
        'sub_cutoff_hour': ('Daily flowers: make tomorrow\'s orders at (hour, India time)', 'h'),
        'min_order': ('Minimum order', '₹'), 'radius_km': ('Delivery radius', 'km'),
        'pay_minutes': ('Unpaid orders cancelled (and stock freed) after', 'min'),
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


@bp.route('/insights')
@admin_required
def insights():
    """Store-intelligence style metrics (after the Instamart Power BI dashboard):
    sales, order value, cancellations, categories against ratings, growers and areas."""
    days = int(request.args.get('days', 30)) if request.args.get('days', '30').isdigit() else 30
    since = utcnow() - timedelta(days=days)
    paid = Order.query.filter(Order.paid_at.isnot(None), Order.paid_at > since).all()
    done = [o for o in paid if o.status == 'settled']
    cancelled = [o for o in paid if o.status == 'cancelled']
    goods = lambda o: (o.final_subtotal_paise if o.final_subtotal_paise is not None else o.subtotal_paise)
    gmv = sum(goods(o) - sum(c.refund_paise for c in o.complaints) for o in done)
    kept = db.session.query(func.coalesce(func.sum(Payout.amount_paise), 0)).join(Order).filter(
        Payout.kind == 'platform', Order.paid_at > since).scalar()
    mins = [(o.delivered_at - o.paid_at).total_seconds() / 60 for o in done if o.delivered_at]
    # Orders per day
    per_day = {}
    for o in paid:
        k = (o.paid_at + timedelta(hours=5, minutes=30)).date()
        per_day.setdefault(k, [0, 0])
        per_day[k][0] += 1
        if o.status == 'cancelled':
            per_day[k][1] += 1
    start = (utcnow() + timedelta(hours=5, minutes=30)).date()
    series = [(start - timedelta(days=i), *per_day.get(start - timedelta(days=i), [0, 0])) for i in range(min(days, 14) - 1, -1, -1)]
    # Categories: sales against ratings of the growers who sell them
    cats = {}
    for o in done:
        r = Rating.query.filter_by(order_id=o.id, target_role='seller').first()
        for it in o.items:
            cat = it.listing.category if it.listing else 'other'
            c = cats.setdefault(cat, {'sales': 0, 'stars': [], 'orders': set()})
            c['sales'] += round(it.price_paise * (it.weighed_qty if it.weighed_qty is not None else it.qty))
            c['orders'].add(o.id)
            if r:
                c['stars'].append(r.stars)
    cat_rows = sorted(((k, v['sales'], len(v['orders']), round(sum(v['stars']) / len(v['stars']), 1) if v['stars'] else None)
                       for k, v in cats.items()), key=lambda x: -x[1])
    # Growers and areas
    growers, areas = {}, {}
    for o in paid:
        g = growers.setdefault(o.seller_id, {'u': o.seller, 'orders': 0, 'done': 0, 'sales': 0, 'cancel': 0})
        g['orders'] += 1
        a = areas.setdefault(o.drop_area, {'orders': 0, 'sales': 0})
        a['orders'] += 1
        if o.status == 'settled':
            g['done'] += 1
            g['sales'] += goods(o)
            a['sales'] += goods(o)
        if o.status == 'cancelled':
            g['cancel'] += 1
    top_items = db.session.query(OrderItem.item, func.count(OrderItem.id)).join(Order).filter(
        Order.paid_at > since, Order.status == 'settled').group_by(OrderItem.item).order_by(func.count(OrderItem.id).desc()).limit(8).all()
    return render_template('admin/insights.html', days=days, n_paid=len(paid), n_done=len(done),
                           gmv=gmv, kept=kept, aov=(gmv // len(done)) if done else 0,
                           cancel_rate=round(100 * len(cancelled) / len(paid)) if paid else 0,
                           avg_min=round(sum(mins) / len(mins)) if mins else None, series=series,
                           peak=max([s[1] for s in series] + [1]), cat_rows=cat_rows,
                           growers=sorted(growers.values(), key=lambda g: -g['sales'])[:10],
                           areas=sorted(((area_name(k), v) for k, v in areas.items()), key=lambda x: -x[1]['orders']),
                           top_items=top_items, live=Listing.query.filter(Listing.in_stock.is_(True)).count())


@bp.route('/moderation', methods=['GET', 'POST'])
@admin_required
def moderation():
    if request.method == 'POST':
        row = db.session.get(Post, int(request.form.get('id', 0))) or abort(404)
        row.hidden = not row.hidden
        db.session.commit()
        return redirect(url_for('admin.moderation'))
    return render_template('admin/moderation.html',
                           posts=Post.query.order_by(Post.id.desc()).limit(30).all())


@bp.route('/promos', methods=['GET', 'POST'])
@admin_required
def promos():
    from datetime import date as _date
    from ..models import Promo
    if request.method == 'POST':
        f = request.form
        if f.get('toggle'):
            p = db.session.get(Promo, int(f['toggle'])) or abort(404)
            p.active = not p.active
        else:
            code = (f.get('code') or '').strip().upper()
            try:
                value, max_off, min_order, per_user = (int(f.get(k) or 0) for k in ('value', 'max_off', 'min_order', 'per_user'))
                expires = _date.fromisoformat(f['expires_on']) if f.get('expires_on') else None
            except ValueError:
                value = None
            if not code.isalnum() or len(code) > 20 or value is None or f.get('kind') not in ('pct', 'flat', 'delivery'):
                flash('Check the code (letters and numbers only) and the numbers.')
                return redirect(url_for('admin.promos'))
            if Promo.query.filter_by(code=code).first():
                flash('That code already exists.')
                return redirect(url_for('admin.promos'))
            if f['kind'] == 'pct' and not 0 < value <= 60:
                flash('Percent off must be between 1 and 60.')
                return redirect(url_for('admin.promos'))
            db.session.add(Promo(code=code, title=(f.get('title') or code)[:80], kind=f['kind'], value=value,
                                 max_off=max_off, min_order=min_order, per_user=max(per_user, 1),
                                 first_order_only=bool(f.get('first_order_only')), expires_on=expires))
        db.session.commit()
        return redirect(url_for('admin.promos'))
    rows = Promo.query.order_by(Promo.id.desc()).all()
    used = dict(db.session.query(Order.promo_code, func.count(Order.id)).filter(
        Order.promo_code.isnot(None), Order.status != 'cancelled', Order.paid_at.isnot(None)).group_by(Order.promo_code).all())
    cost = dict(db.session.query(Order.promo_code, func.sum(Order.discount_paise)).filter(
        Order.promo_code.isnot(None), Order.status != 'cancelled', Order.paid_at.isnot(None)).group_by(Order.promo_code).all())
    return render_template('admin/promos.html', rows=rows, used=used, cost=cost)
