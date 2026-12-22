"""Who may open an uploaded photo. Listing and post photos are for any signed-in user; order, complaint and
garden-application photos only for the people on that order (or the applicant) and staff."""
from ..models import Complaint, FreshnessCheck, GardenPhoto, Listing, Order, Post


def can_see(user, name):
    if user.is_admin:
        return True
    if Listing.query.filter_by(photo=name).first() or Post.query.filter_by(photo=name, hidden=False).first():
        return True
    if FreshnessCheck.query.filter_by(photo=name).first():
        return True                    # made to be shown to buyers
    o = Order.query.filter((Order.pickup_photo == name) | (Order.home_photo == name)).first()
    if o:
        return user.id in (o.buyer_id, o.seller_id, o.rider_id)
    c = Complaint.query.filter_by(photo=name).first()
    if c:
        return user.id in (c.order.buyer_id, c.order.seller_id)
    if GardenPhoto.query.filter_by(photo=name, user_id=user.id).first():
        return True
    if Post.query.filter_by(photo=name, author_id=user.id).first():
        return True                    # a hidden post: still visible to its author
    return False
