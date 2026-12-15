"""Buyer side: home feed, search, grower pages, cart with steppers, pay, track, complain, rate."""
from datetime import date, timedelta

from flask import Blueprint, abort, flash, jsonify, redirect, render_template, request, session, url_for
from flask_login import current_user
from sqlalchemy import update

from ..areas import distance_km
from ..models import Address, Favourite, Follow, Listing, Order, OrderItem, Post, Promo, Rating, Subscription, User, db, utcnow
from ..services import money
from ..services import orders as flow
from ..services import payments
from ..services import photos
from ..services import settings as cfg
from ..services import strategies
from ..services import windows
from ..services import ratelimit
from ..services.reviews import ReviewError
from .common import get_order, needs_profile, to_float

bp = Blueprint('buyer', __name__)
from .. import catalog


def cats():
    return [('all', 'All')] + catalog.live_categories()


def eta_minutes(dist):
    """Rough estimate shown to buyers: packing, rider pickup, then the ride."""
    return 20 + round((dist or 0) * 4)


def _near_areas():
    """Area keys within the delivery radius of the buyer, with their distance."""
    from ..areas import AREAS
    radius = cfg.get('radius_km')
    out = {}
    for key in AREAS:
        d = distance_km(key, current_user.area_key)
        if d is not None and d <= radius:
            out[key] = d
    return out


def _nearby_listings(text=None):
    """Live listings within reach, filtered in SQL (area, stock, expiry, category switches, optional text)."""
    from sqlalchemy import or_
    from sqlalchemy.orm import contains_eager
    near = _near_areas()
    if not near:
        return []
    on = [k for k, _, _ in catalog.CATEGORIES if catalog.is_on(k)]
    q = Listing.query.join(User, Listing.seller_id == User.id).options(contains_eager(Listing.seller)).filter(
        User.seller_status == 'active', User.is_banned.is_(False), User.area_key.in_(list(near)),
        Listing.in_stock.is_(True), Listing.qty_available > 0, Listing.category.in_(on),
        or_(Listing.expires_at.is_(None), Listing.expires_at > utcnow()),
        Listing.seller_id != current_user.id)
    if text:
        like = f'%{text}%'
        q = q.filter(or_(Listing.item.ilike(like), Listing.note.ilike(like), User.name.ilike(like)))
    rows = q.order_by(Listing.created_at.desc()).limit(500).all()
    from ..services.stats import prefetch
    prefetch([l.seller_id for l in rows])
    return [(l, near[l.seller.area_key]) for l in rows]


PAGE = 40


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


def _extras():
    return set(_cart().get('extras') or [])


def line_price(l, extras=None):
    extras = _extras() if extras is None else extras
    return l.price_paise + ((l.extra_paise or 0) if l.extra_name and str(l.id) in extras else 0)


def cart_info():
    """For the sticky cart bar and the ADD steppers on every buyer page."""
    lines = _cart_lines()
    ex = _extras()
    total = sum(round(line_price(l, ex) * q) for l, q in lines)
    return {'count': len(lines), 'total': total, 'total_text': money.rupees(total),
            'seller': lines[0][0].seller.shop_name if lines else '',
            'qty': {l.id: q for l, q in lines}}


def step_for(listing):
    return catalog.unit_step(listing.unit)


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
                               new_seller=l.seller.shop_name)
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
        if key in cart.get('extras', []):
            cart['extras'].remove(key)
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

def india_today():
    from .. import models
    return models.india_today()


SORTS = [('near', 'Nearest'), ('fast', 'Fastest delivery'), ('fresh', 'Freshest'), ('price', 'Price: low to high'),
         ('price_desc', 'Price: high to low'), ('rated', 'Top rated'), ('popular', 'Most ordered')]

