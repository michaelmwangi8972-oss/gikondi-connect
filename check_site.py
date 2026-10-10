"""Checks the site is complete before you push or press Reload.
Laptop:            py check_site.py
PythonAnywhere:    python check_site.py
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
    from entry import application as app
except Exception as error:
    print("❌ The site could not start:", type(error).__name__, error)
    sys.exit(1)

EXPECTED = {
    # app.py
    "home", "privacy", "login", "auth_callback", "register", "dashboard",
    "announcements", "events", "profile", "edit_profile", "logout",
    # admin.py
    "admin_home", "admin_members", "suspend_member", "restore_member",
    "delete_member", "undelete_member", "change_role", "admin_settings",
    "admin_log",
    # admin_content.py
    "admin_announcements", "delete_announcement", "admin_events",
    "delete_event",
    # directory.py
    "directory", "member_detail",
    # opportunities.py
    "uploaded_image", "opportunities", "new_opportunity",
    "opportunity_detail", "report_opportunity", "delete_opportunity",
    "admin_reports", "keep_opportunity",
    # features/pwa.py
    "web_manifest", "service_worker", "offline", "favicon", "robots",
    "sitemap",
    # features/calls.py
    "calls_home", "calls_status", "calls_start", "calls_end",
    "calls_token", "calls_heartbeat", "calls_dismiss",
    "calls_moderation_info", "calls_moderate",
}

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
    if "latest_opportunities" not in context:
        problems.append("latest_opportunities is not loaded (opportunities.py is not being registered)")

for needed in (
    "static/css/style.css", "static/images/hometown.jpg", "requirements.txt",
    "static/sw.js", "static/js/app.js", "static/js/theme.js",
    "static/icons/icon-192.png", "static/icons/icon-512.png",
    "static/icons/icon-maskable-512.png", "static/icons/apple-touch-icon.png",
    "static/js/calls.js",
):
    if not os.path.exists(os.path.join(root, needed)):
        problems.append(f"Missing file: {needed}")

if problems:
    print("❌ Problems found:")
    for line in problems:
        print("  -", line)
    sys.exit(1)

print(f"✅ All good: {len(rules)} routes, {len(existing)} templates, nothing missing.")

