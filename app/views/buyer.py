"""Buyer side: home feed, search, grower pages, cart with steppers, pay, track, complain, rate."""
from datetime import date

from flask import Blueprint, abort, flash, jsonify, redirect, render_template, request, session, url_for
from flask_login import current_user

from ..areas import distance_km
from ..models import Follow, Listing, Order, Post, Rating, Subscription, User, db
from ..services import money
from ..services import orders as flow
from ..services import photos
from ..services import settings as cfg
from ..services import strategies
from .common import get_order, needs_profile, to_float

bp = Blueprint('buyer', __name__)
from .. import catalog


def cats():
    return [('all', 'All')] + catalog.live_categories()


def eta_minutes(dist):
    """Rough estimate shown to buyers: packing, rider pickup, then the ride."""
    return 20 + round((dist or 0) * 4)


def _nearby_listings():
    radius = cfg.get('radius_km')
    rows = Listing.query.join(User, Listing.seller_id == User.id).filter(
        User.seller_status == 'active', User.is_banned.is_(False),
        Listing.in_stock.is_(True), Listing.qty_available > 0,
        Listing.seller_id != current_user.id).order_by(Listing.created_at.desc()).all()
    out = []
    for l in rows:
        d = distance_km(l.seller.area_key, current_user.area_key)
        if l.is_live and d is not None and d <= radius:
            out.append((l, d))
    return out


def _stores(items, following=()):
    """Growers as store cards: cover photo, item count, distance, ETA, badge."""
    stores = {}
    for l, d in items:
        s = stores.setdefault(l.seller_id, {'s': l.seller, 'cover': l.photo, 'n': 0, 'dist': d,
                                            'eta': eta_minutes(d), 'items': []})
        s['n'] += 1
        s['items'].append(l.item)
    out = list(stores.values())
    for s in out:
        s['rating'] = s['s'].rating('seller')
        s['badge'] = s['s'].seller_badge()
        s['followed'] = s['s'].id in following
    out.sort(key=lambda s: (not s['followed'], s['dist']))
    return out


# ---- cart helpers (session: {'seller_id': id, 'lines': {listing_id: qty}}) ----

def _cart():
    return session.get('cart') or {}


def _cart_lines():
    lines = []
    for lid, qty in (_cart().get('lines') or {}).items():
        l = db.session.get(Listing, int(lid))
        if l:
            lines.append((l, qty))
    return lines


def cart_info():
    """For the sticky cart bar and the ADD steppers on every buyer page."""
    lines = _cart_lines()
    total = sum(round(l.price_paise * q) for l, q in lines)
    return {'count': len(lines), 'total': total, 'total_text': money.rupees(total),
            'seller': lines[0][0].seller.display_name if lines else '',
            'qty': {l.id: q for l, q in lines}}


def step_for(listing):
    return 0.25 if listing.unit == 'kg' else 1


@bp.app_context_processor
def inject_cart():
    if current_user.is_authenticated and request.blueprint in ('buyer', 'social', 'auth'):
        return {'cart': cart_info()}
    return {'cart': {'count': 0, 'qty': {}}}


@bp.route('/cart/add', methods=['POST'])
@needs_profile
def cart_add():
    l = db.session.get(Listing, int(request.form.get('listing_id', 0))) or abort(404)
    wants_json = 'application/json' in request.headers.get('Accept', '')
    cart = _cart()
    if cart.get('lines') and cart.get('seller_id') != l.seller_id:
        if request.form.get('replace') != '1':
            other = db.session.get(User, cart['seller_id'])
            if wants_json:
                return jsonify(conflict=True, seller=other.display_name if other else 'another grower',
                               new_seller=l.seller.display_name)
            flash('Your cart had items from another grower, so it was emptied.')
        cart = {}
    lines = cart.setdefault('lines', {})
    key = str(l.id)
    current = lines.get(key, 0)
    step = step_for(l)
    op = request.form.get('op', 'inc')
    if op == 'inc':
        new = current + (1 if current == 0 else step)
    else:
        new = current - step
    if new > l.qty_available:
        new = l.qty_available
        msg = f'Only {l.qty_available:g} {l.unit} left'
    else:
        msg = None
    if not l.is_live or l.seller_id == current_user.id:
        new, msg = 0, 'Not available'
    if new <= 0:
        lines.pop(key, None)
    else:
        lines[key] = round(new, 2)
        cart['seller_id'] = l.seller_id
    session['cart'] = cart if lines else {}
    if wants_json:
        info = cart_info()
        return jsonify(ok=True, id=l.id, qty=lines.get(key, 0), unit=l.unit, msg=msg,
                       count=info['count'], total_text=info['total_text'], seller=info['seller'])
    if msg:
        flash(msg)
    return redirect(request.referrer or url_for('buyer.home'))


