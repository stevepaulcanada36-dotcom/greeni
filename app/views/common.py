from functools import wraps

from flask import abort, flash, redirect, request, url_for
from flask_login import current_user, login_required

from ..models import Order, db


def needs_profile(view):
    """Signed in, with a name, a mobile number and an area."""
    @wraps(view)
    @login_required
    def wrapped(*a, **kw):
        if not current_user.name or not current_user.area_key or not current_user.phone:
            flash('Add your name, mobile number and area first.')
            return redirect(url_for('auth.profile', next=request.path))
        return view(*a, **kw)
    return wrapped


def seller_required(view):
    @wraps(view)
    @needs_profile
    def wrapped(*a, **kw):
        if current_user.seller_status != 'active':
            return redirect(url_for('seller.onboard'))
        return view(*a, **kw)
    return wrapped


def rider_required(view):
    @wraps(view)
    @needs_profile
    def wrapped(*a, **kw):
        if current_user.rider_status != 'approved':
            return redirect(url_for('rider.onboard'))
        return view(*a, **kw)
    return wrapped


def admin_required(view):
    @wraps(view)
    @login_required
    def wrapped(*a, **kw):
        if not current_user.is_admin:
            abort(403)
        return view(*a, **kw)
    return wrapped


def needs(permission):
    """Staff with a role that has this permission (see permissions.py)."""
    def deco(view):
        @wraps(view)
        @login_required
        def wrapped(*a, **kw):
            if not current_user.is_admin or not current_user.can(permission):
                abort(403)
            return view(*a, **kw)
        return wrapped
    return deco


def get_order(order_id, *roles):
    """The order, if the signed-in user plays one of these roles in it (or is admin)."""
    order = db.session.get(Order, order_id) or abort(404)
    ids = {'buyer': order.buyer_id, 'seller': order.seller_id, 'rider': order.rider_id}
    if current_user.is_admin or any(ids[r] == current_user.id for r in roles):
        return order
    abort(403)


def to_float(value, default=None):
    """A finite number from a form, or default. 'nan', 'inf' and huge values count as not a number."""
    import math
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    return v if math.isfinite(v) and abs(v) < 1e7 else default
