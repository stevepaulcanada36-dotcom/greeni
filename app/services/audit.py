"""Admin accountability: every admin change is logged with before/after values, and sensitive changes
(large refunds, money settings) need a second staff member to approve them."""
import json

from ..models import AdminLog, Approval, User, db, utcnow


def log(actor, action, target=None, before=None, after=None, reason=None):
    db.session.add(AdminLog(actor_id=actor.id, action=action[:40],
                            target_type=type(target).__name__ if target is not None else None,
                            target_id=getattr(target, 'id', None),
                            before=json.dumps(before, default=str) if before is not None else None,
                            after=json.dumps(after, default=str) if after is not None else None,
                            reason=(reason or '')[:200] or None))


class ApprovalError(Exception):
    pass


def approvers_exist(requester):
    """True if someone other than the requester can approve. With a single admin, the two-person rule
    can't be met; the change then goes through and the log says it was single-person."""
    return any(u.id != requester.id and u.can('approve_changes') and not u.is_banned
               for u in User.query.filter_by(is_admin=True).all())


def request(kind, payload, summary, requester):
    a = Approval(kind=kind, payload=json.dumps(payload), summary=summary[:200], requested_by=requester.id)
    db.session.add(a)
    log(requester, f'request_{kind}', a, after=payload, reason=summary)
    return a


def decide(approval, approver, approve, note=''):
    """Returns the approval. Raises ApprovalError if the approver may not decide it."""
    if approval.status != 'pending':
        raise ApprovalError('Already decided.')
    if approval.requested_by == approver.id:
        raise ApprovalError('A different person must approve this.')
    if not approver.can('approve_changes'):
        raise ApprovalError("Your role can't approve this.")
    approval.status = 'approved' if approve else 'rejected'
    approval.decided_by, approval.decided_at, approval.note = approver.id, utcnow(), (note or '')[:200]
    log(approver, f"{'approve' if approve else 'reject'}_{approval.kind}", approval, reason=note)
    return approval


def payload(approval):
    return json.loads(approval.payload)