# ---- browsing ----

@bp.route('/')
@needs_profile
def home():
    cat = request.args.get('cat', 'all')
    flt = request.args.get('f', '')
    all_items = _nearby_listings()
    following = {f.seller_id for f in Follow.query.filter_by(follower_id=current_user.id)}
    items = [x for x in all_items if cat == 'all' or x[0].category == cat]
    # Quick filters, like the chips on delivery apps
    if flt == 'today':
        items = [x for x in items if x[0].harvest_date == date.today()]
    elif flt == 'near':
        items = [x for x in items if x[1] <= 2]
    elif flt == 'rated':
        items = [x for x in items if (x[0].seller.rating('seller')[0] or 0) >= 4]
    elif flt == 'following':
        items = [x for x in items if x[0].seller_id in following]
    elif flt in catalog.USE_LABEL:
        items = [x for x in items if flt in x[0].use_list]
    items.sort(key=lambda x: (x[1], -(x[0].harvest_date.toordinal() if x[0].harvest_date else 0)))
    stores = _stores(all_items, following)
    from .social import stories_for
    stories, _ = stories_for(current_user)
    subs = Subscription.query.filter_by(buyer_id=current_user.id, active=True).count()
    return render_template('buyer/home.html', items=items, cat=cat, cats=cats(), stores=stores, flt=flt,
                           stories=stories, soon=catalog.coming_soon(), uses=catalog.USES, subs=subs,
                           followed_stores=[s for s in stores if s['followed']], eta=eta_minutes,
                           free_note=cfg.get('min_order') * 100)


@bp.route('/search')
@needs_profile
def search():
    q = (request.args.get('q') or '').strip().lower()
    items = _nearby_listings()
    if q:
        items = [x for x in items if q in x[0].item.lower() or q in x[0].seller.display_name.lower()
                 or q in (x[0].note or '').lower()
                 or any(q in catalog.USE_LABEL[u].lower() for u in x[0].use_list)]
    else:
        items = []
    items.sort(key=lambda x: x[1])
    popular = sorted({l.item for l, _ in _nearby_listings()})[:10]
    return render_template('buyer/search.html', q=q, items=items, popular=popular, eta=eta_minutes)


@bp.route('/item/<int:listing_id>')
@needs_profile
def item(listing_id):
    l = db.session.get(Listing, listing_id) or abort(404)
    d = distance_km(l.seller.area_key, current_user.area_key)
    more = [x for x in Listing.query.filter(Listing.seller_id == l.seller_id, Listing.id != l.id) if x.is_live][:6]
    return render_template('buyer/item.html', l=l, dist=d, eta=eta_minutes(d), more=more)


@bp.route('/seller/<int:user_id>')
@needs_profile
def seller_page(user_id):
    s = db.session.get(User, user_id)
    if not s or not s.is_seller:
        abort(404)
    listings = [l for l in Listing.query.filter_by(seller_id=s.id).order_by(Listing.category, Listing.item) if l.is_live]
    groups = {}
    for l in listings:
        groups.setdefault(catalog.LABEL.get(l.category, 'Other'), []).append(l)
    reviews = Rating.query.filter_by(to_id=s.id, target_role='seller').order_by(Rating.id.desc()).limit(10).all()
    followed = Follow.query.filter_by(follower_id=current_user.id, seller_id=s.id).first() is not None
    followers = Follow.query.filter_by(seller_id=s.id).count()
    d = distance_km(s.area_key, current_user.area_key)
    posts = Post.query.filter_by(author_id=s.id, hidden=False).order_by(Post.id.desc()).limit(30).all()
    return render_template('buyer/seller.html', posts=posts, tab=request.args.get('tab', 'menu'), s=s, groups=groups, reviews=reviews, followed=followed,
                           followers=followers, dist=d, eta=eta_minutes(d), rating=s.rating('seller'),
                           sales=s.completed_sales())


