"""Seller side: UPI set-up, listings with in-stock toggle, accept and pack orders, earnings."""
from datetime import date, timedelta

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import func

from ..models import Follow, Listing, Order, Payout, Post, User, db, utcnow
from ..services.notify import notify
from ..services import orders as flow
from ..services import photos
from .common import get_order, needs_profile, seller_required, to_float

bp = Blueprint('seller', __name__)
from .. import catalog

UNITS = [k for k, _, _ in catalog.UNITS]
# Leafy greens and flowers spoil fast; blueprint: 48 hours, fruit 4 days.
SHORT_LIFE = ('veg',)


def expiry_for(category):
    """Flowers and leaves wilt: they come off sale at 9 pm on the day they are listed
    (listed after 6 pm, the next day). Vegetables last 2 days, fruit 4."""
    if category in ('flower', 'leaf'):
        now = utcnow() + timedelta(hours=5, minutes=30)          # India time
        day = now.date() + timedelta(days=1 if now.hour >= 18 else 0)
        from datetime import datetime, time
        return datetime.combine(day, time(21, 0)) - timedelta(hours=5, minutes=30)
    return utcnow() + (timedelta(hours=48) if category in SHORT_LIFE else timedelta(days=4))


def _names_match(a, b):
    norm = lambda s: ' '.join((s or '').lower().split())
    return norm(a) and norm(a) == norm(b)


@bp.route('/start', methods=['GET', 'POST'])
@needs_profile
def onboard():
    if request.method == 'POST':
        upi_id = (request.form.get('upi_id') or '').strip()
        upi_name = (request.form.get('upi_name') or '').strip()
        if '@' not in upi_id or not upi_name:
            flash('Enter your UPI ID (like name@okbank) and the name it shows.')
        elif not _names_match(upi_name, current_user.name):
            flash('The UPI name must match your profile name exactly, so payouts reach the right person.')
        elif request.form.get('agree') != 'yes':
            flash('Please confirm what you sell is grown by you.')
        else:
            current_user.upi_id, current_user.upi_name = upi_id, upi_name
            current_user.seller_status = 'active'
            current_user.mode = 'sell'
            db.session.commit()
            flash('You can sell now. A rider will check your garden on your first pickup.')
            return redirect(url_for('seller.listings'))
    return render_template('seller/onboard.html')


@bp.route('/')
@seller_required
def listings():
    rows = Listing.query.filter_by(seller_id=current_user.id).order_by(Listing.created_at.desc()).all()
    waiting = Order.query.filter(Order.seller_id == current_user.id, Order.status == 'placed').count()
    return render_template('seller/listings.html', listings=rows, waiting=waiting)


@bp.route('/new', methods=['GET', 'POST'])
@bp.route('/edit/<int:listing_id>', methods=['GET', 'POST'])
@seller_required
def edit(listing_id=None):
    l = None
    if listing_id:
        l = db.session.get(Listing, listing_id)
        if not l or l.seller_id != current_user.id:
            abort(404)
    if request.method == 'POST':
        f = request.form
        price, qty = to_float(f.get('price')), to_float(f.get('qty'))
        try:
            harvest = date.fromisoformat(f.get('harvest_date')) if f.get('harvest_date') else date.today()
        except ValueError:
            harvest = None
        errors = []
        if not (f.get('item') or '').strip():
            errors.append('Name the item.')
        if not catalog.is_on(f.get('category')) or f.get('unit') not in UNITS:
            errors.append('Choose a type and a unit.')
        if not price or price <= 0 or price > 5000:
            errors.append('Enter a price per unit.')
        if qty is None or qty < 0 or qty > 500:
            errors.append('Enter how much you have.')
        if harvest is None or harvest > date.today() + timedelta(days=1):
            errors.append('Harvest date can be today or earlier.')
        photo = None
        try:
            photo = photos.save(request.files.get('photo'))
        except ValueError as e:
            errors.append(str(e))
        if not photo and not (l and l.photo):
            errors.append('Take a photo of the produce.')
        if errors:
            for e in errors:
                flash(e)
        else:
            if l is None:
                l = Listing(seller_id=current_user.id)
                db.session.add(l)
            l.item, l.category, l.unit = f['item'].strip()[:60], f['category'], f['unit']
            l.price_paise, l.qty_available, l.harvest_date = round(price * 100), qty, harvest
            l.note = (f.get('note') or '').strip()[:200]
            l.uses = ','.join(u for u in f.getlist('uses') if u in catalog.USE_LABEL)
            extra_price = to_float(f.get('extra_price'))
            if (f.get('extra_name') or '').strip() and extra_price and 0 < extra_price <= 2000:
                l.extra_name, l.extra_paise = f['extra_name'].strip()[:40], round(extra_price * 100)
            else:
                l.extra_name, l.extra_paise = None, 0
            l.photo = photo or l.photo
            l.in_stock = qty > 0
            l.expires_at = expiry_for(l.category)
            db.session.commit()
            flash('Listing saved.')
            return redirect(url_for('seller.listings'))
    return render_template('seller/edit.html', l=l, units=catalog.UNITS, cats=catalog.live_categories(),
                           soon=catalog.coming_soon(), uses=catalog.USES, today=date.today().isoformat())


