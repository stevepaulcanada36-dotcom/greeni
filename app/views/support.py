"""Help, support requests and the public pages the e-commerce rules ask for: who runs Greeni, how to reach
the grievance officer, terms, privacy, cancellation and refund policies, and how listings are ranked."""
from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from ..models import Order, Ticket, db
from ..services import support

bp = Blueprint('support', __name__)

PAGES = {'terms': 'Terms of use', 'privacy': 'Privacy policy', 'cancellation': 'Cancellation policy',
         'refunds': 'Refund policy', 'grievance': 'Grievances', 'ranking': 'How we rank growers and flowers',
         'about': 'About Greeni', 'dark-patterns': 'Fair design self-audit'}


@bp.route('/support', methods=['GET', 'POST'])
@login_required
def home():
    if request.method == 'POST':
        order_id = request.form.get('order_id', type=int)
        if order_id:
            o = db.session.get(Order, order_id)
            if not o or current_user.id not in (o.buyer_id, o.seller_id, o.rider_id):
                abort(403)
        from ..services import ratelimit
        try:
            ratelimit.hit('ticket', current_user.id)
            t = support.open_ticket(current_user, request.form.get('subject'), request.form.get('body'),
                                    request.form.get('category'), order_id)
            db.session.commit()
            flash(f'Sent. Your reference is {t.code}.')
            return redirect(url_for('support.ticket', ticket_id=t.id))
        except (support.SupportError, ValueError) as e:
            db.session.rollback()
            flash(str(e))
    mine = Ticket.query.filter_by(user_id=current_user.id).order_by(Ticket.id.desc()).limit(30).all()
    recent = Order.query.filter((Order.buyer_id == current_user.id) | (Order.seller_id == current_user.id)
                                | (Order.rider_id == current_user.id)) \
        .order_by(Order.id.desc()).limit(10).all()
    pre_order = request.args.get('order', type=int)
    if pre_order and pre_order not in {o.id for o in recent}:     # an older delivery a rider is appealing
        o = db.session.get(Order, pre_order)
        if o and current_user.id in (o.buyer_id, o.seller_id, o.rider_id):
            recent.append(o)
    about = request.args.get('about')
    return render_template('shared/support.html', mine=mine, orders=recent, categories=support.CATEGORIES,
                           pre_order=pre_order, pre_category=about if about in support.CATEGORIES else None)


@bp.route('/support/<int:ticket_id>', methods=['GET', 'POST'])
@login_required
def ticket(ticket_id):
    t = db.session.get(Ticket, ticket_id) or abort(404)
    if t.user_id != current_user.id:
        abort(404)
    if request.method == 'POST':
        try:
            support.reply(t, current_user, request.form.get('body'))
            db.session.commit()
        except support.SupportError as e:
            flash(str(e))
        return redirect(url_for('support.ticket', ticket_id=t.id))
    return render_template('shared/ticket.html', tk=t)


@bp.route('/legal/<page>')
def legal(page):
    if page not in PAGES:
        abort(404)
    from ..services import settings as cfg
    return render_template(f'legal/{page}.html', title=PAGES[page], pages=PAGES, s=cfg.all_settings())


@bp.route('/chat/<int:order_id>', methods=['GET', 'POST'])
@login_required
def chat(order_id):
    from ..services import chat as talk
    o = db.session.get(Order, order_id) or abort(404)
    role = talk.role_in(o, current_user)
    if role is None and not current_user.is_admin:
        abort(404)
    if request.method == 'POST':
        try:
            talk.send(o, current_user, request.form.get('body'))
            db.session.commit()
        except talk.ChatError as e:
            flash(str(e))
        return redirect(url_for('support.chat', order_id=o.id) + '#end')
    back = {'buyer': url_for('buyer.order', order_id=o.id), 'seller': url_for('seller.orders'),
            'rider': url_for('rider.job', order_id=o.id)}.get(role, url_for('admin.order', order_id=o.id))
    return render_template('shared/chat.html', o=o, msgs=talk.messages(o), role=role, quick=talk.QUICK.get(role, []),
                           open=talk.is_open(o), back=back)
