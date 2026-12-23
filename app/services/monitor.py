"""What needs a person's attention: shown at the top of the admin dashboard, and checked by
`flask check` (which also tests the live connections to Razorpay and photo storage)."""
from datetime import timedelta

from flask import current_app

from ..models import Approval, JobRun, PaymentEvent, Payout, Refund, Ticket, db, utcnow


def problems(now=None):
    """[{'level': 'error'|'warning', 'text': ..., 'link': ...}]"""
    now = now or utcnow()
    out = []

    def add(level, text, link):
        out.append({'level': level, 'text': text, 'link': link})

    failed_refunds = Refund.query.filter_by(status='failed').count()
    if failed_refunds:
        add('error', f'{failed_refunds} refund{"s" if failed_refunds != 1 else ""} failed and need a person.', '/admin/money')
    slow = Refund.query.filter(Refund.status.in_(('pending', 'sending')), Refund.created_at < now - timedelta(hours=1)).count()
    if slow:
        add('warning', f'{slow} refund{"s" if slow != 1 else ""} not sent after an hour.', '/admin/money')
    bad_events = PaymentEvent.query.filter(PaymentEvent.status == 'failed').count()
    if bad_events:
        add('error', f'{bad_events} Razorpay webhook{"s" if bad_events != 1 else ""} could not be processed.', '/admin/money')
    from ..models import PaymentException
    odd = PaymentException.query.filter_by(status='open').count()
    if odd:
        add('error', f'{odd} payment problem{"s" if odd != 1 else ""} (wrong amount, unknown payment or refund).', '/admin/money')
    failed_payouts = Payout.query.filter_by(status='failed').count()
    if failed_payouts:
        add('error', f'{failed_payouts} payout{"s" if failed_payouts != 1 else ""} failed.', '/admin/money')
    old_owed = Payout.query.filter(Payout.kind.in_(('seller', 'rider')), Payout.status == 'pending',
                                   Payout.amount_paise > 0, Payout.created_at < now - timedelta(days=2)).count()
    if old_owed:
        add('warning', f'{old_owed} payout{"s" if old_owed != 1 else ""} owed for more than 2 days.', '/admin/money')
    from ..models import DeliveryIncident
    for inc in DeliveryIncident.query.filter(DeliveryIncident.status.in_(('open', 'handover'))).order_by(DeliveryIncident.id):
        add('error' if inc.status == 'open' else 'warning',
            f'Delivery problem on {inc.order.code}: ' + ('waiting for a decision' if inc.status == 'open' else 'waiting for the handover'),
            f'/admin/order/{inc.order_id}')
    from ..models import PayoutBatch
    stuck = PayoutBatch.query.filter(PayoutBatch.status == 'sending', PayoutBatch.created_at < now - timedelta(hours=6)).count()
    if stuck:
        add('warning', f'{stuck} payout transfer{"s" if stuck != 1 else ""} started over 6 hours ago without a reference.', '/admin/money')
    late = Ticket.query.filter(Ticket.escalated.is_(True), Ticket.status != 'resolved').count()
    if late:
        add('error', f'{late} support request{"s" if late != 1 else ""} past the legal deadline.', '/admin/tickets')
    waiting = Approval.query.filter(Approval.status == 'pending', Approval.created_at < now - timedelta(days=1)).count()
    if waiting:
        add('warning', f'{waiting} approval{"s" if waiting != 1 else ""} waiting more than a day.', '/admin/approvals')
    last = JobRun.query.filter(JobRun.error.is_(None), JobRun.finished_at.isnot(None)).order_by(JobRun.id.desc()).first()
    if current_app.config.get('SWEEP_TOKEN') and (not last or last.started_at < now - timedelta(minutes=20)):
        add('error', 'Timers have not run for 20 minutes: check the scheduler.', '/admin/')
    if current_app.config['FRESHNESS_AI']:
        from . import vision
        if not vision.available():
            add('warning', 'The freshness AI model is missing: live photos are stamped but not judged. Run `flask init-db`.', '/admin/')
    failing = JobRun.query.order_by(JobRun.id.desc()).limit(3).all()
    if len(failing) == 3 and all(r.error for r in failing):
        add('error', f'The last 3 timer runs failed: {failing[0].error[:120]}', '/admin/')
    return out


def check_integrations():
    """Talks to each configured service. Returns [(name, ok, detail)]."""
    cfg = current_app.config
    results = []
    try:
        from sqlalchemy import text
        db.session.execute(text('select 1'))
        results.append(('Database', True, db.engine.url.get_backend_name()))
    except Exception as e:  # noqa: BLE001 - report every failure
        results.append(('Database', False, str(e)[:200]))
    if cfg['PAYMENT_PROVIDER'] == 'razorpay':
        from . import payments
        try:
            payments.provider()._call('GET', '/payments?count=1')
            live = cfg['RAZORPAY_KEY_ID'].startswith('rzp_live_')
            results.append(('Razorpay', True, 'live keys' if live else 'test keys'))
        except Exception as e:  # noqa: BLE001
            results.append(('Razorpay', False, str(e)[:200]))
    else:
        results.append(('Razorpay', None, 'simulated payments'))
    if cfg['STORAGE'] == 's3':
        from . import storage
        try:
            s3 = storage.backend()
            s3.client.head_bucket(Bucket=s3.bucket)
            results.append(('Photo storage', True, s3.bucket))
        except Exception as e:  # noqa: BLE001
            results.append(('Photo storage', False, str(e)[:200]))
    else:
        results.append(('Photo storage', None, 'the database' if cfg['STORAGE'] == 'db' else 'server disk'))
    from . import mailer, sms
    results.append(('Email', None, f"{cfg['EMAIL_PROVIDER']} configured: sign in by email to test" if mailer.enabled() else 'off'))
    results.append(('SMS', None, 'MSG91 configured: send yourself a code to test' if sms.enabled() else 'off (codes on screen)'))
    results.append(('Error reports', None, 'Sentry on' if cfg.get('SENTRY_DSN') else 'Sentry off'))
    return results