# Purpose-led discovery pages use only seller-declared tags already supported
# by Greeni. They do not imply a bouquet, wrapping, or delivery service that a
# seller has not explicitly configured.
FLOWER_COLLECTIONS = {
    'pooja': {
        'slug': 'pooja', 'use': 'pooja', 'icon': '🪔',
        'short': 'Daily pooja', 'title': 'Flowers for daily pooja',
        'blurb': 'Jasmine, marigold and ritual flowers listed by nearby growers.',
        'description': 'Explore nearby flowers that growers have tagged for pooja. Check each listing for its harvest date, unit, price and available quantity.',
        'promise': 'Choose by the grower’s listing and harvest date. Daily flower subscriptions are available on eligible flowers.',
    },
    'hair': {
        'slug': 'hair', 'use': 'hair', 'icon': '🌼',
        'short': 'For your hair', 'title': 'Flowers for your hair',
        'blurb': 'Find fresh strings and flowers for everyday adornment.',
        'description': 'Browse flowers tagged by nearby growers for hair. Compare the unit and quantity before adding them to your cart.',
        'promise': 'Jasmine is sold using local units such as mulam where the grower offers it.',
    },
    'garlands': {
        'slug': 'garlands', 'use': 'garland', 'icon': '🌺',
        'short': 'Garlands', 'title': 'Flowers for garlands',
        'blurb': 'Explore blooms growers have tagged for garlands and tying.',
        'description': 'Find flowers tagged for garlands from home gardens near your delivery area. Some growers may offer a paid tying add-on on the listing.',
        'promise': 'A tying add-on is shown only when that seller has configured one. It is not included by default.',
    },
    'decor': {
        'slug': 'decor', 'use': 'decor', 'icon': '✨',
        'short': 'Decor & events', 'title': 'Flowers for decoration',
        'blurb': 'Browse locally available flowers for home décor and gatherings.',
        'description': 'Discover nearby flowers growers have tagged for decoration. Availability and quantities change with each harvest.',
        'promise': 'Greeni lists the flowers available from growers; custom decoration services are not implied.',
    },
    'gifting': {
        'slug': 'gifting', 'use': 'gift', 'icon': '🎁',
        'short': 'Thoughtful gifting', 'title': 'Flowers for thoughtful gifting',
        'blurb': 'Send a little colour from a neighbour’s garden.',
        'description': 'Explore flowers tagged for gifting by growers close to your delivery area. Check the individual listing for presentation and any available add-ons.',
        'promise': 'Greeni does not assume bouquet wrapping or gift packaging. Only seller-listed options are included.',
    },
}


def _sold_counts():
    from sqlalchemy import func
    from ..models import OrderItem
    return dict(db.session.query(OrderItem.listing_id, func.count(OrderItem.id)).join(Order)
                .filter(Order.status.in_(('delivered', 'settled'))).group_by(OrderItem.listing_id).all())


def facets():
    """The flower and colour the buyer chose (unknown values ignored), to filter by and to keep in links."""
    out = {}
    t, c = request.args.get('type'), request.args.get('colour')
    if t in catalog.FLOWER_TYPE_LABEL:
        out['type'] = t
    if c in catalog.COLOUR_LABEL:
        out['colour'] = c
    return out


def facet_lists():
    return {'flower_types': catalog.FLOWER_TYPES, 'colours': catalog.COLOURS}


def apply_facets(items, f):
    if 'type' in f:
        items = [x for x in items if x[0].flower_type == f['type']]
    if 'colour' in f:
        items = [x for x in items if x[0].colour == f['colour']]
    return items


def sort_items(items, how):
    """Sort options from the filter sheet (like the Grub/Uber Eats filter screen)."""
    fresh = lambda l: -(l.harvest_date.toordinal() if l.harvest_date else 0)
    if how == 'fast':
        key = lambda x: (eta_minutes(x[1]), fresh(x[0]))
    elif how == 'fresh':
        key = lambda x: (fresh(x[0]), x[1])
    elif how == 'price':
        key = lambda x: (x[0].price_paise, x[1])
    elif how == 'price_desc':
        key = lambda x: (-x[0].price_paise, x[1])
    elif how == 'rated':
        key = lambda x: (-(x[0].seller.rating('seller')[0] or 0), x[1])
    elif how == 'popular':
        sold = _sold_counts()
        key = lambda x: (-sold.get(x[0].id, 0), x[1])
    else:
        key = lambda x: (x[1], fresh(x[0]))
    return sorted(items, key=key)

