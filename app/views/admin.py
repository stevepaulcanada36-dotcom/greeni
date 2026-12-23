"""Admin: approve riders, watch orders, decide complaints, ban, change fees."""
from datetime import timedelta

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import func, update

from ..models import AdminLog, Approval, Complaint, DeliveryIncident, Event, Listing, Order, OrderItem, Payout, Post, Rating, User, db, utcnow
from ..services.money import rupees
from ..areas import area_name
from ..services import audit, incidents, jobs, monitor
from ..services import riders as rider_shifts
from ..services import orders as flow
from ..services import settings as cfg
from ..services.notify import notify
from .common import needs, to_float

bp = Blueprint('admin', __name__)


@bp.route('/')
@needs('view_admin')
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
        pending_sellers=User.query.filter_by(seller_status='pending').count(),
        approvals_waiting=Approval.query.filter_by(status='pending').count(),
        complaints=Complaint.query.filter_by(status='open').all(),
        flagged=[(db.session.get(User, uid), n) for uid, n in flagged],
        low=low,
        sweeps=jobs.last_runs(),
        problems=monitor.problems(),
        scheduled=scheduled,
        scheduler_late=bool(scheduled and scheduled.started_at < utcnow() - timedelta(minutes=20)),
        scheduler_on=bool(current_app.config['SWEEP_TOKEN']),
        recent=Order.query.filter(Order.status != 'pending_payment').order_by(Order.id.desc()).limit(15).all())


@bp.route('/users')
@needs('view_admin')
def users():
    q = (request.args.get('q') or '').strip()
    rows = User.query
    if q:
        rows = rows.filter((User.phone.contains(q)) | (User.email.contains(q.lower())) | (User.name.ilike(f'%{q}%')))
    return render_template('admin/users.html', users=rows.order_by(User.id.desc()).limit(100).all(), q=q)


