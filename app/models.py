"""Database models. Money is stored in paise (integer) to avoid rounding errors."""
from datetime import datetime, timedelta, timezone

from flask_login import UserMixin
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import func

db = SQLAlchemy()


def utcnow():
    # Stored naive in UTC so SQLite and Postgres behave the same.
    return datetime.now(timezone.utc).replace(tzinfo=None)


def india_today():
    """Today's date in India. The server runs on UTC, which is still yesterday until 5:30 am there."""
    return (utcnow() + timedelta(hours=5, minutes=30)).date()


class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    phone = db.Column(db.String(15), unique=True, index=True)   # empty only until an email sign-up fills in the profile
    phone_verified_at = db.Column(db.DateTime)     # a code sent to it was entered; empty = typed in, never checked
    email = db.Column(db.String(200), unique=True, index=True)  # only ever saved after its code was entered
    email_verified_at = db.Column(db.DateTime)
    name = db.Column(db.String(80), default='')
    area_key = db.Column(db.String(40))
    mode = db.Column(db.String(8), default='buy')  # buy | sell | ride
    lang = db.Column(db.String(2))                 # en | ta | hi (None: the cookie, else English)
    is_admin = db.Column(db.Boolean, default=False)     # can open the admin pages; staff_role says what they may do
    staff_role = db.Column(db.String(12))                # support | operations | admin (empty + is_admin = admin)
    is_banned = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=utcnow)

    # Seller side: phone OTP -> UPI name match -> rider's first-pickup home check
    seller_status = db.Column(db.String(10), default='none')  # none | pending | active | rejected | suspended
    upi_id = db.Column(db.String(80))
    upi_name = db.Column(db.String(80))
    home_checked = db.Column(db.Boolean, default=False)
    seller_strikes = db.Column(db.Integer, default=0)
    # Seller application and verification record
    garden_name = db.Column(db.String(80))           # the shop's public name ("Malli Mood"), shown instead of the person
    shop_handle = db.Column(db.String(24), unique=True)  # @mallimood: lowercase letters, digits, dots, underscores
    garden_about = db.Column(db.String(300))
    business_address = db.Column(db.String(200))    # the address shown to buyers as the law asks: a shop, stall or
                                                    # pickup point the grower chooses, never assumed to be home
    address_consent_at = db.Column(db.DateTime)     # grower confirmed it is not their home, or agreed to show it
    care_phone = db.Column(db.String(15))           # customer-care number shown to buyers (may differ from login)
    gstin = db.Column(db.String(15))                # kept for our records, not shown publicly
    msme_no = db.Column(db.String(30))
    id_type = db.Column(db.String(20))              # aadhaar | voter_id | pan | driving_licence
    id_last4 = db.Column(db.String(4))              # only the last 4 digits are stored
    agreement_version = db.Column(db.String(10))
    agreed_at = db.Column(db.DateTime)
    applied_at = db.Column(db.DateTime)
    verified_name = db.Column(db.String(80))        # the name checked at approval; changing it needs re-verification
    seller_reviewed_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    seller_reviewed_at = db.Column(db.DateTime)
    seller_review_note = db.Column(db.String(200))

    # Rider side: ID check by admin -> training -> kit
    rider_status = db.Column(db.String(10), default='none')  # none | pending | approved | suspended
    rider_online = db.Column(db.Boolean, default=False)
    rider_strikes = db.Column(db.Integer, default=0)
    vehicle_note = db.Column(db.String(80))
    rider_id_checked = db.Column(db.Boolean, default=False)
    rider_licence_checked = db.Column(db.Boolean, default=False)
    rider_trained = db.Column(db.Boolean, default=False)
    rider_reviewed_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    rider_reviewed_at = db.Column(db.DateTime)
    rider_review_note = db.Column(db.String(200))

    @property
    def display_name(self):
        return self.name or ('User ' + self.phone[-4:] if self.phone else 'New user')

    @property
    def phone_unchecked(self):
        """The number was typed in by someone who signs in by email. It may not be theirs."""
        return bool(self.phone and self.email and not self.phone_verified_at)

    @property
    def contact(self):
        """For staff pages."""
        phone = self.phone and self.phone + (' (number not checked)' if self.phone_unchecked else '')
        return ', '.join(x for x in (phone, self.email) if x) or 'no contact yet'

    @property
    def shop_name(self):
        """What buyers see for a grower: their shop's name, not the person. The verified legal name stays in
        the shop page's Seller details, as the e-commerce rules require."""
        return self.garden_name or self.display_name

    @property
    def role(self):
        """Staff role for permission checks, or None for non-staff."""
        if not self.is_admin:
            return None
        return self.staff_role or 'admin'

    def can(self, permission):
        from .permissions import allowed
        return allowed(self.role, permission)

    @property
    def is_seller(self):
        return self.seller_status == 'active'

    @property
    def is_rider(self):
        return self.rider_status == 'approved'

    def rating(self, role):
        """(average stars, count) received in a role: seller, rider or buyer. Uses the page's prefetched
        numbers when stats.prefetch() loaded them, so a list of growers costs two queries, not two per grower."""
        from .services.stats import cached
        hit = cached('rating', (self.id, role))
        if hit is not None:
            return hit
        avg, n = db.session.query(func.avg(Rating.stars), func.count(Rating.id)).filter(
            Rating.to_id == self.id, Rating.target_role == role).one()
        return (round(float(avg), 1) if avg else None, n)

    def completed_sales(self):
        from .services.stats import cached
        hit = cached('sales', self.id)
        if hit is not None:
            return hit
        return Order.query.filter_by(seller_id=self.id, status='settled').count()

    def seller_badge(self):
        """Blueprint rule: no stars until 5 completed orders."""
        sales = self.completed_sales()
        if sales < 5:
            return 'New, home checked' if self.home_checked else 'New seller'
        avg, n = self.rating('seller')
        return f'{avg} stars ({n})' if avg else 'No ratings yet'


