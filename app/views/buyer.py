"""Buyer side: nearby feed, follow sellers, cart, pay, track, complain, rate."""
from flask import Blueprint, abort, flash, redirect, render_template, request, session, url_for
from flask_login import current_user

from ..areas import distance_km
from ..models import Follow, Listing, Order, Rating, User, db
from ..services import orders as flow
from ..services import photos
from ..services import settings as cfg
from .common import get_order, needs_profile, to_float

bp = Blueprint('buyer', __name__)
CATS = {'all': 'All', 'veg': 'Vegetables', 'fruit': 'Fruit', 'flower': 'Flowers'}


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


@bp.route('/')
@needs_profile
def home():
    cat = request.args.get('cat', 'all')
    feed = request.args.get('feed', 'near')
    items = _nearby_listings()
    following = {f.seller_id for f in Follow.query.filter_by(follower_id=current_user.id)}
    if feed == 'following':
        items = [x for x in items if x[0].seller_id in following]
    if cat in ('veg', 'fruit', 'flower'):
        items = [x for x in items if x[0].category == cat]
    items.sort(key=lambda x: (x[1], -(x[0].harvest_date.toordinal() if x[0].harvest_date else 0)))
    # Seller "stories" row: nearby sellers with something fresh, followed ones first
    sellers = []
    for l, d in _nearby_listings():
        if l.seller not in sellers:
            sellers.append(l.seller)
    sellers.sort(key=lambda s: s.id not in following)
    return render_template('buyer/home.html', items=items, cat=cat, cats=CATS, feed=feed,
                           sellers=sellers[:12], following=following)


@bp.route('/item/<int:listing_id>', methods=['GET', 'POST'])
@needs_profile
def item(listing_id):
    l = db.session.get(Listing, listing_id) or abort(404)
    if request.method == 'POST':
        qty = to_float(request.form.get('qty'), 0)
        if not l.is_live or qty <= 0 or qty > l.qty_available:
            flash(f'Choose up to {l.qty_available:g} {l.unit}.')
        else:
            cart = session.get('cart') or {}
            if cart.get('seller_id') not in (None, l.seller_id):
                flash('Your cart had items from another seller, so it was emptied. One seller per order for now.')
                cart = {}
            cart['seller_id'] = l.seller_id
            cart.setdefault('lines', {})[str(l.id)] = qty
            session['cart'] = cart
            flash(f'Added {qty:g} {l.unit} {l.item} to your cart.')
            return redirect(url_for('buyer.cart'))
    return render_template('buyer/item.html', l=l, dist=distance_km(l.seller.area_key, current_user.area_key))


@bp.route('/seller/<int:user_id>')
@needs_profile
def seller_page(user_id):
    s = db.session.get(User, user_id)
    if not s or not s.is_seller:
        abort(404)
    listings = [l for l in Listing.query.filter_by(seller_id=s.id).order_by(Listing.created_at.desc()) if l.is_live]
    reviews = Rating.query.filter_by(to_id=s.id, target_role='seller').order_by(Rating.id.desc()).limit(10).all()
    followed = Follow.query.filter_by(follower_id=current_user.id, seller_id=s.id).first() is not None
    followers = Follow.query.filter_by(seller_id=s.id).count()
    return render_template('buyer/seller.html', s=s, listings=listings, reviews=reviews, followed=followed,
                           followers=followers, dist=distance_km(s.area_key, current_user.area_key))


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


def _cart_lines():
    cart = session.get('cart') or {}
    lines = []
    for lid, qty in (cart.get('lines') or {}).items():
        l = db.session.get(Listing, int(lid))
        if l:
            lines.append((l, qty))
    return lines


@bp.route('/cart', methods=['GET', 'POST'])
@needs_profile
def cart():
    lines = _cart_lines()
    if request.method == 'POST':
        if request.form.get('remove'):
            c = session.get('cart') or {}
            (c.get('lines') or {}).pop(request.form['remove'], None)
            session['cart'] = c if c.get('lines') else {}
            return redirect(url_for('buyer.cart'))
        try:
            order = flow.create(current_user, lines, request.form.get('slot'), current_user.area_key,
                                request.form.get('address_note'))
        except flow.FlowError as e:
            flash(str(e))
        else:
            session.pop('cart', None)
            return redirect(url_for('buyer.pay', order_id=order.id))
    subtotal = sum(round(l.price_paise * q) for l, q in lines)
    return render_template('buyer/cart.html', lines=lines, subtotal=subtotal,
                           fee=cfg.get('delivery_fee') * 100, min_order=cfg.get('min_order') * 100)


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
    rows = Order.query.filter_by(buyer_id=current_user.id).order_by(Order.id.desc()).limit(50).all()
    return render_template('buyer/orders.html', orders=rows)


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
    return render_template('buyer/order.html', o=o, rated=rated, can_cancel=flow.buyer_can_cancel(o),
                           steps=flow.STEPS, now_step=flow.STEPS.index(o.status) if o.status in flow.STEPS else -1,
                           goods_left=flow.goods_left(o))
