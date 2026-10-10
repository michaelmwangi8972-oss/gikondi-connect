"""Audio calls for Gikondi Connect (LiveKit).

Free-hosting note: the host blocks this server from reaching LiveKit's API, so
the server only signs join tickets and keeps its own records (who started,
who joined, who was removed). Muting and the "call ended" signal travel
inside the call as messages that carry the sender's signed role; each phone
obeys them only when the sender's role allows it.
"""

import asyncio
import json
import os
import re
from datetime import timedelta
from urllib.parse import urlsplit
from uuid import uuid4

import aiohttp
from flask import g, jsonify, render_template, request
from livekit import api
from sqlalchemy import func, or_

MAX_PARTICIPANTS = 50
ROOM_PREFIX = "gikondi-call-"
FIRST_JOIN_GRACE = 180   # seconds the starter has to join
SILENCE_LIMIT = 150      # seconds with no sign of life before a call closes
REMINDER_GAP = 20        # seconds between reminder rounds
MAX_ROUNDS = 5
MEMBER_CALLS_PER_DAY = 3


def register(ctx):
    app, db, Member = ctx.app, ctx.db, ctx.Member

    class CallSession(db.Model):
        id = db.Column(db.Integer, primary_key=True)
        room_name = db.Column(db.String(80), unique=True, nullable=False)
        started_by_id = db.Column(db.Integer, nullable=False)
        started_at = db.Column(db.DateTime, nullable=False, default=ctx.utcnow)
        ended_at = db.Column(db.DateTime, nullable=True)

    class CallBan(db.Model):
        id = db.Column(db.Integer, primary_key=True)
        call_id = db.Column(db.Integer, nullable=False, index=True)
        member_id = db.Column(db.Integer, nullable=False)
        created_at = db.Column(db.DateTime, nullable=False, default=ctx.utcnow)
        __table_args__ = (db.UniqueConstraint("call_id", "member_id"),)

    class CallMember(db.Model):
        id = db.Column(db.Integer, primary_key=True)
        call_id = db.Column(db.Integer, nullable=False, index=True)
        member_id = db.Column(db.Integer, nullable=False)
        joined = db.Column(db.Boolean, nullable=False, default=False)
        dismissed = db.Column(db.Boolean, nullable=False, default=False)
        last_seen = db.Column(db.DateTime, nullable=True)
        __table_args__ = (db.UniqueConstraint("call_id", "member_id"),)

    class CallMeta(db.Model):
        id = db.Column(db.Integer, primary_key=True)
        call_id = db.Column(db.Integer, nullable=False, unique=True)
        rounds = db.Column(db.Integer, nullable=False, default=0)
        last_round_at = db.Column(db.DateTime, nullable=False)

    with app.app_context():
        db.create_all()

    # ----- helpers -----

    def config():
        return (os.environ.get("LIVEKIT_URL", "").strip(),
                os.environ.get("LIVEKIT_API_KEY", "").strip(),
                os.environ.get("LIVEKIT_API_SECRET", "").strip())

    def is_admin(member):
        return member.role in ("admin", "super_admin")

    def member_for_identity(identity):
        match = re.fullmatch(r"member-(\d+)", identity or "")
        return db.session.get(Member, int(match.group(1))) if match else None

    def can_mute(actor, target):
        if target is None or target.id == actor.id or ctx.is_owner(target):
            return False
        if actor.role == "super_admin":
            return True
        return actor.role == "admin" and target.role in ("member", "admin")

    def current_call():
        call = CallSession.query.filter_by(ended_at=None).order_by(
            CallSession.started_at.desc()).first()
        if call is None:
            return None
        now = ctx.utcnow()
        last = db.session.query(func.max(CallMember.last_seen)).filter(
            CallMember.call_id == call.id).scalar()
        if last is None:
            stale = (now - call.started_at).total_seconds() > FIRST_JOIN_GRACE
        else:
            stale = (now - last).total_seconds() > SILENCE_LIMIT
        if stale:
            call.ended_at = now
            db.session.commit()
            return None
        return call

    def touch(call, member_id, joined=False):
        row = CallMember.query.filter_by(
            call_id=call.id, member_id=member_id).first()
        if row is None:
            row = CallMember(call_id=call.id, member_id=member_id,
                             joined=joined)
            db.session.add(row)
        row.last_seen = ctx.utcnow()
        if joined:
            row.joined = True
        db.session.commit()
        return row

    def maybe_remind(call):
        """Every ~20 seconds, nudge members who have not joined (max 5 times)."""
        meta = CallMeta.query.filter_by(call_id=call.id).first()
        if meta is None or meta.rounds >= MAX_ROUNDS:
            return
        now = ctx.utcnow()
        if (now - meta.last_round_at).total_seconds() < REMINDER_GAP:
            return
        claimed = CallMeta.query.filter(
            CallMeta.id == meta.id,
            CallMeta.last_round_at == meta.last_round_at,
        ).update({"last_round_at": now, "rounds": meta.rounds + 1})
        db.session.commit()
        if not claimed:
            return
        skip = {call.started_by_id}
        skip |= {r.member_id for r in CallMember.query.filter(
            CallMember.call_id == call.id,
            or_(CallMember.joined.is_(True),
                CallMember.dismissed.is_(True))).all()}
        skip |= {b.member_id for b in
                 CallBan.query.filter_by(call_id=call.id).all()}
        ids = [r.id for r in Member.query.with_entities(Member.id).filter(
            Member.status == "active").all() if r.id not in skip]
        push_now = getattr(ctx, "push_now", None)
        if ids and push_now:
            push_now(ids, "📞 Community call is live", "Tap to join the call.",
                     "/calls", tag="call", ttl=60)

    async def with_livekit(callback):
        url, key, secret = config()
        timeout = aiohttp.ClientTimeout(total=8)
        try:
            async with aiohttp.ClientSession(trust_env=True,
                                             timeout=timeout) as session:
                async with api.LiveKitAPI(url, key, secret,
                                          session=session) as lk:
                    return await callback(lk)
        except aiohttp.ClientHttpProxyError:
            return None  # blocked by the free host; carry on without it

    @app.after_request
    def call_security_policy(response):
        # Only the call pages may load the LiveKit library and reach LiveKit.
        if not request.path.startswith("/calls"):
            return response
        directives = {}
        for directive in response.headers.get(
                "Content-Security-Policy", "").split(";"):
            parts = directive.strip().split()
            if parts:
                directives[parts[0]] = parts[1:]
        directives.setdefault("default-src", ["'self'"])
        directives.setdefault("img-src", ["'self'", "data:"])
        directives.setdefault("style-src", ["'self'", "'unsafe-inline'"])
        directives.setdefault("frame-ancestors", ["'none'"])
        directives.setdefault("base-uri", ["'self'"])
        directives.setdefault("form-action", ["'self'"])
        directives.setdefault("script-src", ["'self'"]).append(
            "https://cdn.jsdelivr.net")
        parts = urlsplit(os.environ.get("LIVEKIT_URL", "").strip())
        if parts.scheme in ("wss", "https") and parts.netloc:
            directives.setdefault("connect-src", ["'self'"]).append(
                f"{parts.scheme}://{parts.netloc}")
        directives.setdefault("media-src", ["'self'"]).append("blob:")
        directives.setdefault("worker-src", ["'self'"]).append("blob:")
        response.headers["Content-Security-Policy"] = "; ".join(
            " ".join([name] + list(dict.fromkeys(values)))
            for name, values in directives.items())
        return response

    # ----- pages and actions -----

    @app.route("/calls")
    @ctx.login_required
    def calls_home():
        call = current_call()
        banned = bool(call and CallBan.query.filter_by(
            call_id=call.id, member_id=g.member.id).first())
        can_end = bool(call and (is_admin(g.member)
                                 or call.started_by_id == g.member.id))
        return render_template("calls.html", call=call, banned=banned,
                               is_admin=is_admin(g.member), can_end=can_end,
                               is_configured=all(config()))

    @app.route("/calls/status")
    @ctx.login_required
    def calls_status():
        call = current_call()
        if call is None:
            return jsonify(active=False)
        maybe_remind(call)
        now = ctx.utcnow()
        row = CallMember.query.filter_by(
            call_id=call.id, member_id=g.member.id).first()
        present = CallMember.query.filter(
            CallMember.call_id == call.id,
            CallMember.last_seen >= now - timedelta(seconds=60)).count()
        starter = db.session.get(Member, call.started_by_id)
        return jsonify(
            active=True, id=call.id, count=present,
            starter=starter.name if starter else "A member",
            joined=bool(row and row.joined)
            or call.started_by_id == g.member.id,
            dismissed=bool(row and row.dismissed))

    @app.route("/calls/start", methods=["POST"])
    @ctx.login_required
    def calls_start():
        if not all(config()):
            return jsonify(error="Calls are not set up yet."), 503
        if current_call():
            return jsonify(error="A group call is already active.",
                           url="/calls"), 409
        if not is_admin(g.member):
            today = CallSession.query.filter(
                CallSession.started_by_id == g.member.id,
                CallSession.started_at >= ctx.utcnow() - timedelta(hours=24)
            ).count()
            if today >= MEMBER_CALLS_PER_DAY:
                return jsonify(error="You can start up to 3 calls a day."), 429
        call = CallSession(room_name=ROOM_PREFIX + uuid4().hex[:18],
                           started_by_id=g.member.id)
        db.session.add(call)
        db.session.flush()
        db.session.add(CallMeta(call_id=call.id,
                                last_round_at=ctx.utcnow()))
        ctx.log_action("Started group call")
        notify = getattr(ctx, "notify_members", None)
        if notify:
            ids = [r.id for r in Member.query.with_entities(Member.id).filter(
                Member.status == "active", Member.id != g.member.id).all()]
            notify(ids, "call", "📞 Group call started",
                   f"{g.member.name} started a community call. Tap to join.",
                   "/calls", tag="call", ttl=120)
        db.session.commit()
        return jsonify(ok=True, url="/calls"), 201

    @app.route("/calls/end", methods=["POST"])
    @ctx.login_required
    def calls_end():
        call = current_call()
        if call is None:
            return jsonify(error="There is no active call."), 404
        if not (is_admin(g.member) or call.started_by_id == g.member.id):
            return jsonify(error="Only the person who started the call, "
                                 "or an admin, can end it."), 403

        async def delete(lk):
            rooms = await lk.room.list_rooms(
                api.ListRoomsRequest(names=[call.room_name]))
            if rooms.rooms:
                await lk.room.delete_room(
                    api.DeleteRoomRequest(room=call.room_name))

        try:
            asyncio.run(with_livekit(delete))
        except Exception:
            app.logger.warning("Could not close the LiveKit room", exc_info=True)
        call.ended_at = ctx.utcnow()
        ctx.log_action("Ended group call")
        db.session.commit()
        return jsonify(ok=True, url="/calls")

    @app.route("/calls/token", methods=["POST"])
    @ctx.login_required
    def calls_token():
        call = current_call()
        if call is None:
            return jsonify(error="There is no active group call."), 404
        if CallBan.query.filter_by(call_id=call.id,
                                   member_id=g.member.id).first():
            return jsonify(error="You have been removed from this call."), 403
        url, key, secret = config()
        if not all((url, key, secret)):
            return jsonify(error="Calls are not set up yet."), 503
        meta = {"role": g.member.role, "owner": ctx.is_owner(g.member),
                "starter": call.started_by_id == g.member.id}
        try:
            token = (api.AccessToken(key, secret)
                     .with_identity(f"member-{g.member.id}")
                     .with_name(g.member.name)
                     .with_metadata(json.dumps(meta))
                     .with_ttl(timedelta(minutes=30))
                     .with_grants(api.VideoGrants(
                         room_join=True, room=call.room_name,
                         can_publish=True, can_subscribe=True,
                         can_publish_data=True,
                         can_publish_sources=["microphone"]))
                     .with_room_config(api.RoomConfiguration(
                         max_participants=MAX_PARTICIPANTS,
                         empty_timeout=600))
                     .to_jwt())
        except Exception:
            app.logger.exception("Unable to create LiveKit access token")
            return jsonify(error="Could not prepare your call connection."), 502
        touch(call, g.member.id, joined=True)
        return jsonify(url=url, token=token, identity=f"member-{g.member.id}",
                       name=g.member.name, role=g.member.role,
                       owner=meta["owner"], starter=meta["starter"],
                       isAdmin=is_admin(g.member))

    @app.route("/calls/heartbeat", methods=["POST"])
    @ctx.login_required
    def calls_heartbeat():
        call = current_call()
        if call is None:
            return jsonify(active=False)
        touch(call, g.member.id)
        maybe_remind(call)
        return jsonify(active=True)

    @app.route("/calls/dismiss", methods=["POST"])
    @ctx.login_required
    def calls_dismiss():
        call = current_call()
        if call is not None:
            row = CallMember.query.filter_by(
                call_id=call.id, member_id=g.member.id).first()
            if row is None:
                row = CallMember(call_id=call.id, member_id=g.member.id)
                db.session.add(row)
            row.dismissed = True
            db.session.commit()
        return jsonify(ok=True)

    @app.route("/calls/moderation-info", methods=["POST"])
    @ctx.admin_required
    def calls_moderation_info():
        data = request.get_json(silent=True) or {}
        identities = data.get("identities", [])
        result = {}
        if isinstance(identities, list):
            for identity in identities[:MAX_PARTICIPANTS]:
                target = member_for_identity(identity) \
                    if isinstance(identity, str) else None
                if target is not None:
                    result[identity] = {
                        "mute": can_mute(g.member, target),
                        "remove": ctx.can_manage(g.member, target)}
        return jsonify(result=result)

    @app.route("/calls/moderate", methods=["POST"])
    @ctx.admin_required
    def calls_moderate():
        """Records a removal, so the person cannot get a new ticket."""
        call = current_call()
        if call is None:
            return jsonify(error="There is no active call."), 404
        data = request.get_json(silent=True) or {}
        if data.get("action") != "remove":
            return jsonify(error="Unknown action."), 400
        target = member_for_identity(data.get("identity", ""))
        if target is None or not ctx.can_manage(g.member, target):
            return jsonify(error="You cannot remove that member."), 403
        if not CallBan.query.filter_by(call_id=call.id,
                                       member_id=target.id).first():
            db.session.add(CallBan(call_id=call.id, member_id=target.id))
            ctx.log_action("Removed member from call", target.name)
            db.session.commit()
        return jsonify(ok=True)