"""Request IDs, one JSON log line per request, and optional Sentry error reports."""
import json
import logging
import time
import uuid

from flask import g, request


class JsonFormatter(logging.Formatter):
    def format(self, record):
        out = {'t': self.formatTime(record, '%Y-%m-%dT%H:%M:%S'), 'level': record.levelname,
               'logger': record.name, 'msg': record.getMessage()}
        try:
            out['request_id'] = g.request_id
        except (AttributeError, RuntimeError):
            pass
        for key in ('path', 'method', 'status', 'ms', 'user'):
            if hasattr(record, key):
                out[key] = getattr(record, key)
        if record.exc_info:
            out['error'] = self.formatException(record.exc_info)
        return json.dumps(out)


def setup(app):
    if not app.debug and not app.testing:
        handler = logging.StreamHandler()
        handler.setFormatter(JsonFormatter())
        root = logging.getLogger()
        root.handlers[:] = [handler]
        root.setLevel(logging.INFO)
        logging.getLogger('werkzeug').setLevel(logging.WARNING)

    if app.config.get('SENTRY_DSN'):
        import sentry_sdk
        from sentry_sdk.integrations.flask import FlaskIntegration
        sentry_sdk.init(dsn=app.config['SENTRY_DSN'], integrations=[FlaskIntegration()], traces_sample_rate=0.0,
                        send_default_pii=False, environment='production' if not app.debug else 'development')

    access = logging.getLogger('greeni.request')

    @app.before_request
    def _start():
        given = request.headers.get('X-Request-Id', '')
        g.request_id = given[:64] if given.replace('-', '').isalnum() and len(given) >= 8 else uuid.uuid4().hex[:16]
        g.started = time.perf_counter()

    @app.after_request
    def _finish(resp):
        rid = getattr(g, 'request_id', None)
        if rid:
            resp.headers['X-Request-Id'] = rid
        if not request.path.startswith(('/static/', '/healthz')):
            from flask_login import current_user
            access.info('request', extra={'path': request.path, 'method': request.method, 'status': resp.status_code,
                                          'ms': round((time.perf_counter() - getattr(g, 'started', time.perf_counter())) * 1000),
                                          'user': current_user.id if current_user and current_user.is_authenticated else None})
        return resp