@bp.route('/seller/<int:user_id>/follow', methods=['POST'])
@needs_profile
def follow(user_id):
    if user_id != current_user.id and db.session.get(User, user_id):
        f = Follow.query.filter_by(follower_id=current_user.id, seller_id=user_id).first()
        if f:
            db.session.delete(f)
        else:
            db.session.add(Follow(follower_id=current_user.id, seller_id=user_id))
        db.session.commit()
    return redirect(request.referrer or url_for('buyer.seller_page', user_id=user_id))


# ---- checkout ----

@bp.route('/cart', methods=['GET', 'POST'])
@needs_profile
def cart():
    lines = _cart_lines()
    if request.method == 'POST':
        try:
            order = flow.create(current_user, lines, request.form.get('slot'), current_user.area_key,
                                request.form.get('address_note'))
        except flow.FlowError as e:
            flash(str(e))
        else:
            session.pop('cart', None)
            return redirect(url_for('buyer.pay', order_id=order.id))
    subtotal = sum(round(l.price_paise * q) for l, q in lines)
    seller = lines[0][0].seller if lines else None
    d = distance_km(seller.area_key, current_user.area_key) if seller else None
    last = Order.query.filter(Order.buyer_id == current_user.id, Order.address_note != '') \
        .order_by(Order.id.desc()).first()
    return render_template('buyer/cart.html', lines=lines, subtotal=subtotal, seller=seller, dist=d,
                           eta=eta_minutes(d) if d is not None else None,
                           fee=cfg.get('delivery_fee') * 100, min_order=cfg.get('min_order') * 100,
                           last_address=last.address_note if last else '')


@bp.route('/pay/<int:order_id>', methods=['GET', 'POST'])
@needs_profile
def pay(order_id):
    order = get_order(order_id, 'buyer')
    if order.status != 'pending_payment':
        return redirect(url_for('buyer.order', order_id=order.id))
    if request.method == 'POST':
        try:
            flow.confirm_payment(order, current_user)
        except flow.FlowError as e:
            flash(str(e))
            flow.cancel(order, current_user, 'Item sold out')
        return redirect(url_for('buyer.order', order_id=order.id))
    return render_template('buyer/pay.html', o=order)


@bp.route('/orders')
@needs_profile
def orders():
    rows = Order.query.filter(Order.buyer_id == current_user.id, Order.status != 'pending_payment') \
        .order_by(Order.id.desc()).limit(50).all()
    active = [o for o in rows if o.status in flow.ACTIVE]
    return render_template('buyer/orders.html', orders=rows, active=active)


@bp.route('/order/<int:order_id>/again', methods=['POST'])
@needs_profile
def order_again(order_id):
    o = get_order(order_id, 'buyer')
    lines, missing = {}, []
    for it in o.items:
        if it.listing and it.listing.is_live:
            lines[str(it.listing_id)] = min(it.qty, it.listing.qty_available)
        else:
            missing.append(it.item)
    if lines:
        session['cart'] = {'seller_id': o.seller_id, 'lines': lines}
    if missing:
        flash('Sold out now: ' + ', '.join(missing))
    return redirect(url_for('buyer.cart') if lines else url_for('buyer.seller_page', user_id=o.seller_id))


