"""Seller side: UPI set-up, listings with in-stock toggle, accept and pack orders, earnings."""
from datetime import date, datetime, timedelta

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import func

from ..models import Follow, Listing, Order, Payout, Post, User, db, india_today, utcnow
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


SELLER_AGREEMENT_VERSION = '2026-12'
ID_TYPES = {'aadhaar': 'Aadhaar', 'voter_id': 'Voter ID', 'pan': 'PAN', 'driving_licence': 'Driving licence'}


@bp.route('/start', methods=['GET', 'POST'])
@needs_profile
def onboard():
    """Apply to sell. An admin checks the application and garden photos before the grower can list."""
    from ..models import GardenPhoto
    from ..services import otp
    u = current_user
    if u.seller_status == 'active':
        return redirect(url_for('seller.listings'))
    if request.method == 'POST' and u.seller_status in ('none', 'rejected', 'pending'):
        from ..services import ratelimit
        try:
            ratelimit.hit('apply', u.id)
        except ratelimit.Limited as e:
            flash(str(e))
            return redirect(url_for('seller.onboard'))
        f = request.form
        upi_id, upi_name = (f.get('upi_id') or '').strip(), (f.get('upi_name') or '').strip()
        care = otp.normalise(f.get('care_phone')) if (f.get('care_phone') or '').strip() else u.phone
        last4 = (f.get('id_last4') or '').strip()
        errors = []
        from ..services import shops
        shop_name = None
        try:
            shop_name = shops.clean_name(f.get('garden_name'))
        except shops.ShopError as e:
            errors.append(str(e))
        if len((f.get('garden_about') or '').strip()) < 20:
            errors.append('Describe what you grow (a sentence or two).')
        if len((f.get('business_address') or '').strip()) < 10:
            errors.append('Enter the address to show buyers: a shop, stall or pickup point is fine.')
        if f.get('address_ok') != '1':
            errors.append('Confirm the address shown to buyers is not your home, or that you agree to show it.')
        if not care:
            errors.append('Enter a 10-digit customer-care number.')
        if f.get('id_type') not in ID_TYPES or not (last4.isdigit() or last4.isalnum()) or len(last4) != 4:
            errors.append('Choose an ID and enter its last 4 characters. We check the full ID when we call you.')
        if '@' not in upi_id or not upi_name:
            errors.append('Enter your UPI ID (like name@okbank) and the name it shows.')
        elif not _names_match(upi_name, u.name):
            errors.append('The UPI name must match your profile name exactly, so payouts reach the right person.')
        gstin = (f.get('gstin') or '').strip().upper()
        if gstin and len(gstin) != 15:
            errors.append('A GSTIN has 15 characters (leave it empty if you have none).')
        if f.get('agree') != 'yes':
            errors.append('Please accept the seller agreement.')
        new_photos = []
        for key in ('garden_photo1', 'garden_photo2'):
            try:
                ph = photos.save(request.files.get(key))
            except ValueError as e:
                errors.append(str(e))
                ph = None
            if ph:
                new_photos.append(ph)
        have = GardenPhoto.query.filter_by(user_id=u.id).count()
        if have + len(new_photos) < 2:
            errors.append('Add two photos of your garden or plants.')
        if errors:
            for e in errors:
                flash(e)
            return render_template('seller/onboard.html', ids=ID_TYPES, version=SELLER_AGREEMENT_VERSION,
                                   form=f, photos=have), 400
        u.garden_name, u.garden_about = shop_name, f['garden_about'].strip()[:300]
        new_address = f['business_address'].strip()[:200]
        if new_address != u.business_address or not u.address_consent_at:
            u.address_consent_at = utcnow()
        u.business_address, u.care_phone = new_address, care
        u.gstin, u.msme_no = gstin or None, (f.get('msme_no') or '').strip()[:30] or None
        u.id_type, u.id_last4 = f['id_type'], last4.upper()
        u.upi_id, u.upi_name = upi_id, upi_name
        u.agreement_version, u.agreed_at, u.applied_at = SELLER_AGREEMENT_VERSION, utcnow(), utcnow()
        u.seller_status = 'pending'
        for ph in new_photos:
            db.session.add(GardenPhoto(user_id=u.id, photo=ph))
        db.session.commit()
        for admin in User.query.filter_by(is_admin=True).all():
            if admin.can('approve_people'):
                notify(admin, f'New grower application: {u.garden_name}.', '/admin/people')
        db.session.commit()
        flash("Thanks. We'll check your application and call you, usually within a day.")
        return redirect(url_for('seller.onboard'))
    return render_template('seller/onboard.html', ids=ID_TYPES, version=SELLER_AGREEMENT_VERSION, form={},
                           photos=GardenPhoto.query.filter_by(user_id=u.id).count())


@bp.route('/agreement')
def agreement():
    from ..services import settings as cfg
    return render_template('seller/agreement.html', version=SELLER_AGREEMENT_VERSION, commission=cfg.get('commission_pct'))


