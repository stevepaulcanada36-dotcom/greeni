"""The social side: growers post what's ready or growing, neighbours follow,
like and comment, and every post with produce has a Shop button."""
from datetime import timedelta

from flask import Blueprint, abort, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user

from ..areas import distance_km
from ..models import Comment, Follow, Like, Post, db, utcnow
from ..services import settings as cfg
from ..services.notify import notify
from .common import needs_profile

bp = Blueprint('social', __name__)


def _visible_posts():
    return Post.query.filter(Post.hidden.is_(False)).order_by(Post.created_at.desc())


def _near(post):
    d = distance_km(post.author.area_key, current_user.area_key)
    return d if d is not None and d <= cfg.get('radius_km') else None


@bp.route('/feed')
@needs_profile
def feed():
    tab = request.args.get('tab', 'near')
    following = {f.seller_id for f in Follow.query.filter_by(follower_id=current_user.id)}
    posts = []
    for p in _visible_posts().limit(200):
        if p.author.is_banned or p.author.seller_status != 'active':
            continue
        d = _near(p)
        if tab == 'following':
            if p.author_id in following:
                posts.append((p, d))
        elif d is not None or p.author_id == current_user.id:
            posts.append((p, d))
        if len(posts) >= 40:
            break
    # Story bubbles: growers with a post in the last 2 days, followed first
    since = utcnow() - timedelta(days=2)
    stories, seen = [], set()
    for p, d in posts:
        if p.created_at > since and p.author_id not in seen:
            seen.add(p.author_id)
            stories.append(p)
    stories.sort(key=lambda p: p.author_id not in following)
    liked = {l.post_id for l in Like.query.filter_by(user_id=current_user.id)}
    return render_template('social/feed.html', posts=posts, tab=tab, stories=stories,
                           following=following, liked=liked)


@bp.route('/post/<int:post_id>', methods=['GET', 'POST'])
@needs_profile
def post(post_id):
    p = db.session.get(Post, post_id)
    if not p or (p.hidden and not current_user.is_admin):
        abort(404)
    if request.method == 'POST':
        text = (request.form.get('text') or '').strip()
        recent = Comment.query.filter(Comment.user_id == current_user.id,
                                      Comment.created_at > utcnow() - timedelta(hours=1)).count()
        if not text:
            flash('Write something first.')
        elif recent >= 20:
            flash('Too many comments in an hour. Try again later.')
        else:
            db.session.add(Comment(post=p, user_id=current_user.id, text=text[:300]))
            if p.author_id != current_user.id:
                notify(p.author, f'{current_user.display_name} commented: {text[:80]}', f'/post/{p.id}')
            db.session.commit()
        return redirect(url_for('social.post', post_id=p.id) + '#comments')
    liked = Like.query.filter_by(post_id=p.id, user_id=current_user.id).first() is not None
    followed = Follow.query.filter_by(follower_id=current_user.id, seller_id=p.author_id).first() is not None
    return render_template('social/post.html', p=p, d=_near(p), liked=liked, followed=followed,
                           comments=[c for c in p.comments if not c.hidden])


@bp.route('/post/<int:post_id>/like', methods=['POST'])
@needs_profile
def like(post_id):
    p = db.session.get(Post, post_id) or abort(404)
    row = Like.query.filter_by(post_id=p.id, user_id=current_user.id).first()
    if row:
        db.session.delete(row)
    else:
        db.session.add(Like(post_id=p.id, user_id=current_user.id))
    db.session.commit()
    count = Like.query.filter_by(post_id=p.id).count()
    if 'application/json' in request.headers.get('Accept', ''):
        return jsonify(liked=row is None, count=count)
    return redirect(request.referrer or url_for('social.post', post_id=p.id))


@bp.route('/comment/<int:comment_id>/<action>', methods=['POST'])
@needs_profile
def comment_action(comment_id, action):
    c = db.session.get(Comment, comment_id) or abort(404)
    if action == 'report':
        c.reported = True
        flash('Thanks. An admin will look at it.')
    elif action == 'delete' and (current_user.id in (c.user_id, c.post.author_id) or current_user.is_admin):
        c.hidden = True
    else:
        abort(403)
    db.session.commit()
    return redirect(url_for('social.post', post_id=c.post_id) + '#comments')