@bp.route('/order/<int:order_id>', methods=['GET', 'POST'])
@needs_profile
def order(order_id):
    o = get_order(order_id, 'buyer')
    if request.method == 'POST':
        action = request.form.get('action')
        try:
            if action == 'cancel':
                if not flow.buyer_can_cancel(o):
                    raise flow.FlowError('This order can no longer be cancelled.')
                flow.cancel(o, current_user, 'Buyer cancelled')
            elif action == 'complain':
                photo = photos.save(request.files.get('photo'))
                amount = round((to_float(request.form.get('amount'), 0)) * 100)
                flow.complain(o, current_user, request.form.get('kind'), request.form.get('note'), photo, amount)
                flash('Problem reported.')
            elif action == 'rate':
                for role in ('seller', 'rider'):
                    if request.form.get(role):
                        flow.rate(o, current_user, role, request.form[role], request.form.get(role + '_note'))
                flash('Thanks for rating.')
        except (flow.FlowError, ValueError) as e:
            flash(str(e))
        return redirect(url_for('buyer.order', order_id=o.id))
    rated = {r.target_role for r in Rating.query.filter_by(order_id=o.id, from_id=current_user.id)}
    d = distance_km(o.seller.area_key, o.drop_area)
    return render_template('buyer/order.html', o=o, rated=rated, can_cancel=flow.buyer_can_cancel(o),
                           steps=flow.STEPS[:6], now_step=flow.STEPS.index(o.status) if o.status in flow.STEPS else -1,
                           goods_left=flow.goods_left(o), eta=eta_minutes(d))


# ---- daily flowers ----

@bp.route('/subscribe/<int:listing_id>', methods=['GET', 'POST'])
@needs_profile
def subscribe(listing_id):
    from ..services import subscriptions as subs
    l = db.session.get(Listing, listing_id)
    if not l or not l.is_live or l.seller_id == current_user.id:
        abort(404)
    if request.method == 'POST':
        qty = to_float(request.form.get('qty'))
        days = sorted({int(d) for d in request.form.getlist('days') if d.isdigit() and 0 <= int(d) <= 6})
        if not qty or qty <= 0 or qty > 20:
            flash('Choose how much you want each time.')
        elif not days:
            flash('Pick at least one day.')
        elif round(l.price_paise * qty) < subs.SUB_MIN_PAISE:
            flash(f'Daily orders start at {money.rupees(subs.SUB_MIN_PAISE)}. Add a little more.')
        else:
            s = Subscription(buyer_id=current_user.id, listing_id=l.id, qty=qty, days=','.join(map(str, days)),
                             address_note=(request.form.get('address_note') or '').strip()[:200])
            db.session.add(s)
            db.session.commit()
            nd = subs.next_delivery(s)
            flash(f"Done. First delivery {nd.strftime('%a %d %b')}, 7–10 am. We'll ask you to pay the evening before.")
            return redirect(url_for('buyer.subscriptions'))
    last = Order.query.filter_by(buyer_id=current_user.id).order_by(Order.id.desc()).first()
    d = distance_km(l.seller.area_key, current_user.area_key)
    from ..services.subscriptions import DAY_NAMES, SUB_MIN_PAISE
    return render_template('buyer/subscribe.html', l=l, dist=d, day_names=DAY_NAMES, sub_min=SUB_MIN_PAISE,
                           last_address=last.address_note if last else '',
                           fee=strategies.delivery_fee_paise(l.seller.area_key, current_user.area_key))


@bp.route('/subscriptions', methods=['GET', 'POST'])
@needs_profile
def subscriptions():
    from ..services import subscriptions as subs
    if request.method == 'POST':
        s = db.session.get(Subscription, int(request.form.get('id', 0)))
        if not s or s.buyer_id != current_user.id:
            abort(404)
        action = request.form.get('action')
        if action == 'pause':
            s.active = not s.active
        elif action == 'stop':
            db.session.delete(s)
        db.session.commit()
        return redirect(url_for('buyer.subscriptions'))
    rows = Subscription.query.filter_by(buyer_id=current_user.id).order_by(Subscription.id.desc()).all()
    due = Order.query.filter(Order.buyer_id == current_user.id, Order.subscription_id.isnot(None),
                             Order.status == 'pending_payment').all()
    return render_template('buyer/subscriptions.html', rows=rows, due=due, describe=subs.describe_days,
                           next_delivery=subs.next_delivery)
