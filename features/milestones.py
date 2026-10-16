import os
import re
import uuid
from datetime import datetime, timedelta

from flask import abort, flash, g, redirect, render_template, request, url_for
from PIL import Image, ImageOps
from sqlalchemy import func

Image.MAX_IMAGE_PIXELS = 25_000_000
ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP"}
MAX_PHOTO_BYTES = 5 * 1024 * 1024
PHOTOS_PER_UPLOAD = 10
PHOTOS_PER_HIGHLIGHT = 40
PER_PAGE = 12


def register(ctx):
    app, db, Member, Event = ctx.app, ctx.db, ctx.Member, ctx.Event
    login_required, log_action, utcnow = (
        ctx.login_required, ctx.log_action, ctx.utcnow)

    upload_dir = os.path.join(app.instance_path, "uploads")
    os.makedirs(upload_dir, exist_ok=True)
    # Several photos at once need a roomier limit than the default.
    app.config["MAX_CONTENT_LENGTH"] = max(
        app.config.get("MAX_CONTENT_LENGTH") or 0, 32 * 1024 * 1024)

    class EventHighlight(db.Model):
        id = db.Column(db.Integer, primary_key=True)
        event_id = db.Column(db.Integer, nullable=True, index=True)
        title = db.Column(db.String(120), nullable=False)
        happened_on = db.Column(db.Date, nullable=False, index=True)
        location = db.Column(db.String(150), nullable=False)
        achievements = db.Column(db.String(3000), nullable=False)
        participants = db.Column(db.Integer, nullable=True)
        author_name = db.Column(db.String(100), nullable=False)
        created_at = db.Column(db.DateTime, default=utcnow)
        updated_at = db.Column(db.DateTime, nullable=True)

    class HighlightPhoto(db.Model):
        id = db.Column(db.Integer, primary_key=True)
        highlight_id = db.Column(db.Integer, nullable=False, index=True)
        filename = db.Column(db.String(60), nullable=False)
        created_at = db.Column(db.DateTime, default=utcnow)

    with app.app_context():
        db.create_all()

    # ---------- helpers ----------

    def today():
        return (utcnow() + timedelta(hours=3)).date()

    def is_admin(member):
        return member.role in ("admin", "super_admin")

    def can_write(member):
        """Admins, the Super Admin and the Secretary."""
        if is_admin(member):
            return True
        check = app.jinja_env.globals.get("can_post_minutes")
        return bool(check and check(member))

    def save_image(file):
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
        except Exception:
            raise ValueError("Photos must be real JPG, PNG or WebP images.")
        base = uuid.uuid4().hex
        full = img.copy()
        full.thumbnail((1600, 1600))
        full.save(os.path.join(upload_dir, base + ".jpg"), "JPEG",
                  quality=82, optimize=True)
        small = img.copy()
        small.thumbnail((480, 480))
        small.save(os.path.join(upload_dir, base + "_t.jpg"), "JPEG",
                   quality=72, optimize=True)
        return base + ".jpg"

    def remove_files(names):
        for name in names:
            for variant in (name, name.replace(".jpg", "_t.jpg")):
                try:
                    os.remove(os.path.join(upload_dir, variant))
                except OSError:
                    pass

    def file_size(file):
        file.stream.seek(0, os.SEEK_END)
        size = file.stream.tell()
        file.stream.seek(0)
        return size

    def pick_files(slots):
        files = [f for f in request.files.getlist("photos")
                 if f and f.filename]
        limit = min(slots, PHOTOS_PER_UPLOAD)
        if files and limit <= 0:
            return [], ["This event already has the maximum number of photos."]
        if len(files) > limit:
            return [], [f"You can add up to {limit} photos at a time."]
        for f in files:
            if file_size(f) > MAX_PHOTO_BYTES:
                return [], ["Each photo must be under 5 MB."]
        return files, []

    def read_form():
        form = {k: request.form.get(k, "").strip() for k in (
            "title", "happened_on", "location", "achievements",
            "participants")}
        errors = []
        if not 3 <= len(form["title"]) <= 120:
            errors.append("Give the event a title (3 to 120 characters).")
        happened = None
        try:
            happened = datetime.strptime(form["happened_on"], "%Y-%m-%d").date()
            if happened > today() or happened.year < 2000:
                raise ValueError
        except ValueError:
            happened = None
            errors.append("Choose the date the event took place. It cannot "
                          "be in the future.")
        if not 2 <= len(form["location"]) <= 150:
            errors.append("Add where it took place.")
        if not 10 <= len(form["achievements"]) <= 3000:
            errors.append("Describe what was achieved (10 to 3000 characters).")
        participants = None
        if form["participants"]:
            if re.fullmatch(r"\d{1,6}", form["participants"]) \
                    and 1 <= int(form["participants"]) <= 100000:
                participants = int(form["participants"])
            else:
                errors.append("Enter the number of people as a whole number, "
                              "or leave it blank.")
        return form, happened, participants, errors

    def get_highlight(highlight_id):
        row = db.session.get(EventHighlight, highlight_id)
        if row is None:
            abort(404)
        return row

    def photos_of(highlight_id):
        return HighlightPhoto.query.filter_by(
            highlight_id=highlight_id).order_by(HighlightPhoto.id).all()

    # ---------- small helpers for other pages ----------

    def latest_highlights(limit=3):
        rows = EventHighlight.query.order_by(
            EventHighlight.happened_on.desc(),
            EventHighlight.id.desc()).limit(limit).all()
        thumbs = {}
        if rows:
            for p in HighlightPhoto.query.filter(
                    HighlightPhoto.highlight_id.in_([r.id for r in rows])
            ).order_by(HighlightPhoto.id).all():
                thumbs.setdefault(p.highlight_id, p.filename)
        return [{"h": r, "thumb": thumbs.get(r.id)} for r in rows]

    def highlight_for_event(event_id):
        row = EventHighlight.query.filter_by(event_id=event_id).first()
        return row.id if row else None

    app.jinja_env.globals["latest_highlights"] = latest_highlights
    app.jinja_env.globals["highlight_for_event"] = highlight_for_event
    app.jinja_env.globals["can_write_highlights"] = can_write

    # ---------- the completed events list ----------

    @app.route("/events/past")
    @login_required
    def highlights():
        page = request.args.get("page", 1, type=int)
        results = EventHighlight.query.order_by(
            EventHighlight.happened_on.desc(),
            EventHighlight.id.desc()).paginate(
            page=page, per_page=PER_PAGE, error_out=False)
        ids = [h.id for h in results.items]
        thumbs, counts = {}, {}
        if ids:
            for p in HighlightPhoto.query.filter(
                    HighlightPhoto.highlight_id.in_(ids)
            ).order_by(HighlightPhoto.id).all():
                thumbs.setdefault(p.highlight_id, p.filename)
            counts = dict(db.session.query(
                HighlightPhoto.highlight_id, func.count(HighlightPhoto.id)
            ).filter(HighlightPhoto.highlight_id.in_(ids)).group_by(
                HighlightPhoto.highlight_id).all())
        return render_template("highlights.html", results=results,
                               thumbs=thumbs, counts=counts,
                               writer=can_write(g.member))

    @app.route("/events/past/<int:highlight_id>")
    @login_required
    def highlight_view(highlight_id):
        h = get_highlight(highlight_id)
        return render_template("highlight_view.html", h=h,
                               photos=photos_of(h.id),
                               writer=can_write(g.member),
                               admin=is_admin(g.member))

    # ---------- writing ----------

    @app.route("/events/past/new", methods=["GET", "POST"])
    @login_required
    def highlight_new():
        if not can_write(g.member):
            abort(404)
        event_id = request.args.get("event", type=int) \
            or request.form.get("event_id", type=int)
        linked = None
        if event_id:
            linked = db.session.get(Event, event_id)
            if linked is None:
                abort(404)
            existing = EventHighlight.query.filter_by(event_id=event_id).first()
            if existing:
                flash("Highlights already exist for that event.")
                return redirect(url_for("highlight_view",
                                        highlight_id=existing.id))
        form = {"title": "", "happened_on": "", "location": "",
                "achievements": "", "participants": ""}
        if linked and request.method == "GET":
            form["title"], form["location"] = linked.title, linked.location
            form["happened_on"] = (
                linked.starts_at + timedelta(hours=3)).date().isoformat()
        errors = []
        if request.method == "POST":
            form, happened, participants, errors = read_form()
            files, file_errors = pick_files(PHOTOS_PER_HIGHLIGHT)
            errors += file_errors
            saved = []
            if not errors:
                try:
                    for f in files:
                        saved.append(save_image(f))
                except ValueError as problem:
                    remove_files(saved)
                    errors.append(str(problem))
            if not errors:
                row = EventHighlight(
                    event_id=event_id or None, title=form["title"],
                    happened_on=happened, location=form["location"],
                    achievements=form["achievements"],
                    participants=participants, author_name=g.member.name)
                db.session.add(row)
                db.session.flush()
                for name in saved:
                    db.session.add(HighlightPhoto(highlight_id=row.id,
                                                  filename=name))
                log_action("Posted event highlights", row.title)
                notify = getattr(ctx, "notify_members", None)
                if notify:
                    ids = [m.id for m in Member.query.with_entities(
                        Member.id).filter(Member.status == "active",
                                          Member.id != g.member.id).all()]
                    notify(ids, "event", "🏆 " + row.title,
                           "See what we achieved together.",
                           f"/events/past/{row.id}")
                db.session.commit()
                flash("Saved. This stays on the site for good.")
                return redirect(url_for("highlight_view",
                                        highlight_id=row.id))
        return render_template(
            "highlight_form.html", heading="Add a completed event",
            form=form, errors=errors, photos=[], event_id=event_id or "",
            button="Save completed event", back=url_for("highlights"),
            slots=PHOTOS_PER_UPLOAD)

    @app.route("/events/past/<int:highlight_id>/edit", methods=["GET", "POST"])
    @login_required
    def highlight_edit(highlight_id):
        if not can_write(g.member):
            abort(404)
        h = get_highlight(highlight_id)
        photos = photos_of(h.id)
        errors = []
        form = {"title": h.title, "happened_on": h.happened_on.isoformat(),
                "location": h.location, "achievements": h.achievements,
                "participants": str(h.participants or "")}
        if request.method == "POST":
            form, happened, participants, errors = read_form()
            drop = {int(x) for x in request.form.getlist("remove_photo")
                    if x.isdigit()}
            keep = [p for p in photos if p.id not in drop]
            files, file_errors = pick_files(PHOTOS_PER_HIGHLIGHT - len(keep))
            errors += file_errors
            saved = []
            if not errors:
                try:
                    for f in files:
                        saved.append(save_image(f))
                except ValueError as problem:
                    remove_files(saved)
                    errors.append(str(problem))
            if not errors:
                h.title, h.happened_on = form["title"], happened
                h.location, h.achievements = \
                    form["location"], form["achievements"]
                h.participants, h.updated_at = participants, utcnow()
                remove_files([p.filename for p in photos if p.id in drop])
                for p in photos:
                    if p.id in drop:
                        db.session.delete(p)
                for name in saved:
                    db.session.add(HighlightPhoto(highlight_id=h.id,
                                                  filename=name))
                log_action("Edited event highlights", h.title)
                db.session.commit()
                flash("Saved.")
                return redirect(url_for("highlight_view",
                                        highlight_id=h.id))
        return render_template(
            "highlight_form.html", heading="Edit completed event",
            form=form, errors=errors, photos=photos, event_id="",
            button="Save changes",
            back=url_for("highlight_view", highlight_id=h.id),
            slots=PHOTOS_PER_UPLOAD)

    @app.route("/events/past/<int:highlight_id>/confirm-delete")
    @login_required
    def highlight_confirm_delete(highlight_id):
        if not is_admin(g.member):
            abort(404)
        h = get_highlight(highlight_id)
        return render_template("highlight_confirm_delete.html", h=h,
                               count=len(photos_of(h.id)))

    @app.route("/events/past/<int:highlight_id>/delete", methods=["POST"])
    @login_required
    def highlight_delete(highlight_id):
        if not is_admin(g.member):
            abort(404)
        h = get_highlight(highlight_id)
        photos = photos_of(h.id)
        remove_files([p.filename for p in photos])
        for p in photos:
            db.session.delete(p)
        log_action("Deleted event highlights", h.title)
        db.session.delete(h)
        db.session.commit()
        flash("Deleted.")
        return redirect(url_for("highlights"))