@bp.route('/user/<int:user_id>', methods=['POST'])
@needs('view_admin')
def user_action(user_id):
    u = db.session.get(User, user_id) or abort(404)
    action = request.form.get('action', '')
    reason = (request.form.get('reason') or '').strip()[:200]
    need = {'approve_rider': 'approve_people', 'reject_rider': 'approve_people', 'approve_seller': 'approve_people',
            'reject_seller': 'approve_people', 'reverify_seller': 'approve_people', 'home_checked': 'approve_people',
            'suspend_rider': 'suspend_people', 'suspend_seller': 'suspend_people', 'restore_seller': 'suspend_people',
            'restore_rider': 'suspend_people', 'remove_strike': 'suspend_people', 'ban': 'ban_users', 'unban': 'ban_users'}.get(action)
    if need is None:
        abort(400)
    if not current_user.can(need):
        abort(403)
    fields = ('seller_status', 'rider_status', 'is_banned', 'home_checked', 'rider_online', 'rider_strikes')
    before = {k: getattr(u, k) for k in fields}
    now = utcnow()
    if u.id == current_user.id and action in ('ban', 'suspend_seller', 'suspend_rider'):
        flash("You can't do that to yourself.")
        return redirect(request.referrer or url_for('admin.users'))
    if action in ('reject_seller', 'reject_rider', 'suspend_seller', 'suspend_rider', 'ban', 'reverify_seller', 'remove_strike') and not reason:
        flash('Give a reason. The person is told it, and it is kept in the log.')
        return redirect(request.referrer or url_for('admin.people'))
    if action == 'approve_rider':
        checks = {k: request.form.get(k) == 'yes' for k in ('id_checked', 'licence_checked', 'trained')}
        if not all(checks.values()):
            flash('Tick all three: ID checked, licence checked and training done.')
            return redirect(request.referrer or url_for('admin.people'))
        u.rider_status = 'approved'
        u.rider_id_checked = u.rider_licence_checked = u.rider_trained = True
        u.rider_reviewed_by, u.rider_reviewed_at, u.rider_review_note = current_user.id, now, reason or None
        notify(u, 'You are approved as a Greeni rider. Go online to see jobs near you.', '/ride/')
    elif action == 'reject_rider':
        u.rider_status = 'none'
        u.rider_reviewed_by, u.rider_reviewed_at, u.rider_review_note = current_user.id, now, reason
        notify(u, f'Your rider application was not approved: {reason}', '/ride/start')
    elif action == 'approve_seller':
        if u.seller_status != 'pending':
            flash('Only a pending application can be approved.')
            return redirect(request.referrer or url_for('admin.people'))
        u.seller_status, u.verified_name = 'active', u.name
        u.seller_reviewed_by, u.seller_reviewed_at, u.seller_review_note = current_user.id, now, reason or None
        notify(u, 'Your garden is approved. You can list flowers now.', '/sell/')
    elif action == 'reject_seller':
        u.seller_status = 'rejected'
        u.seller_reviewed_by, u.seller_reviewed_at, u.seller_review_note = current_user.id, now, reason
        notify(u, f'Your seller application was not approved: {reason}', '/sell/start')
    elif action == 'reverify_seller':
        u.seller_status = 'pending'
        u.seller_review_note = reason
        notify(u, f'Please confirm your seller details again: {reason}', '/sell/start')
    elif action == 'suspend_rider':
        u.rider_status, u.rider_review_note = 'suspended', reason
        rider_shifts.set_online(u, False)
    elif action == 'restore_rider':
        u.rider_status = 'approved'
        notify(u, 'Your rider account is active again. Go online to see jobs near you.', '/ride/')
    elif action == 'remove_strike':
        u.rider_strikes = max(0, (u.rider_strikes or 0) - 1)
        notify(u, f'One strike was removed after your appeal: {reason}', '/ride/earnings')
    elif action == 'suspend_seller':
        u.seller_status, u.seller_review_note = 'suspended', reason
    elif action == 'restore_seller':
        u.seller_status = 'active'
    elif action == 'home_checked':
        u.home_checked = True
    elif action == 'ban':
        u.is_banned = True
        rider_shifts.set_online(u, False)
        if u.seller_status == 'active':
            u.seller_status = 'suspended'
    elif action == 'unban':
        u.is_banned = False
    audit.log(current_user, action, u, before, {k: getattr(u, k) for k in fields}, reason)
    db.session.commit()
    flash(f'{u.display_name}: {action.replace("_", " ")} done.')
    return redirect(request.referrer or url_for('admin.users'))


@bp.route('/people')
@needs('view_admin')
def people():
    """Applications waiting for a decision."""
    from ..models import GardenPhoto
    sellers = User.query.filter_by(seller_status='pending').order_by(User.applied_at).all()
    photos_by = {u.id: GardenPhoto.query.filter_by(user_id=u.id).all() for u in sellers}
    riders = User.query.filter_by(rider_status='pending').order_by(User.id).all()
    return render_template('admin/people.html', sellers=sellers, photos_by=photos_by, riders=riders)


@bp.route('/orders')
@needs('view_admin')
def orders():
    status = request.args.get('status')
    q = Order.query.filter(Order.status != 'pending_payment')
    if status:
        q = q.filter_by(status=status)
    return render_template('admin/orders.html', orders=q.order_by(Order.id.desc()).limit(100).all(), status=status)