@bp.route('/')
@seller_required
def today():
    """The grower's home: what needs doing now, then today's numbers, then stock."""
    from ..services import demand, windows
    mine = Order.query.filter(Order.seller_id == current_user.id)
    by_status = dict(db.session.query(Order.status, func.count(Order.id)).filter(
        Order.seller_id == current_user.id, Order.status.in_(('placed', 'accepted', 'ready', 'rider')))
        .group_by(Order.status).all())
    start = datetime.combine(india_today(), datetime.min.time()) - timedelta(hours=5, minutes=30)   # India midnight
    today_orders = mine.filter(Order.created_at >= start, Order.status.notin_(('pending_payment', 'cancelled'))).all()
    sold = sum(o.final_subtotal_paise if o.final_subtotal_paise is not None else o.subtotal_paise for o in today_orders)
    upcoming = mine.filter(Order.delivery_window_id.isnot(None),
                           Order.status.in_(('placed', 'accepted', 'ready'))).all()
    by_window = {}
    for o in upcoming:
        by_window.setdefault(windows.describe(o), []).append(o)
    rows = Listing.query.filter_by(seller_id=current_user.id).all()
    live = [l for l in rows if l.is_live]
    low = [l for l in live if l.qty_available <= 2]
    owed = db.session.query(func.coalesce(func.sum(Payout.amount_paise), 0)).filter(
        Payout.user_id == current_user.id, Payout.kind == 'seller', Payout.status.in_(('pending', 'failed'))).scalar()
    first_waiting = mine.filter(Order.status == 'placed').order_by(Order.paid_at).first()
    from ..services import settings as cfg
    accept_by = windows.accept_by(first_waiting, cfg.get('accept_minutes')) if first_waiting else None
    from ..services import shopfront
    shelf = shopfront.shelf(current_user)
    cover = next((r['l'] for r in shelf if r['l'].photo and r['state'] in ('live', 'low')), None) \
        or next((r['l'] for r in shelf if r['l'].photo), None)
    shop_url = (url_for('buyer.shop', handle=current_user.shop_handle, _external=True) if current_user.shop_handle
                else url_for('buyer.seller_page', user_id=current_user.id, _external=True))
    return render_template('seller/today.html', by_status=by_status, today_count=len(today_orders), sold=sold,
                           by_window=by_window, live=live, low=low, total=len(rows), owed=owed,
                           accept_by=accept_by, local_time=windows.local_time, asked=demand.for_seller(current_user),
                           followers=Follow.query.filter_by(seller_id=current_user.id).count(),
                           rating=current_user.rating('seller'), shelf=shelf, best=shopfront.best_seller(shelf),
                           sales=shopfront.sales(current_user), cover=cover, shop_url=shop_url)


@bp.route('/shop', methods=['GET', 'POST'])
@seller_required
def shop_settings():
    """The shop's public name and @handle. The verified legal name never changes here."""
    from ..services import audit, shops
    from sqlalchemy.exc import IntegrityError
    if request.method == 'POST':
        before = {'shop_name': current_user.garden_name, 'shop_handle': current_user.shop_handle}
        try:
            name = shops.clean_name(request.form.get('shop_name'))
            handle = shops.clean_handle(request.form.get('shop_handle'), current_user.id)
            current_user.garden_name, current_user.shop_handle = name, handle
            audit.log(current_user, 'shop_profile', current_user, before, {'shop_name': name, 'shop_handle': handle})
            db.session.commit()
            flash('Shop saved.')
            return redirect(url_for('seller.today'))
        except shops.ShopError as e:
            db.session.rollback()
            flash(str(e))
        except IntegrityError:              # someone took the handle a moment ago
            db.session.rollback()
            flash('That handle is taken. Try another.')
    from ..services.shops import suggest_handle
    return render_template('seller/shop.html', suggestion=current_user.shop_handle or suggest_handle(current_user.garden_name))


