"""Sign-in with a code sent by SMS or email, profile and the Buy / Sell / Ride mode switch."""
from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required, login_user, logout_user
from sqlalchemy.exc import IntegrityError

from .. import i18n
from ..areas import AREAS
from ..models import Notification, User, db, utcnow
from ..services import mailer, otp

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


def _login_page(by, status=200):
    ways = otp.methods()
    return render_template('auth/login.html', by=by, other=next((w for w in ways if w != by), None)), status


@bp.route('/login', methods=['GET', 'POST'])
def login():
    """A mobile number or an email address, whichever this server can send codes to (services/otp.methods)."""
    if current_user.is_authenticated:
        return redirect(url_for('buyer.home'))
    ways = otp.methods()
    asked = request.args.get('by') if request.method == 'GET' else 'email' if 'email' in request.form else 'phone'
    by = asked if asked in ways else (ways or ['phone'])[0]
    if request.method != 'POST':
        return _login_page(by)
    if asked not in ways:
        flash('That way of signing in is not available. Use the form below.')
        return _login_page(by, 400)
    if by == 'email':
        who = email = mailer.normalise(request.form.get('email'))
        problem = 'Enter a valid email address.'
    else:
        who, email = otp.normalise(request.form.get('phone')), None
        problem = 'Enter a 10-digit Indian mobile number.'
    if not who:
        flash(problem)
        return _login_page(by, 400)
    try:
        code = otp.send_code(who, ip=request.remote_addr, email=email)
    except ValueError as e:
        flash(str(e))
        return _login_page(by, 429)
    session.pop('otp_phone', None)
    session.pop('otp_email', None)
    session['otp_' + by] = who
    session['dev_code'] = code
    return redirect(url_for('auth.verify', next=_safe_next(request.args.get('next'))))


def _count_try():
    """One code entry from this network. Raises Limited."""
    from ..services import ratelimit
    ratelimit.hit('verify_ip', request.remote_addr or '-')
    db.session.commit()


def _enter(user):
    """Sign this person in and send them where they were going."""
    if user.is_banned:
        db.session.rollback()
        flash('This account is blocked. Contact support.')
        return redirect(url_for('auth.login'))
    cfg = current_app.config
    if (user.phone and user.phone_verified_at and user.phone == cfg['ADMIN_PHONE']) or \
            (user.email and user.email_verified_at and user.email == cfg['ADMIN_EMAIL']):
        user.is_admin = True
    db.session.commit()
    for key in ('otp_phone', 'otp_email', 'dev_code'):
        session.pop(key, None)
    login_user(user, remember=True)
    if not user.name or not user.area_key or not user.phone:
        return redirect(url_for('auth.profile', next=_safe_next(request.args.get('next'))))
    return redirect(_safe_next(request.args.get('next')) or url_for(home_for(user)))


@bp.route('/verify', methods=['GET', 'POST'])
def verify():
    phone, email = session.get('otp_phone'), session.get('otp_email')
    if not phone and not email:
        return redirect(url_for('auth.login'))

    def page(status=200):
        return render_template('auth/verify.html', phone=phone, email=email, dev_code=session.get('dev_code')), status
    if request.method != 'POST':
        return page()
    try:
        _count_try()
    except ValueError as e:             # ratelimit.Limited
        flash(str(e))
        return page(429)
    if not otp.check_code(email or phone, request.form.get('code')):
        flash('Wrong or expired code.')
        return page(400)
    now = utcnow()
    if email:
        user = User.query.filter_by(email=email).first()
        if user is None:
            user = User(email=email)
            db.session.add(user)
        user.email_verified_at = user.email_verified_at or now
        proven = session.get('proven_phone')        # they just showed this number is theirs too
        if proven and proven == user.phone and not user.is_banned:
            user.phone_verified_at = now
        session.pop('proven_phone', None)
        return _enter(user)
    user = User.query.filter_by(phone=phone).first()
    if user is not None and user.phone_unchecked:
        # Someone who signs in by email typed this number in. It may be the same person, or a stranger's
        # account: ask, and never open it on the phone code alone.
        session.pop('otp_phone', None)
        session.pop('dev_code', None)
        session['proven_phone'] = phone
        return redirect(url_for('auth.phone_taken'))
    if user is None:
        user = User(phone=phone)
        db.session.add(user)
    user.phone_verified_at = user.phone_verified_at or now
    return _enter(user)


