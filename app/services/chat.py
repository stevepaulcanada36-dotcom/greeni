"""Order chat: buyer, grower and rider of one order write to each other without sharing phone numbers."""
import re
from datetime import timedelta

from ..models import OrderMessage, db, utcnow
from .notify import notify

OPEN_AFTER_DELIVERY = timedelta(hours=24)
QUICK = {
    'buyer': ['Please ring the bell', 'Leave it with the security guard', 'I am on my way down', 'Call me when you arrive'],
    'seller': ['Packing it now', 'Ready at the gate', 'Running 10 minutes late'],
    'rider': ['On my way', 'I am at the gate', "I can't find the address", 'Stuck in traffic, 10 minutes'],
}
PHONE = re.compile(r'(?:\+?91[\s-]?)?[6-9](?:[\s-]?\d){9}')


class ChatError(Exception):
    pass


def role_in(order, user):
    return {order.buyer_id: 'buyer', order.seller_id: 'seller'}.get(user.id) or \
        ('rider' if order.rider_id and order.rider_id == user.id else None)


def is_open(order, now=None):
    if order.status in ('pending_payment', 'cancelled'):
        return False
    if order.status in ('delivered', 'settled', 'disputed') and order.delivered_at:
        return (now or utcnow()) < order.delivered_at + OPEN_AFTER_DELIVERY
    return True


def send(order, sender, body):
    from . import ratelimit
    role = role_in(order, sender)
    try:
        ratelimit.hit('chat', sender.id)
    except ratelimit.Limited:
        raise ChatError('You are sending messages too fast. Wait a few minutes.')
    if role is None:
        raise ChatError('You are not on this order.')
    if not is_open(order):
        raise ChatError('Chat is closed for this order. Use Help if something is wrong.')
    body = (body or '').strip()
    if not body:
        raise ChatError('Write a message.')
    body = PHONE.sub('[number hidden]', body)[:300]     # numbers stay private; calls go through Greeni
    m = OrderMessage(order_id=order.id, sender_id=sender.id, body=body)
    db.session.add(m)
    others = {order.buyer, order.seller} | ({order.rider} if order.rider else set())
    who = sender.shop_name if sender.id == order.seller_id else sender.display_name   # a grower is their shop
    for u in others - {sender}:
        notify(u, f'{who} on {order.code}: {body[:80]}', f'/chat/{order.id}')
    return m


def messages(order):
    return OrderMessage.query.filter_by(order_id=order.id).order_by(OrderMessage.id).all()
