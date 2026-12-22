"""Deleting what the privacy page says we keep only for a while.

Sign-in codes: 1 day. Complaint photos: 1 year after the complaint. Live freshness photos: 30 days, or
1 year when an order was placed on them. The complaint, refund and order records stay
(tax and consumer law need them for years); only the photo goes. Safe to run again and again: a photo whose file
could not be deleted keeps its reference, so the next run retries it.
"""
import logging
from datetime import timedelta

from ..models import Complaint, DeliveryIncident, GardenPhoto, Listing, Order, OtpCode, Post, db, utcnow
from . import storage

log = logging.getLogger(__name__)
CODES_FOR = timedelta(days=1)
COMPLAINT_PHOTOS_FOR = timedelta(days=365)


def _still_used(name, complaint_id):
    """Another record shows the same file (never expected, but never delete what something else shows)."""
    checks = [
        Complaint.query.filter(Complaint.photo == name, Complaint.id != complaint_id),
        Listing.query.filter(Listing.photo == name),
        Post.query.filter(Post.photo == name),
        GardenPhoto.query.filter(GardenPhoto.photo == name),
        Order.query.filter((Order.pickup_photo == name) | (Order.home_photo == name)),
        DeliveryIncident.query.filter((DeliveryIncident.photo == name) | (DeliveryIncident.handover_photo == name)),
    ]
    return any(q.first() is not None for q in checks)


def run(now=None, limit=200):
    """Returns (codes deleted, photos deleted)."""
    now = now or utcnow()
    codes = OtpCode.query.filter(OtpCode.created_at < now - CODES_FOR).delete(synchronize_session=False)
    photos = 0
    old = Complaint.query.filter(Complaint.photo.isnot(None), Complaint.created_at < now - COMPLAINT_PHOTOS_FOR) \
        .order_by(Complaint.id).limit(limit).all()
    for c in old:
        name = c.photo
        if not _still_used(name, c.id):
            try:
                storage.delete(name)
            except Exception:  # noqa: BLE001 - keep the reference and retry on the next run
                log.exception('Could not delete complaint photo %s; will retry', name)
                continue
        c.photo = None
        photos += 1
    from .freshness import clean_up
    for f in clean_up(now, limit):
        try:
            storage.delete(f.photo)
        except Exception:  # noqa: BLE001
            log.exception('Could not delete freshness photo %s; will retry', f.photo)
            continue
        f.photo = None
        photos += 1
    db.session.commit()
    return codes, photos