class OtpCode(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    phone = db.Column(db.String(254), index=True, nullable=False)   # where it was sent: a phone number or an email address
    code_hash = db.Column(db.String(64), nullable=False)
    expires_at = db.Column(db.DateTime, nullable=False)
    attempts = db.Column(db.Integer, default=0)
    used = db.Column(db.Boolean, default=False)
    ip = db.Column(db.String(45), index=True)   # who asked, for the per-address limit
    created_at = db.Column(db.DateTime, default=utcnow)
    superseded = db.Column(db.Boolean, default=False)   # a newer code was sent; this one can never be used


class StoredPhoto(db.Model):
    """Photos kept in the database (STORAGE=db), for hosting without a separate photo store."""
    name = db.Column(db.String(60), primary_key=True)
    data = db.Column(db.LargeBinary, nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow)


class Listing(db.Model):
    __table_args__ = (db.Index('ix_listing_facets', 'category', 'flower_type', 'colour'),)
    id = db.Column(db.Integer, primary_key=True)
    seller_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    item = db.Column(db.String(60), nullable=False)
    category = db.Column(db.String(10), nullable=False)  # flower | leaf | veg | fruit (see catalog.py)
    unit = db.Column(db.String(10), nullable=False)      # mulam | g100 | bunch | piece | kg
    uses = db.Column(db.String(60), default='')          # comma list: pooja,hair,garland,decor,gift
    extra_name = db.Column(db.String(40))                # optional add-on, e.g. "Tied into a garland"
    extra_paise = db.Column(db.Integer, default=0)       # added to the price per unit
    price_paise = db.Column(db.Integer, nullable=False)  # per unit
    qty_available = db.Column(db.Float, nullable=False)
    harvest_date = db.Column(db.Date)
    note = db.Column(db.String(200), default='')
    flower_type = db.Column(db.String(40))     # catalog.FLOWER_TYPES, chosen by the grower; empty = not said
    colour = db.Column(db.String(20))          # catalog.COLOURS
    photo = db.Column(db.String(60))
    in_stock = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=utcnow)
    expires_at = db.Column(db.DateTime)
    # Evening price: the grower may let what's left of today's picking drop by this many percent after
    # the evening hour (services/markdowns.py). The old price comes back the next morning.
    evening_pct = db.Column(db.Integer)
    evening_from_paise = db.Column(db.Integer)   # the price before tonight's drop, while it is on
    evening_at = db.Column(db.DateTime)          # when tonight's drop was made; None = not dropped

    seller = db.relationship('User')

    @property
    def use_list(self):
        return [u for u in (self.uses or '').split(',') if u]

    @property
    def is_live(self):
        from .catalog import is_on
        return self.in_stock and self.qty_available > 0 and is_on(self.category) and (
            self.expires_at is None or self.expires_at > utcnow())