@bp.route('/order/<int:order_id>', methods=['GET', 'POST'])
@needs('view_admin')
def order(order_id):
    o = db.session.get(Order, order_id) or abort(404)
    if request.method == 'POST':
        action = request.form.get('action')
        try:
            if action == 'cancel':
                if not current_user.can('cancel_orders'):
                    abort(403)
                reason = (request.form.get('reason') or 'Cancelled by Greeni support').strip()[:120]
                before = o.status
                flow.cancel(o, current_user, reason)
                audit.log(current_user, 'cancel_order', o, {'status': before}, {'status': o.status}, reason)
                db.session.commit()
            elif action == 'incident':
                if not current_user.can('resolve_complaints'):
                    abort(403)
                inc = incidents.open_for(o)
                if inc is None or inc.status != 'open':
                    raise flow.FlowError('No open delivery problem on this order.')
                how, note = request.form.get('resolution'), request.form.get('note')
                at_fault = request.form.get('rider_at_fault') == '1'
                limit = cfg.get('dual_approval_rupees') * 100
                if how == 'refund' and o.refundable_paise > limit and audit.approvers_exist(current_user):
                    if not current_user.can('refunds'):
                        abort(403)
                    if not note or len(note.strip()) < 5:
                        raise flow.FlowError('Write what you checked or agreed.')
                    audit.request('incident_refund', {'incident_id': inc.id, 'order_id': o.id, 'note': note.strip()[:300],
                                                      'rider_at_fault': at_fault, 'amount_paise': o.refundable_paise},
                                  f'Refund lost order {o.code} in full ({rupees(o.refundable_paise)})', current_user)
                    db.session.commit()
                    flash(f'Refunds above {rupees(limit)} need a second person. Sent for approval.')
                else:
                    rider = db.session.get(User, request.form.get('new_rider', type=int) or 0)
                    incidents.resolve(inc, current_user, how, note, new_rider=rider,
                                      new_address=request.form.get('new_address'), rider_at_fault=at_fault)
                    audit.log(current_user, 'delivery_incident', inc, None,
                              {'resolution': how, 'new_rider': rider.id if rider else None, 'rider_at_fault': at_fault}, note)
                    db.session.commit()
            elif action == 'resolve':
                if not current_user.can('resolve_complaints'):
                    abort(403)
                c = db.session.get(Complaint, request.form.get('complaint_id', type=int) or 0)
                if not c or c.order_id != o.id:
                    abort(404)
                amount = round(to_float(request.form.get('refund'), 0) * 100)
                limit = cfg.get('dual_approval_rupees') * 100
                if amount > limit and audit.approvers_exist(current_user):
                    if Approval.query.filter_by(kind='refund', status='pending').filter(
                            Approval.payload.contains(f'"complaint_id": {c.id},')).first():
                        flash('A refund for this complaint is already waiting for approval.')
                    else:
                        audit.request('refund', {'complaint_id': c.id, 'order_id': o.id, 'amount_paise': amount},
                                      f'Refund {rupees(amount)} on {o.code}', current_user)
                        db.session.commit()
                        flash(f'Refunds above {rupees(limit)} need a second person. Sent for approval.')
                else:
                    flow.resolve(c, current_user, amount)
                    audit.log(current_user, 'resolve_complaint', c, None, {'refund_paise': amount},
                              None if amount <= limit else 'single admin: no one else to approve')
                    db.session.commit()
        except flow.FlowError as e:
            db.session.rollback()
            flash(str(e))
        return redirect(url_for('admin.order', order_id=o.id))
    ratings = Rating.query.filter_by(order_id=o.id).all()
    payouts = Payout.query.filter_by(order_id=o.id).all()
    return render_template('admin/order.html', o=o, ratings=ratings, payouts=payouts,
                           goods_left=flow.goods_left(o), incident=incidents.open_for(o),
                           incidents_all=DeliveryIncident.query.filter_by(order_id=o.id).order_by(DeliveryIncident.id).all(),
                           kinds=incidents.KINDS, free_riders=incidents.staff_riders() if o.status == 'incident' else [])


