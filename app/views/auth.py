"""Phone OTP sign-in, profile and the Buy / Sell / Ride mode switch."""
from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required, login_user, logout_user

from ..areas import AREAS
from ..models import Notification, User, db
from ..services import otp

bp = Blueprint('auth', __name__)


def home_for(user):
    """The dashboard to open after sign-in: the one the person last used, if they still have that role."""
    if user.mode == 'sell' and user.is_seller:
        return 'seller.today'
    if user.mode == 'ride' and user.is_rider:
        return 'rider.jobs'
    return 'buyer.home'


def _safe_next(target):
    # a path on this site only: not //host, and not /\\host, which some browsers read as //host
    ok = target and target.startswith('/') and not target.startswith(('//', '/\\')) and '\\' not in target
    return target if ok else None


@bp.route('/login', methods=['GET', 'POST'])
def login():
    if current_user.is_authenticated:
        return redirect(url_for('buyer.home'))
    if request.method == 'POST':
        phone = otp.normalise(request.form.get('phone'))
        if not phone:
            flash('Enter a 10-digit Indian mobile number.')
            return render_template('auth/login.html'), 400
        try:
            code = otp.send_code(phone, ip=request.remote_addr)
        except ValueError as e:
            flash(str(e))
            return render_template('auth/login.html'), 429
        session['otp_phone'] = phone
        session['dev_code'] = code
        return redirect(url_for('auth.verify', next=_safe_next(request.args.get('next'))))
    return render_template('auth/login.html')


@bp.route('/verify', methods=['GET', 'POST'])
def verify():
    phone = session.get('otp_phone')
    if not phone:
        return redirect(url_for('auth.login'))
    if request.method == 'POST':
        from ..services import ratelimit
        try:
            ratelimit.hit('verify_ip', request.remote_addr or '-')
            db.session.commit()
        except ratelimit.Limited as e:
            flash(str(e))
            return render_template('auth/verify.html', phone=phone, dev_code=session.get('dev_code')), 429
        if not otp.check_code(phone, request.form.get('code')):
            flash('Wrong or expired code.')
            return render_template('auth/verify.html', phone=phone, dev_code=session.get('dev_code')), 400
        user = User.query.filter_by(phone=phone).first()
        if user is None:
            user = User(phone=phone)
            db.session.add(user)
        if user.is_banned:
            flash('This account is blocked. Contact support.')
            return redirect(url_for('auth.login'))
        if phone == current_app.config['ADMIN_PHONE']:
            user.is_admin = True
        db.session.commit()
        session.pop('otp_phone', None)
        session.pop('dev_code', None)
        login_user(user, remember=True)
        if not user.name or not user.area_key:
            return redirect(url_for('auth.profile'))
        return redirect(_safe_next(request.args.get('next')) or url_for(home_for(user)))
    return render_template('auth/verify.html', phone=phone, dev_code=session.get('dev_code'))


@bp.route('/logout', methods=['POST'])
def logout():
    logout_user()
    return redirect(url_for('auth.login'))


@bp.route('/profile', methods=['GET', 'POST'])
@login_required
def profile():
    if request.method == 'POST':
        name = (request.form.get('name') or '').strip()[:80]
        area = request.form.get('area_key')
        verified = current_user.seller_status in ('pending', 'active', 'suspended') or current_user.rider_status in ('pending', 'approved')
        if not name or area not in AREAS:
            flash('Enter your name and choose your area.')
        elif verified and name != current_user.name:
            # The name was checked against the UPI account and ID; changing it needs a fresh check.
            flash('Your name was verified for selling or riding. Contact Greeni support to change it.')
        else:
            current_user.name, current_user.area_key = name, area
            db.session.commit()
            flash('Saved.')
            return redirect(_safe_next(request.args.get('next')) or url_for('buyer.home'))
    return render_template('auth/profile.html',
                           seller_rating=current_user.rating('seller'),
                           rider_rating=current_user.rating('rider'),
                           buyer_rating=current_user.rating('buyer'))


@bp.route('/mode/<mode>', methods=['POST'])
@login_required
def switch_mode(mode):
    targets = {'buy': 'buyer.home', 'sell': 'seller.today', 'ride': 'rider.jobs'}
    if mode not in targets:
        return redirect(url_for('buyer.home'))
    if mode == 'sell' and not current_user.is_seller:         # not approved yet: the application, not the tabs
        return redirect(url_for('seller.onboard'))
    if mode == 'ride' and not current_user.is_rider:
        return redirect(url_for('rider.onboard'))
    current_user.mode = mode
    db.session.commit()
    return redirect(url_for(targets[mode]))


@bp.route('/lang/<code>', methods=['POST'])
def set_lang(code):
    """Tamil or English, before or after sign-in. Goes back to the page the visitor was on."""
    from .. import i18n
    if code not in i18n.LANGS:
        code = 'en'
    if current_user.is_authenticated:
        current_user.lang = code
        db.session.commit()
    resp = redirect(_safe_next(request.form.get('next')) or url_for('buyer.home'))
    resp.set_cookie(i18n.COOKIE, code, max_age=365 * 86400, samesite='Lax', httponly=True,
                    secure=request.is_secure)
    return resp


@bp.route('/notifications')
@login_required
def notifications():
    rows = Notification.query.filter_by(user_id=current_user.id).order_by(Notification.id.desc()).limit(60).all()
    unread = [n.id for n in rows if not n.read]
    page = render_template('auth/notifications.html', rows=rows, unread=set(unread))
    if unread:
        Notification.query.filter(Notification.id.in_(unread)).update({'read': True}, synchronize_session=False)
        db.session.commit()
    return page


@bp.route('/push/subscribe', methods=['POST'])
@login_required
def push_subscribe():
    from ..services import push
    if not push.enabled():
        abort(404)
    try:
        push.subscribe(current_user, request.get_json(silent=True) or {})
    except ValueError:
        abort(400)
    db.session.commit()
    return {'ok': True}