class Order(db.Model):
    # A rider holds at most one job at a time, enforced by the database (orders.rider_accept also checks).
    __table_args__ = (db.Index('uq_order_rider_active', 'rider_id', unique=True,
                               sqlite_where=db.text("status IN ('rider', 'picked', 'incident', 'handover')"),
                               postgresql_where=db.text("status IN ('rider', 'picked', 'incident', 'handover')")),
                      # one daily-flower order per subscription per morning, even if two sweeps race
                      db.Index('uq_order_subscription_day', 'subscription_id', 'for_date', unique=True))
    id = db.Column(db.Integer, primary_key=True)
    buyer_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    seller_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    rider_id = db.Column(db.Integer, db.ForeignKey('user.id'), index=True)
    status = db.Column(db.String(16), default='pending_payment', index=True)
    drop_area = db.Column(db.String(40))
    address_note = db.Column(db.String(200))   # shown to the rider only after accepting
    slot = db.Column(db.String(10), default='now')     # now | morning | evening
    delivery_window_id = db.Column(db.Integer, db.ForeignKey('delivery_window.id'), index=True)
    window_released_at = db.Column(db.DateTime)
    riders_told_at = db.Column(db.DateTime)      # when riders were told it is ready to take (window orders wait)        # place given back (cancelled); set once
    delivery_window = db.relationship('DeliveryWindow')
    subscription_id = db.Column(db.Integer, db.ForeignKey('subscription.id'))

    subtotal_paise = db.Column(db.Integer, default=0)        # what the buyer ordered
    delivery_fee_paise = db.Column(db.Integer, default=0)
    final_subtotal_paise = db.Column(db.Integer)              # after the rider weighs
    refunded_paise = db.Column(db.Integer, default=0)
    discount_paise = db.Column(db.Integer, default=0)        # coupon, paid for by Greeni
    promo_code = db.Column(db.String(20))
    commission_pct = db.Column(db.Integer, default=20)
    gateway_pct = db.Column(db.Integer, default=2)

    payment_ref = db.Column(db.String(60))
    gateway_order_id = db.Column(db.String(60), unique=True, index=True)   # Razorpay order id, made when the pay page opens
    gateway_fee_paise = db.Column(db.Integer)          # what the gateway actually charged (from Razorpay), for reconciliation
    for_date = db.Column(db.Date)                      # daily-flower orders: the morning they are for
    # Delivery safeguards
    rider_at_seller_at = db.Column(db.DateTime)      # the rider tapped "I'm at the gate"
    rider_at_buyer_at = db.Column(db.DateTime)
    pickup_code_tries = db.Column(db.Integer, default=0)
    delivery_code_tries = db.Column(db.Integer, default=0)
    absent_reported_at = db.Column(db.DateTime)        # rider said the buyer isn't answering; the wait starts here
    absent_calls = db.Column(db.Integer, default=0)    # calls the rider says they made
    delivery_otp = db.Column(db.String(4))
    pickup_otp = db.Column(db.String(4))        # seller reads it to the rider at pickup
    pickup_photo = db.Column(db.String(60))
    home_photo = db.Column(db.String(60))
    buyer_absent = db.Column(db.Boolean, default=False)
    cancel_reason = db.Column(db.String(120))

    created_at = db.Column(db.DateTime, default=utcnow)
    paid_at = db.Column(db.DateTime)
    accepted_at = db.Column(db.DateTime)
    ready_at = db.Column(db.DateTime)
    rider_at = db.Column(db.DateTime)
    picked_at = db.Column(db.DateTime)
    delivered_at = db.Column(db.DateTime)
    complaint_deadline = db.Column(db.DateTime)
    settled_at = db.Column(db.DateTime)
    cancelled_at = db.Column(db.DateTime)

    buyer = db.relationship('User', foreign_keys=[buyer_id])
    seller = db.relationship('User', foreign_keys=[seller_id])
    rider = db.relationship('User', foreign_keys=[rider_id])
    items = db.relationship('OrderItem', backref='order', cascade='all, delete-orphan')
    events = db.relationship('Event', backref='order', order_by='Event.id')
    complaints = db.relationship('Complaint', backref='order')

    @property
    def code(self):
        return f'GR{self.id:05d}'

    @property
    def paid_paise(self):
        return self.subtotal_paise + self.delivery_fee_paise - (self.discount_paise or 0)

    @property
    def refundable_paise(self):
        return max(self.paid_paise - (self.refunded_paise or 0), 0)


class OrderItem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, db.ForeignKey('order.id'), nullable=False)
    listing_id = db.Column(db.Integer, db.ForeignKey('listing.id'))
    item = db.Column(db.String(60))
    unit = db.Column(db.String(10))
    price_paise = db.Column(db.Integer)
    qty = db.Column(db.Float)
    weighed_qty = db.Column(db.Float)
    freshness_check_id = db.Column(db.Integer, db.ForeignKey('freshness_check.id', name='fk_order_item_freshness_check'))
                                                 # what the buyer was shown when ordering

    listing = db.relationship('Listing')
    freshness_check = db.relationship('FreshnessCheck')


