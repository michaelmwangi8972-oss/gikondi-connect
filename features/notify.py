import re
from datetime import timedelta

from flask import flash, g, redirect, render_template, request, url_for
from sqlalchemy import event, func, insert, select
from sqlalchemy.orm import object_session

DAILY_MATCH_LIMIT = 5

STOPWORDS = set("""
a an the and or but for nor so yet to of in on at by from with without into
about over under again then once here there when where why how all any both
each few more most other some such no not only own same than too very can
will just should now our your you they them their this that these those are
was were been being have has had having do does did doing job jobs work
working works apply application applications applicant applicants
opportunity opportunities position positions role roles new kenya nairobi
remote deadline details detail please looking look need needs needed want
wants good great best help helps join team company organisation organization
email phone contact intern internship internships training trainings student
students studying study university college school member members community
gikondi hello thanks thank today tomorrow week month year open available
based
""".split())
SHORT_OK = {"ai", "it", "hr", "ux", "ui", "pr", "ml", "qa", "bi"}


def norm(word):
    for suffix in ("ing", "ers", "er", "ed", "es", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 4:
            word = word[: -len(suffix)]
            break
    if word.endswith("e") and len(word) > 4:
        word = word[:-1]
    return word


def stems(text):
    found = set()
    for word in re.findall(r"[a-z0-9]+", (text or "").lower()):
        if word in STOPWORDS:
            continue
        if len(word) < 3 and word not in SHORT_OK:
            continue
        found.add(norm(word))
    return found


def register(ctx):
    app, db, Member = ctx.app, ctx.db, ctx.Member
    login_required, utcnow = ctx.login_required, ctx.utcnow

    class Notification(db.Model):
        id = db.Column(db.Integer, primary_key=True)
        member_id = db.Column(db.Integer, nullable=False, index=True)
        kind = db.Column(db.String(30), nullable=False)
        title = db.Column(db.String(120), nullable=False)
        body = db.Column(db.String(200), nullable=False, default="")
        url = db.Column(db.String(200), nullable=False, default="/")
        created_at = db.Column(db.DateTime, default=utcnow, index=True)
        read_at = db.Column(db.DateTime, nullable=True)

    class NotificationSetting(db.Model):
        id = db.Column(db.Integer, primary_key=True)
        member_id = db.Column(db.Integer, nullable=False, unique=True)
        match_alerts = db.Column(db.Boolean, nullable=False, default=True)

    with app.app_context():
        db.create_all()

    # ----- helpers that work inside a database flush -----

    def active_rows(connection):
        m = Member.__table__
        return connection.execute(
            select(m.c.id, m.c.role, m.c.speciality, m.c.skills,
                   m.c.interests).where(m.c.status == "active")).all()

    def queue(connection, target, member_ids, kind, title, body, url):
        member_ids = list(dict.fromkeys(member_ids))
        if not member_ids:
            return
        now = utcnow()
        connection.execute(insert(Notification.__table__), [
            {"member_id": mid, "kind": kind, "title": title[:120],
             "body": body[:200], "url": url, "created_at": now,
             "read_at": None} for mid in member_ids])
        session = object_session(target)
        if session is not None:  # used later by phone push notifications
            session.info.setdefault("gc_pending", []).append({
                "member_ids": member_ids, "title": title, "body": body,
                "url": url})

    def matching_ids(connection, text, exclude=()):
        wanted = stems(text)
        if not wanted:
            return []
        s, n = NotificationSetting.__table__, Notification.__table__
        muted = {r[0] for r in connection.execute(
            select(s.c.member_id).where(s.c.match_alerts == False)).all()}  # noqa: E712
        cutoff = utcnow() - timedelta(hours=24)
        busy = {r[0] for r in connection.execute(
            select(n.c.member_id, func.count()).where(
                n.c.kind == "match", n.c.created_at >= cutoff
            ).group_by(n.c.member_id)).all() if r[1] >= DAILY_MATCH_LIMIT}
        result = []
        for row in active_rows(connection):
            if row.id in exclude or row.id in muted or row.id in busy:
                continue
            mine = stems(" ".join([row.speciality or "", row.skills or "",
                                   row.interests or ""]))
            if mine & wanted:
                result.append(row.id)
        return result

    def everyone(connection):
        return [r.id for r in active_rows(connection)]

    def admins(connection, exclude=()):
        return [r.id for r in active_rows(connection)
                if r.role in ("admin", "super_admin") and r.id not in exclude]

    def count_reports(connection, model, column, value):
        table = model.__table__
        return connection.execute(
            select(func.count()).select_from(table).where(
                table.c[column] == value)).scalar()

    # ----- what triggers a notification -----

    def on_announcement(mapper, connection, t):
        queue(connection, t, everyone(connection), "announcement",
              "📢 " + t.title, "New announcement", "/announcements")

    def on_event(mapper, connection, t):
        queue(connection, t, everyone(connection), "event",
              "📅 New event: " + t.title, t.location, "/events")

    def on_minutes(mapper, connection, t):
        queue(connection, t, everyone(connection), "minutes",
              "📝 Minutes posted: " + t.title, "Meeting minutes", "/minutes")

    def on_member(mapper, connection, t):
        queue(connection, t, admins(connection, exclude=(t.id,)), "admin",
              "🙋 New member", f"{t.name} joined from {t.county}",
              "/admin/members")

    def on_opportunity(mapper, connection, t):
        text = f"{t.title} {t.organisation} {t.description}"
        queue(connection, t,
              matching_ids(connection, text, exclude=(t.poster_id,)),
              "match", "💼 " + t.title, f"{t.organisation} · {t.location}",
              f"/opportunities/{t.id}")

    def on_wall_post(mapper, connection, t):
        queue(connection, t,
              matching_ids(connection, t.body, exclude=(t.author_id,)),
              "match", "💬 New on the wall", t.body[:120], "/wall")

    def on_opportunity_report(Report):
        def handler(mapper, connection, t):
            count = count_reports(connection, Report, "opportunity_id",
                                  t.opportunity_id)
            if count in (1, 3):
                queue(connection, t, admins(connection), "admin",
                      "⚠️ Post reported" if count == 1
                      else "🚫 Post hidden after 3 reports",
                      "Opportunities", "/admin/reports")
        return handler

    def on_wall_report(Report):
        def handler(mapper, connection, t):
            count = count_reports(connection, Report, "post_id", t.post_id)
            if count in (1, 3):
                queue(connection, t, admins(connection), "admin",
                      "⚠️ Wall post reported" if count == 1
                      else "🚫 Wall post hidden after 3 reports",
                      "Community wall", "/admin/wall")
        return handler

    state = {"attached": False}

    def attach_listeners():
        classes = {m.class_.__name__: m.class_
                   for m in db.Model.registry.mappers}
        pairs = [
            (ctx.Announcement, on_announcement), (ctx.Event, on_event),
            (ctx.Member, on_member),
            (classes.get("Minutes"), on_minutes),
            (classes.get("Opportunity"), on_opportunity),
            (classes.get("WallPost"), on_wall_post),
        ]
        if classes.get("OpportunityReport"):
            pairs.append((classes["OpportunityReport"], on_opportunity_report(
                classes["OpportunityReport"])))
        if classes.get("WallReport"):
            pairs.append((classes["WallReport"],
                          on_wall_report(classes["WallReport"])))
        for cls, handler in pairs:
            if cls is not None:
                event.listen(cls, "after_insert", handler)

    @app.before_request
    def attach_once():
        # Wait until every feature has loaded, then connect once.
        if not state["attached"]:
            state["attached"] = True
            attach_listeners()

    # ----- pages -----

    def unread_count():
        if not hasattr(g, "_unread"):
            member = getattr(g, "member", None)
            g._unread = 0 if member is None else Notification.query.filter(
                Notification.member_id == member.id,
                Notification.read_at.is_(None)).count()
        return g._unread

    app.jinja_env.globals["unread_count"] = unread_count

    @app.route("/notifications")
    @login_required
    def notifications():
        Notification.query.filter(
            Notification.created_at < utcnow() - timedelta(days=30)
        ).delete(synchronize_session=False)
        items = Notification.query.filter_by(member_id=g.member.id).order_by(
            Notification.created_at.desc()).limit(50).all()
        unread = {n.id for n in items if n.read_at is None}
        if unread:
            Notification.query.filter(
                Notification.member_id == g.member.id,
                Notification.read_at.is_(None)).update(
                    {"read_at": utcnow()}, synchronize_session=False)
        db.session.commit()
        g._unread = 0
        setting = NotificationSetting.query.filter_by(
            member_id=g.member.id).first()
        return render_template(
            "notifications.html", items=items, unread=unread,
            match_alerts=setting.match_alerts if setting else True)

    @app.route("/notifications/settings", methods=["POST"])
    @login_required
    def notification_settings():
        enabled = request.form.get("match_alerts") == "yes"
        setting = NotificationSetting.query.filter_by(
            member_id=g.member.id).first()
        if setting is None:
            db.session.add(NotificationSetting(member_id=g.member.id,
                                               match_alerts=enabled))
        else:
            setting.match_alerts = enabled
        db.session.commit()
        flash("Match alerts are on." if enabled else "Match alerts are off.")
        return redirect(url_for("notifications"))