@bp.route('/flowers')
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
            harvest = date.fromisoformat(f.get('harvest_date')) if f.get('harvest_date') else india_today()
        except ValueError:
            harvest = None
        errors = []
        if not (f.get('item') or '').strip():
            errors.append('Name the item.')
        if not catalog.is_on(f.get('category')) or f.get('unit') not in UNITS:
            errors.append('Choose a type and a unit.')
        ftype, colour = (f.get('flower_type') or '').strip() or None, (f.get('colour') or '').strip() or None
        if (ftype and ftype not in catalog.FLOWER_TYPE_LABEL) or (colour and colour not in catalog.COLOUR_LABEL):
            errors.append('Choose the flower and colour from the lists.')
        if f.get('category') != 'flower':
            ftype = colour = None          # leaves have no flower type or colour
        if not price or price <= 0 or price > 5000:
            errors.append('Enter a price per unit.')
        if qty is None or qty < 0 or qty > 500:
            errors.append('Enter how much you have.')
        if harvest is None or harvest > india_today():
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
            new_listing = l is None
            if new_listing:
                l = Listing(seller_id=current_user.id, qty_available=0)
                db.session.add(l)
            old_price = l.price_paise
            l.item, l.category, l.unit = f['item'].strip()[:60], f['category'], f['unit']
            l.price_paise, l.harvest_date = round(price * 100), harvest
            db.session.flush()
            try:
                # qty is what the grower has in hand now; what's promised to buyers is kept aside
                flow.set_stock(l, qty, current_user)
            except flow.FlowError as e:
                db.session.rollback()
                flash(str(e))
                return redirect(request.url)
            if new_listing or old_price != l.price_paise:
                from ..services.compliance import record_price
                record_price(l, current_user)
                l.evening_from_paise = l.evening_at = None    # the grower set tonight's price themselves
            from ..services.markdowns import CHOICES
            pct = to_float(f.get('evening_pct'))
            l.evening_pct = int(pct) if pct in CHOICES else None
            l.note = (f.get('note') or '').strip()[:200]
            l.uses = ','.join(u for u in f.getlist('uses') if u in catalog.USE_LABEL)
            l.flower_type, l.colour = ftype, colour
            extra_price = to_float(f.get('extra_price'))
            if (f.get('extra_name') or '').strip() and extra_price and 0 < extra_price <= 2000:
                l.extra_name, l.extra_paise = f['extra_name'].strip()[:40], round(extra_price * 100)
            else:
                l.extra_name, l.extra_paise = None, 0
            l.photo = photo or l.photo
            l.in_stock = l.qty_available > 0
            l.expires_at = expiry_for(l.category)
            db.session.commit()
            from ..services import demand
            told = demand.notify_back(l)
            flash('Listing saved.')
            if told:
                flash(f'{told} neighbours who asked for it were told it is back.' if told > 1 else
                      'A neighbour who asked for it was told it is back.')
            return redirect(url_for('seller.listings'))
    held = flow.held_qty(l.id) if l else 0
    from ..services import markdowns, settings as _cfg
    return render_template('seller/edit.html', l=l, held=held, units=catalog.UNITS, cats=catalog.live_categories(),
                           evening_choices=markdowns.CHOICES, evening_time=f"{_cfg.get('evening_hour') % 12 or 12} pm",
                           soon=catalog.coming_soon(), uses=catalog.USES, today=india_today().isoformat(),
                           flower_types=catalog.FLOWER_TYPES, colours=catalog.COLOURS)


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
    from ..services import demand
    demand.notify_back(l)
    return redirect(url_for('seller.listings'))


def _own_listing(listing_id):
    l = db.session.get(Listing, listing_id)
    if not l or l.seller_id != current_user.id:
        abort(404)
    return l


@bp.route('/fresh/<int:listing_id>/start', methods=['POST'])
@seller_required
def fresh_start(listing_id):
    from ..i18n import tx
    from ..services import freshness
    l = _own_listing(listing_id)
    try:
        return {'token': freshness.start(l).token}
    except ValueError as e:         # CheckError or the rate limit
        db.session.rollback()
        return {'error': tx(str(e))}, 400


@bp.route('/fresh/<int:listing_id>', methods=['GET', 'POST'])
@seller_required
def fresh(listing_id):
    """Live freshness check: camera only, stamped with the server's time (services/freshness.py)."""
    from ..i18n import tx
    from ..services import freshness
    l = _own_listing(listing_id)
    if request.method == 'POST':
        try:
            c = freshness.finish(l, request.form.get('token'), [f.read() for f in request.files.getlist('frame')[:3]],
                                 request.form.get('picked'), request.form.get('kept'),
                                 current_app.config['MAX_PHOTO_PIXELS'])
        except ValueError as e:
            db.session.rollback()
            return {'error': tx(str(e))}, 400
        flash({'fresh': 'Checked: looks fresh. Buyers can see it now.',
               'tired': 'Checked: may be past its best. Buyers can see this. Pick fresh ones and check again.',
               'unsure': "Checked: the AI couldn't tell. Buyers see your live photo and judge for themselves.",
               'photo': 'Live photo saved. Buyers can see it now.'}[c.verdict])
        return {'ok': True, 'verdict': c.verdict, 'next': url_for('seller.fresh', listing_id=l.id)}
    return render_template('seller/fresh.html', l=l, last=freshness.current(l), picked=freshness.PICKED,
                           kept=freshness.KEPT, per_day=freshness.PER_DAY)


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
            shop = current_user.shop_name      # followers see the shop, never the grower's own name
            if kind == 'ready':
                text = f'{shop} has fresh {listing.item}.' if listing else f'{shop} has fresh flowers ready.'
            else:
                text = f'{shop} shared what is blooming.' if kind == 'growing' else f'{shop} shared a garden tip.'
            for fol in Follow.query.filter_by(seller_id=current_user.id):
                notify(db.session.get(User, fol.follower_id), text, f'/post/{p.id}')
            db.session.commit()
            flash('Posted. It shows as a story in the shop for 24 hours.')
            return redirect(url_for('seller.posts'))
    return render_template('seller/post_form.html', listings=mine, kinds=POST_KINDS,
                           today=india_today().isoformat())


@bp.route('/post/<int:post_id>/delete', methods=['POST'])
@seller_required
def delete_post(post_id):
    p = db.session.get(Post, post_id)
    if not p or p.author_id != current_user.id:
        abort(404)
    db.session.delete(p)
    db.session.commit()
    return redirect(url_for('seller.posts'))
