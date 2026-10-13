"""Checks the site is complete before you push or press Reload.

Laptop:          py check_site.py            (add --pages to also open every page)
PythonAnywhere:  python check_site.py        (do NOT use --pages on the live site)
"""
import glob
import os
import re
import sys

os.environ["PRODUCTION"] = "0"
root = os.path.dirname(os.path.abspath(__file__))
os.chdir(root)
sys.path.insert(0, root)

try:
    import entry
except Exception as error:
    print("❌ The site could not start:", type(error).__name__, error)
    sys.exit(1)

app, ctx = entry.application, entry.ctx

EXPECTED = {
    "home", "privacy", "login", "auth_callback", "register", "dashboard",
    "announcements", "events", "profile", "edit_profile", "logout",
    "admin_home", "admin_members", "suspend_member", "restore_member",
    "delete_member", "undelete_member", "change_role", "admin_settings",
    "admin_log", "admin_announcements", "delete_announcement",
    "admin_events", "delete_event", "directory", "member_detail",
    "uploaded_image", "opportunities", "new_opportunity",
    "opportunity_detail", "report_opportunity", "delete_opportunity",
    "admin_reports", "keep_opportunity",
    "web_manifest", "service_worker", "offline", "favicon", "robots",
    "sitemap", "rules",
    "avatar_image", "upload_photo", "remove_photo", "set_secretary",
    "minutes", "new_minutes", "delete_minutes",
    "wall", "wall_post", "wall_report", "wall_delete", "admin_wall",
    "wall_keep", "notifications", "notification_settings",
    "push_public_key", "push_subscribe", "push_unsubscribe", "push_test",
    "calls_home", "calls_status", "calls_start", "calls_end", "calls_token",
    "calls_heartbeat", "calls_dismiss", "calls_moderation_info",
    "calls_moderate",
    "edit_wall_post", "confirm_wall_delete", "add_comment", "edit_comment",
    "delete_comment",
    "finance", "campaign", "contribute", "my_contributions",
    "dispute_contribution", "finance_desk", "confirm_contribution",
    "reject_contribution", "edit_contribution", "finance_ledger",
    "new_expense", "edit_expense", "void_expense", "flag_item",
    "resolve_flag", "finance_audit", "new_campaign", "campaign_status",
    "finance_roles", "set_finance_role",
    "market", "market_mine", "market_new", "market_edit", "market_status",
    "market_confirm_delete", "market_delete", "market_view",
    "market_report", "admin_market", "market_keep", "market_remove",
}

PAGES = [
    "/dashboard", "/announcements", "/events", "/profile", "/profile/edit",
    "/members", "/opportunities", "/opportunities/new", "/wall",
    "/notifications", "/market", "/market/new", "/market/mine", "/minutes",
    "/minutes/new", "/finance", "/finance/mine", "/finance/desk",
    "/finance/audit", "/finance/campaign/new", "/calls", "/admin",
    "/admin/members", "/admin/announcements", "/admin/events",
    "/admin/reports", "/admin/wall", "/admin/market", "/admin/settings",
    "/admin/log", "/admin/finance-roles", "/privacy", "/rules", "/offline",
    "/manifest.webmanifest", "/robots.txt", "/sitemap.xml",
]

problems = []
rules = list(app.url_map.iter_rules())
endpoints = {rule.endpoint for rule in rules}

for name in sorted(EXPECTED - endpoints):
    problems.append(f"Missing route: {name}")

templates_dir = os.path.join(root, "templates")
existing = set(os.listdir(templates_dir))

python_files = glob.glob(os.path.join(root, "*.py")) + \
    glob.glob(os.path.join(root, "features", "*.py"))
for path in python_files:
    text = open(path, encoding="utf-8").read()
    for name in re.findall(r'render_template\(\s*"([^"]+)"', text):
        if name not in existing:
            problems.append(f"{os.path.basename(path)} needs missing template {name}")

for name in sorted(existing):
    text = open(os.path.join(templates_dir, name), encoding="utf-8").read()
    try:
        app.jinja_env.get_template(name)
    except Exception as error:
        problems.append(f"Template {name} is broken: {error}")
    for ref in re.findall(r'{%\s*(?:extends|include|from)\s+"([^"]+)"', text):
        if ref not in existing:
            problems.append(f"{name} needs missing template {ref}")
    for endpoint in re.findall(r"url_for\(\s*['\"]([^'\"]+)['\"]", text):
        if endpoint not in endpoints:
            problems.append(f"{name} links to missing route {endpoint}")

with app.test_request_context("/"):
    context = {}
    app.update_template_context(context)
    for helper in ("latest_opportunities", "latest_listings", "open_campaigns",
                   "unread_count", "asset_version"):
        if helper not in context and helper not in app.jinja_env.globals:
            problems.append(f"The page helper {helper} is not loaded")

for needed in (
    "static/css/style.css", "static/css/extra.css",
    "static/images/hometown.jpg", "requirements.txt", "static/sw.js",
    "static/js/app.js", "static/js/theme.js", "static/js/calls.js",
    "static/icons/icon-192.png", "static/icons/icon-512.png",
    "static/icons/icon-maskable-512.png", "static/icons/apple-touch-icon.png",
):
    if not os.path.exists(os.path.join(root, needed)):
        problems.append(f"Missing file: {needed}")

# Optional: really open every page, signed in as the Super Admin (laptop only).
if "--pages" in sys.argv:
    app.config["PROPAGATE_EXCEPTIONS"] = True
    with app.app_context():
        owner = ctx.Member.query.filter_by(
            role="super_admin", status="active").first()
        owner_id = owner.id if owner else None
    if owner_id is None:
        problems.append("The page test needs a Super Admin in this database.")
    else:
        client = app.test_client()
        with client.session_transaction() as browser:
            browser["member_id"] = owner_id
        for path in PAGES + ["/"]:
            wanted = 302 if path == "/" else 200
            try:
                status = client.get(path).status_code
                if status != wanted:
                    problems.append(f"{path} returned {status} (expected {wanted})")
            except Exception as error:
                problems.append(f"{path} crashed: {type(error).__name__}: {error}")

if problems:
    print("❌ Problems found:")
    for line in problems:
        print("  -", line)
    sys.exit(1)

extra = f" and opened {len(PAGES) + 1} pages" if "--pages" in sys.argv else ""
print(f"✅ All good: {len(rules)} routes, {len(existing)} templates{extra}, nothing missing.")