class FreshnessCheck(db.Model):
    """One live photo of a listing (services/freshness.py). Starts as an unused one-time code; captured_at, from
    the server's clock, is set when the photo arrives."""
    id = db.Column(db.Integer, primary_key=True)
    listing_id = db.Column(db.Integer, db.ForeignKey('listing.id'), nullable=False, index=True)
    seller_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    token = db.Column(db.String(48), nullable=False, unique=True)
    issued_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    captured_at = db.Column(db.DateTime, index=True)
    item = db.Column(db.String(60))              # the listing's name then: renaming it ends the check
    photo = db.Column(db.String(60), index=True)
    photo_hash = db.Column(db.String(16))
    picked = db.Column(db.String(10))            # the grower's word: freshness.PICKED
    kept = db.Column(db.String(10))              # the grower's word: freshness.KEPT
    verdict = db.Column(db.String(10))           # fresh | unsure | tired | photo (no AI opinion)
    score = db.Column(db.Float)
    mixed = db.Column(db.Boolean, nullable=False, default=False)     # one part looks worse than the rest
    model = db.Column(db.String(40))
    sample = db.Column(db.Boolean, nullable=False, default=False)    # demo data, not a live photo


class Event(db.Model):
    """Timeline of an order, also the audit log (who did what, when)."""
    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, db.ForeignKey('order.id'), index=True)
    actor_id = db.Column(db.Integer, db.ForeignKey('user.id'))
    text = db.Column(db.String(240))
    from_status = db.Column(db.String(20))      # set on events that changed the order's status
    to_status = db.Column(db.String(20))
    created_at = db.Column(db.DateTime, default=utcnow)


class Complaint(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, db.ForeignKey('order.id'), nullable=False)
    buyer_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    kind = db.Column(db.String(20))     # spoiled | wrong_item | short_weight | damaged | other
    note = db.Column(db.String(300))
    photo = db.Column(db.String(60))
    requested_paise = db.Column(db.Integer, default=0)
    refund_paise = db.Column(db.Integer, default=0)
    status = db.Column(db.String(10), default='open')  # open | refunded | rejected
    created_at = db.Column(db.DateTime, default=utcnow)
    resolved_at = db.Column(db.DateTime)
    request_key = db.Column(db.String(40), unique=True)   # from the form: a double-tap can't file it twice


class Rating(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, db.ForeignKey('order.id'), nullable=False)
    from_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    to_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    target_role = db.Column(db.String(8), nullable=False)  # seller | rider | buyer
    stars = db.Column(db.Integer, nullable=False)
    note = db.Column(db.String(200), default='')
    created_at = db.Column(db.DateTime, default=utcnow)
    __table_args__ = (db.UniqueConstraint('order_id', 'from_id', 'target_role'),)


class Payout(db.Model):
    __table_args__ = (db.UniqueConstraint('order_id', 'kind', name='uq_payout_order_kind'),)  # one payout of each kind
    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, db.ForeignKey('order.id'), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'))  # empty for our own share
    kind = db.Column(db.String(10))  # seller | rider | platform | gateway
    amount_paise = db.Column(db.Integer, nullable=False)
    status = db.Column(db.String(10), default='pending')  # pending | paid | failed (platform and gateway rows: info)
    created_at = db.Column(db.DateTime, default=utcnow)
    sent_paise = db.Column(db.Integer)            # what actually went out
    reference = db.Column(db.String(60))          # UPI transaction id or bank reference
    paid_at = db.Column(db.DateTime)
    paid_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    note = db.Column(db.String(200))
    batch_id = db.Column(db.Integer, db.ForeignKey('payout_batch.id'), index=True)   # the transfer it is part of


