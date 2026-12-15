"""Grower updates. Greeni is a shop, not a social network: there is no feed,
no likes and no comments. A grower's posts live on their profile, and for
24 hours each one is also a story bubble in the shop that opens in a pop-up
with an ADD button for the linked product."""
from datetime import timedelta

from flask import Blueprint, abort, redirect, render_template, url_for
from flask_login import current_user

from ..areas import distance_km
from ..models import Follow, Post, db, utcnow
from ..services import settings as cfg
from .common import needs_profile

bp = Blueprint('social', __name__)


def stories_for(user, limit=12):
    """Latest story per nearby grower from the last 24 hours, followed growers first."""
    since = utcnow() - timedelta(hours=24)
    following = {f.seller_id for f in Follow.query.filter_by(follower_id=user.id)}
    seen, out = set(), []
    for p in Post.query.filter(Post.hidden.is_(False), Post.created_at > since).order_by(Post.created_at.desc()):
        a = p.author
        if a.id in seen or a.is_banned or a.seller_status != 'active':
            continue
        d = distance_km(a.area_key, user.area_key)
        if a.id != user.id and (d is None or d > cfg.get('radius_km')):
            continue
        seen.add(a.id)
        out.append(p)
    out.sort(key=lambda p: p.author_id not in following)
    return out[:limit], following


@bp.route('/feed')
def feed():
    """Old link from the feed tab, which was removed."""
    return redirect(url_for('buyer.home'))


@bp.route('/post/<int:post_id>')
@needs_profile
def post(post_id):
    p = db.session.get(Post, post_id)
    if not p or (p.hidden and not current_user.is_admin and p.author_id != current_user.id):
        abort(404)
    if p.author_id != current_user.id and not current_user.is_admin:
        # Garden updates are pop-ups in the shop, not pages: open it there while it is up, else the grower's shop
        if p.created_at > utcnow() - timedelta(hours=24):
            return redirect(url_for('buyer.home', story=p.id))
        return redirect(url_for('buyer.seller_page', user_id=p.author_id))
    more = Post.query.filter(Post.author_id == p.author_id, Post.id != p.id, Post.hidden.is_(False)).order_by(
        Post.id.desc()).limit(9).all()
    return render_template('social/post.html', p=p, more=more,
                           d=distance_km(p.author.area_key, current_user.area_key))