@bp.route('/phone-taken', methods=['GET', 'POST'])
def phone_taken():
    """The visitor proved a number that an email account had typed in. Theirs: sign in by email, and the number
    is marked checked. Not theirs: the number is taken off that account and they start their own."""
    phone = session.get('proven_phone')
    if not phone:
        return redirect(url_for('auth.login'))
    if request.method == 'POST':
        old = User.query.filter_by(phone=phone).first()
        if old is not None and not old.phone_unchecked:
            session.pop('proven_phone', None)
            return redirect(url_for('auth.login'))
        if old is not None:
            old.phone = None
            db.session.flush()
        user = User(phone=phone, phone_verified_at=utcnow())
        db.session.add(user)
        session.pop('proven_phone', None)
        return _enter(user)
    return render_template('auth/phone_taken.html', phone=phone)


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
        # A number we checked by SMS stays. One that was only typed in can be corrected until selling or riding starts.
        fixed = current_user.phone and (not current_user.phone_unchecked or verified)
        phone = current_user.phone if fixed else otp.normalise(request.form.get('phone'))
        if not name or area not in AREAS:
            flash('Enter your name and choose your area.')
        elif not phone:
            flash('Enter a 10-digit Indian mobile number.')
        elif verified and name != current_user.name:
            # The name was checked against the UPI account and ID; changing it needs a fresh check.
            flash('Your name was verified for selling or riding. Contact Greeni support to change it.')
        else:
            current_user.name, current_user.area_key, current_user.phone = name, area, phone
            try:
                db.session.commit()
            except IntegrityError:
                db.session.rollback()
                flash('That mobile number already has a Greeni account. Sign in to that one, or contact support.')
            else:
                flash('Saved.')
                return redirect(_safe_next(request.args.get('next')) or url_for('buyer.home'))
    return render_template('auth/profile.html', email_on='email' in otp.methods(),
                           seller_rating=current_user.rating('seller'),
                           rider_rating=current_user.rating('rider'),
                           buyer_rating=current_user.rating('buyer'))


@bp.route('/profile/email', methods=['POST'])
@login_required
def add_email():
    """Add or change the email address: a code goes there first, and nothing is saved until it is entered."""
    email = mailer.normalise(request.form.get('email'))
    if 'email' not in otp.methods():
        abort(404)
    if not email:
        flash('Enter a valid email address.')
    elif email == current_user.email:
        flash('That is already your email address.')
    else:
        try:
            code = otp.send_code(otp.link_key(current_user, email), ip=request.remote_addr, email=email)
        except ValueError as e:
            flash(str(e))
        else:
            session['link_email'], session['link_code'] = email, code
            return redirect(url_for('auth.verify_email'))
    return redirect(url_for('auth.profile'))


@bp.route('/profile/email/verify', methods=['GET', 'POST'])
@login_required
def verify_email():
    email = session.get('link_email')
    if not email:
        return redirect(url_for('auth.profile'))

    def page(status=200):
        return render_template('auth/verify.html', email=email, phone=None, dev_code=session.get('link_code'),
                               linking=True), status
    if request.method != 'POST':
        return page()
    try:
        _count_try()
    except ValueError as e:
        flash(str(e))
        return page(429)
    if not otp.check_code(otp.link_key(current_user, email), request.form.get('code')):
        flash('Wrong or expired code.')
        return page(400)
    session.pop('link_email', None)
    session.pop('link_code', None)
    before = current_user.email
    current_user.email, current_user.email_verified_at = email, utcnow()
    if before:
        mailer.queue(before, i18n.for_user(current_user, "The email address on your Greeni account was changed. "
                                           "If this was not you, contact support now."),
                     '/support')
    try:
        db.session.commit()
    except IntegrityError:              # said only now: they have shown the address is theirs
        db.session.rollback()
        flash('That email address already has its own Greeni account. Sign in with it instead.')
    else:
        flash('Email address checked and saved.')
    return redirect(url_for('auth.profile'))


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