@bp.route('/collections/<slug>')
@needs_profile
def collection(slug):
    """Purpose-led flower collection using only existing seller-declared tags."""
    spec = FLOWER_COLLECTIONS.get(slug)
    if spec is None:
        abort(404)
    fc = facets()
    items = apply_facets([x for x in _nearby_listings() if spec['use'] in x[0].use_list], fc)
    sort = request.args.get('s', 'near')
    if sort not in dict(SORTS):
        sort = 'near'
    items = sort_items(items, sort)
    page = max(request.args.get('page', 1, type=int), 1)
    more = len(items) > page * PAGE
    items = items[:page * PAGE]
    favs = {f.listing_id for f in Favourite.query.filter_by(user_id=current_user.id)}
    return render_template('buyer/collection.html', collection=spec, items=items, favs=favs,
                           eta=eta_minutes, sort=sort, sorts=SORTS, page=page, more=more,
                           collections=list(FLOWER_COLLECTIONS.values()), facets=fc, **facet_lists())


def again_items(nearby, limit=8):
    """Flowers this buyer had delivered before that are on sale again near them."""
    from ..models import OrderItem
    seen = []
    rows = OrderItem.query.join(Order).filter(Order.buyer_id == current_user.id,
                                              Order.status.in_(('delivered', 'settled'))).order_by(Order.id.desc()).limit(40)
    ids = [r.listing_id for r in rows]
    live = {l.id: (l, d) for l, d in nearby}
    for i in ids:
        if i in live and live[i] not in seen:
            seen.append(live[i])
    return seen[:limit]

@bp.route('/')
@needs_profile
def home():
    cat = request.args.get('cat', 'all')
    flt = request.args.get('f', '')
    all_items = _nearby_listings()
    # Curated shelf is separate from the chosen category/filter results.
    fresh_today = sort_items([x for x in all_items if x[0].harvest_date == india_today()], 'near')[:8]
    following = {f.seller_id for f in Follow.query.filter_by(follower_id=current_user.id)}
    fc = facets()
    items = apply_facets([x for x in all_items if cat == 'all' or x[0].category == cat], fc)
    # Quick filters, like the chips on delivery apps
    if flt == 'today':
        items = [x for x in items if x[0].harvest_date == india_today()]
    elif flt == 'near':
        items = [x for x in items if x[1] <= 2]
    elif flt == 'rated':
        items = [x for x in items if (x[0].seller.rating('seller')[0] or 0) >= 4]
    elif flt == 'following':
        items = [x for x in items if x[0].seller_id in following]
    elif flt in catalog.USE_LABEL:
        items = [x for x in items if flt in x[0].use_list]
    sort = request.args.get('s', 'near')
    items = sort_items(items, sort)
    page = max(request.args.get('page', 1, type=int), 1)
    more = len(items) > page * PAGE
    items = items[:page * PAGE]
    stores = _stores(all_items, following)
    again = again_items(all_items)
    favs = {f.listing_id for f in Favourite.query.filter_by(user_id=current_user.id)}
    from .social import stories_for
    stories, _ = stories_for(current_user)
    subs = Subscription.query.filter_by(buyer_id=current_user.id, active=True).count()
    return render_template('buyer/home.html', items=items, cat=cat, cats=cats(), stores=stores, flt=flt,
                           stories=stories, soon=catalog.coming_soon(), uses=catalog.USES, subs=subs,
                           sort=sort, sorts=SORTS, again=again, favs=favs,
                           followed_stores=[s for s in stores if s['followed']], eta=eta_minutes,
                           page=page, more=more,
                           fresh_today=fresh_today, collections=list(FLOWER_COLLECTIONS.values()),
                           complaint_hours=cfg.get('complaint_hours'),
                           facets=fc, **facet_lists(),
                           free_note=cfg.get('min_order') * 100)


