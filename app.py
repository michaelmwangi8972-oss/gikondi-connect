import os, re, hmac
from datetime import datetime, timedelta, timezone
from functools import wraps
from dotenv import load_dotenv
from flask import (Flask, render_template, redirect, url_for, session,
                   request, flash, g, abort)
from flask_sqlalchemy import SQLAlchemy
from flask_wtf.csrf import CSRFProtect
from authlib.integrations.flask_client import OAuth

load_dotenv()
PRODUCTION = os.environ.get("PRODUCTION") == "1"


class ForceHTTPS:
    """In production the site is only ever served over HTTPS."""

    def __init__(self, wsgi_app):
        self.wsgi_app = wsgi_app

    def __call__(self, environ, start_response):
        environ["wsgi.url_scheme"] = "https"
        return self.wsgi_app(environ, start_response)


app = Flask(__name__)
if PRODUCTION:
    app.wsgi_app = ForceHTTPS(app.wsgi_app)
app.secret_key = os.environ["SECRET_KEY"]
app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///gikondi.db"
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SECURE"] = PRODUCTION
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=30)
db = SQLAlchemy(app)
CSRFProtect(app)

JOIN_CODE = os.environ["JOIN_CODE"].strip().lower()
SUPER_ADMIN_EMAIL = os.environ["SUPER_ADMIN_EMAIL"].strip().lower()
MAX_JOIN_FAILURES = 5
EAT = timezone(timedelta(hours=3))
MEMBER_TYPES = {"student": "Student", "professional": "Working professional"}
REQUIRED_KEYS = ("name", "phone", "county", "member_type", "speciality")
OPTIONAL_KEYS = ("skills", "interests", "bio")
COUNTIES = [
    "Baringo", "Bomet", "Bungoma", "Busia", "Elgeyo-Marakwet", "Embu",
    "Garissa", "Homa Bay", "Isiolo", "Kajiado", "Kakamega", "Kericho",
    "Kiambu", "Kilifi", "Kirinyaga", "Kisii", "Kisumu", "Kitui", "Kwale",
    "Laikipia", "Lamu", "Machakos", "Makueni", "Mandera", "Marsabit",
    "Meru", "Migori", "Mombasa", "Murang'a", "Nairobi", "Nakuru", "Nandi",
    "Narok", "Nyamira", "Nyandarua", "Nyeri", "Samburu", "Siaya",
    "Taita-Taveta", "Tana River", "Tharaka-Nithi", "Trans Nzoia",
    "Turkana", "Uasin Gishu", "Vihiga", "Wajir", "West Pokot",
    "Outside Kenya",
]

oauth = OAuth(app)
oauth.register(
    name="google",
    client_id=os.environ["GOOGLE_CLIENT_ID"],
    client_secret=os.environ["GOOGLE_CLIENT_SECRET"],
    server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
    client_kwargs={"scope": "openid email profile"},
)


@app.after_request
def security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' data:; "
        "style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; "
        "base-uri 'self'; form-action 'self'")
    if PRODUCTION:
        response.headers.setdefault("Strict-Transport-Security",
                                    "max-age=31536000")
    return response


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def to_eat(dt):
    return dt.replace(tzinfo=timezone.utc).astimezone(EAT)


@app.template_filter("eat")
def eat_filter(dt):
    return "" if dt is None else to_eat(dt).strftime("%d %b %Y, %H:%M")


@app.template_filter("eatlong")
def eatlong_filter(dt):
    return "" if dt is None else to_eat(dt).strftime("%A %d %B %Y, %I:%M %p")


# ---------- Database models ----------

