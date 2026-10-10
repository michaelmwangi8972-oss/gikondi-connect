from datetime import timedelta

from flask import abort, flash, g, redirect, render_template, request, url_for
from sqlalchemy import func

WALL_LIFETIME = timedelta(hours=24)
REPORT_LIMIT = 3
DAILY_POST_LIMIT = 10


def register(ctx):
    app, db = ctx.app, ctx.db
    login_required, admin_required = ctx.login_required, ctx.admin_required
    log_action, utcnow = ctx.log_action, ctx.utcnow

    class WallPost(db.Model):
        id = db.Column(db.Integer, primary_key=True)
        author_id = db.Column(db.Integer, nullable=False, index=True)
        author_name = db.Column(db.String(100), nullable=False)
        body = db.Column(db.String(500), nullable=False)
        status = db.Column(db.String(20), nullable=False, default="active")
        cleared = db.Column(db.Boolean, nullable=False, default=False)
        created_at = db.Column(db.DateTime, default=utcnow, index=True)

    class WallReport(db.Model):
        id = db.Column(db.Integer, primary_key=True)
        post_id = db.Column(db.Integer, nullable=False, index=True)
        reporter_id = db.Column(db.Integer, nullable=False)
        created_at = db.Column(db.DateTime, default=utcnow)
        __table_args__ = (db.UniqueConstraint("post_id", "reporter_id"),)

    with app.app_context():
        db.create_all()

    def is_admin(member):
        return member.role in ("admin", "super_admin")

    def live_posts():
        return WallPost.query.filter(
            WallPost.status == "active",
            WallPost.created_at >= utcnow() - WALL_LIFETIME)

    def purge_old():
        cutoff = utcnow() - timedelta(days=7)
        ids = [row.id for row in WallPost.query.with_entities(WallPost.id)
               .filter(WallPost.created_at < cutoff).all()]
        if ids:
            WallReport.query.filter(WallReport.post_id.in_(ids)).delete(
                synchronize_session=False)
            WallPost.query.filter(WallPost.id.in_(ids)).delete(
                synchronize_session=False)
            db.session.commit()

    def time_left(post):
        seconds = int((post.created_at + WALL_LIFETIME - utcnow())
                      .total_seconds())
        if seconds <= 0:
            return "expiring"
        hours, minutes = divmod(seconds // 60, 60)
        return f"{hours}h {minutes}m left" if hours else f"{minutes} min left"

    def review_items():
        """Reported posts still waiting for an admin (last 7 days)."""
        counts = dict(db.session.query(
            WallReport.post_id, func.count(WallReport.id)
        ).group_by(WallReport.post_id).all())
        if not counts:
            return [], {}
        items = WallPost.query.filter(
            WallPost.id.in_(list(counts.keys())),
            WallPost.status.in_(("active", "hidden")),
            WallPost.cleared.is_(False),
            WallPost.created_at >= utcnow() - timedelta(days=7),
        ).order_by(WallPost.created_at.desc()).all()
        return items, counts

    @app.route("/wall")
    @login_required
    def wall():
        purge_old()
        posts = live_posts().order_by(WallPost.created_at.desc()).limit(100).all()
        reported = set()
        if posts:
            reported = {r.post_id for r in WallReport.query.filter(
                WallReport.reporter_id == g.member.id,
                WallReport.post_id.in_([p.id for p in posts])).all()}
        pending = len(review_items()[0]) if is_admin(g.member) else 0
        return render_template(
            "wall.html", posts=posts, reported=reported, pending=pending,
            left={p.id: time_left(p) for p in posts})

    @app.route("/wall/new", methods=["POST"])
    @login_required
    def wall_post():
        body = request.form.get("body", "").strip()
        if not 2 <= len(body) <= 500:
            flash("Write a message of 2 to 500 characters.")
            return redirect(url_for("wall"))
        recent = WallPost.query.filter(
            WallPost.author_id == g.member.id,
            WallPost.created_at >= utcnow() - timedelta(hours=24)).count()
        if recent >= DAILY_POST_LIMIT:
            flash("You can post up to 10 times a day. Please try again later.")
            return redirect(url_for("wall"))
        db.session.add(WallPost(author_id=g.member.id,
                                author_name=g.member.name, body=body))
        db.session.commit()
        flash("Posted. It stays on the wall for 24 hours.")
        return redirect(url_for("wall"))

    @app.route("/wall/<int:post_id>/report", methods=["POST"])
    @login_required
    def wall_report(post_id):
        post = db.session.get(WallPost, post_id)
        if post is None or post.status != "active" or \
                post.author_id == g.member.id:
            abort(404)
        try:
            db.session.add(WallReport(post_id=post.id,
                                      reporter_id=g.member.id))
            db.session.commit()
        except Exception:
            db.session.rollback()  # this member already reported it
        count = WallReport.query.filter_by(post_id=post.id).count()
        if count >= REPORT_LIMIT and not post.cleared:
            post.status = "hidden"
            db.session.commit()
        flash("Thank you. An admin will review this post.")
        return redirect(url_for("wall"))

    @app.route("/wall/<int:post_id>/delete", methods=["POST"])
    @login_required
    def wall_delete(post_id):
        post = db.session.get(WallPost, post_id)
        if post is None or post.status == "removed":
            abort(404)
        own = post.author_id == g.member.id
        if not own and not is_admin(g.member):
            abort(404)
        post.status = "removed"
        if not own:
            log_action("Removed wall post", post.author_name)
        db.session.commit()
        flash("Post removed.")
        if request.form.get("next") == "review" and is_admin(g.member):
            return redirect(url_for("admin_wall"))
        return redirect(url_for("wall"))

    @app.route("/admin/wall")
    @admin_required
    def admin_wall():
        items, counts = review_items()
        return render_template("admin_wall.html", items=items, counts=counts)

    @app.route("/admin/wall/<int:post_id>/keep", methods=["POST"])
    @admin_required
    def wall_keep(post_id):
        post = db.session.get(WallPost, post_id)
        if post is None or post.status not in ("active", "hidden"):
            abort(404)
        post.status = "active"
        post.cleared = True
        WallReport.query.filter_by(post_id=post.id).delete()
        log_action("Kept reported wall post", post.author_name)
        db.session.commit()
        flash("Post kept. Reports cleared.")
        return redirect(url_for("admin_wall"))