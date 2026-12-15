"""Greeni: home-grown fruit, vegetables and flowers, delivered by local riders.
Application factory in the style of tcp_platform."""
import logging
import os
import time
from datetime import date, timedelta

import click
from flask import Flask, render_template, send_from_directory
from flask_login import LoginManager, current_user, login_required
from flask_migrate import Migrate
from flask_wtf.csrf import CSRFProtect

from . import areas
from .config import config_map
from .models import Order, User, db, utcnow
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

    if not app.debug and not app.testing:
        if app.config['SECRET_KEY'] == 'dev-only-secret':
            raise RuntimeError('Set SECRET_KEY before running in production.')
        if app.config['OTP_DEV_MODE']:
            app.logger.warning('OTP_DEV_MODE is on: login codes are shown on screen. Pilot use only.')

    db.init_app(app)
    from .schema import MIGRATIONS
    migrate.init_app(app, db, directory=MIGRATIONS, render_as_batch=True)  # batch mode lets SQLite alter tables
    csrf.init_app(app)
    login_manager.init_app(app)
    login_manager.login_view = 'auth.login'
    login_manager.login_message = 'Sign in with your phone number to continue.'

    @login_manager.user_loader
    def load_user(uid):
        user = db.session.get(User, int(uid))
        return None if user is None or user.is_banned else user

    from .views import admin, auth, buyer, rider, seller, social
    app.register_blueprint(auth.bp)
    app.register_blueprint(buyer.bp)
    app.register_blueprint(social.bp)
    app.register_blueprint(seller.bp, url_prefix='/sell')
    app.register_blueprint(rider.bp, url_prefix='/ride')
    app.register_blueprint(admin.bp, url_prefix='/admin')

    @app.before_request
    def run_timers():
        # Timeouts and payouts, at most once a minute per process.
        if app.testing or time.time() - _last_sweep[0] < 60:
            return
        _last_sweep[0] = time.time()
        try:
            flow.sweep()
        except Exception:  # never block a page because of the sweep
            db.session.rollback()
            app.logger.exception('sweep failed')

    @app.route('/media/<name>')
    @login_required
    def media(name):
        return send_from_directory(app.config['UPLOAD_FOLDER'], name)

    @app.route('/healthz')
    def health():
        return {'ok': True}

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

    @app.context_processor
    def helpers():
        return {
            'rupees': money.rupees,
            'area_name': areas.area_name,
            'area_groups': areas.grouped(),
            'status_label': flow.LABELS,
            'payment_is_test': app.config['PAYMENT_PROVIDER'] == 'simulated',
            'today': date.today,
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
        return UNIT_LABEL.get(code, code)

    @app.template_global('unit_label')
    def unit_label(code):
        from .catalog import UNIT_LABEL
        return UNIT_LABEL.get(code, code)

    @app.template_global('unit_short')
    def unit_short(code):
        from .catalog import UNIT_SHORT
        return UNIT_SHORT.get(code, code)

    @app.template_filter('ago')
    def ago(dt):
        from .models import utcnow
        mins = int((utcnow() - dt).total_seconds() // 60)
        if mins < 1:
            return 'just now'
        if mins < 60:
            return f'{mins} min ago'
        if mins < 60 * 24:
            return f'{mins // 60} h ago'
        return f'{mins // 1440} d ago'

    @app.template_filter('when')
    def when(dt):
        if not dt:
            return ''
        # Shown in India time (UTC+5:30).
        from datetime import timedelta
        return (dt + timedelta(hours=5, minutes=30)).strftime('%d %b, %I:%M %p').lstrip('0')

    @app.errorhandler(404)
    def not_found(e):
        return render_template('shared/error.html', code=404, msg='That page does not exist.'), 404

    @app.errorhandler(403)
    def forbidden(e):
        return render_template('shared/error.html', code=403, msg="You don't have access to that."), 403

    @app.cli.command('init-db')
    def init_db():
        """Create or upgrade the tables to the latest migration (same as `flask db upgrade`,
        but also adopts databases made before migrations existed)."""
        from .schema import ensure_schema
        ensure_schema()
        click.echo('Tables ready.')

    @app.cli.command('sweep')
    def sweep_cmd():
        """Run timeouts and payouts now (for a cron job)."""
        click.echo(f'{flow.sweep()} orders updated.')

    @app.cli.command('make-admin')
    @click.argument('phone')
    def make_admin(phone):
        user = User.query.filter_by(phone=phone).first()
        if not user:
            raise click.ClickException('No user with that phone. Sign in once first.')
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
