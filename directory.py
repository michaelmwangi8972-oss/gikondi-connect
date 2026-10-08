from flask import render_template, request, abort
from sqlalchemy import or_

PER_PAGE = 20


def _escape_like(text):
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def register_directory(app, db, Member, login_required, counties, member_types):

    @app.template_filter("intl")
    def intl(phone):
        digits = "".join(ch for ch in phone if ch.isdigit())
        if digits.startswith("254"):
            return digits
        if digits.startswith("0"):
            return "254" + digits[1:]
        return digits

    @app.route("/members")
    @login_required
    def directory():
        q = request.args.get("q", "").strip()[:60]
        county = request.args.get("county", "")
        mtype = request.args.get("type", "")
        page = request.args.get("page", 1, type=int)

        query = Member.query.filter(Member.status == "active")
        if q:
            pattern = f"%{_escape_like(q)}%"
            query = query.filter(or_(
                Member.name.ilike(pattern, escape="\\"),
                Member.speciality.ilike(pattern, escape="\\"),
                Member.skills.ilike(pattern, escape="\\"),
                Member.interests.ilike(pattern, escape="\\"),
            ))
        if county in counties:
            query = query.filter(Member.county == county)
        if mtype in member_types:
            query = query.filter(Member.member_type == mtype)

        results = query.order_by(Member.name).paginate(
            page=page, per_page=PER_PAGE, error_out=False)
        return render_template("directory.html", results=results, q=q,
                               county=county, mtype=mtype, counties=counties,
                               member_types=member_types)

    @app.route("/members/<int:member_id>")
    @login_required
    def member_detail(member_id):
        person = db.session.get(Member, member_id)
        if person is None or person.status != "active":
            abort(404)
        return render_template("member_detail.html", person=person,
                               member_types=member_types)