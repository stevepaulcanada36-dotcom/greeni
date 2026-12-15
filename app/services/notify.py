"""Notification manager with pluggable senders, as in the Swiggy/Zomato
low-level designs (NotificationMgr + push / SMS senders). In-app always;
SMS through MSG91 when an alert template is set (services/sms.py)."""
import logging

from ..models import Notification, db

log = logging.getLogger(__name__)


class InAppSender:
    """The bell in the app, plus a Web Push to the user's phones when push is set up."""
    def send(self, user, text, url):
        db.session.add(Notification(user_id=user.id, text=text[:200], url=url))
        from . import push
        push.queue(user, text, url)


class SmsSender:
    """Only for messages that matter when the app is closed."""
    def send(self, user, text, url):
        from . import sms
        sms.send_alert(user.phone, text)


SENDERS = {'app': InAppSender(), 'sms': SmsSender()}


def notify(user, text, url='/', channels=('app',)):
    if user is None:
        return
    for ch in channels:
        SENDERS[ch].send(user, text, url)


def unread_count(user):
    return Notification.query.filter_by(user_id=user.id, read=False).count()
