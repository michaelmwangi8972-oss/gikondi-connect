import os
from flask import Response, jsonify, render_template, send_from_directory, url_for


def register(ctx):
    app = ctx.app

    @app.route("/manifest.webmanifest")
    def web_manifest():
        data = {
            "id": "/",
            "name": "Gikondi Connect",
            "short_name": "Gikondi",
            "description": "The private home of the Gikondi community. Connect. Learn. Grow.",
            "lang": "en",
            "start_url": "/?source=app",
            "scope": "/",
            "display": "standalone",
            "orientation": "portrait",
            "background_color": "#f1faf6",
            "theme_color": "#1f8a70",
            "categories": ["social", "education"],
            "icons": [
                {"src": "/static/icons/icon-192.png", "sizes": "192x192",
                 "type": "image/png", "purpose": "any"},
                {"src": "/static/icons/icon-512.png", "sizes": "512x512",
                 "type": "image/png", "purpose": "any"},
                {"src": "/static/icons/icon-maskable-512.png",
                 "sizes": "512x512", "type": "image/png",
                 "purpose": "maskable"},
            ],
            "shortcuts": [
                {"name": "Opportunities", "url": "/opportunities"},
                {"name": "Members", "url": "/members"},
                {"name": "Events", "url": "/events"},
            ],
        }
        response = jsonify(data)
        response.headers["Content-Type"] = "application/manifest+json"
        response.headers["Cache-Control"] = "public, max-age=3600"
        return response

    @app.route("/sw.js", endpoint="pwa_service_worker")
    def service_worker():
        response = send_from_directory(app.static_folder, "sw.js",
                                       mimetype="text/javascript")
        response.headers["Cache-Control"] = "no-cache"
        response.headers["Service-Worker-Allowed"] = "/"
        return response

    @app.route("/offline")
    def offline():
        return render_template("offline.html")

    @app.route("/favicon.ico")
    def favicon():
        return send_from_directory(
            os.path.join(app.static_folder, "icons"), "icon-192.png",
            mimetype="image/png")

    @app.route("/robots.txt")
    def robots():
        private = ["/admin", "/dashboard", "/members", "/opportunities",
                   "/announcements", "/events", "/minutes", "/profile",
                   "/uploads", "/avatars", "/login", "/auth", "/register"]
        lines = ["User-agent: *"] + ["Disallow: " + p for p in private]
        lines += ["", "Sitemap: " + url_for("sitemap", _external=True)]
        return Response("\n".join(lines) + "\n", mimetype="text/plain")

    @app.route("/sitemap.xml")
    def sitemap():
        urls = [url_for("home", _external=True),
                url_for("privacy", _external=True)]
        body = "".join(f"<url><loc>{u}</loc></url>" for u in urls)
        xml = ('<?xml version="1.0" encoding="UTF-8"?>'
               '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
               + body + "</urlset>")
        return Response(xml, mimetype="application/xml")
