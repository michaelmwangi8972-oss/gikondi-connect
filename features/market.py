import os
import re
import uuid
from datetime import timedelta

from flask import abort, flash, g, redirect, render_template, request, url_for
from PIL import Image, ImageOps
from sqlalchemy import func, or_

Image.MAX_IMAGE_PIXELS = 25_000_000
ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP"}
MAX_IMAGES = 3
MAX_IMAGE_BYTES = 5 * 1024 * 1024
PRICE_CAP = 10_000_000
REPORT_LIMIT = 3
LISTINGS_PER_DAY = 5
PER_PAGE = 20

# To add jobs later, add a "job" entry to each of these three.
KINDS = {"product": "Product", "service": "Service"}
ICONS = {"product": "📦", "service": "🛠️"}
CATEGORIES = {
    "product": ["Food and farm produce", "Clothing and shoes", "Electronics",
                "Furniture and home", "Vehicles and bikes",
                "Books and learning", "Other"],
    "service": ["Web, tech and design", "Tutoring and training",
                "Building and repairs", "Transport and delivery",
                "Beauty and wellness", "Events and catering",
                "Farming services", "Other"],
}


def _escape(text):
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def register(ctx):
    app, db, Member = ctx.app, ctx.db, ctx.Member
    login_required, admin_required = ctx.login_required, ctx.admin_required
    log_action, utcnow = ctx.log_action, ctx.utcnow

    upload_dir = os.path.join(app.instance_path, "uploads")
    os.makedirs(upload_dir, exist_ok=True)
    app.config["MAX_CONTENT_LENGTH"] = 16 * 1024 * 1024

    class Listing(db.Model):
        id = db.Column(db.Integer, primary_key=True)
        seller_id = db.Column(db.Integer, nullable=False, index=True)
        kind = db.Column(db.String(12), nullable=False)
        category = db.Column(db.String(40), nullable=False)
        title = db.Column(db.String(100), nullable=False)
        description = db.Column(db.String(1500), nullable=False)
        price = db.Column(db.Integer, nullable=True)
        price_note = db.Column(db.String(40), nullable=False, default="")
        location = db.Column(db.String(80), nullable=False)
        status = db.Column(db.String(12), nullable=False, default="active")
        cleared = db.Column(db.Boolean, nullable=False, default=False)
        created_at = db.Column(db.DateTime, default=utcnow)

    class ListingImage(db.Model):
        id = db.Column(db.Integer, primary_key=True)
        listing_id = db.Column(db.Integer, nullable=False, index=True)
        filename = db.Column(db.String(60), nullable=False)

    class ListingReport(db.Model):
        id = db.Column(db.Integer, primary_key=True)
        listing_id = db.Column(db.Integer, nullable=False, index=True)
        reporter_id = db.Column(db.Integer, nullable=False)
        reason = db.Column(db.String(200), nullable=False, default="")
        created_at = db.Column(db.DateTime, default=utcnow)
        __table_args__ = (db.UniqueConstraint("listing_id", "reporter_id"),)

    with app.app_context():
        db.create_all()

    # ---------- helpers ----------

    def is_admin(member):
        return member.role in ("admin", "super_admin")

    def admin_ids():
        return [m.id for m in Member.query.with_entities(Member.id).filter(
            Member.role.in_(("admin", "super_admin")),
            Member.status == "active").all()]

    def notify(ids, title, body, url):
        send = getattr(ctx, "notify_members", None)
        ids = [i for i in dict.fromkeys(ids) if i != g.member.id]
        if send and ids:
            send(ids, "market", title, body, url)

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
        full.thumbnail((1200, 1200))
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
        files = [f for f in request.files.getlist("images")
                 if f and f.filename]
        errors = []
        if len(files) > slots:
            errors.append(f"You can have up to {MAX_IMAGES} photos on a listing.")
            return [], errors
        for f in files:
            if file_size(f) > MAX_IMAGE_BYTES:
                errors.append("Each photo must be under 5 MB.")
                return [], errors
        return files, errors

    def read_form():
        form = {k: request.form.get(k, "").strip() for k in (
            "title", "description", "category", "price", "price_note",
            "location")}
        errors = []
        kind, _, category = form["category"].partition("|")
        if kind not in KINDS or category not in CATEGORIES.get(kind, []):
            errors.append("Choose a category.")
        if not 3 <= len(form["title"]) <= 100:
            errors.append("Give it a title (3 to 100 characters).")
        if not 10 <= len(form["description"]) <= 1500:
            errors.append("Describe it in 10 to 1500 characters.")
        price = None
        if form["price"]:
            cleaned = re.sub(r"[,\s]", "", form["price"]).lower()
            if cleaned.startswith("ksh"):
                cleaned = cleaned[3:]
            if re.fullmatch(r"\d{1,8}", cleaned) and \
                    1 <= int(cleaned) <= PRICE_CAP:
                price = int(cleaned)
            else:
                errors.append("Enter the price as a number from KSh 1 to "
                              "KSh 10,000,000, or leave it blank.")
        if len(form["price_note"]) > 40:
            errors.append("Keep the price note under 40 characters.")
        if not 2 <= len(form["location"]) <= 80:
            errors.append("Add where the item or service is.")
        return form, kind, category, price, errors

    def own_listing(listing_id, statuses=("active", "sold", "inactive")):
        listing = db.session.get(Listing, listing_id)
        if listing is None or listing.seller_id != g.member.id \
                or listing.status not in statuses:
            abort(404)
        return listing

    def images_of(listing_id):
        return ListingImage.query.filter_by(listing_id=listing_id).order_by(
            ListingImage.id).all()

    def drop_images(listing_id):
        rows = images_of(listing_id)
        remove_files([r.filename for r in rows])
        for row in rows:
            db.session.delete(row)

    # ---------- browsing ----------

    @app.route("/market")
    @login_required
    def market():
        q = request.args.get("q", "").strip()[:60]
        kind = request.args.get("kind", "")
        category = request.args.get("category", "")
        page = request.args.get("page", 1, type=int)
        valid = {c for names in CATEGORIES.values() for c in names}
        query = Listing.query.join(
            Member, Member.id == Listing.seller_id).filter(
            Listing.status == "active", Member.status == "active")
        if q:
            pattern = f"%{_escape(q)}%"
            query = query.filter(or_(
                Listing.title.ilike(pattern, escape="\\"),
                Listing.description.ilike(pattern, escape="\\")))
        if kind in KINDS:
            query = query.filter(Listing.kind == kind)
        if category in valid:
            query = query.filter(Listing.category == category)
        results = query.order_by(Listing.created_at.desc()).paginate(
            page=page, per_page=PER_PAGE, error_out=False)
        ids = [item.id for item in results.items]
        thumbs = {}
        if ids:
            for row in ListingImage.query.filter(
                    ListingImage.listing_id.in_(ids)).order_by(
                    ListingImage.id).all():
                thumbs.setdefault(row.listing_id, row.filename)
        sellers = {}
        if ids:
            sellers = {m.id: m.name for m in Member.query.filter(
                Member.id.in_({i.seller_id for i in results.items})).all()}
        return render_template(
            "market.html", results=results, q=q, kind=kind,
            category=category, kinds=KINDS, categories=CATEGORIES,
            icons=ICONS, thumbs=thumbs, sellers=sellers)

    @app.route("/market/mine")
    @login_required
    def market_mine():
        rows = Listing.query.filter(
            Listing.seller_id == g.member.id,
            Listing.status != "removed").order_by(
            Listing.created_at.desc()).all()
        thumbs = {}
        for row in ListingImage.query.filter(ListingImage.listing_id.in_(
                [r.id for r in rows] or [0])).order_by(ListingImage.id).all():
            thumbs.setdefault(row.listing_id, row.filename)
        return render_template("my_listings.html", rows=rows, thumbs=thumbs,
                               icons=ICONS)

    # ---------- create and edit ----------

    @app.route("/market/new", methods=["GET", "POST"])
    @login_required
    def market_new():
        errors, form = [], {k: "" for k in (
            "title", "description", "category", "price", "price_note",
            "location")}
        if request.method == "POST":
            form, kind, category, price, errors = read_form()
            files, file_errors = pick_files(MAX_IMAGES)
            errors += file_errors
            recent = Listing.query.filter(
                Listing.seller_id == g.member.id,
                Listing.created_at >= utcnow() - timedelta(hours=24)).count()
            if recent >= LISTINGS_PER_DAY:
                errors.append("You can create up to 5 listings a day.")
            saved = []
            if not errors:
                try:
                    for f in files:
                        saved.append(save_image(f))
                except ValueError as problem:
                    remove_files(saved)
                    errors.append(str(problem))
            if not errors:
                listing = Listing(
                    seller_id=g.member.id, kind=kind, category=category,
                    title=form["title"], description=form["description"],
                    price=price, price_note=form["price_note"],
                    location=form["location"])
                db.session.add(listing)
                db.session.flush()
                for name in saved:
                    db.session.add(ListingImage(listing_id=listing.id,
                                                filename=name))
                db.session.commit()
                flash("Your listing is live.")
                return redirect(url_for("market_view", listing_id=listing.id))
        return render_template("listing_form.html", heading="Sell or offer something",
                               form=form, errors=errors, images=[],
                               kinds=KINDS, categories=CATEGORIES,
                               icons=ICONS, slots=MAX_IMAGES,
                               button="Publish listing")

    @app.route("/market/<int:listing_id>/edit", methods=["GET", "POST"])
    @login_required
    def market_edit(listing_id):
        listing = own_listing(listing_id)
        images = images_of(listing.id)
        errors = []
        form = {"title": listing.title, "description": listing.description,
                "category": f"{listing.kind}|{listing.category}",
                "price": str(listing.price) if listing.price else "",
                "price_note": listing.price_note,
                "location": listing.location}
        if request.method == "POST":
            form, kind, category, price, errors = read_form()
            drop = {int(x) for x in request.form.getlist("remove_image")
                    if x.isdigit()}
            keep = [i for i in images if i.id not in drop]
            files, file_errors = pick_files(MAX_IMAGES - len(keep))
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
                listing.kind, listing.category = kind, category
                listing.title, listing.description = \
                    form["title"], form["description"]
                listing.price, listing.price_note = price, form["price_note"]
                listing.location = form["location"]
                remove_files([i.filename for i in images if i.id in drop])
                for image in images:
                    if image.id in drop:
                        db.session.delete(image)
                for name in saved:
                    db.session.add(ListingImage(listing_id=listing.id,
                                                filename=name))
                db.session.commit()
                flash("Listing updated.")
                return redirect(url_for("market_view", listing_id=listing.id))
        return render_template(
            "listing_form.html", heading="Edit your listing", form=form,
            errors=errors, images=images, kinds=KINDS, categories=CATEGORIES,
            icons=ICONS, slots=MAX_IMAGES, button="Save changes")

    @app.route("/market/<int:listing_id>/status", methods=["POST"])
    @login_required
    def market_status(listing_id):
        listing = own_listing(listing_id)
        action = request.form.get("action", "")
        if action not in ("sold", "inactive", "active") \
                or listing.status == action:
            abort(400)
        listing.status = action
        db.session.commit()
        flash({"sold": "Marked as sold.", "inactive": "Listing deactivated.",
               "active": "Listing is active again."}[action])
        return redirect(url_for("market_view", listing_id=listing.id))

    @app.route("/market/<int:listing_id>/confirm-delete")
    @login_required
    def market_confirm_delete(listing_id):
        listing = own_listing(listing_id, ("active", "sold", "inactive", "hidden"))
        return render_template("listing_confirm_delete.html", listing=listing)

    @app.route("/market/<int:listing_id>/delete", methods=["POST"])
    @login_required
    def market_delete(listing_id):
        listing = own_listing(listing_id, ("active", "sold", "inactive", "hidden"))
        drop_images(listing.id)
        ListingReport.query.filter_by(listing_id=listing.id).delete()
        db.session.delete(listing)
        db.session.commit()
        flash("Listing deleted.")
        return redirect(url_for("market_mine"))

    # ---------- viewing, contacting and reporting ----------

    @app.route("/market/<int:listing_id>")
    @login_required
    def market_view(listing_id):
        listing = db.session.get(Listing, listing_id)
        if listing is None or listing.status == "removed":
            abort(404)
        admin = is_admin(g.member)
        owner = listing.seller_id == g.member.id
        if listing.status == "hidden" and not (owner or admin):
            abort(404)
        seller = db.session.get(Member, listing.seller_id)
        if seller is None or (seller.status != "active" and not admin):
            abort(404)
        reported = ListingReport.query.filter_by(
            listing_id=listing.id, reporter_id=g.member.id).first() is not None
        return render_template(
            "listing_detail.html", l=listing, seller=seller,
            images=images_of(listing.id), owner=owner, admin=admin,
            reported=reported, icons=ICONS, kinds=KINDS)

    @app.route("/market/<int:listing_id>/report", methods=["POST"])
    @login_required
    def market_report(listing_id):
        listing = db.session.get(Listing, listing_id)
        if listing is None or listing.status != "active" \
                or listing.seller_id == g.member.id:
            abort(404)
        reason = request.form.get("reason", "").strip()[:200]
        try:
            db.session.add(ListingReport(
                listing_id=listing.id, reporter_id=g.member.id,
                reason=reason))
            db.session.commit()
        except Exception:
            db.session.rollback()  # this member already reported it
        count = ListingReport.query.filter_by(listing_id=listing.id).count()
        if count >= REPORT_LIMIT and not listing.cleared:
            listing.status = "hidden"
            notify(admin_ids(), "🚫 Listing hidden after reports",
                   "A marketplace listing needs a review.", "/admin/market")
            db.session.commit()
        flash("Thank you. An admin will review this listing.")
        return redirect(url_for("market"))

    # ---------- moderation ----------

    @app.route("/admin/market")
    @admin_required
    def admin_market():
        counts = dict(db.session.query(
            ListingReport.listing_id, func.count(ListingReport.id)
        ).group_by(ListingReport.listing_id).all())
        items, reasons = [], {}
        if counts:
            items = Listing.query.filter(
                Listing.id.in_(list(counts.keys())),
                Listing.status.in_(("active", "hidden")),
                Listing.cleared.is_(False)
            ).order_by(Listing.created_at.desc()).all()
            for r in ListingReport.query.filter(
                    ListingReport.listing_id.in_([i.id for i in items])).all():
                if r.reason:
                    reasons.setdefault(r.listing_id, []).append(r.reason)
        sellers = {m.id: m.name for m in Member.query.filter(
            Member.id.in_([i.seller_id for i in items] or [0])).all()}
        return render_template("admin_market.html", items=items,
                               counts=counts, reasons=reasons,
                               sellers=sellers, icons=ICONS)

    @app.route("/admin/market/<int:listing_id>/keep", methods=["POST"])
    @admin_required
    def market_keep(listing_id):
        listing = db.session.get(Listing, listing_id)
        if listing is None or listing.status not in ("active", "hidden"):
            abort(404)
        listing.status, listing.cleared = "active", True
        ListingReport.query.filter_by(listing_id=listing.id).delete()
        log_action("Kept reported listing", listing.title)
        db.session.commit()
        flash("Listing kept. Reports cleared.")
        return redirect(url_for("admin_market"))

    @app.route("/admin/market/<int:listing_id>/remove", methods=["POST"])
    @admin_required
    def market_remove(listing_id):
        listing = db.session.get(Listing, listing_id)
        if listing is None or listing.status == "removed":
            abort(404)
        listing.status = "removed"
        drop_images(listing.id)
        ListingReport.query.filter_by(listing_id=listing.id).delete()
        log_action("Removed listing", listing.title)
        notify([listing.seller_id], "Listing removed",
               "An admin removed one of your marketplace listings.",
               "/market/mine")
        db.session.commit()
        flash("Listing removed.")
        return redirect(url_for("admin_market"))