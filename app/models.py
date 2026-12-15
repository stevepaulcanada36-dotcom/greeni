"""Database models. Money is stored in paise (integer) to avoid rounding errors."""
from datetime import datetime, timezone

from flask_login import UserMixin
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import func

db = SQLAlchemy()


def utcnow():
    # Stored naive in UTC so SQLite and Postgres behave the same.
    return datetime.now(timezone.utc).replace(tzinfo=None)


class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    phone = db.Column(db.String(15), unique=True, nullable=False, index=True)
    name = db.Column(db.String(80), default='')
    area_key = db.Column(db.String(40))
    mode = db.Column(db.String(8), default='buy')  # buy | sell | ride
    is_admin = db.Column(db.Boolean, default=False)
    is_banned = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=utcnow)

    # Seller side: phone OTP -> UPI name match -> rider's first-pickup home check
    seller_status = db.Column(db.String(10), default='none')  # none | active | suspended
    upi_id = db.Column(db.String(80))
    upi_name = db.Column(db.String(80))
    home_checked = db.Column(db.Boolean, default=False)
    seller_strikes = db.Column(db.Integer, default=0)

    # Rider side: ID check by admin -> training -> kit
    rider_status = db.Column(db.String(10), default='none')  # none | pending | approved | suspended
    rider_online = db.Column(db.Boolean, default=False)
    rider_strikes = db.Column(db.Integer, default=0)
    vehicle_note = db.Column(db.String(80))

    @property
    def display_name(self):
        return self.name or ('User ' + self.phone[-4:])

    @property
    def is_seller(self):
        return self.seller_status == 'active'

    @property
    def is_rider(self):
        return self.rider_status == 'approved'

    def rating(self, role):
        """(average stars, count) received in a role: seller, rider or buyer."""
        avg, n = db.session.query(func.avg(Rating.stars), func.count(Rating.id)).filter(
            Rating.to_id == self.id, Rating.target_role == role).one()
        return (round(float(avg), 1) if avg else None, n)

    def completed_sales(self):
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
    phone = db.Column(db.String(15), index=True, nullable=False)
    code_hash = db.Column(db.String(64), nullable=False)
    expires_at = db.Column(db.DateTime, nullable=False)
    attempts = db.Column(db.Integer, default=0)
    used = db.Column(db.Boolean, default=False)
    ip = db.Column(db.String(45), index=True)   # who asked, for the per-address limit
    created_at = db.Column(db.DateTime, default=utcnow)


class Listing(db.Model):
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
    photo = db.Column(db.String(60))
    in_stock = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=utcnow)
    expires_at = db.Column(db.DateTime)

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
                               sqlite_where=db.text("status IN ('rider', 'picked')"),
                               postgresql_where=db.text("status IN ('rider', 'picked')")),)
    id = db.Column(db.Integer, primary_key=True)
    buyer_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    seller_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    rider_id = db.Column(db.Integer, db.ForeignKey('user.id'), index=True)
    status = db.Column(db.String(16), default='pending_payment', index=True)
    drop_area = db.Column(db.String(40))
    address_note = db.Column(db.String(200))   # shown to the rider only after accepting
    slot = db.Column(db.String(10), default='now')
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

    listing = db.relationship('Listing')


class Event(db.Model):
    """Timeline of an order, also the audit log (who did what, when)."""
    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, db.ForeignKey('order.id'), index=True)
    actor_id = db.Column(db.Integer, db.ForeignKey('user.id'))
    text = db.Column(db.String(240))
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
    status = db.Column(db.String(10), default='pending')  # pending | paid
    created_at = db.Column(db.DateTime, default=utcnow)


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
    """Every gateway webhook we act on, once: a repeated delivery hits the unique key and is skipped."""
    id = db.Column(db.Integer, primary_key=True)
    provider_event_id = db.Column(db.String(80), unique=True, nullable=False)
    kind = db.Column(db.String(40), nullable=False)
    order_id = db.Column(db.Integer, db.ForeignKey('order.id'), index=True)
    note = db.Column(db.String(200))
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