@bp.route('/settings', methods=['GET', 'POST'])
@needs('settings')
def settings():
    labels = {
        'commission_pct': ('Our commission', '%'), 'delivery_fee': ('Delivery fee, to the rider', '₹'),
        'delivery_per_km': ('Extra delivery fee per km after 2 km (0 = flat)', '₹'),
        'sell_veg': ('Sell vegetables (1 = on; needs FSSAI_LICENCE set on the server)', ''),
        'sell_fruit': ('Sell fruit (1 = on; needs FSSAI_LICENCE set on the server)', ''),
        'sub_cutoff_hour': ('Daily flowers: make tomorrow\'s orders at (hour, India time)', 'h'),
        'window_capacity': ('Orders per area in each delivery window (new windows)', ''),
        'evening_hour': ('Growers\' evening price drops start at (hour, India time)', 'h'),
        'min_order': ('Minimum order', '₹'), 'radius_km': ('Delivery radius', 'km'),
        'pay_minutes': ('Unpaid orders cancelled (and stock freed) after', 'min'),
        'absent_wait_minutes': ('Rider waits at the door before marking the buyer absent', 'min'),
        'dual_approval_rupees': ('Refunds above this need a second admin', '₹'),
        'accept_minutes': ('Seller must accept within', 'min'),
        'ready_minutes': ('Buyer may cancel if not packed after', 'min'),
        'rider_minutes': ('Cancel if no rider after', 'min'),
        'complaint_hours': ('Check window after delivery', 'hours'),
        'gateway_pct': ('Payment gateway fee', '%'), 'auto_refund_limit': ('Auto-refund first complaints up to', '₹'),
    }
    if request.method == 'POST':
        values, errors = {}, []
        for key in labels:
            raw = request.form.get(key)
            if raw in (None, ''):
                continue
            v, err = cfg.validate(key, raw)
            if err:
                errors.append(f'{labels[key][0]} {err}.')
            else:
                values[key] = v
        if errors:
            for e in errors:
                flash(e)
            return render_template('admin/settings.html', values={**cfg.all_settings(), **request.form.to_dict()},
                                   labels=labels, rules=cfg.RULES), 400
        current = cfg.all_settings()
        changes = {k: v for k, v in values.items() if current.get(k) != v}
        money = {k: v for k, v in changes.items() if k in cfg.MONEY_KEYS}
        now = {k: v for k, v in changes.items() if k not in cfg.MONEY_KEYS}
        if money and audit.approvers_exist(current_user):
            audit.request('settings', money, 'Change ' + ', '.join(f'{labels[k][0]}: {current[k]} to {v}'
                                                                    for k, v in money.items()), current_user)
            flash('Money settings need a second person. Sent for approval; the other changes are saved.')
        else:
            now.update(money)
        for key, v in now.items():
            cfg.put(key, v)
        if now:
            audit.log(current_user, 'settings', None, {k: current[k] for k in now}, now)
            db.session.add(Event(actor_id=current_user.id, text='Settings changed'))
        db.session.commit()
        if now:
            flash('Saved. New orders use these values.')
        return redirect(url_for('admin.settings'))
    return render_template('admin/settings.html', values=cfg.all_settings(), labels=labels, rules=cfg.RULES)


@bp.route('/insights')
@needs('view_admin')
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
@needs('moderate_posts')
def moderation():
    if request.method == 'POST':
        row = db.session.get(Post, int(request.form.get('id', 0))) or abort(404)
        row.hidden = not row.hidden
        db.session.commit()
        return redirect(url_for('admin.moderation'))
    return render_template('admin/moderation.html',
                           posts=Post.query.order_by(Post.id.desc()).limit(30).all())


@bp.route('/promos', methods=['GET', 'POST'])
@needs('promos')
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


@bp.route('/approvals', methods=['GET', 'POST'])
@needs('view_admin')
def approvals():
    if request.method == 'POST':
        a = db.session.get(Approval, int(request.form.get('id', 0))) or abort(404)
        approve = request.form.get('decision') == 'approve'
        try:
            audit.decide(a, current_user, approve, request.form.get('note'))
            if approve:
                _carry_out(a)
            db.session.commit()
            flash('Approved and done.' if approve else 'Rejected.')
        except (audit.ApprovalError, flow.FlowError) as e:
            db.session.rollback()
            flash(str(e))
        return redirect(url_for('admin.approvals'))
    pending = Approval.query.filter_by(status='pending').order_by(Approval.id).all()
    done = Approval.query.filter(Approval.status != 'pending').order_by(Approval.id.desc()).limit(30).all()
    return render_template('admin/approvals.html', pending=pending, done=done)


def _carry_out(a):
    data = audit.payload(a)
    if a.kind == 'refund':
        c = db.session.get(Complaint, data['complaint_id'])
        flow.resolve(c, a.requester, data['amount_paise'])
    elif a.kind == 'incident_refund':
        incidents.resolve(db.session.get(DeliveryIncident, data['incident_id']), a.requester, 'refund', data['note'],
                          rider_at_fault=data['rider_at_fault'])
    elif a.kind == 'settings':
        before = cfg.all_settings()
        for key, v in data.items():
            cfg.put(key, v)
        audit.log(current_user, 'settings', None, {k: before[k] for k in data}, data, f'approved request #{a.id}')


