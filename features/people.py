import os
import re
import uuid
from datetime import datetime, timedelta

from flask import (abort, flash, g, redirect, render_template, request,
                   send_from_directory, url_for)
from PIL import Image, ImageOps

Image.MAX_IMAGE_PIXELS = 25_000_000
ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP"}
AVATAR_RE = re.compile(r"[0-9a-f]{32}\.jpg")


def register(ctx):
    app, db = ctx.app, ctx.db
    Member = ctx.Member
    login_required, super_required = ctx.login_required, ctx.super_required
    log_action, utcnow, read_form = ctx.log_action, ctx.utcnow, ctx.read_form

    avatar_dir = os.path.join(app.instance_path, "avatars")
    os.makedirs(avatar_dir, exist_ok=True)

    class ProfilePicture(db.Model):
        id = db.Column(db.Integer, primary_key=True)
        member_id = db.Column(db.Integer, nullable=False, unique=True)
        filename = db.Column(db.String(60), nullable=False)

    class Permission(db.Model):
        id = db.Column(db.Integer, primary_key=True)
        member_id = db.Column(db.Integer, nullable=False, index=True)
        name = db.Column(db.String(30), nullable=False)
        __table_args__ = (db.UniqueConstraint("member_id", "name"),)

    class Minutes(db.Model):
        id = db.Column(db.Integer, primary_key=True)
        title = db.Column(db.String(150), nullable=False)
        meeting_date = db.Column(db.Date, nullable=False)
        body = db.Column(db.String(10000), nullable=False)
        author_name = db.Column(db.String(100), nullable=False)
        created_at = db.Column(db.DateTime, default=utcnow)

    with app.app_context():
        db.create_all()

    # ----- helpers shared with the templates -----

    def can_post_minutes(member):
        if member.role == "super_admin":
            return True
        return Permission.query.filter_by(
            member_id=member.id, name="secretary").first() is not None

    def secretary_ids():
        return {row.member_id for row in
                Permission.query.filter_by(name="secretary").all()}

    def avatar_map():
        if not hasattr(g, "_avatar_map"):
            g._avatar_map = {row.member_id: row.filename
                             for row in ProfilePicture.query.all()}
        return g._avatar_map

    app.jinja_env.globals["avatar_file"] = \
        lambda member_id: avatar_map().get(member_id)
    app.jinja_env.globals["can_post_minutes"] = can_post_minutes
    app.jinja_env.globals["secretary_ids"] = secretary_ids

    # ----- profile photos -----

    def save_avatar(file):
        """Check it really is an image, crop to a square, strip metadata."""
        try:
            Image.open(file.stream).verify()
            file.stream.seek(0)
            img = Image.open(file.stream)
            if img.format not in ALLOWED_FORMATS:
                raise ValueError("format")
            img = ImageOps.exif_transpose(img)
            if img.mode in ("RGBA", "LA", "P"):
                img = img.convert("RGBA")
                background = Image.new("RGB", img.size, "white")
                background.paste(img, mask=img.split()[-1])
                img = background
            else:
                img = img.convert("RGB")
            img = ImageOps.fit(img, (400, 400), Image.LANCZOS)
        except Exception:
            raise ValueError("Please upload a JPG, PNG or WebP photo.")
        name = uuid.uuid4().hex + ".jpg"
        img.save(os.path.join(avatar_dir, name), "JPEG",
                 quality=85, optimize=True)
        return name

    def delete_existing_photo(member_id):
        row = ProfilePicture.query.filter_by(member_id=member_id).first()
        if row:
            try:
                os.remove(os.path.join(avatar_dir, row.filename))
            except OSError:
                pass
            db.session.delete(row)

    @app.route("/avatars/<filename>")
    @login_required
    def avatar_image(filename):
        if not AVATAR_RE.fullmatch(filename):
            abort(404)
        response = send_from_directory(avatar_dir, filename)
        response.headers["Cache-Control"] = "private, max-age=86400"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.route("/profile/photo", methods=["POST"])
    @login_required
    def upload_photo():
        upload = request.files.get("photo")
        if not upload or not upload.filename:
            flash("Choose a photo first.")
            return redirect(url_for("profile"))
        try:
            name = save_avatar(upload)
        except ValueError as problem:
            flash(str(problem))
            return redirect(url_for("profile"))
        delete_existing_photo(g.member.id)
        db.session.add(ProfilePicture(member_id=g.member.id, filename=name))
        db.session.commit()
        flash("Photo updated.")
        return redirect(url_for("profile"))

    @app.route("/profile/photo/remove", methods=["POST"])
    @login_required
    def remove_photo():
        delete_existing_photo(g.member.id)
        db.session.commit()
        flash("Photo removed.")
        return redirect(url_for("profile"))

    # ----- secretary role (Super Admin only) -----

    @app.route("/admin/members/<int:member_id>/secretary", methods=["POST"])
    @super_required
    def set_secretary(member_id):
        target = db.session.get(Member, member_id)
        if target is None or target.status != "active":
            abort(404)
        give = request.form.get("action") == "give"
        existing = Permission.query.filter_by(
            member_id=target.id, name="secretary").first()
        if give and not existing:
            db.session.add(Permission(member_id=target.id, name="secretary"))
            log_action("Made secretary", target.name)
            flash(f"{target.name} is now a secretary.")
        elif not give and existing:
            db.session.delete(existing)
            log_action("Removed secretary role", target.name)
            flash(f"{target.name} is no longer a secretary.")
        db.session.commit()
        return redirect(url_for("admin_members"))

    # ----- meeting minutes -----

    @app.route("/minutes")
    @login_required
    def minutes():
        items = Minutes.query.order_by(
            Minutes.meeting_date.desc(), Minutes.created_at.desc()
        ).limit(50).all()
        return render_template("minutes.html", items=items,
                               can_post=can_post_minutes(g.member))

    @app.route("/minutes/new", methods=["GET", "POST"])
    @login_required
    def new_minutes():
        if not can_post_minutes(g.member):
            abort(404)
        errors, form = [], {}
        if request.method == "POST":
            form = read_form(("title", "meeting_date", "body"))
            if not 3 <= len(form["title"]) <= 150:
                errors.append("Give the minutes a title (3 to 150 characters).")
            try:
                meeting_date = datetime.strptime(
                    form["meeting_date"], "%Y-%m-%d").date()
            except ValueError:
                meeting_date = None
                errors.append("Choose the date of the meeting.")
            if meeting_date and \
                    meeting_date > (utcnow() + timedelta(hours=3)).date():
                errors.append("Minutes are for meetings that have already happened.")
            if not 10 <= len(form["body"]) <= 10000:
                errors.append("Write the minutes (10 to 10,000 characters).")
            if not errors:
                db.session.add(Minutes(
                    title=form["title"], meeting_date=meeting_date,
                    body=form["body"], author_name=g.member.name))
                log_action("Posted minutes", form["title"])
                db.session.commit()
                flash("Minutes posted.")
                return redirect(url_for("minutes"))
        return render_template("new_minutes.html", errors=errors, form=form)

    @app.route("/minutes/<int:item_id>/delete", methods=["POST"])
    @login_required
    def delete_minutes(item_id):
        if not can_post_minutes(g.member):
            abort(404)
        item = db.session.get(Minutes, item_id)
        if item is None:
            abort(404)
        log_action("Deleted minutes", item.title)
        db.session.delete(item)
        db.session.commit()
        flash("Minutes deleted.")
        return redirect(url_for("minutes"))