@bp.route('/search')
@needs_profile
def search():
    q = (request.args.get('q') or '').strip().lower()[:60]
    items = []
    if q:
        uses = [u for u, label in catalog.USE_LABEL.items() if q in label.lower()]
        items = _nearby_listings(q)
        if uses:       # "pooja", "wedding": match what the flowers are for, too
            seen = {l.id for l, _ in items}
            items += [x for x in _nearby_listings() if x[0].id not in seen and set(uses) & set(x[0].use_list)]
    fc = facets()
    if fc and not q:            # browsing by flower or colour alone
        items = _nearby_listings()
    items = apply_facets(items, fc)
    items.sort(key=lambda x: (x[1], x[0].id))
    page = max(request.args.get('page', 1, type=int), 1)
    more = len(items) > page * PAGE
    items = items[:page * PAGE]
    from sqlalchemy import func as _f
    popular = [r[0] for r in db.session.query(Listing.item).filter(
        Listing.in_stock.is_(True), Listing.qty_available > 0, Listing.category.in_(catalog.live_keys()),
        (Listing.expires_at.is_(None)) | (Listing.expires_at > utcnow()))
               .group_by(Listing.item).order_by(_f.count(Listing.id).desc()).limit(10).all()]
    return render_template('buyer/search.html', q=q, items=items, popular=popular, eta=eta_minutes,
                           page=page, more=more, facets=fc, **facet_lists())


@bp.route('/item/<int:listing_id>')
@needs_profile
def item(listing_id):
    l = db.session.get(Listing, listing_id) or abort(404)
    if not catalog.is_on(l.category) and current_user.id != l.seller_id and not current_user.is_admin:
        abort(404)              # categories not on sale (food before FSSAI) have no public pages
    d = distance_km(l.seller.area_key, current_user.area_key)
    more = [x for x in Listing.query.filter(Listing.seller_id == l.seller_id, Listing.id != l.id) if x.is_live][:6]
    saved = Favourite.query.filter_by(user_id=current_user.id, listing_id=l.id).first() is not None
    from ..services import reviews
    from ..services.compliance import earlier_price
    from ..catalog import unit_step
    from ..services import demand
    return render_template('buyer/item.html', l=l, dist=d, eta=eta_minutes(d), more=more, saved=saved,
                           far=d is None or d > cfg.get('radius_km'),
                           asked=None if l.is_live else demand.mine(current_user, l),
                           ask_steps=[round(unit_step(l.unit) * i, 2) for i in (1, 2, 3, 4, 6, 10)],
                           was=earlier_price(l), fresh=reviews.summary(l.id), fresh_notes=reviews.recent(l.id))


@bp.route('/item/<int:listing_id>/ask', methods=['POST'])
@needs_profile
def ask_tomorrow(listing_id):
    """'Sold out? Ask for tomorrow': a signal to the grower, not an order. See services/demand.py."""
    l = db.session.get(Listing, listing_id) or abort(404)
    if not catalog.is_on(l.category):
        abort(404)
    from ..services import demand
    if request.form.get('action') == 'withdraw':
        if demand.withdraw(current_user, l):
            flash('Request cancelled.')
        return redirect(url_for('buyer.item', listing_id=l.id))
    try:
        demand.ask(current_user, l, to_float(request.form.get('qty')))
        flash(f"Asked for tomorrow. We'll tell you when {l.item} is back.")
    except demand.DemandError as e:
        db.session.rollback()
        flash(str(e))
    return redirect(url_for('buyer.item', listing_id=l.id))


BEST_DAYS, BEST_MIN = 30, 3       # a bestseller: 3+ completed orders in the last 30 days


