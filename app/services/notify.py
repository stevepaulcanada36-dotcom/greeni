"""Notification manager with pluggable senders, as in the Swiggy/Zomato
low-level designs (NotificationMgr + push / SMS senders). In-app always;
when the app is closed, SMS if an alert template is set (services/sms.py), else email (services/mailer.py)."""
import logging

from ..models import Notification, db

log = logging.getLogger(__name__)


class InAppSender:
    """The bell in the app, plus a Web Push to the user's phones when push is set up."""
    def send(self, user, text, url):
        db.session.add(Notification(user_id=user.id, text=text[:200], url=url))   # English; shown translated
        from . import push
        from .. import i18n
        push.queue(user, i18n.for_user(user, text), url)     # a phone alert: in the recipient's language now


class SmsSender:
    """Only for messages that matter when the app is closed."""
    def send(self, user, text, url):
        from . import mailer, sms
        if user.phone and not user.phone_unchecked and sms.enabled() and sms.alerts_on():
            sms.send_alert(user.phone, text)
        elif user.email:                 # free, and works without an approved SMS template
            from .. import i18n
            mailer.queue(user.email, i18n.for_user(user, text), url)


SENDERS = {'app': InAppSender(), 'sms': SmsSender()}


def notify(user, text, url='/', channels=('app',)):
    if user is None:
        return
    for ch in channels:
        SENDERS[ch].send(user, text, url)


def unread_count(user):
    return Notification.query.filter_by(user_id=user.id, read=False).count()