class Follow(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    follower_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    seller_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    __table_args__ = (db.UniqueConstraint('follower_id', 'seller_id'),)


class Setting(db.Model):
    key = db.Column(db.String(40), primary_key=True)
    value = db.Column(db.Integer, nullable=False)


class Post(db.Model):
    """A grower's update: what's ready now, what's growing, or a tip.
    Shown on the grower's profile; for 24 hours it is also a story in the shop."""
    id = db.Column(db.Integer, primary_key=True)
    author_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    kind = db.Column(db.String(8), default='ready')  # ready | growing | tip
    caption = db.Column(db.String(500), default='')
    photo = db.Column(db.String(60), nullable=False)
    listing_id = db.Column(db.Integer, db.ForeignKey('listing.id'))
    ready_on = db.Column(db.Date)                    # for 'growing' posts
    hidden = db.Column(db.Boolean, default=False)    # hidden by an admin
    created_at = db.Column(db.DateTime, default=utcnow, index=True)

    author = db.relationship('User')
    listing = db.relationship('Listing')

    @property
    def is_story(self):
        from datetime import timedelta
        return self.created_at > utcnow() - timedelta(hours=24)


class Notification(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    text = db.Column(db.String(200), nullable=False)
    url = db.Column(db.String(120), default='/')
    read = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=utcnow)


class Subscription(db.Model):
    """Daily flowers: e.g. 2 mulam of jasmine every Tuesday and Friday for pooja.
    Each evening the next morning's order is made and the buyer is asked to pay
    (UPI Autopay can replace that step once payments are connected)."""
    id = db.Column(db.Integer, primary_key=True)
    buyer_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    listing_id = db.Column(db.Integer, db.ForeignKey('listing.id'), nullable=False)
    qty = db.Column(db.Float, nullable=False)
    days = db.Column(db.String(13), default='0,1,2,3,4,5,6')  # Monday = 0
    address_note = db.Column(db.String(200), default='')
    active = db.Column(db.Boolean, default=True)
    last_made = db.Column(db.Date)        # the delivery date of the last order made
    stopped_at = db.Column(db.DateTime)   # stopped for good (kept for the history of its mornings)
    created_at = db.Column(db.DateTime, default=utcnow)

    buyer = db.relationship('User')
    listing = db.relationship('Listing')

    @property
    def day_list(self):
        return [int(d) for d in (self.days or '').split(',') if d.strip().isdigit()]


class Address(db.Model):
    """Saved delivery addresses: Home, Work, Mother's house, the temple..."""
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    label = db.Column(db.String(30), default='Home')
    area_key = db.Column(db.String(40), nullable=False)
    note = db.Column(db.String(200), nullable=False)   # house, street, landmark
    is_default = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=utcnow)


class Promo(db.Model):
    """Coupon codes. The discount comes out of Greeni's share, never the grower's or rider's."""
    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(20), unique=True, nullable=False)
    title = db.Column(db.String(80), nullable=False)
    kind = db.Column(db.String(10), default='pct')     # pct | flat | delivery (free delivery)
    value = db.Column(db.Integer, default=0)           # percent, or rupees for flat
    max_off = db.Column(db.Integer, default=0)         # rupees cap for pct (0 = no cap)
    min_order = db.Column(db.Integer, default=0)       # rupees of goods
    first_order_only = db.Column(db.Boolean, default=False)
    per_user = db.Column(db.Integer, default=1)        # times one buyer may use it
    active = db.Column(db.Boolean, default=True)
    expires_on = db.Column(db.Date)


class Favourite(db.Model):
    """A buyer's saved flowers (gardens are followed instead)."""
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    listing_id = db.Column(db.Integer, db.ForeignKey('listing.id'), nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow)
    listing = db.relationship('Listing')
    __table_args__ = (db.UniqueConstraint('user_id', 'listing_id'),)


class PaymentEvent(db.Model):
    """Every gateway webhook, keyed on the gateway's event id. Only a 'processed' event is skipped when it
    comes again; one that is received, failed, or stuck in processing (a crash) is handled again."""
    id = db.Column(db.Integer, primary_key=True)
    provider_event_id = db.Column(db.String(80), unique=True, nullable=False)
    kind = db.Column(db.String(40), nullable=False)
    status = db.Column(db.String(12), default='received', index=True)   # received | processing | processed | failed
    attempts = db.Column(db.Integer, default=0)
    payload = db.Column(db.Text)                       # the signed body, to re-run a failed event
    order_id = db.Column(db.Integer, db.ForeignKey('order.id'), index=True)
    note = db.Column(db.String(200))
    created_at = db.Column(db.DateTime, default=utcnow)
    updated_at = db.Column(db.DateTime, default=utcnow)


