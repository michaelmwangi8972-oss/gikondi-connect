from datetime import timedelta
from flask import render_template, redirect, url_for, flash, g, abort


def register_admin_content(c):
    app, db = c.app, c.db
    Announcement, Event = c.Announcement, c.Event
    admin_required = c.admin_required
    log_action, utcnow, read_form = c.log_action, c.utcnow, c.read_form
    parse_event_time = c.parse_event_time
    lifetime = c.announcement_lifetime

    @app.route("/admin/announcements", methods=["GET", "POST"])
    @admin_required
    def admin_announcements():
        from flask import request
        error, form = "", {"title": "", "body": ""}
        if request.method == "POST":
            form = read_form(("title", "body"))
            if not 3 <= len(form["title"]) <= 120:
                error = "Give the announcement a title (3 to 120 characters)."
            elif not 3 <= len(form["body"]) <= 2000:
                error = "Write the message (up to 2000 characters)."
            else:
                db.session.add(Announcement(
                    title=form["title"], body=form["body"],
                    author_name=g.member.name))
                log_action("Posted announcement", form["title"])
                db.session.commit()
                flash("Announcement posted. Members will see it for 24 hours.")
                return redirect(url_for("admin_announcements"))
        items = Announcement.query.order_by(
            Announcement.created_at.desc()).limit(50).all()
        return render_template("admin_announcements.html", items=items,
                               form=form, error=error,
                               cutoff=utcnow() - lifetime)

    @app.route("/admin/announcements/<int:item_id>/delete", methods=["POST"])
    @admin_required
    def delete_announcement(item_id):
        item = db.session.get(Announcement, item_id)
        if item is None:
            abort(404)
        log_action("Deleted announcement", item.title)
        db.session.delete(item)
        db.session.commit()
        return redirect(url_for("admin_announcements"))

    @app.route("/admin/events", methods=["GET", "POST"])
    @admin_required
    def admin_events():
        from flask import request
        error = ""
        form = {"title": "", "description": "", "location": "",
                "starts_at": ""}
        if request.method == "POST":
            form = read_form(("title", "description", "location", "starts_at"))
            starts = parse_event_time(form["starts_at"])
            if not 3 <= len(form["title"]) <= 120:
                error = "Give the event a title (3 to 120 characters)."
            elif not 2 <= len(form["location"]) <= 150:
                error = "Add where it takes place."
            elif len(form["description"]) > 1000:
                error = "Keep the description under 1000 characters."
            elif starts is None:
                error = "Choose the date and time."
            elif starts < utcnow() - timedelta(hours=1):
                error = "The date and time must be in the future."
            else:
                db.session.add(Event(
                    title=form["title"], description=form["description"],
                    location=form["location"], starts_at=starts,
                    author_name=g.member.name))
                log_action("Posted event", form["title"])
                db.session.commit()
                flash("Event posted.")
                return redirect(url_for("admin_events"))
        items = Event.query.order_by(Event.starts_at.desc()).limit(50).all()
        return render_template("admin_events.html", items=items, form=form,
                               error=error, now=utcnow())

    @app.route("/admin/events/<int:item_id>/delete", methods=["POST"])
    @admin_required
    def delete_event(item_id):
        item = db.session.get(Event, item_id)
        if item is None:
            abort(404)
        log_action("Deleted event", item.title)
        db.session.delete(item)
        db.session.commit()
        return redirect(url_for("admin_events"))