@bp.route('/windows', methods=['GET', 'POST'])
@needs('view_admin')
def delivery_windows():
    from ..models import DeliveryWindow
    from ..services import windows
    if request.method == 'POST':
        if not current_user.can('delivery_windows'):
            abort(403)
        w = db.session.get(DeliveryWindow, request.form.get('id', type=int) or 0) or abort(404)
        before = {'capacity': w.capacity, 'active': w.active}
        try:
            windows.set_capacity(w, request.form.get('capacity', type=int) or 0, request.form.get('active') == '1')
            audit.log(current_user, 'delivery_window', w, before, {'capacity': w.capacity, 'active': w.active})
            db.session.commit()
            flash('Window updated.')
        except ValueError as e:
            db.session.rollback()
            flash(str(e))
        return redirect(url_for('admin.delivery_windows'))
    return render_template('admin/windows.html', rows=windows.upcoming(), labels=windows.WINDOWS)


@bp.route('/log')
@needs('view_admin')
def admin_log():
    rows = AdminLog.query.order_by(AdminLog.id.desc()).limit(200).all()
    return render_template('admin/log.html', rows=rows)


@bp.route('/staff', methods=['GET', 'POST'])
@needs('staff')
def staff():
    from ..permissions import PERMISSIONS, ROLE_LABEL, ROLES
    from ..services import otp
    if request.method == 'POST':
        from ..services import mailer
        who = request.form.get('phone')
        phone, email = otp.normalise(who), mailer.normalise(who)
        role = request.form.get('role')
        u = (User.query.filter_by(phone=phone).first() if phone else
             User.query.filter_by(email=email).first() if email else None)
        if u is None:
            flash('No one with that phone or email. They sign in once first.')
        elif u.id == current_user.id:
            flash("You can't change your own role.")
        elif role != 'none' and phone and u.phone_unchecked:
            flash('That number was never checked, so it may not be theirs. Use the email address they sign in with.')
        elif role not in ROLES + ('none',):
            abort(400)
        else:
            before = {'is_admin': u.is_admin, 'staff_role': u.staff_role}
            u.is_admin, u.staff_role = (role != 'none'), (None if role == 'none' else role)
            audit.log(current_user, 'staff_role', u, before, {'is_admin': u.is_admin, 'staff_role': u.staff_role})
            db.session.commit()
            flash(f'{u.display_name}: {ROLE_LABEL.get(role, "no staff access")}.')
        return redirect(url_for('admin.staff'))
    return render_template('admin/staff.html', staff=User.query.filter_by(is_admin=True).all(),
                           perms=PERMISSIONS, roles=ROLES, labels=ROLE_LABEL)