class Refund(db.Model):
    """Every refund we owe, written in the same transaction as the order change that caused it, then sent
    by refunds.process(). key is ours and goes to the gateway in the refund notes, so after a timeout we look
    the refund up instead of sending a second one."""
    id = db.Column(db.Integer, primary_key=True)
    key = db.Column(db.String(40), unique=True, nullable=False)
    order_id = db.Column(db.Integer, db.ForeignKey('order.id'), nullable=False, index=True)
    payment_id = db.Column(db.String(60))              # gateway payment refunded
    amount_paise = db.Column(db.Integer, nullable=False)
    reason = db.Column(db.String(120))
    status = db.Column(db.String(12), default='pending', index=True)    # pending | sending | sent | processed | failed
    gateway_refund_id = db.Column(db.String(60), index=True)
    attempts = db.Column(db.Integer, default=0)
    error = db.Column(db.String(200))
    created_at = db.Column(db.DateTime, default=utcnow)
    updated_at = db.Column(db.DateTime, default=utcnow)
    order = db.relationship('Order')


class StockMove(db.Model):
    """Every change to a listing's free stock and why: held by an order, given back, or set by the grower."""
    id = db.Column(db.Integer, primary_key=True)
    listing_id = db.Column(db.Integer, db.ForeignKey('listing.id'), nullable=False, index=True)
    delta = db.Column(db.Float, nullable=False)
    reason = db.Column(db.String(20), nullable=False)   # order_hold | order_cancel | grower_set
    order_id = db.Column(db.Integer, db.ForeignKey('order.id'))
    actor_id = db.Column(db.Integer, db.ForeignKey('user.id'))
    created_at = db.Column(db.DateTime, default=utcnow)


class JobRun(db.Model):
    """One run of a timed job (the sweep), so the admin page can show that the scheduler is alive."""
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(30), nullable=False, index=True)
    trigger = db.Column(db.String(10))          # schedule | request | cli
    started_at = db.Column(db.DateTime, default=utcnow, index=True)
    finished_at = db.Column(db.DateTime)
    changed = db.Column(db.Integer, default=0)
    error = db.Column(db.String(300))


class PriceHistory(db.Model):
    """Every price a listing has had, so an advertised reduction can show the real earlier price."""
    id = db.Column(db.Integer, primary_key=True)
    listing_id = db.Column(db.Integer, db.ForeignKey('listing.id'), nullable=False, index=True)
    price_paise = db.Column(db.Integer, nullable=False)
    actor_id = db.Column(db.Integer, db.ForeignKey('user.id'))
    created_at = db.Column(db.DateTime, default=utcnow)


class GardenPhoto(db.Model):
    """Photos sent with a seller application, seen only by the grower and staff."""
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    photo = db.Column(db.String(60), nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow)


class AdminLog(db.Model):
    """Who did what in the admin pages, with the values before and after."""
    id = db.Column(db.Integer, primary_key=True)
    actor_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    action = db.Column(db.String(40), nullable=False)
    target_type = db.Column(db.String(20))
    target_id = db.Column(db.Integer)
    before = db.Column(db.Text)       # JSON
    after = db.Column(db.Text)        # JSON
    reason = db.Column(db.String(200))
    created_at = db.Column(db.DateTime, default=utcnow, index=True)
    actor = db.relationship('User', foreign_keys=[actor_id])


class Approval(db.Model):
    """A sensitive change one staff member asks for and a different one must approve:
    large complaint refunds and changes to money settings."""
    id = db.Column(db.Integer, primary_key=True)
    kind = db.Column(db.String(20), nullable=False)          # refund | settings
    payload = db.Column(db.Text, nullable=False)              # JSON
    summary = db.Column(db.String(200))
    status = db.Column(db.String(10), default='pending', index=True)   # pending | approved | rejected
    requested_by = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    decided_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    note = db.Column(db.String(200))
    created_at = db.Column(db.DateTime, default=utcnow)
    decided_at = db.Column(db.DateTime)
    requester = db.relationship('User', foreign_keys=[requested_by])
    decider = db.relationship('User', foreign_keys=[decided_by])


class Ticket(db.Model):
    """A support request or grievance, with the deadlines the e-commerce rules set:
    acknowledged within 48 hours, resolved within one month. Order complaints open one automatically."""
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    order_id = db.Column(db.Integer, db.ForeignKey('order.id'))
    complaint_id = db.Column(db.Integer, db.ForeignKey('complaint.id'))
    category = db.Column(db.String(20), default='other')   # order_problem | payment | refund | account | grower | rider | other
    subject = db.Column(db.String(120), nullable=False)
    status = db.Column(db.String(12), default='open', index=True)   # open | acknowledged | resolved
    escalated = db.Column(db.Boolean, default=False)
    assigned_to = db.Column(db.Integer, db.ForeignKey('user.id'))
    created_at = db.Column(db.DateTime, default=utcnow)
    ack_due = db.Column(db.DateTime)
    resolve_due = db.Column(db.DateTime)
    acknowledged_at = db.Column(db.DateTime)
    resolved_at = db.Column(db.DateTime)
    resolution = db.Column(db.String(300))
    reopened = db.Column(db.Integer, default=0)      # times the person wrote again after it was resolved
    user = db.relationship('User', foreign_keys=[user_id])
    messages = db.relationship('TicketMessage', order_by='TicketMessage.id', lazy=True)

    @property
    def code(self):
        return f'GT{self.id:06d}'