def shop_menu(s, q=None):
    """A Poo Kadai's menu, like a food-delivery menu: {category key: [listings]} with what's on sale first
    (newest harvest, then most ordered), sold-out items after it (still today's, shown greyed), and a
    bestseller shelf from real completed orders. q searches this shop only (name, note, flower, colour)."""
    from sqlalchemy import func as _f
    now = utcnow()
    rows = [l for l in Listing.query.filter_by(seller_id=s.id) if catalog.is_on(l.category)
            and l.in_stock and (l.expires_at is None or l.expires_at > now)]       # hidden or expired: not shown
    counts = dict(db.session.query(OrderItem.listing_id, _f.count(_f.distinct(Order.id)))
                  .join(Order, Order.id == OrderItem.order_id)
                  .filter(Order.seller_id == s.id, Order.status == 'settled',
                          Order.settled_at >= now - timedelta(days=BEST_DAYS))
                  .group_by(OrderItem.listing_id).all())
    q = (q or '').strip().lower()[:40]
    if q:
        def hit(l):
            words = ' '.join(filter(None, [l.item, l.note, catalog.FLOWER_TYPE_LABEL.get(l.flower_type or ''),
                                          catalog.COLOUR_LABEL.get(l.colour or '')])).lower()
            return q in words
        rows = [l for l in rows if hit(l)]
    rows.sort(key=lambda l: (l.qty_available <= 0, -(l.harvest_date.toordinal() if l.harvest_date else 0),
                             -counts.get(l.id, 0), l.item.lower()))
    groups = {}
    for l in rows:
        groups.setdefault(l.category, []).append(l)
    best = [] if q else sorted((l for l in rows if l.qty_available > 0 and counts.get(l.id, 0) >= BEST_MIN),
                               key=lambda l: -counts[l.id])[:3]
    return groups, best, q


@bp.route('/shop/<handle>')
@needs_profile
def shop(handle):
    s = User.query.filter_by(shop_handle=(handle or '').lower()).first() or abort(404)
    return seller_page(s.id)


