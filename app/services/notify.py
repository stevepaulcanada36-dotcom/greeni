"""Notification manager with pluggable senders, as in the Swiggy/Zomato
low-level designs (NotificationMgr + push / SMS senders). In-app works now;
SMS and push are logged until a provider is connected."""
import logging

from ..models import Notification, db

log = logging.getLogger(__name__)


class InAppSender:
    def send(self, user, text, url):
        db.session.add(Notification(user_id=user.id, text=text[:200], url=url))


class SmsSender:
    """Only for messages that matter when the app is closed."""
    def send(self, user, text, url):
        log.info('SMS (not connected) to ...%s: %s', user.phone[-4:], text)


SENDERS = {'app': InAppSender(), 'sms': SmsSender()}


def notify(user, text, url='/', channels=('app',)):
    if user is None:
        return
    for ch in channels:
        SENDERS[ch].send(user, text, url)


def unread_count(user):
    return Notification.query.filter_by(user_id=user.id, read=False).count()
