import importlib
import os
import pkgutil
import sys
from types import SimpleNamespace

root = os.path.dirname(os.path.abspath(__file__))
if root not in sys.path:
    sys.path.insert(0, root)

import app as core  # noqa: E402

SHARED = (
    "app", "db", "Member", "Setting", "AdminAction", "DailyStat",
    "Announcement", "Event", "login_required", "admin_required",
    "super_required", "can_manage", "is_owner", "log_action", "utcnow",
    "today_key", "read_form", "COUNTIES", "MEMBER_TYPES",
)
ctx = SimpleNamespace(**{name: getattr(core, name) for name in SHARED})

import features  # noqa: E402

for info in sorted(pkgutil.iter_modules(features.__path__),
                   key=lambda m: m.name):
    importlib.import_module(f"features.{info.name}").register(ctx)

application = core.app