@bp.route('/toggle/<int:listing_id>', methods=['POST'])
@seller_required
def toggle(listing_id):
    l = db.session.get(Listing, listing_id)
    if not l or l.seller_id != current_user.id:
        abort(404)
    l.in_stock = not l.in_stock
    if l.in_stock:
        l.expires_at = expiry_for(l.category)
    db.session.commit()
    return redirect(url_for('seller.listings'))


@bp.route('/orders')
@seller_required
def orders():
    rows = Order.query.filter(Order.seller_id == current_user.id, Order.status != 'pending_payment') \
        .order_by(Order.id.desc()).limit(50).all()
    return render_template('seller/orders.html', orders=rows)


@bp.route('/order/<int:order_id>', methods=['POST'])
@seller_required
def act(order_id):
    o = get_order(order_id, 'seller')
    action = request.form.get('action')
    try:
        if action == 'accept':
            flow.accept(o, current_user)
        elif action == 'decline':
            flow.decline(o, current_user)
        elif action == 'ready':
            flow.mark_ready(o, current_user)
        elif action == 'rate':
            flow.rate(o, current_user, 'buyer', request.form.get('stars'), request.form.get('note'))
            flash('Thanks for rating.')
    except flow.FlowError as e:
        db.session.rollback()
        flash(str(e))
    return redirect(url_for('seller.orders'))


@bp.route('/earnings')
@seller_required
def earnings():
    rows = Payout.query.filter_by(user_id=current_user.id, kind='seller').order_by(Payout.id.desc()).limit(50).all()
    total = db.session.query(func.coalesce(func.sum(Payout.amount_paise), 0)).filter_by(
        user_id=current_user.id, kind='seller').scalar()
    held = Order.query.filter(Order.seller_id == current_user.id,
                              Order.status.in_(('picked', 'delivered', 'disputed'))).count()
    return render_template('seller/earnings.html', rows=rows, total=total, held=held,
                           rating=current_user.rating('seller'))


POST_KINDS = {'ready': 'Ready now', 'growing': 'Growing', 'tip': 'Garden tip'}


@bp.route('/posts')
@seller_required
def posts():
    rows = Post.query.filter_by(author_id=current_user.id).order_by(Post.id.desc()).all()
    return render_template('seller/posts.html', posts=rows, kinds=POST_KINDS)


@bp.route('/post/new', methods=['GET', 'POST'])
@seller_required
def new_post():
    mine = [l for l in Listing.query.filter_by(seller_id=current_user.id) if l.is_live]
    if request.method == 'POST':
        f = request.form
        kind = f.get('kind') if f.get('kind') in POST_KINDS else 'ready'
        listing = next((l for l in mine if str(l.id) == f.get('listing_id')), None)
        ready_on = None
        if kind == 'growing' and f.get('ready_on'):
            try:
                ready_on = date.fromisoformat(f['ready_on'])
            except ValueError:
                ready_on = None
        try:
            photo = photos.save(request.files.get('photo'))
        except ValueError as e:
            photo = None
            flash(str(e))
        if not photo:
            flash('Add a photo of your plants or harvest.')
        else:
            p = Post(author_id=current_user.id, kind=kind, caption=(f.get('caption') or '').strip()[:500],
                     photo=photo, listing_id=listing.id if listing else None, ready_on=ready_on)
            db.session.add(p)
            db.session.flush()
            label = {'ready': 'has fresh', 'growing': 'shared what is blooming', 'tip': 'shared a garden tip'}[kind]
            what = f' {listing.item}' if listing and kind == 'ready' else ''
            for fol in Follow.query.filter_by(seller_id=current_user.id):
                notify(db.session.get(User, fol.follower_id),
                       f'{current_user.display_name} {label}{what}.', f'/post/{p.id}')
            db.session.commit()
            flash('Posted. It shows as a story in the shop for 24 hours.')
            return redirect(url_for('seller.posts'))
    return render_template('seller/post_form.html', listings=mine, kinds=POST_KINDS,
                           today=date.today().isoformat())


@bp.route('/post/<int:post_id>/delete', methods=['POST'])
@seller_required
def delete_post(post_id):
    p = db.session.get(Post, post_id)
    if not p or p.author_id != current_user.id:
        abort(404)
    db.session.delete(p)
    db.session.commit()
    return redirect(url_for('seller.posts'))