class TicketMessage(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    ticket_id = db.Column(db.Integer, db.ForeignKey('ticket.id'), nullable=False, index=True)
    sender_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    body = db.Column(db.String(1000), nullable=False)
    from_staff = db.Column(db.Boolean, default=False)
    internal = db.Column(db.Boolean, default=False)   # staff-only note
    created_at = db.Column(db.DateTime, default=utcnow)
    sender = db.relationship('User')


class RateCounter(db.Model):
    """Rate-limit counts in fixed time windows, raised with one conditional UPDATE so two requests at the
    same moment can't both slip under the limit (works across server processes)."""
    id = db.Column(db.Integer, primary_key=True)
    key = db.Column(db.String(80), nullable=False)
    window_start = db.Column(db.DateTime, nullable=False)
    count = db.Column(db.Integer, nullable=False, default=0)
    __table_args__ = (db.UniqueConstraint('key', 'window_start', name='uq_rate_counter_window'),)


class ItemReview(db.Model):
    """The buyer's verdict on one flower from one order: fresh? as described? Shown on the listing,
    so buyers judge the flower itself, not only the grower."""
    id = db.Column(db.Integer, primary_key=True)
    order_item_id = db.Column(db.Integer, db.ForeignKey('order_item.id'), nullable=False, unique=True)
    listing_id = db.Column(db.Integer, db.ForeignKey('listing.id'), nullable=False, index=True)
    buyer_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    freshness = db.Column(db.Integer, nullable=False)          # 1 to 5
    as_described = db.Column(db.Boolean, default=True)
    note = db.Column(db.String(200), default='')
    created_at = db.Column(db.DateTime, default=utcnow)
    buyer = db.relationship('User')


class OrderMessage(db.Model):
    """Chat on one order between buyer, grower and rider. No phone numbers are shared."""
    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, db.ForeignKey('order.id'), nullable=False, index=True)
    sender_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    body = db.Column(db.String(300), nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow)
    sender = db.relationship('User')


class PushSubscription(db.Model):
    """A browser that asked for order updates by Web Push."""
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    endpoint = db.Column(db.String(500), nullable=False, unique=True)
    p256dh = db.Column(db.String(200), nullable=False)
    auth = db.Column(db.String(60), nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow)


class PaymentException(db.Model):
    """Money the gateway reports that doesn't match an order: a person must look at each one."""
    id = db.Column(db.Integer, primary_key=True)
    kind = db.Column(db.String(30), nullable=False)    # amount_mismatch | currency_mismatch | unknown_order | refund_unmatched
    order_id = db.Column(db.Integer, db.ForeignKey('order.id'))
    gateway_payment_id = db.Column(db.String(40))
    gateway_refund_id = db.Column(db.String(40))
    amount_paise = db.Column(db.Integer)
    detail = db.Column(db.String(300))
    status = db.Column(db.String(10), default='open', index=True)   # open | resolved
    resolved_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    resolution = db.Column(db.String(300))
    created_at = db.Column(db.DateTime, default=utcnow)
    resolved_at = db.Column(db.DateTime)
    dedupe_key = db.Column(db.String(100), unique=True)   # one row per problem, however often the webhook repeats


class SubscriptionRun(db.Model):
    """One morning of one subscription. The run row and its order are saved in one transaction, so a crash
    leaves neither (and the next sweep tries again), never a claimed morning without an order."""
    id = db.Column(db.Integer, primary_key=True)
    subscription_id = db.Column(db.Integer, db.ForeignKey('subscription.id'), nullable=False)
    for_date = db.Column(db.Date, nullable=False)
    status = db.Column(db.String(15), nullable=False)   # order_created | skipped | cancelled
    order_id = db.Column(db.Integer, db.ForeignKey('order.id'))
    reason = db.Column(db.String(200))
    created_at = db.Column(db.DateTime, default=utcnow)
    __table_args__ = (db.UniqueConstraint('subscription_id', 'for_date', name='uq_subscription_run_day'),)


