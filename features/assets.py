import hashlib
import os


def register(ctx):
    app = ctx.app
    digest = hashlib.md5()
    for folder in ("css", "js"):
        base = os.path.join(app.static_folder, folder)
        if os.path.isdir(base):
            for name in sorted(os.listdir(base)):
                path = os.path.join(base, name)
                digest.update(name.encode())
                digest.update(str(os.path.getmtime(path)).encode())
    app.jinja_env.globals["asset_version"] = digest.hexdigest()[:10]