class Member(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    google_id = db.Column(db.String(64), unique=True, nullable=False)
    email = db.Column(db.String(255), nullable=False)
    name = db.Column(db.String(100), nullable=False)
    phone = db.Column(db.String(20), nullable=False)
    county = db.Column(db.String(40), nullable=False)
    member_type = db.Column(db.String(20), nullable=False)
    speciality = db.Column(db.String(150), nullable=False)
    skills = db.Column(db.String(200), nullable=False, default="")
    interests = db.Column(db.String(200), nullable=False, default="")
    bio = db.Column(db.String(500), nullable=False, default="")
    role = db.Column(db.String(20), nullable=False, default="member")
    status = db.Column(db.String(20), nullable=False, default="active")
    created_at = db.Column(db.DateTime, default=utcnow)
    deleted_at = db.Column(db.DateTime, nullable=True)

    @property
    def completeness(self):
        extras = sum(1 for v in (self.skills, self.interests, self.bio) if v)
        return round((5 + extras) / 8 * 100)


class Setting(db.Model):
    key = db.Column(db.String(50), primary_key=True)
    value = db.Column(db.String(200), nullable=False)


class AdminAction(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    actor_id = db.Column(db.Integer, nullable=False)
    actor_name = db.Column(db.String(100), nullable=False)
    action = db.Column(db.String(80), nullable=False)
    target_name = db.Column(db.String(100), nullable=False, default="")
    created_at = db.Column(db.DateTime, default=utcnow)


class DailyStat(db.Model):
    day = db.Column(db.String(10), primary_key=True)
    visits = db.Column(db.Integer, nullable=False, default=0)
    logins = db.Column(db.Integer, nullable=False, default=0)


class Announcement(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(120), nullable=False)
    body = db.Column(db.String(2000), nullable=False)
    author_name = db.Column(db.String(100), nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow)


class Event(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(120), nullable=False)
    description = db.Column(db.String(1000), nullable=False, default="")
    location = db.Column(db.String(150), nullable=False)
    starts_at = db.Column(db.DateTime, nullable=False)
    author_name = db.Column(db.String(100), nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow)


class JoinFailure(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    google_id = db.Column(db.String(64), nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=utcnow)


with app.app_context():
    db.create_all()


# ---------- Helpers ----------

def today_key(offset=0):
    return (datetime.now(EAT) - timedelta(days=offset)).strftime("%Y-%m-%d")


def bump(field):
    """Count a visit or login. Counts only, nothing about who."""
    try:
        row = db.session.get(DailyStat, today_key())
        if row is None:
            row = DailyStat(day=today_key(), visits=0, logins=0)
            db.session.add(row)
        setattr(row, field, getattr(row, field) + 1)
        db.session.commit()
    except Exception:
        db.session.rollback()


def get_join_code():
    row = db.session.get(Setting, "join_code")
    return row.value if row else JOIN_CODE


def is_owner(member):
    return member.email.lower() == SUPER_ADMIN_EMAIL


def can_manage(actor, target):
    if target.id == actor.id or is_owner(target):
        return False
    if actor.role == "super_admin":
        return target.role != "super_admin" or is_owner(actor)
    return actor.role == "admin" and target.role == "member"


def log_action(action, target=""):
    db.session.add(AdminAction(actor_id=g.member.id, actor_name=g.member.name,
                               action=action, target_name=target))


def purge_old_deletions():
    cutoff = utcnow() - timedelta(days=30)
    Member.query.filter(Member.status == "deleted",
                        Member.deleted_at < cutoff).delete()
    JoinFailure.query.filter(
        JoinFailure.created_at < utcnow() - timedelta(days=1)).delete()
    db.session.commit()


def upcoming_events(limit=None):
    query = Event.query.filter(Event.starts_at >= utcnow()) \
        .order_by(Event.starts_at)
    return query.limit(limit).all() if limit else query.all()


def parse_event_time(text):
    """Admin enters Kenya time; we store UTC."""
    try:
        local = datetime.strptime(text, "%Y-%m-%dT%H:%M")
    except ValueError:
        return None
    return local.replace(tzinfo=EAT).astimezone(timezone.utc).replace(tzinfo=None)


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        member_id = session.get("member_id")
        member = db.session.get(Member, member_id) if member_id else None
        if member is None or member.status != "active":
            session.clear()
            return redirect(url_for("home"))
        g.member = member
        return view(*args, **kwargs)
    return wrapped


def role_required(*roles):
    def decorator(view):
        @wraps(view)
        @login_required
        def wrapped(*args, **kwargs):
            if g.member.role not in roles:
                abort(404)  # admin pages do not exist for regular members
            return view(*args, **kwargs)
        return wrapped
    return decorator


admin_required = role_required("admin", "super_admin")
super_required = role_required("super_admin")


def read_form(keys):
    return {k: request.form.get(k, "").strip() for k in keys}


def validate_profile(form):
    errors = []
    phone = re.sub(r"[\s-]", "", form["phone"])
    if not 2 <= len(form["name"]) <= 100:
        errors.append("Enter your full name.")
    if not re.fullmatch(r"(?:\+254|0)[17]\d{8}", phone):
        errors.append("Enter a valid Kenyan phone number, like 0712 345 678.")
    if form["county"] not in COUNTIES:
        errors.append("Choose your county.")
    if form["member_type"] not in MEMBER_TYPES:
        errors.append("Choose Student or Working professional.")
    if not 2 <= len(form["speciality"]) <= 150:
        errors.append("Tell us what you do or specialise in.")
    if len(form.get("skills", "")) > 200:
        errors.append("Skills must be 200 characters or fewer.")
    if len(form.get("interests", "")) > 200:
        errors.append("Career interests must be 200 characters or fewer.")
    if len(form.get("bio", "")) > 500:
        errors.append("Your bio must be 500 characters or fewer.")
    return errors, phone


# ---------- Public and member pages ----------

@app.route("/")
def home():
    bump("visits")
    member_id = session.get("member_id")
    if member_id:
        member = db.session.get(Member, member_id)
        if member and member.status == "active":
            return redirect(url_for("dashboard"))  # already signed in
        session.clear()
    return render_template("landing.html")


@app.route("/privacy")
def privacy():
    return render_template("privacy.html")


@app.route("/login")
def login():
    return oauth.google.authorize_redirect(
        url_for("auth_callback", _external=True), prompt="select_account")


@app.route("/auth/callback")
def auth_callback():
    token = oauth.google.authorize_access_token()
    info = token["userinfo"]
    verified = bool(info.get("email_verified"))
    member = Member.query.filter_by(google_id=info["sub"]).first()
    session.clear()
    if member:
        if member.status != "active":
            flash("This account is not active. Please contact an admin.")
            return redirect(url_for("home"))
        if verified and info["email"].lower() == SUPER_ADMIN_EMAIL \
                and member.role != "super_admin":
            member.role = "super_admin"
            db.session.commit()
        session["member_id"] = member.id
        session.permanent = True
        bump("logins")
        return redirect(url_for("dashboard"))
    session["pending"] = {
        "google_id": info["sub"],
        "email": info["email"],
        "name": info.get("name", ""),
        "verified": verified,
    }
    return redirect(url_for("register"))


@app.route("/register", methods=["GET", "POST"])
def register():
    pending = session.get("pending")
    if not pending:
        return redirect(url_for("home"))
    errors, form = [], {}
    if request.method == "POST":
        form = read_form(REQUIRED_KEYS + ("join_code",))
        errors, phone = validate_profile(form)
        recent_failures = JoinFailure.query.filter(
            JoinFailure.google_id == pending["google_id"],
            JoinFailure.created_at >= utcnow() - timedelta(hours=1),
        ).count()
        if recent_failures >= MAX_JOIN_FAILURES:
            errors.append("Too many wrong codes. Please try again in an hour, "
                          "or ask an admin for the code.")
        elif not hmac.compare_digest(form["join_code"].lower().encode(),
                                     get_join_code().encode()):
            db.session.add(JoinFailure(google_id=pending["google_id"]))
            db.session.commit()
            errors.append("That join code is not correct.")
        if not errors:
            owner = pending["verified"] and \
                pending["email"].lower() == SUPER_ADMIN_EMAIL
            member = Member(
                google_id=pending["google_id"], email=pending["email"],
                name=form["name"], phone=phone, county=form["county"],
                member_type=form["member_type"], speciality=form["speciality"],
                role="super_admin" if owner else "member",
            )
            db.session.add(member)
            db.session.commit()
            session.clear()
            session["member_id"] = member.id
            session.permanent = True
            bump("logins")
            return redirect(url_for("dashboard"))
    return render_template("register.html", counties=COUNTIES,
                           member_types=MEMBER_TYPES, errors=errors,
                           form=form, google_name=pending["name"])


@app.route("/dashboard")
@login_required
def dashboard():
    active = Member.query.filter_by(status="active")
    stats = {
        "members": active.count(),
        "students": active.filter_by(member_type="student").count(),
        "professionals": active.filter_by(member_type="professional").count(),
    }
    latest = Announcement.query.order_by(Announcement.created_at.desc()).first()
    return render_template("dashboard.html", member=g.member,
                           member_types=MEMBER_TYPES, stats=stats,
                           latest=latest, next_events=upcoming_events(3))


@app.route("/announcements")
@login_required
def announcements():
    items = Announcement.query.order_by(Announcement.created_at.desc()) \
        .limit(30).all()
    return render_template("announcements.html", items=items)


@app.route("/events")
@login_required
def events():
    return render_template("events.html", items=upcoming_events())


@app.route("/profile")
@login_required
def profile():
    return render_template("profile.html", member=g.member,
                           member_types=MEMBER_TYPES)


@app.route("/profile/edit", methods=["GET", "POST"])
@login_required
def edit_profile():
    member = g.member
    keys = REQUIRED_KEYS + OPTIONAL_KEYS
    errors = []
    if request.method == "POST":
        form = read_form(keys)
        errors, phone = validate_profile(form)
        if not errors:
            for k in keys:
                setattr(member, k, form[k])
            member.phone = phone
            db.session.commit()
            return redirect(url_for("profile"))
    else:
        form = {k: getattr(member, k) for k in keys}
    return render_template("edit_profile.html", counties=COUNTIES,
                           member_types=MEMBER_TYPES, errors=errors, form=form)


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("home"))


# ---------- Admin area ----------

@app.route("/admin")
@admin_required
def admin_home():
    purge_old_deletions()
    week_ago = utcnow() - timedelta(days=7)
    active = Member.query.filter_by(status="active")
    stats = {
        "members": active.count(),
        "new_week": Member.query.filter(Member.created_at >= week_ago,
                                        Member.status != "deleted").count(),
        "students": active.filter_by(member_type="student").count(),
        "professionals": active.filter_by(member_type="professional").count(),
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
    return render_template("admin_home.html", stats=stats, visitor=visitor)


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
                           deleted=deleted, member_types=MEMBER_TYPES,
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


@app.route("/admin/members/<int:member_id>/delete", methods=["GET", "POST"])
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
            flash(f"{target.name} was deleted. The Super Admin can restore "
                  "them for 30 days.")
            return redirect(url_for("admin_members"))
        error = "That does not match the member's name."
    return render_template("admin_delete.html", target=target, error=error)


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
        labels = {"admin": "Made admin", "member": "Removed admin role",
                  "super_admin": "Made backup Super Admin"}
        target.role = new_role
        log_action(labels[new_role], target.name)
        db.session.commit()
    return redirect(url_for("admin_members"))


@app.route("/admin/announcements", methods=["GET", "POST"])
@admin_required
def admin_announcements():
    error, form = "", {"title": "", "body": ""}
    if request.method == "POST":
        form = read_form(("title", "body"))
        if not 3 <= len(form["title"]) <= 120:
            error = "Give the announcement a title (3 to 120 characters)."
        elif not 3 <= len(form["body"]) <= 2000:
            error = "Write the message (up to 2000 characters)."
        else:
            db.session.add(Announcement(title=form["title"], body=form["body"],
                                        author_name=g.member.name))
            log_action("Posted announcement", form["title"])
            db.session.commit()
            flash("Announcement posted.")
            return redirect(url_for("admin_announcements"))
    items = Announcement.query.order_by(Announcement.created_at.desc()) \
        .limit(50).all()
    return render_template("admin_announcements.html", items=items,
                           form=form, error=error)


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
    error = ""
    form = {"title": "", "description": "", "location": "", "starts_at": ""}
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
            db.session.add(Event(title=form["title"],
                                 description=form["description"],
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
            log_action("Changed the join code")  # the code itself is never logged
            db.session.commit()
            flash("Join code updated.")
            return redirect(url_for("admin_settings"))
    return render_template("admin_settings.html", code=get_join_code(),
                           error=error)


@app.route("/admin/log")
@super_required
def admin_log():
    actions = AdminAction.query.order_by(AdminAction.created_at.desc()) \
        .limit(200).all()
    return render_template("admin_log.html", actions=actions)


# ---------- Member directory (directory.py) ----------

from directory import register_directory
register_directory(app, db, Member, login_required, COUNTIES, MEMBER_TYPES)


# ---------- Opportunities (opportunities.py) ----------

from opportunities import register_opportunities
register_opportunities(app, db, login_required, admin_required,
                       log_action, utcnow, read_form)


if __name__ == "__main__":
    app.run(debug=True)