class PayoutBatch(db.Model):
    """One UPI transfer to one person. Starting a batch claims its payouts in the database, so two staff
    can't both send money for the same payouts; the batch is paid only when someone records the reference."""
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    amount_paise = db.Column(db.Integer, nullable=False)
    status = db.Column(db.String(10), default='sending', index=True)   # sending | paid | failed | cancelled
    upi_id = db.Column(db.String(80))                  # where it was sent, as it was at the time
    reference = db.Column(db.String(60))
    note = db.Column(db.String(200))
    started_by = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    confirmed_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    created_at = db.Column(db.DateTime, default=utcnow)
    finished_at = db.Column(db.DateTime)
    user = db.relationship('User', foreign_keys=[user_id])
    starter = db.relationship('User', foreign_keys=[started_by])


class DeliveryIncident(db.Model):
    """Something went wrong after pickup: breakdown, accident, damage, can't find or reach the address, or the
    buyer can't show the delivery code. Support decides; if the goods move to another rider, the handover
    is recorded (who had them, who took them, in what condition)."""
    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, db.ForeignKey('order.id'), nullable=False, index=True)
    kind = db.Column(db.String(20), nullable=False)
    note = db.Column(db.String(300))
    photo = db.Column(db.String(60))
    reported_by = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    from_rider_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)   # had the goods
    to_rider_id = db.Column(db.Integer, db.ForeignKey('user.id'))                     # takes them over
    handover_code = db.Column(db.String(6))
    handover_photo = db.Column(db.String(60))
    handover_condition = db.Column(db.String(200))
    handed_over_at = db.Column(db.DateTime)
    status = db.Column(db.String(10), default='open', index=True)   # open | handover | resolved
    resolution = db.Column(db.String(20))      # continue | reassign | delivered | refund
    resolution_note = db.Column(db.String(300))
    rider_at_fault = db.Column(db.Boolean)
    resolved_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    created_at = db.Column(db.DateTime, default=utcnow)
    resolved_at = db.Column(db.DateTime)
    order = db.relationship('Order')
    from_rider = db.relationship('User', foreign_keys=[from_rider_id])
    to_rider = db.relationship('User', foreign_keys=[to_rider_id])


class DeliveryWindow(db.Model):
    """A delivery time for one area on one day ("Tue 17 Dec, 7–10 am, Mylapore") with a limited number of
    places. Rows appear with the first booking (services/windows.py); booked_count only moves through
    conditional UPDATEs."""
    __table_args__ = (db.UniqueConstraint('area_key', 'service_date', 'code', name='uq_delivery_window'),
                      db.CheckConstraint('capacity > 0', name='ck_window_capacity'),
                      db.CheckConstraint('booked_count >= 0', name='ck_window_booked'))
    id = db.Column(db.Integer, primary_key=True)
    area_key = db.Column(db.String(40), nullable=False)
    service_date = db.Column(db.Date, nullable=False, index=True)
    code = db.Column(db.String(20), nullable=False)          # morning | evening
    starts_at = db.Column(db.DateTime, nullable=False)
    ends_at = db.Column(db.DateTime, nullable=False)
    cutoff_at = db.Column(db.DateTime, nullable=False)
    capacity = db.Column(db.Integer, nullable=False)
    booked_count = db.Column(db.Integer, nullable=False, default=0)
    active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, default=utcnow)


class RiderShift(db.Model):
    """One stretch of time a rider was online, for "online today" and earnings per hour. Opened by going
    online, closed by going offline (or by an admin taking them offline)."""
    id = db.Column(db.Integer, primary_key=True)
    rider_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    started_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    ended_at = db.Column(db.DateTime)


class DemandRequest(db.Model):
    """A buyer asking for a sold-out flower for tomorrow morning (services/demand.py). The grower sees only
    totals and neighbourhood names, never who asked; the buyer is told once when it is back."""
    id = db.Column(db.Integer, primary_key=True)
    buyer_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    seller_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    listing_id = db.Column(db.Integer, db.ForeignKey('listing.id'), nullable=False, index=True)
    qty = db.Column(db.Float, nullable=False)
    area_key = db.Column(db.String(40), nullable=False)
    for_date = db.Column(db.Date, nullable=False)
    notified_at = db.Column(db.DateTime)
    order_id = db.Column(db.Integer, db.ForeignKey('order.id'))     # the order that followed, if any
    created_at = db.Column(db.DateTime, default=utcnow)
    __table_args__ = (db.UniqueConstraint('buyer_id', 'listing_id', 'for_date', name='uq_demand_request_day'),)

    listing = db.relationship('Listing')
