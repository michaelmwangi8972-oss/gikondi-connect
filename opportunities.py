import os, re, uuid
from datetime import datetime, timedelta
from flask import (render_template, request, redirect, url_for, flash, g,
                   abort, send_from_directory)
from sqlalchemy import func, or_
from PIL import Image, ImageOps

Image.MAX_IMAGE_PIXELS = 25_000_000
CATEGORIES = {
    "job": "Job", "internship": "Internship", "attachment": "Attachment",
    "scholarship": "Scholarship", "fellowship": "Fellowship",
    "competition": "Competition", "training": "Training",
}
ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP"}
FILE_RE = re.compile(r"[0-9a-f]{32}(_t)?\.jpg")
PER_PAGE = 20
REPORT_LIMIT = 3
DAILY_POST_LIMIT = 5


def _escape_like(text):
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def register_opportunities(app, db, login_required, admin_required,
                           log_action, utcnow, read_form):

    upload_dir = os.path.join(app.instance_path, "uploads")
    os.makedirs(upload_dir, exist_ok=True)
    app.config["MAX_CONTENT_LENGTH"] = 6 * 1024 * 1024

    class Opportunity(db.Model):
        id = db.Column(db.Integer, primary_key=True)
        poster_id = db.Column(db.Integer, nullable=False)
        poster_name = db.Column(db.String(100), nullable=False)
        title = db.Column(db.String(120), nullable=False)
        category = db.Column(db.String(20), nullable=False)
        organisation = db.Column(db.String(120), nullable=False)
        location = db.Column(db.String(100), nullable=False)
        deadline = db.Column(db.Date, nullable=True)
        description = db.Column(db.String(2000), nullable=False)
        apply_info = db.Column(db.String(300), nullable=False)
        status = db.Column(db.String(20), nullable=False, default="active")
        cleared = db.Column(db.Boolean, nullable=False, default=False)
        created_at = db.Column(db.DateTime, default=utcnow)

    class OpportunityReport(db.Model):
        id = db.Column(db.Integer, primary_key=True)
        opportunity_id = db.Column(db.Integer, nullable=False, index=True)
        reporter_id = db.Column(db.Integer, nullable=False)
        reason = db.Column(db.String(200), nullable=False, default="")
        created_at = db.Column(db.DateTime, default=utcnow)
        __table_args__ = (
            db.UniqueConstraint("opportunity_id", "reporter_id"),
        )

    class OpportunityImage(db.Model):
        id = db.Column(db.Integer, primary_key=True)
        opportunity_id = db.Column(db.Integer, nullable=False, unique=True)
        filename = db.Column(db.String(60), nullable=False)

    with app.app_context():
        db.create_all()

    # ----- helpers -----

    def today_eat():
        return (utcnow() + timedelta(hours=3)).date()

    def parse_date(text):
        try:
            return datetime.strptime(text, "%Y-%m-%d").date()
        except ValueError:
            return None

    def active_query():
        return Opportunity.query.filter(
            Opportunity.status == "active",
            or_(Opportunity.deadline.is_(None),
                Opportunity.deadline >= today_eat()))

    def is_admin(member):
        return member.role in ("admin", "super_admin")

    def save_image(file):
        """Check the upload really is an image, shrink it, strip metadata."""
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
            raise ValueError("Please upload a JPG, PNG or WebP image.")
        base = uuid.uuid4().hex
        full = img.copy()
        full.thumbnail((1200, 1200))
        full.save(os.path.join(upload_dir, base + ".jpg"), "JPEG",
                  quality=82, optimize=True)
        small = img.copy()
        small.thumbnail((480, 480))
        small.save(os.path.join(upload_dir, base + "_t.jpg"), "JPEG",
                   quality=72, optimize=True)
        return base + ".jpg"

    def remove_image(opportunity_id):
        row = OpportunityImage.query.filter_by(
            opportunity_id=opportunity_id).first()
        if row:
            for name in (row.filename, row.filename.replace(".jpg", "_t.jpg")):
                try:
                    os.remove(os.path.join(upload_dir, name))
                except OSError:
                    pass
            db.session.delete(row)

    @app.template_filter("is_url")
    def is_url(text):
        return bool(re.fullmatch(r"https?://\S+", text or ""))

    @app.template_filter("thumb")
    def thumb(name):
        return name.replace(".jpg", "_t.jpg")

    @app.context_processor
    def opportunity_helpers():
        def latest_opportunities(limit=3):
            return active_query().order_by(
                Opportunity.created_at.desc()).limit(limit).all()
        return {"latest_opportunities": latest_opportunities}

    @app.errorhandler(413)
    def too_large(error):
        flash("That image is too large. Please choose one under 5 MB.")
        return redirect(url_for("new_opportunity"))

    # ----- images (signed-in members only) -----

    @app.route("/uploads/<filename>")
    @login_required
    def uploaded_image(filename):
        if not FILE_RE.fullmatch(filename):
            abort(404)
        response = send_from_directory(upload_dir, filename)
        response.headers["Cache-Control"] = "private, max-age=3600"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    # ----- member pages -----

    @app.route("/opportunities")
    @login_required
    def opportunities():
        q = request.args.get("q", "").strip()[:60]
        category = request.args.get("category", "")
        page = request.args.get("page", 1, type=int)
        query = active_query()
        if q:
            pattern = f"%{_escape_like(q)}%"
            query = query.filter(or_(
                Opportunity.title.ilike(pattern, escape="\\"),
                Opportunity.organisation.ilike(pattern, escape="\\"),
                Opportunity.location.ilike(pattern, escape="\\"),
            ))
        if category in CATEGORIES:
            query = query.filter(Opportunity.category == category)
        results = query.order_by(Opportunity.created_at.desc()).paginate(
            page=page, per_page=PER_PAGE, error_out=False)
        ids = [p.id for p in results.items]
        images = {}
        if ids:
            images = {
                i.opportunity_id: i.filename
                for i in OpportunityImage.query.filter(
                    OpportunityImage.opportunity_id.in_(ids)).all()
            }
        return render_template("opportunities.html", results=results, q=q,
                               category=category, categories=CATEGORIES,
                               images=images)

    @app.route("/opportunities/new", methods=["GET", "POST"])
    @login_required
    def new_opportunity():
        errors, form = [], {}
        if request.method == "POST":
            keys = ("title", "category", "organisation", "location",
                    "deadline", "description", "apply_info")
            form = read_form(keys)
            if not 3 <= len(form["title"]) <= 120:
                errors.append("Give the opportunity a title (3 to 120 characters).")
            if form["category"] not in CATEGORIES:
                errors.append("Choose a category.")
            if not 2 <= len(form["organisation"]) <= 120:
                errors.append("Add the company or organisation.")
            if not 2 <= len(form["location"]) <= 100:
                errors.append("Add the location.")
            if not 10 <= len(form["description"]) <= 2000:
                errors.append("Describe it in 10 to 2000 characters.")
            if not 3 <= len(form["apply_info"]) <= 300:
                errors.append("Say how to apply (a link, email or phone number).")
            deadline = None
            if form["deadline"]:
                deadline = parse_date(form["deadline"])
                if deadline is None:
                    errors.append("Choose a valid deadline date.")
                elif deadline < today_eat():
                    errors.append("The deadline must be today or later.")
            if request.form.get("no_fee") != "yes":
                errors.append("Please confirm that applicants are not asked to pay.")
            recent = Opportunity.query.filter(
                Opportunity.poster_id == g.member.id,
                Opportunity.created_at >= utcnow() - timedelta(hours=24),
            ).count()
            if recent >= DAILY_POST_LIMIT:
                errors.append("You can post up to 5 opportunities a day. "
                              "Please try again tomorrow.")
            filename = None
            if not errors:
                upload = request.files.get("image")
                if upload and upload.filename:
                    try:
                        filename = save_image(upload)
                    except ValueError as problem:
                        errors.append(str(problem))
            if not errors:
                item = Opportunity(
                    poster_id=g.member.id, poster_name=g.member.name,
                    title=form["title"], category=form["category"],
                    organisation=form["organisation"],
                    location=form["location"], deadline=deadline,
                    description=form["description"],
                    apply_info=form["apply_info"])
                db.session.add(item)
                db.session.flush()
                if filename:
                    db.session.add(OpportunityImage(
                        opportunity_id=item.id, filename=filename))
                db.session.commit()
                flash("Opportunity posted.")
                return redirect(url_for("opportunity_detail", item_id=item.id))
        return render_template("opportunity_new.html", errors=errors,
                               form=form, categories=CATEGORIES)

    @app.route("/opportunities/<int:item_id>")
    @login_required
    def opportunity_detail(item_id):
        p = db.session.get(Opportunity, item_id)
        admin = is_admin(g.member)
        if p is None or p.status == "removed" or \
                (p.status != "active" and not admin):
            abort(404)
        already = OpportunityReport.query.filter_by(
            opportunity_id=p.id, reporter_id=g.member.id).first() is not None
        expired = p.deadline is not None and p.deadline < today_eat()
        image_row = OpportunityImage.query.filter_by(
            opportunity_id=p.id).first()
        return render_template(
            "opportunity_detail.html", p=p, categories=CATEGORIES,
            expired=expired, already_reported=already,
            image=image_row.filename if image_row else None,
            can_delete=(p.poster_id == g.member.id or admin))

    @app.route("/opportunities/<int:item_id>/report", methods=["POST"])
    @login_required
    def report_opportunity(item_id):
        p = db.session.get(Opportunity, item_id)
        if p is None or p.status != "active" or p.poster_id == g.member.id:
            abort(404)
        reason = request.form.get("reason", "").strip()[:200]
        try:
            db.session.add(OpportunityReport(
                opportunity_id=p.id, reporter_id=g.member.id, reason=reason))
            db.session.commit()
        except Exception:
            db.session.rollback()  # already reported by this member
        count = OpportunityReport.query.filter_by(opportunity_id=p.id).count()
        if count >= REPORT_LIMIT and not p.cleared:
            p.status = "hidden"
            db.session.commit()
        flash("Thank you. An admin will review this post.")
        return redirect(url_for("opportunities"))

    @app.route("/opportunities/<int:item_id>/delete", methods=["POST"])
    @login_required
    def delete_opportunity(item_id):
        p = db.session.get(Opportunity, item_id)
        if p is None or p.status == "removed":
            abort(404)
        own = p.poster_id == g.member.id
        if not own and not is_admin(g.member):
            abort(404)
        p.status = "removed"
        remove_image(p.id)
        if not own:
            log_action("Removed opportunity", p.title)
        db.session.commit()
        flash("Post removed.")
        if request.form.get("next") == "reports" and is_admin(g.member):
            return redirect(url_for("admin_reports"))
        return redirect(url_for("opportunities"))

    # ----- admin pages -----

    @app.route("/admin/reports")
    @admin_required
    def admin_reports():
        counts = dict(db.session.query(
            OpportunityReport.opportunity_id,
            func.count(OpportunityReport.id),
        ).group_by(OpportunityReport.opportunity_id).all())
        items, reasons = [], {}
        if counts:
            items = Opportunity.query.filter(
                Opportunity.id.in_(list(counts.keys())),
                Opportunity.status.in_(("active", "hidden")),
                Opportunity.cleared.is_(False),
            ).order_by(Opportunity.created_at.desc()).all()
            for r in OpportunityReport.query.filter(
                    OpportunityReport.opportunity_id.in_(
                        [i.id for i in items])).all():
                if r.reason:
                    reasons.setdefault(r.opportunity_id, []).append(r.reason)
        return render_template("admin_reports.html", items=items,
                               counts=counts, reasons=reasons,
                               categories=CATEGORIES)

    @app.route("/admin/opportunities/<int:item_id>/keep", methods=["POST"])
    @admin_required
    def keep_opportunity(item_id):
        p = db.session.get(Opportunity, item_id)
        if p is None or p.status not in ("active", "hidden"):
            abort(404)
        p.status = "active"
        p.cleared = True
        OpportunityReport.query.filter_by(opportunity_id=p.id).delete()
        log_action("Kept reported opportunity", p.title)
        db.session.commit()
        flash("Post kept. Reports cleared.")
        return redirect(url_for("admin_reports"))