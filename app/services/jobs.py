"""Timed jobs. A scheduler (GitHub Actions, Render cron or any uptime pinger) calls POST /internal/sweep
every few minutes; page requests also run it at most once a minute as a backup. Running it twice at once
is safe: every order change in the sweep is claimed in the database (see orders.py)."""
import logging
from datetime import timedelta

from ..models import JobRun, db, utcnow
from . import orders as flow

log = logging.getLogger(__name__)
KEEP_DAYS = 7


def run_sweep(trigger):
    run = JobRun(name='sweep', trigger=trigger)
    db.session.add(run)
    db.session.commit()
    run_id = run.id
    try:
        from ..seed import renew_samples
        renew_samples()             # demo only; first, so daily-flower orders find the flowers on sale
        changed = flow.sweep()
        error = None
    except Exception as e:      # recorded and logged; the next run tries again
        db.session.rollback()
        log.exception('sweep failed')
        changed, error = 0, f'{type(e).__name__}: {e}'[:300]
    run = db.session.get(JobRun, run_id)
    run.finished_at, run.changed, run.error = utcnow(), changed, error
    JobRun.query.filter(JobRun.started_at < utcnow() - timedelta(days=KEEP_DAYS)).delete()
    db.session.commit()
    return run


def last_runs(limit=5):
    return JobRun.query.filter_by(name='sweep').order_by(JobRun.id.desc()).limit(limit).all()


def last_scheduled():
    return JobRun.query.filter_by(name='sweep', trigger='schedule').order_by(JobRun.id.desc()).first()
