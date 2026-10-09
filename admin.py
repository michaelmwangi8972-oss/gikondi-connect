import re
from datetime import timedelta
from flask import render_template, redirect, url_for, request, flash, g, abort


def register_admin(c):
    app, db = c.app, c.db
    Member, Setting = c.Member, c.Setting
    DailyStat, AdminAction = c.DailyStat, c.AdminAction
    admin_required, super_required = c.admin_required, c.super_required
    can_manage, is_owner = c.can_manage, c.is_owner
    log_action, utcnow, today_key = c.log_action, c.utcnow, c.today_key
    member_types = c.member_types

    @app.route("/admin")
    @admin_required
    def admin_home():
        c.purge_old_deletions()
        week_ago = utcnow() - timedelta(days=7)
        active = Member.query.filter_by(status="active")
        stats = {
            "members": active.count(),
            "new_week": Member.query.filter(
                Member.created_at >= week_ago,
                Member.status != "deleted").count(),
            "students": active.filter_by(member_type="student").count(),
            "professionals": active.filter_by(
                member_type="professional").count(),
        }
        days = [today_key(i) for i in range(30)]
        rows = DailyStat.query.filter(DailyStat.day.in_(days)).all()
        week = set(days[:7])
        visitor = {
            "today_visits": sum(r.visits for r in rows if r.day == days[0]),
            "today_logins": sum(r.logins for r in rows if r.day == days[0]),
            "week_visits": sum(r.visits for r in rows if r.day in week),
            "week_logins": sum(r.logins for r in rows if r.day in week),
            "month_visits": sum(r.visits for r in rows),
            "month_logins": sum(r.logins for r in rows),
        }
        return render_template("admin_home.html", stats=stats,
                               visitor=visitor)

    @app.route("/admin/members")
    @admin_required
    def admin_members():
        members = Member.query.filter(Member.status != "deleted") \
            .order_by(Member.created_at.desc()).all()
        deleted = []
        if g.member.role == "super_admin":
            deleted = Member.query.filter_by(status="deleted") \
                .order_by(Member.deleted_at.desc()).all()
        return render_template("admin_members.html", members=members,
                               deleted=deleted, member_types=member_types,
                               week_ago=utcnow() - timedelta(days=7),
                               can_manage=can_manage, is_owner=is_owner)

    def get_target(member_id):
        target = db.session.get(Member, member_id)
        if target is None or not can_manage(g.member, target):
            abort(404)
        return target

    @app.route("/admin/members/<int:member_id>/suspend", methods=["POST"])
    @admin_required
    def suspend_member(member_id):
        target = get_target(member_id)
        if target.status == "active":
            target.status = "suspended"
            log_action("Suspended member", target.name)
            db.session.commit()
        return redirect(url_for("admin_members"))

    @app.route("/admin/members/<int:member_id>/restore", methods=["POST"])
    @admin_required
    def restore_member(member_id):
        target = get_target(member_id)
        if target.status == "suspended":
            target.status = "active"
            log_action("Restored suspended member", target.name)
            db.session.commit()
        return redirect(url_for("admin_members"))

    @app.route("/admin/members/<int:member_id>/delete",
               methods=["GET", "POST"])
    @admin_required
    def delete_member(member_id):
        target = get_target(member_id)
        if target.status == "deleted":
            abort(404)
        error = ""
        if request.method == "POST":
            typed = request.form.get("confirm_name", "").strip().lower()
            if typed == target.name.strip().lower():
                target.status = "deleted"
                target.deleted_at = utcnow()
                log_action("Deleted member", target.name)
                db.session.commit()
                flash(f"{target.name} was deleted. The Super Admin can "
                      "restore them for 30 days.")
                return redirect(url_for("admin_members"))
            error = "That does not match the member's name."
        return render_template("admin_delete.html", target=target,
                               error=error)

    @app.route("/admin/members/<int:member_id>/undelete", methods=["POST"])
    @super_required
    def undelete_member(member_id):
        target = db.session.get(Member, member_id)
        if target is None or target.status != "deleted":
            abort(404)
        target.status = "active"
        target.deleted_at = None
        log_action("Restored deleted member", target.name)
        db.session.commit()
        flash(f"{target.name} was restored.")
        return redirect(url_for("admin_members"))

    @app.route("/admin/members/<int:member_id>/role", methods=["POST"])
    @super_required
    def change_role(member_id):
        target = get_target(member_id)
        new_role = request.form.get("role")
        if new_role not in ("member", "admin", "super_admin") \
                or target.status != "active":
            abort(400)
        if new_role == "super_admin" and not is_owner(g.member):
            abort(404)
        if target.role != new_role:
            labels = {"admin": "Made admin",
                      "member": "Removed admin role",
                      "super_admin": "Made backup Super Admin"}
            target.role = new_role
            log_action(labels[new_role], target.name)
            db.session.commit()
        return redirect(url_for("admin_members"))

    @app.route("/admin/settings", methods=["GET", "POST"])
    @super_required
    def admin_settings():
        error = ""
        if request.method == "POST":
            code = request.form.get("join_code", "").strip().lower()
            if not re.fullmatch(r"[a-z0-9_-]{4,40}", code):
                error = "Use 4 to 40 letters, numbers, dashes or underscores."
            else:
                row = db.session.get(Setting, "join_code")
                if row:
                    row.value = code
                else:
                    db.session.add(Setting(key="join_code", value=code))
                log_action("Changed the join code")  # code is never logged
                db.session.commit()
                flash("Join code updated.")
                return redirect(url_for("admin_settings"))
        return render_template("admin_settings.html", code=c.get_join_code(),
                               error=error)

    @app.route("/admin/log")
    @super_required
    def admin_log():
        actions = AdminAction.query.order_by(
            AdminAction.created_at.desc()).limit(200).all()
        return render_template("admin_log.html", actions=actions)