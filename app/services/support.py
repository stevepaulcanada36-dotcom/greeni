"""Support tickets and grievances, with the e-commerce rules' deadlines: acknowledge within 48 hours and
resolve within one month. The sweep escalates tickets that miss either deadline."""
from datetime import timedelta

from ..models import Ticket, TicketMessage, User, db, utcnow
from .notify import notify

ACK_HOURS = 48
RESOLVE_DAYS = 30
CATEGORIES = {'order_problem': 'Problem with an order', 'payment': 'Payment', 'refund': 'Refund',
              'account': 'My account', 'grower': 'A grower', 'rider': 'A rider',
              'appeal': 'Appeal a strike or a held fee', 'other': 'Something else'}


class SupportError(Exception):
    pass


def open_ticket(user, subject, body, category='other', order_id=None, complaint_id=None):
    if not (subject or '').strip() or not (body or '').strip():
        raise SupportError('Add a subject and tell us what happened.')
    now = utcnow()
    t = Ticket(user_id=user.id, subject=subject.strip()[:120], category=category if category in CATEGORIES else 'other',
               order_id=order_id, complaint_id=complaint_id, ack_due=now + timedelta(hours=ACK_HOURS),
               resolve_due=now + timedelta(days=RESOLVE_DAYS))
    db.session.add(t)
    db.session.flush()
    db.session.add(TicketMessage(ticket_id=t.id, sender_id=user.id, body=body.strip()[:1000]))
    notify(user, f'We got your request {t.code}. We reply within 48 hours.', f'/support/{t.id}')
    for staff in User.query.filter_by(is_admin=True).all():
        if staff.can('support_tickets'):
            notify(staff, f'New support request {t.code}: {t.subject}', f'/admin/ticket/{t.id}')
    return t


def reply(ticket, sender, body, internal=False):
    if not (body or '').strip():
        raise SupportError('Write a message.')
    staff = sender.is_admin and sender.id != ticket.user_id
    db.session.add(TicketMessage(ticket_id=ticket.id, sender_id=sender.id, body=body.strip()[:1000],
                                 from_staff=staff, internal=internal and staff))
    if staff and not internal:
        acknowledge(ticket, sender)
        notify(ticket.user, f'Greeni replied on {ticket.code}.', f'/support/{ticket.id}')
    elif not staff and ticket.status == 'resolved':
        reopen(ticket, sender)


def reopen(ticket, person):
    """The person wrote again after it was resolved: a fresh cycle with fresh deadlines, as if new."""
    now = utcnow()
    ticket.status, ticket.resolved_at, ticket.acknowledged_at, ticket.escalated = 'open', None, None, False
    ticket.ack_due, ticket.resolve_due = now + timedelta(hours=ACK_HOURS), now + timedelta(days=RESOLVE_DAYS)
    ticket.reopened = (ticket.reopened or 0) + 1
    db.session.add(TicketMessage(ticket_id=ticket.id, sender_id=person.id, from_staff=False, internal=True,
                                 body=f'Reopened by {person.display_name}. Previous resolution: {ticket.resolution}'))
    for staff in User.query.filter_by(is_admin=True).all():
        if staff.can('support_tickets'):
            notify(staff, f'{ticket.code} reopened: {ticket.subject}', f'/admin/ticket/{ticket.id}')


def acknowledge(ticket, staff):
    if ticket.status == 'open':
        ticket.status, ticket.acknowledged_at = 'acknowledged', utcnow()
        # first staff member to take it keeps it (a conditional UPDATE, so two can't both be assigned)
        from sqlalchemy import update
        db.session.execute(update(Ticket).where(Ticket.id == ticket.id, Ticket.assigned_to.is_(None))
                           .values(assigned_to=staff.id).execution_options(synchronize_session=False))


def resolve(ticket, staff, resolution):
    if not (resolution or '').strip():
        raise SupportError('Say how it was resolved; the person sees this.')
    acknowledge(ticket, staff)
    ticket.status, ticket.resolved_at, ticket.resolution = 'resolved', utcnow(), resolution.strip()[:300]
    notify(ticket.user, f'{ticket.code} resolved: {ticket.resolution}', f'/support/{ticket.id}')


def escalate_overdue(now=None):
    """Called by the sweep. Returns how many tickets were newly escalated."""
    now = now or utcnow()
    late = Ticket.query.filter(Ticket.escalated.is_(False), Ticket.status != 'resolved').filter(
        ((Ticket.status == 'open') & (Ticket.ack_due < now)) | (Ticket.resolve_due < now)).all()
    for t in late:
        t.escalated = True
        for staff in User.query.filter_by(is_admin=True).all():
            if staff.can('approve_changes'):
                notify(staff, f'{t.code} is past its deadline: {t.subject}', f'/admin/ticket/{t.id}')
    if late:
        db.session.commit()
    return len(late)
