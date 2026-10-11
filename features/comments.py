from datetime import timedelta

from flask import abort, flash, g, redirect, render_template, request, url_for
from sqlalchemy import select

WALL_LIFETIME = timedelta(hours=24)
COMMENTS_PER_DAY = 30


def register(ctx):
    app, db = ctx.app, ctx.db
    login_required, log_action, utcnow = (
        ctx.login_required, ctx.log_action, ctx.utcnow)

    class WallComment(db.Model):
        id = db.Column(db.Integer, primary_key=True)
        post_id = db.Column(db.Integer, nullable=False, index=True)
        author_id = db.Column(db.Integer, nullable=False, index=True)
        author_name = db.Column(db.String(100), nullable=False)
        body = db.Column(db.String(300), nullable=False)
        status = db.Column(db.String(20), nullable=False, default="active")
        created_at = db.Column(db.DateTime, default=utcnow)

    class WallEdit(db.Model):
        id = db.Column(db.Integer, primary_key=True)
        kind = db.Column(db.String(10), nullable=False)
        item_id = db.Column(db.Integer, nullable=False)
        edited_at = db.Column(db.DateTime, default=utcnow)
        __table_args__ = (db.UniqueConstraint("kind", "item_id"),)

    with app.app_context():
        db.create_all()

    def post_class():
        # features/wall.py loads after this file, so find its model lazily.
        for mapper in db.Model.registry.mappers:
            if mapper.class_.__name__ == "WallPost":
                return mapper.class_
        abort(404)

    def is_admin(member):
        return member.role in ("admin", "super_admin")

    def live_post(post_id):
        """The post, only if it is visible and has not expired."""
        post = db.session.get(post_class(), post_id)
        if post is None or post.status != "active" \
                or post.created_at < utcnow() - WALL_LIFETIME:
            abort(404)
        return post

    def get_comment(comment_id):
        comment = db.session.get(WallComment, comment_id)
        if comment is None or comment.status != "active":
            abort(404)
        return comment

    def mark_edited(kind, item_id):
        row = WallEdit.query.filter_by(kind=kind, item_id=item_id).first()
        if row is None:
            db.session.add(WallEdit(kind=kind, item_id=item_id))
        else:
            row.edited_at = utcnow()

    def back_to(post_id):
        return url_for("wall", open=post_id) + f"#post-{post_id}"

    # ----- tidy-up: no comments left behind when a post is gone -----

    @app.before_request
    def tidy_wall():
        if request.endpoint != "wall":
            return
        try:
            posts = select(post_class().id)
            WallComment.query.filter(~WallComment.post_id.in_(posts)).delete(
                synchronize_session=False)
            WallEdit.query.filter(
                WallEdit.kind == "post", ~WallEdit.item_id.in_(posts)
            ).delete(synchronize_session=False)
            comments = select(WallComment.id)
            WallEdit.query.filter(
                WallEdit.kind == "comment", ~WallEdit.item_id.in_(comments)
            ).delete(synchronize_session=False)
            db.session.commit()
        except Exception:
            db.session.rollback()

    # ----- helpers for the wall page -----

    def wall_comments(post_ids):
        post_ids = list(post_ids)
        grouped = {}
        if post_ids:
            rows = WallComment.query.filter(
                WallComment.post_id.in_(post_ids),
                WallComment.status == "active",
            ).order_by(WallComment.created_at.asc()).all()
            for row in rows:
                grouped.setdefault(row.post_id, []).append(row)
        return grouped

    def wall_edited(kind, ids):
        ids = list(ids)
        if not ids:
            return set()
        rows = WallEdit.query.filter(
            WallEdit.kind == kind, WallEdit.item_id.in_(ids)).all()
        return {row.item_id for row in rows}

    app.jinja_env.globals["wall_comments"] = wall_comments
    app.jinja_env.globals["wall_edited"] = wall_edited

    # ----- posts: edit and confirmed delete -----

    @app.route("/wall/<int:post_id>/edit", methods=["GET", "POST"])
    @login_required
    def edit_wall_post(post_id):
        post = live_post(post_id)
        if post.author_id != g.member.id:
            abort(404)
        error, body = "", post.body
        if request.method == "POST":
            body = request.form.get("body", "").strip()
            if not 2 <= len(body) <= 500:
                error = "Write a message of 2 to 500 characters."
            elif body == post.body:
                error = "You have not changed anything."
            else:
                post.body = body
                mark_edited("post", post.id)
                db.session.commit()
                flash("Post updated.")
                return redirect(url_for("wall") + f"#post-{post.id}")
        return render_template("wall_edit.html", post=post, body=body,
                               error=error)

    @app.route("/wall/<int:post_id>/confirm-delete")
    @login_required
    def confirm_wall_delete(post_id):
        post = db.session.get(post_class(), post_id)
        if post is None or post.status == "removed":
            abort(404)
        if post.author_id != g.member.id and not is_admin(g.member):
            abort(404)
        count = WallComment.query.filter_by(
            post_id=post.id, status="active").count()
        return render_template("wall_confirm_delete.html", post=post,
                               comments=count)

    # ----- comments -----

    @app.route("/wall/<int:post_id>/comments", methods=["POST"])
    @login_required
    def add_comment(post_id):
        post = live_post(post_id)
        body = request.form.get("body", "").strip()
        if not 1 <= len(body) <= 300:
            flash("Write a comment of 1 to 300 characters.")
            return redirect(back_to(post.id))
        recent = WallComment.query.filter(
            WallComment.author_id == g.member.id,
            WallComment.created_at >= utcnow() - timedelta(hours=24)).count()
        if recent >= COMMENTS_PER_DAY:
            flash("You can add up to 30 comments a day. Please try later.")
            return redirect(back_to(post.id))
        repeat = WallComment.query.filter(
            WallComment.post_id == post.id,
            WallComment.author_id == g.member.id,
            WallComment.body == body,
            WallComment.created_at >= utcnow() - timedelta(minutes=2)).first()
        if repeat:
            flash("You already posted that comment.")
            return redirect(back_to(post.id))
        db.session.add(WallComment(
            post_id=post.id, author_id=g.member.id,
            author_name=g.member.name, body=body))
        notify = getattr(ctx, "notify_members", None)
        if notify and post.author_id != g.member.id:
            notify([post.author_id], "comment", "💬 New comment on your post",
                   f"{g.member.name} commented on your wall post",
                   f"/wall?open={post.id}#post-{post.id}")
        db.session.commit()
        flash("Comment added.")
        return redirect(back_to(post.id))

    @app.route("/wall/comments/<int:comment_id>/edit",
               methods=["GET", "POST"])
    @login_required
    def edit_comment(comment_id):
        comment = get_comment(comment_id)
        if comment.author_id != g.member.id:
            abort(404)
        post = live_post(comment.post_id)
        error, body = "", comment.body
        if request.method == "POST":
            body = request.form.get("body", "").strip()
            if not 1 <= len(body) <= 300:
                error = "Write a comment of 1 to 300 characters."
            elif body == comment.body:
                error = "You have not changed anything."
            else:
                comment.body = body
                mark_edited("comment", comment.id)
                db.session.commit()
                flash("Comment updated.")
                return redirect(back_to(post.id))
        return render_template("comment_edit.html", comment=comment,
                               body=body, error=error)

    @app.route("/wall/comments/<int:comment_id>/delete", methods=["POST"])
    @login_required
    def delete_comment(comment_id):
        comment = get_comment(comment_id)
        own = comment.author_id == g.member.id
        if not own and not is_admin(g.member):
            abort(404)
        comment.status = "removed"
        if not own:
            log_action("Removed wall comment", comment.author_name)
        db.session.commit()
        flash("Comment deleted.")
        return redirect(back_to(comment.post_id))