@bp.route('/seller/<int:user_id>')
@needs_profile
def seller_page(user_id):
    s = db.session.get(User, user_id)
    if not s or not s.is_seller:
        abort(404)
    groups, best, q = shop_menu(s, request.args.get('q'))
    reviews = Rating.query.filter_by(to_id=s.id, target_role='seller').order_by(Rating.id.desc()).limit(10).all()
    followed = Follow.query.filter_by(follower_id=current_user.id, seller_id=s.id).first() is not None
    followers = Follow.query.filter_by(seller_id=s.id).count()
    d = distance_km(s.area_key, current_user.area_key)
    return render_template('buyer/seller.html', s=s, groups=groups, best=best, q=q, reviews=reviews, followed=followed,
                           followers=followers, dist=d, eta=eta_minutes(d), rating=s.rating('seller'),
                           far=d is None or d > cfg.get('radius_km'),   # another city: no '1722 min'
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

# What the buyer can tell the rider at checkout. Fixed phrases, so they are translated for a Tamil- or
# Hindi-reading rider and can't carry a phone number.
DROP_TIPS = ('Please ring the bell', 'Call me when you arrive', 'Leave it with the security guard')


@bp.route('/cart', methods=['GET', 'POST'])
@needs_profile
def cart():
    lines = _cart_lines()
    ex = _extras()
    addresses = Address.query.filter_by(user_id=current_user.id).order_by(Address.is_default.desc(), Address.id).all()
    if request.method == 'POST':
        addr = next((a for a in addresses if str(a.id) == request.form.get('address_id')), None)
        note = addr.note if addr else request.form.get('address_note')
        tip = request.form.get('drop_tip')
        if tip in DROP_TIPS and note:
            note = f'{note.strip()[:200 - len(tip) - 3]} · {tip}'
        area = addr.area_key if addr else current_user.area_key
        try:
            ratelimit.hit('order', current_user.id)
            slot, _, day = (request.form.get('slot') or 'now').partition('|')
            try:
                day = date.fromisoformat(day) if day else None
            except ValueError:
                day = None
            if slot != 'now' and day is None:
                raise flow.FlowError('Choose a delivery time again.')
            order = flow.create(current_user, [(l, q, str(l.id) in ex) for l, q in lines], slot,
                                area, note, promo_code=_cart().get('promo'), window_date=day)
        except (flow.FlowError, ratelimit.Limited) as e:
            db.session.rollback()
            flash(str(e))
        else:
            if not addr and request.form.get('save_address') and note:
                db.session.add(Address(user_id=current_user.id, label=(request.form.get('label') or 'Home')[:30],
                                       area_key=area, note=note.strip()[:200], is_default=not addresses))
                db.session.commit()
            session.pop('cart', None)
            return redirect(url_for('buyer.pay', order_id=order.id))
    subtotal = sum(round(line_price(l, ex) * q) for l, q in lines)
    seller = lines[0][0].seller if lines else None
    d = distance_km(seller.area_key, current_user.area_key) if seller else None
    fee = strategies.delivery_fee_paise(seller.area_key, current_user.area_key) if seller else cfg.get('delivery_fee') * 100
    last = Order.query.filter(Order.buyer_id == current_user.id, Order.address_note != '') \
        .order_by(Order.id.desc()).first()
    promo, discount, promo_error = _cart().get('promo'), 0, None
    if promo and lines:
        from ..services import promos
        try:
            discount = promos.discount_for(promos.find(promo), current_user, subtotal, fee)
        except promos.PromoError as e:
            promo_error = str(e)
    best = None
    if lines and not promo:
        from ..services import promos
        offers = [o for o in promos.offers_for(current_user, subtotal, fee) if o[1]]
        best = max(offers, key=lambda o: o[1]) if offers else None
    return render_template('buyer/cart.html', lines=lines, subtotal=subtotal, seller=seller, dist=d,
                           eta=eta_minutes(d) if d is not None else None, extras=ex, line_price=line_price,
                           far=seller is not None and (d is None or d > cfg.get('radius_km')),
                           fee=fee, min_order=cfg.get('min_order') * 100, addresses=addresses,
                           promo=promo, discount=discount, promo_error=promo_error, best=best,
                           last_address=last.address_note if last else '',
                           windows=windows.choices(current_user.area_key), drop_tips=DROP_TIPS,
                           absent_wait=cfg.get('absent_wait_minutes'))


@bp.route('/pay/<int:order_id>', methods=['GET', 'POST'])
@needs_profile
def pay(order_id):
    order = get_order(order_id, 'buyer')
    if order.status != 'pending_payment':
        return redirect(url_for('buyer.order', order_id=order.id))
    gateway = payments.provider()
    if gateway.is_test:
        if request.method == 'POST':
            try:
                flow.confirm_payment(order, current_user)
            except flow.FlowError as e:
                # Stock is held when the order is made, so this only happens if the order changed meanwhile
                # (for example the payment window ran out and it was cancelled).
                db.session.rollback()
                flash(str(e))
                return redirect(url_for('buyer.order', order_id=order.id))
            return redirect(url_for('buyer.order', order_id=order.id, placed=1))
        return render_template('buyer/pay.html', o=order)
    # Razorpay: one gateway order per Greeni order, made the first time the pay page opens.
    if not order.gateway_order_id:
        try:
            gid = gateway.create_order(order)
        except payments.PaymentError as e:
            flash(str(e))
            return redirect(url_for('buyer.order', order_id=order.id))
        db.session.execute(update(Order).where(Order.id == order.id, Order.gateway_order_id.is_(None))
                           .values(gateway_order_id=gid).execution_options(synchronize_session=False))
        db.session.commit()
        db.session.refresh(order)
    return render_template('buyer/pay.html', o=order, razorpay_key=gateway.key_id)


@bp.route('/pay/<int:order_id>/done', methods=['POST'])
@needs_profile
def pay_done(order_id):
    """Razorpay Checkout's success handler posts here. Nothing is trusted until the signature matches
    and the payment, read back from Razorpay, is for this order and amount."""
    order = get_order(order_id, 'buyer')
    gateway = payments.provider()
    pid = request.form.get('razorpay_payment_id', '')
    if gateway.is_test or not order.gateway_order_id or \
            request.form.get('razorpay_order_id') != order.gateway_order_id or \
            not gateway.signature_ok(order.gateway_order_id, pid, request.form.get('razorpay_signature', '')):
        abort(400)
    try:
        paid = gateway.captured_payment(pid, order.gateway_order_id, order.paid_paise)
    except payments.PaymentError as e:
        flash(f'{e} If money left your account, it will be refunded automatically.')
        return redirect(url_for('buyer.order', order_id=order.id))
    result = flow.take_gateway_payment(order, pid, gateway.fee_of(paid))
    if result == 'placed':
        return redirect(url_for('buyer.order', order_id=order.id, placed=1))
    if result in ('refunded', 'refund_failed'):
        flash('This order had already closed, so your payment is being refunded in full.')
    return redirect(url_for('buyer.order', order_id=order.id))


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
                ratelimit.hit('complaint', current_user.id)
                photo = photos.save(request.files.get('photo'))
                amount = round((to_float(request.form.get('amount'), 0)) * 100)
                flow.complain(o, current_user, request.form.get('kind'), request.form.get('note'), photo, amount,
                              request_key=request.form.get('request_key'))
                flash('Problem reported.')
            elif action == 'rate':
                from ..services import reviews
                scores = {it.id: (request.form[f'fresh_{it.id}'], request.form.get(f'described_{it.id}') != 'no',
                                  request.form.get(f'fresh_note_{it.id}'))
                          for it in o.items if request.form.get(f'fresh_{it.id}')}
                if scores:
                    reviews.review_items(o, current_user, scores)
                for role in ('seller', 'rider'):
                    if request.form.get(role):
                        flow.rate(o, current_user, role, request.form[role], request.form.get(role + '_note'))
                db.session.commit()
                flash('Thanks for rating.')
        except (flow.FlowError, ValueError, ReviewError) as e:
            db.session.rollback()
            flash(str(e))
        return redirect(url_for('buyer.order', order_id=o.id))
    rated = {r.target_role for r in Rating.query.filter_by(order_id=o.id, from_id=current_user.id)}
    from ..models import ItemReview
    reviewed = {r.order_item_id for r in ItemReview.query.filter(ItemReview.order_item_id.in_([it.id for it in o.items]))}
    to_review = [it for it in o.items if it.listing_id and it.id not in reviewed and not o.buyer_absent]
    d = distance_km(o.seller.area_key, o.drop_area)
    return render_template('buyer/order.html', o=o, accept_minutes=cfg.get('accept_minutes'), rated=rated, can_cancel=flow.buyer_can_cancel(o),
                           steps=flow.STEPS[:6], now_step=flow.STEPS.index('picked' if o.status in ('incident', 'handover') else o.status) if o.status in flow.STEPS + ['incident', 'handover'] else -1,
                           goods_left=flow.goods_left(o), eta=eta_minutes(d), to_review=to_review,
                           request_key=__import__('secrets').token_hex(16))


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
    # daily orders go to the buyer's own area, so only offer an address from an order to that same area
    last = Order.query.filter_by(buyer_id=current_user.id, drop_area=current_user.area_key) \
        .order_by(Order.id.desc()).first()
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
            if not s.active:
                subs.stop_tomorrow(s, current_user, 'Daily flowers paused')
        elif action == 'stop':
            s.active, s.stopped_at = False, utcnow()
            subs.stop_tomorrow(s, current_user, 'Daily flowers stopped')
        elif action == 'skip' and s.active:
            try:
                d = subs.skip_next(s, current_user)
            except flow.FlowError as e:
                db.session.rollback()
                flash(str(e))
            else:
                flash(f"Skipped {d.strftime('%a')} {d.day} {d.strftime('%b')}. Your plan carries on after that.")
        db.session.commit()
        return redirect(url_for('buyer.subscriptions'))
    rows = Subscription.query.filter_by(buyer_id=current_user.id, stopped_at=None).order_by(Subscription.id.desc()).all()
    due = Order.query.filter(Order.buyer_id == current_user.id, Order.subscription_id.isnot(None),
                             Order.status == 'pending_payment').all()
    return render_template('buyer/subscriptions.html', rows=rows, due=due, describe=subs.describe_days,
                           next_delivery=subs.next_delivery)


# ---- extras, coupons, favourites, addresses (ideas from the Grub / Uber Eats clone) ----

@bp.route('/cart/extra', methods=['POST'])
@needs_profile
def cart_extra():
    """Turn a grower's add-on (say, tied into a garland) on or off for a cart line."""
    cart = _cart()
    key = request.form.get('listing_id', '')
    if key in (cart.get('lines') or {}):
        ex = set(cart.get('extras') or [])
        ex.symmetric_difference_update({key})
        cart['extras'] = sorted(ex)
        session['cart'] = cart
    return redirect(request.referrer or url_for('buyer.cart'))


@bp.route('/cart/coupons', methods=['GET', 'POST'])
@needs_profile
def coupons():
    from ..services import promos
    lines = _cart_lines()
    ex = _extras()
    subtotal = sum(round(line_price(l, ex) * q) for l, q in lines)
    seller = lines[0][0].seller if lines else None
    fee = strategies.delivery_fee_paise(seller.area_key, current_user.area_key) if seller else cfg.get('delivery_fee') * 100
    if request.method == 'POST':
        cart = _cart()
        if request.form.get('remove'):
            cart.pop('promo', None)
            session['cart'] = cart
            return redirect(url_for('buyer.cart'))
        p = promos.find(request.form.get('code'))
        try:
            off = promos.discount_for(p, current_user, subtotal, fee)
        except promos.PromoError as e:
            flash(str(e))
        else:
            if not cart.get('lines'):
                flash('Add flowers to your cart first.')
            else:
                cart['promo'] = p.code
                session['cart'] = cart
                flash(f'{p.code} applied. You save {money.rupees(off)}.')
                return redirect(url_for('buyer.cart'))
    return render_template('buyer/coupons.html', offers=promos.offers_for(current_user, subtotal, fee))


@bp.route('/favourite/<int:listing_id>', methods=['POST'])
@needs_profile
def favourite(listing_id):
    l = db.session.get(Listing, listing_id) or abort(404)
    row = Favourite.query.filter_by(user_id=current_user.id, listing_id=l.id).first()
    if row:
        db.session.delete(row)
    else:
        db.session.add(Favourite(user_id=current_user.id, listing_id=l.id))
    db.session.commit()
    if 'application/json' in request.headers.get('Accept', ''):
        return jsonify(saved=row is None)
    return redirect(request.referrer or url_for('buyer.item', listing_id=l.id))


@bp.route('/favourites')
@needs_profile
def favourites():
    rows = Favourite.query.filter_by(user_id=current_user.id).order_by(Favourite.id.desc()).all()
    live, gone = [], []
    for f in rows:
        d = distance_km(f.listing.seller.area_key, current_user.area_key)
        (live if f.listing.is_live and d is not None and d <= cfg.get('radius_km') else gone).append((f.listing, d))
    gardens = [db.session.get(User, f.seller_id) for f in Follow.query.filter_by(follower_id=current_user.id)]
    return render_template('buyer/favourites.html', live=live, gone=gone, gardens=[g for g in gardens if g],
                           eta=eta_minutes, favs={f.listing_id for f in rows})


@bp.route('/addresses', methods=['GET', 'POST'])
@needs_profile
def addresses():
    from ..areas import AREAS
    rows = Address.query.filter_by(user_id=current_user.id).order_by(Address.is_default.desc(), Address.id).all()
    if request.method == 'POST':
        action = request.form.get('action', 'add')
        if action == 'add':
            note, area = (request.form.get('note') or '').strip(), request.form.get('area_key')
            if not note or area not in AREAS:
                flash('Choose the area and write the house, street and landmark.')
            elif len(rows) >= 8:
                flash('You can save up to 8 addresses.')
            else:
                db.session.add(Address(user_id=current_user.id, label=(request.form.get('label') or 'Home').strip()[:30],
                                       area_key=area, note=note[:200], is_default=not rows))
                db.session.commit()
        else:
            a = db.session.get(Address, int(request.form.get('id', 0)))
            if not a or a.user_id != current_user.id:
                abort(404)
            if action == 'delete':
                db.session.delete(a)
            elif action == 'default':
                for r in rows:
                    r.is_default = r.id == a.id
                current_user.area_key = a.area_key
            db.session.commit()
        return redirect(request.args.get('next') or url_for('buyer.addresses'))
    return render_template('buyer/addresses.html', rows=rows, areas=AREAS)


@bp.route('/order/<int:order_id>/receipt')
@needs_profile
def receipt(order_id):
    """A receipt naming the grower as the seller, as prominently as Greeni."""
    o = get_order(order_id, 'buyer')
    if not o.paid_at:
        abort(404)
    return render_template('buyer/receipt.html', o=o)
