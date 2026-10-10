import asyncio
import json
import os

import aiohttp
from flask import g, jsonify, request
from pywebpush import WebPushException, webpush_async
from sqlalchemy import delete, event, select
from sqlalchemy.orm import Session

MAX_DEVICES_PER_MEMBER = 5


def register(ctx):
    app, db = ctx.app, ctx.db
    login_required, utcnow = ctx.login_required, ctx.utcnow

    class PushSubscription(db.Model):
        id = db.Column(db.Integer, primary_key=True)
        member_id = db.Column(db.Integer, nullable=False, index=True)
        endpoint = db.Column(db.String(600), unique=True, nullable=False)
        p256dh = db.Column(db.String(200), nullable=False)
        auth = db.Column(db.String(100), nullable=False)
        created_at = db.Column(db.DateTime, default=utcnow)

    with app.app_context():
        db.create_all()

    table = PushSubscription.__table__

    def vapid():
        return (os.environ.get("VAPID_PUBLIC_KEY", "").strip(),
                os.environ.get("VAPID_PRIVATE_KEY", "").strip(),
                os.environ.get("VAPID_SUBJECT", "mailto:admin@example.com").strip())

    def deliver(member_ids, payload, ttl=3600):
        """Send a push to every phone of these members. Returns how many accepted."""
        public, private, subject = vapid()
        member_ids = list(member_ids)
        if not (public and private) or not member_ids:
            return 0
        with db.engine.connect() as connection:
            rows = connection.execute(
                select(table.c.id, table.c.endpoint, table.c.p256dh,
                       table.c.auth).where(table.c.member_id.in_(member_ids))
            ).all()
        if not rows:
            return 0
        data = json.dumps(payload)

        async def run():
            gate = asyncio.Semaphore(20)
            timeout = aiohttp.ClientTimeout(total=10)
            async with aiohttp.ClientSession(trust_env=True,
                                             timeout=timeout) as session:
                async def one(row):
                    info = {"endpoint": row.endpoint,
                            "keys": {"p256dh": row.p256dh, "auth": row.auth}}
                    options = dict(data=data, vapid_private_key=private,
                                   vapid_claims={"sub": subject}, ttl=ttl)
                    async with gate:
                        try:
                            try:
                                await webpush_async(
                                    info, aiohttp_session=session, **options)
                            except TypeError:
                                options["vapid_claims"] = {"sub": subject}
                                await webpush_async(info, **options)
                            return row.id, "ok"
                        except WebPushException as error:
                            reply = getattr(error, "response", None)
                            status = getattr(reply, "status", None) or \
                                getattr(reply, "status_code", None)
                            return row.id, "gone" if status in (404, 410) else "fail"
                        except Exception:
                            return row.id, "fail"
                return await asyncio.gather(*(one(row) for row in rows))

        try:
            results = asyncio.run(asyncio.wait_for(run(), timeout=30))
        except Exception:
            app.logger.warning("Push delivery failed", exc_info=True)
            return 0
        gone = [row_id for row_id, state in results if state == "gone"]
        if gone:
            with db.engine.begin() as connection:
                connection.execute(delete(table).where(table.c.id.in_(gone)))
        return sum(1 for _, state in results if state == "ok")

    def push_now(member_ids, title, body, url="/", tag=None, ttl=300):
        return deliver(member_ids, {"title": title, "body": body,
                                    "url": url, "tag": tag}, ttl)

    def notify_members(member_ids, kind, title, body, url, tag=None, ttl=3600):
        """Inbox entry now, phone notification as soon as the request saves."""
        ids = list(dict.fromkeys(member_ids))
        if not ids:
            return
        classes = {m.class_.__name__: m.class_
                   for m in db.Model.registry.mappers}
        inbox = classes.get("Notification")
        session = db.session()
        if inbox is not None:
            now = utcnow()
            session.add_all([inbox(member_id=m, kind=kind, title=title[:120],
                                   body=body[:200], url=url, created_at=now)
                             for m in ids])
        session.info.setdefault("gc_pending", []).append({
            "member_ids": ids, "title": title, "body": body, "url": url,
            "tag": tag, "ttl": ttl})

    ctx.push_now = push_now
    ctx.notify_members = notify_members

    # Notifications queued during a request are sent once the request saves.
    @event.listens_for(Session, "after_commit")
    def send_pending(session):
        pending = session.info.pop("gc_pending", None)
        for item in pending or []:
            try:
                push_now(item["member_ids"], item["title"], item["body"],
                         item.get("url", "/"), item.get("tag"),
                         item.get("ttl", 3600))
            except Exception:
                app.logger.warning("Push failed", exc_info=True)

    @event.listens_for(Session, "after_soft_rollback")
    def forget_pending(session, previous_transaction):
        session.info.pop("gc_pending", None)

    # ----- routes used by the app's JavaScript -----

    @app.route("/push/public-key")
    @login_required
    def push_public_key():
        public, private, _ = vapid()
        return jsonify(key=public if public and private else None)

    @app.route("/push/subscribe", methods=["POST"])
    @login_required
    def push_subscribe():
        data = request.get_json(silent=True) or {}
        keys = data.get("keys") or {}
        endpoint = str(data.get("endpoint", ""))
        p256dh, auth = str(keys.get("p256dh", "")), str(keys.get("auth", ""))
        if not endpoint.startswith("https://") or len(endpoint) > 600 \
                or not p256dh or len(p256dh) > 200 \
                or not auth or len(auth) > 100:
            return jsonify(error="That notification registration was not valid."), 400
        row = PushSubscription.query.filter_by(endpoint=endpoint).first()
        if row is None:
            db.session.add(PushSubscription(
                endpoint=endpoint, member_id=g.member.id,
                p256dh=p256dh, auth=auth))
        else:
            row.member_id, row.p256dh, row.auth = g.member.id, p256dh, auth
        db.session.commit()
        extra = PushSubscription.query.filter_by(
            member_id=g.member.id).order_by(
            PushSubscription.created_at.desc()
        ).offset(MAX_DEVICES_PER_MEMBER).all()
        for old in extra:
            db.session.delete(old)
        if extra:
            db.session.commit()
        return jsonify(ok=True)

    @app.route("/push/unsubscribe", methods=["POST"])
    @login_required
    def push_unsubscribe():
        endpoint = str((request.get_json(silent=True) or {}).get("endpoint", ""))
        PushSubscription.query.filter_by(
            endpoint=endpoint, member_id=g.member.id).delete()
        db.session.commit()
        return jsonify(ok=True)

    @app.route("/push/test", methods=["POST"])
    @login_required
    def push_test():
        sent = push_now([g.member.id], "🔔 Test notification",
                        "Phone notifications are working.", "/notifications",
                        ttl=300)
        return jsonify(sent=sent)