@bp.route('/money', methods=['GET', 'POST'])
@needs('view_admin')
def money():
    from datetime import date as _date
    from ..models import Refund
    from ..services import reconcile, refunds
    if request.method == 'POST':
        action = request.form.get('action')
        try:
            if action in ('start_payout', 'batch_paid', 'batch_failed', 'batch_cancel'):
                if not current_user.can('payouts'):
                    abort(403)
                if action == 'start_payout':
                    b = reconcile.start_batch(request.form.getlist('payout'), current_user)
                    flash(f'Send {rupees(b.amount_paise)} to {b.upi_id} now, then record the reference below.')
                else:
                    from ..models import PayoutBatch
                    b = db.session.get(PayoutBatch, int(request.form.get('batch', 0))) or abort(404)
                    if action == 'batch_paid':
                        reconcile.confirm_batch(b, current_user, request.form.get('reference'),
                                                round(to_float(request.form.get('sent'), 0) * 100))
                        flash('Payout recorded.')
                    else:
                        reconcile.fail_batch(b, current_user, request.form.get('note'), sent=action == 'batch_failed')
                        flash('Kept reserved: check the bank, then record it as paid or not sent.'
                              if action == 'batch_failed' else 'The payouts are owed again.')
            elif action == 'resolve_exception':
                if not current_user.can('refunds'):
                    abort(403)
                from ..models import PaymentException
                ex = db.session.get(PaymentException, int(request.form.get('exception', 0))) or abort(404)
                note = (request.form.get('resolution') or '').strip()
                if len(note) < 6:
                    raise reconcile.ReconcileError('Say what was done (for example the manual refund reference).')
                if db.session.execute(update(PaymentException).where(
                        PaymentException.id == ex.id, PaymentException.status == 'open').values(
                        status='resolved', resolved_by=current_user.id, resolution=note[:300],
                        resolved_at=utcnow())).rowcount != 1:
                    raise reconcile.ReconcileError('Someone already resolved this.')
                audit.log(current_user, 'payment_exception', ex, None, {'resolution': note})
            elif action in ('retry_refund', 'refund_by_hand'):
                if not current_user.can('refunds'):
                    abort(403)
                r = db.session.get(Refund, int(request.form.get('refund', 0))) or abort(404)
                if action == 'retry_refund':
                    refunds.retry(r, current_user)
                    audit.log(current_user, 'refund_retry', r)
                else:
                    ref = (request.form.get('reference') or '').strip()
                    if len(ref) < 6:
                        raise reconcile.ReconcileError('Enter the reference of the refund you made by hand.')
                    refunds.mark_done_by_hand(r, current_user, ref)
                    audit.log(current_user, 'refund_by_hand', r, None, {'reference': ref})
            db.session.commit()
        except reconcile.ReconcileError as e:
            db.session.rollback()
            flash(str(e))
        return redirect(url_for('admin.money', day=request.args.get('day')))
    try:
        day = _date.fromisoformat(request.args['day']) if request.args.get('day') else (utcnow() + reconcile.IST).date()
    except ValueError:
        day = (utcnow() + reconcile.IST).date()
    if request.args.get('csv'):
        from flask import Response
        return Response(reconcile.csv_for(day), mimetype='text/csv',
                        headers={'Content-Disposition': f'attachment; filename=greeni-money-{day}.csv'})
    open_refunds = Refund.query.filter(Refund.status.in_(('pending', 'sending', 'failed'))).order_by(Refund.id).all()
    from ..models import PaymentException
    exceptions = PaymentException.query.filter_by(status='open').order_by(PaymentException.id).all()
    return render_template('admin/money.html', owed=reconcile.owed(), refunds=open_refunds, exceptions=exceptions,
                           sending=reconcile.sending(),
                           gaps=reconcile.fee_gaps(), day=day, totals=reconcile.daily(day),
                           paid=Payout.query.filter_by(status='paid').order_by(Payout.paid_at.desc()).limit(20).all())


@bp.route('/tickets')
@needs('support_tickets')
def tickets():
    from ..models import Ticket
    show = request.args.get('show', 'open')
    q = Ticket.query
    q = q.filter(Ticket.status == 'resolved') if show == 'resolved' else q.filter(Ticket.status != 'resolved')
    rows = q.order_by(Ticket.escalated.desc(), Ticket.ack_due).limit(200).all()
    return render_template('admin/tickets.html', rows=rows, show=show, now=utcnow())


@bp.route('/ticket/<int:ticket_id>', methods=['GET', 'POST'])
@needs('support_tickets')
def ticket(ticket_id):
    from ..models import Ticket
    from ..services import support
    t = db.session.get(Ticket, ticket_id) or abort(404)
    if request.method == 'POST':
        action = request.form.get('action')
        try:
            if action == 'reply':
                support.reply(t, current_user, request.form.get('body'), internal=request.form.get('internal') == 'yes')
            elif action == 'acknowledge':
                support.acknowledge(t, current_user)
            elif action == 'resolve':
                support.resolve(t, current_user, request.form.get('resolution'))
                audit.log(current_user, 'resolve_ticket', t, None, {'resolution': t.resolution})
            db.session.commit()
        except support.SupportError as e:
            db.session.rollback()
            flash(str(e))
        return redirect(url_for('admin.ticket', ticket_id=t.id))
    return render_template('admin/ticket.html', tk=t, now=utcnow())
