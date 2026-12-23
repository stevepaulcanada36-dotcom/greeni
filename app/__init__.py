"""Greeni: home-grown fruit, vegetables and flowers, delivered by local riders.
Application factory in the style of tcp_platform."""
import logging
import os
import time
from datetime import timedelta

import click
from flask import Flask, abort, render_template, request
from flask_login import LoginManager, current_user, login_required
from flask_migrate import Migrate
from flask_wtf.csrf import CSRFProtect

from . import areas, i18n
from .config import config_map
from .models import Order, User, db, india_today, utcnow
from .services import money
from .services.notify import unread_count
from .services import orders as flow

login_manager = LoginManager()
csrf = CSRFProtect()
migrate = Migrate()
_last_sweep = [0.0]


def create_app(config_name=None):
    app = Flask(__name__, instance_relative_config=True)
    app.config.from_object(config_map[config_name or os.getenv('FLASK_ENV', 'default')])
    os.makedirs(app.instance_path, exist_ok=True)
    logging.basicConfig(level=logging.INFO)
    from .observability import setup as setup_observability
    from .services import push as _push  # noqa: F401 - registers the send-after-commit hook
    setup_observability(app)
    i18n.load()

    if not app.debug and not app.testing:
        from .checks import problems
        errors, warnings = problems(app.config)
        for w in warnings:
            app.logger.warning(w)
        if errors:
            raise RuntimeError('Greeni is not configured for production:\n- ' + '\n- '.join(errors))
        # Render's proxy terminates HTTPS: trust one hop for the scheme and client address.
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    db.init_app(app)
    from .schema import MIGRATIONS
    migrate.init_app(app, db, directory=MIGRATIONS, render_as_batch=True)  # batch mode lets SQLite alter tables
    csrf.init_app(app)
    login_manager.init_app(app)
    login_manager.login_view = 'auth.login'
    login_manager.login_message = 'Sign in to continue.'

    @login_manager.user_loader
    def load_user(uid):
        user = db.session.get(User, int(uid))
        return None if user is None or user.is_banned else user

    from .views import admin, auth, buyer, rider, seller, social, support, webhooks
    app.register_blueprint(auth.bp)
    app.register_blueprint(buyer.bp)
    app.register_blueprint(social.bp)
    app.register_blueprint(seller.bp, url_prefix='/sell')
    app.register_blueprint(rider.bp, url_prefix='/ride')
    app.register_blueprint(admin.bp, url_prefix='/admin')
    app.register_blueprint(webhooks.bp)
    app.register_blueprint(support.bp)

    @app.before_request
    def run_timers():
        # Timeouts and payouts, at most once a minute per process.
        if app.testing or time.time() - _last_sweep[0] < 60:
            return
        if request.path.startswith(('/static/', '/healthz', '/internal/', '/webhooks/')):
            return                  # before the stamp, or a health check would use up this minute's run
        _last_sweep[0] = time.time()
        from .services.jobs import run_sweep
        try:
            run_sweep('request')
        except Exception:  # never block a page because of the sweep
            db.session.rollback()
            app.logger.exception('sweep failed')

    @app.route('/internal/sweep', methods=['POST'])
    @csrf.exempt
    def scheduled_sweep():
        """For the scheduler: Authorization: Bearer <SWEEP_TOKEN>. Hidden (404) when no token is set."""
        import hmac
        token = app.config['SWEEP_TOKEN']
        given = request.headers.get('Authorization', '').removeprefix('Bearer ').strip()
        if not token:
            abort(404)
        if not hmac.compare_digest(given.encode(), token.encode()):
            abort(403)
        from .services.jobs import run_sweep
        run = run_sweep('schedule')
        return {'ok': run.error is None, 'changed': run.changed, 'error': run.error}, 200 if run.error is None else 500

    @app.route('/media/<name>')
    @login_required
    def media(name):
        from .services import photos, storage
        from .services.media_access import can_see
        if not photos.is_valid_name(name) or not can_see(current_user, name):
            abort(404)
        return storage.response(name)

    @app.route('/healthz')
    def health():
        # Render's health check: also proves the database answers.
        from sqlalchemy import text
        try:
            db.session.execute(text('select 1'))
        except Exception:
            db.session.rollback()
            app.logger.exception('health check: database unreachable')
            return {'ok': False}, 503
        return {'ok': True}

    @app.after_request
    def security_headers(resp):
        h = resp.headers
        h.setdefault('X-Content-Type-Options', 'nosniff')
        if not app.config.get('ALLOW_FRAMING'):      # only DevelopmentConfig can set it (demo recordings)
            h.setdefault('X-Frame-Options', 'DENY')
        h.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
        h.setdefault('Permissions-Policy', 'camera=(self), geolocation=(), microphone=()')
        if not app.debug and not app.testing:
            h.setdefault('Strict-Transport-Security', 'max-age=31536000; includeSubDomains')
        if resp.mimetype == 'text/html' and current_user.is_authenticated:
            h.setdefault('Cache-Control', 'no-store')   # signed-in pages are personal: never cached
        return resp

    @app.route('/credits')
    def credits():
        import json
        with open(os.path.join(app.static_folder, 'photos', 'credits.json'), encoding='utf-8') as fh:
            photos = json.load(fh)
        return render_template('shared/credits.html', photos=photos)

    @app.template_global('day_part')
    def day_part():
        """Morning, afternoon or evening in India, for the home banner and greeting."""
        h = (utcnow() + timedelta(hours=5, minutes=30)).hour
        return 'morning' if 4 <= h < 12 else 'afternoon' if 12 <= h < 17 else 'evening'   # 0-4 am is evening

    def _window_text(order):
        from .services import windows
        w = order.delivery_window
        if w is None:
            return None
        label = windows.WINDOWS.get(w.code, (w.code,))[0]
        return f"{day_short(w.service_date)} {i18n.t(w.service_date.strftime('%b'))}, {i18n.t(label)}"

    def _area_name(key):
        a = areas.AREAS.get(key)
        return f'{i18n.t(a[0])}, {i18n.t(a[1])}' if a else i18n.t('Area not set')

    @app.template_global('date_short')
    def date_short(day):
        """'16 Dec' in the visitor's language."""
        return f"{day.day} {i18n.t(day.strftime('%b'))}"

    @app.template_global('day_short')
    def day_short(day):
        """'Tue 16' in the visitor's language."""
        return f"{i18n.t(day.strftime('%a'))} {day.day}"

    @app.context_processor
    def helpers():
        return {
            'rupees': money.rupees,
            'area_name': _area_name,
            'area_groups': [(i18n.t(city), [(k, i18n.t(n)) for k, n in opts]) for city, opts in areas.grouped()],
            'status_label': i18n.Labels(flow.LABELS),
            'payment_is_test': app.config['PAYMENT_PROVIDER'] == 'simulated',
            'today': india_today,
            'window_text': _window_text,
            't': i18n.t,
            'lang': i18n.current_lang(),
            'LANGS': i18n.LANGS,
            'LANG_SHORT': i18n.SHORT,
            'unread': unread_count(current_user) if current_user.is_authenticated else 0,
        }

    @app.template_filter('qty')
    def qty(x):
        try:
            return f'{float(x):g}'
        except (TypeError, ValueError):
            return x or ''

    @app.template_filter('unit')
    def unit_filter(code):
        from .catalog import UNIT_LABEL
        return i18n.t(UNIT_LABEL.get(code, code))

    @app.template_global('cat_label')
    def cat_label(key):
        from .catalog import LABEL
        return i18n.t(LABEL.get(key, 'Other'))

    @app.template_global('colour_label')
    def colour_label(key):
        from .catalog import COLOUR_LABEL
        return i18n.t(COLOUR_LABEL.get(key, key))

    @app.template_filter('use_label')
    def use_label(key):
        from .catalog import USE_LABEL
        return i18n.t(USE_LABEL.get(key, key))

    app.add_template_filter(i18n.t, 't')
    from .services.upi import masked as _upi_masked
    app.add_template_filter(_upi_masked, 'upi_mask')
    app.add_template_filter(i18n.tx, 'tx')

    @app.template_global('js_strings')
    def js_strings():
        return {k: i18n.t(k) for k in i18n.JS_STRINGS}

    @app.template_global('unit_label')
    def unit_label(code):
        from .catalog import UNIT_LABEL
        return i18n.t(UNIT_LABEL.get(code, code))

    @app.template_global('unit_short')
    def unit_short(code):
        from .catalog import UNIT_SHORT
        return i18n.t(UNIT_SHORT.get(code, code))

    @app.template_global('fresh_check')
    def fresh_check(listing):
        from .services import freshness
        return freshness.current(listing)

    @app.context_processor
    def freshness_words():
        from .services import freshness as f
        return {'VERDICT': f.VERDICT_LABEL, 'PICKED': f.PICKED_LABEL, 'KEPT': f.KEPT_LABEL}

    @app.template_global('amount')
    def amount(n, code):
        """A quantity with its unit, read the way a grower says it: 50 of '100 g' is '5 kg', 3 is '300 g';
        other units as '3 mulam', '12 pieces'."""
        n = float(n or 0)
        if code == 'g100':
            grams = round(n * 100)
            return f"{grams / 1000:g} {i18n.t('kg')}" if grams >= 1000 else f"{grams} {i18n.t('g')}"
        return f'{n:g} {unit_short(code)}'

    @app.template_filter('ago')
    def ago(dt):
        from .models import utcnow
        mins = int((utcnow() - dt).total_seconds() // 60)
        if mins < 1:
            return i18n.t('just now')
        if mins < 60:
            return i18n.t('{n} min ago', n=mins)
        if mins < 60 * 24:
            return i18n.t('{n} h ago', n=mins // 60)
        return i18n.t('{n} d ago', n=mins // 1440)

    @app.template_filter('when')
    def when(dt):
        if not dt:
            return ''
        # Shown in India time (UTC+5:30).
        from datetime import timedelta
        d = dt + timedelta(hours=5, minutes=30)
        return f"{d.day} {i18n.t(d.strftime('%b'))}, {d.strftime('%I:%M').lstrip('0')} {d.strftime('%p')}"

    @app.errorhandler(404)
    def not_found(e):
        return render_template('shared/error.html', code=404, msg=i18n.t('That page does not exist.')), 404

    @app.errorhandler(413)
    def too_big(e):
        return render_template('shared/error.html', code=413, msg=i18n.t('That photo is too large. Use one under 8 MB.')), 413

    @app.errorhandler(500)
    def server_error(e):
        db.session.rollback()
        return render_template('shared/error.html', code=500, msg=i18n.t('Something went wrong on our side. Please try again.')), 500

    @app.errorhandler(403)
    def forbidden(e):
        return render_template('shared/error.html', code=403, msg=i18n.t("You don't have access to that.")), 403

    @app.cli.command('init-db')
    def init_db():
        """Create or upgrade the tables to the latest migration (same as `flask db upgrade`,
        but also adopts databases made before migrations existed)."""
        from .schema import ensure_schema
        ensure_schema()
        click.echo('Tables ready.')
        if app.config['FRESHNESS_AI']:
            from .services import vision
            click.echo('Freshness model ready.' if vision.fetch() else 'No freshness model: photos will be stamped, not judged.')

    @app.route('/sw.js')
    def service_worker():
        """Shows Web Push messages and opens the right page when one is tapped. Served from / for full scope."""
        from flask import send_from_directory
        resp = send_from_directory(app.static_folder, 'sw.js', mimetype='application/javascript')
        resp.headers['Cache-Control'] = 'no-cache'
        return resp

    @app.cli.command('vapid-keys')
    def vapid_keys():
        """Make a Web Push key pair. Put both values in the server's environment; never commit them."""
        import base64
        from cryptography.hazmat.primitives import serialization
        from py_vapid import Vapid
        v = Vapid()
        v.generate_keys()
        raw = v.public_key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        priv = v.private_key.private_numbers().private_value.to_bytes(32, 'big')
        enc = lambda b: base64.urlsafe_b64encode(b).decode().rstrip('=')
        click.echo(f'VAPID_PUBLIC_KEY={enc(raw)}')
        click.echo(f'VAPID_PRIVATE_KEY={enc(priv)}')

    @app.cli.command('check')
    def check_command():
        """Test the connections to the database, Razorpay and photo storage, and list open problems."""
        from .services.monitor import check_integrations, problems
        bad = False
        for name, ok, detail in check_integrations():
            mark = {True: 'OK  ', False: 'FAIL', None: '--  '}[ok]
            bad = bad or ok is False
            click.echo(f'{mark} {name}: {detail}')
        for p in problems():
            click.echo(f"{p['level'].upper():7} {p['text']}")
        if bad:
            raise SystemExit(1)

    @app.cli.command('sweep')
    def sweep_cmd():
        """Run timeouts and payouts now (for a cron job)."""
        from .services.jobs import run_sweep
        run = run_sweep('cli')
        if run.error:
            raise click.ClickException(run.error)
        click.echo(f'{run.changed} orders updated.')

    @app.cli.command('make-admin')
    @click.argument('who')
    def make_admin(who):
        """Phone number or email address of someone who has signed in once."""
        user = User.query.filter((User.phone == who) | (User.email == who.strip().lower())).first()
        if not user:
            raise click.ClickException('No user with that phone or email. Sign in once first.')
        user.is_admin = True
        db.session.commit()
        click.echo('Done.')

    @app.cli.command('seed-demo')
    def seed_demo():
        """Sample sellers, a rider and listings for trying the app locally."""
        from .schema import ensure_schema
        from .seed import seed
        ensure_schema()
        click.echo(seed())
        if app.config['FRESHNESS_AI']:
            from .services import vision
            click.echo('Freshness model ready.' if vision.fetch() else 'No freshness model: photos will be stamped, not judged.')

    # Tests build tables straight from the models. Development upgrades on start so `flask run` just works.
    # Production upgrades in the build step (`flask init-db` or `flask seed-demo`), never at start-up.
    if app.testing:
        with app.app_context():
            db.create_all()
    elif app.debug and os.getenv('GREENI_SKIP_SCHEMA') != '1':
        from .schema import ensure_schema
        with app.app_context():
            ensure_schema()
    return app


__all__ = ['create_app', 'db', 'Order', 'current_user']
