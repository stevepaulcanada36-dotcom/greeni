"""Optional Web Push (VAPID): order updates reach the phone's lock screen even when the app is closed.
On only when VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY are set (generate them with `flask vapid-keys`).
Messages are queued in the database transaction and sent only after it commits."""
import json
import logging

from flask import current_app
from sqlalchemy import event
from sqlalchemy.orm import Session

from ..models import PushSubscription, db

log = logging.getLogger(__name__)


def enabled():
    c = current_app.config
    return bool(c.get('VAPID_PUBLIC_KEY') and c.get('VAPID_PRIVATE_KEY'))


def queue(user, text, url):
    if enabled():
        db.session.info.setdefault('greeni_push', []).append((user.id, text[:120], url))


def subscribe(user, data):
    endpoint = (data.get('endpoint') or '')[:500]
    keys = data.get('keys') or {}
    if not endpoint.startswith('https://') or not keys.get('p256dh') or not keys.get('auth'):
        raise ValueError('Bad subscription.')
    row = PushSubscription.query.filter_by(endpoint=endpoint).first()
    if row:
        row.user_id = user.id
    else:
        db.session.add(PushSubscription(user_id=user.id, endpoint=endpoint, p256dh=keys['p256dh'][:200],
                                        auth=keys['auth'][:60]))


def _send(user_id, text, url):
    from pywebpush import WebPushException, webpush
    c = current_app.config
    for sub in PushSubscription.query.filter_by(user_id=user_id).all():
        try:
            webpush({'endpoint': sub.endpoint, 'keys': {'p256dh': sub.p256dh, 'auth': sub.auth}},
                    json.dumps({'title': 'Greeni', 'body': text, 'url': url}),
                    vapid_private_key=c['VAPID_PRIVATE_KEY'],
                    vapid_claims={'sub': c.get('VAPID_CONTACT') or 'mailto:support@example.com'}, timeout=5)
        except WebPushException as e:
            if e.response is not None and e.response.status_code in (404, 410):
                db.session.delete(sub)          # the browser unsubscribed
            else:
                log.warning('push to user %s failed: %s', user_id, e)
        except Exception:  # noqa: BLE001 - a push problem never breaks the page
            log.exception('push to user %s failed', user_id)


@event.listens_for(Session, 'after_commit')
def _flush_queue(session):
    items = session.info.pop('greeni_push', None)
    if not items:
        return
    try:
        for user_id, text, url in items:
            _send(user_id, text, url)
        if db.session.deleted:
            db.session.commit()
    except Exception:  # noqa: BLE001
        log.exception('push sending failed')


@event.listens_for(Session, 'after_rollback')
def _drop_queue(session):
    session.info.pop('greeni_push', None)
