"""Audio calls and live in-call chat for Gikondi Connect.

Free-hosting note: PythonAnywhere free accounts can only reach allowlisted
websites, and LiveKit's servers are not on that list. So this file never
*needs* to call LiveKit. It signs tickets (tokens) that let phones join, and
the phones connect straight to LiveKit, which creates the room when the first
person joins. Admin controls (mute, remove, end) are sent to the other phones
as signed-role messages inside the call; the call page obeys them only when
the sender's signed role allows it. The server-side LiveKit API is still tried
where it helps, and if the host blocks it the call carries on.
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


MAX_PARTICIPANTS = 50
ROOM_PREFIX = "gikondi-call-"
AUDIO_TRACK = 0  # LiveKit's enum value for audio tracks
BLOCKED_MESSAGE = (
    "This hosting plan stops the server from reaching LiveKit, so this "
    "control is not available yet."
)


class HostingBlocked(Exception):
    """The hosting plan does not allow this server to reach LiveKit."""


def register(ctx):
    app, db, Member = ctx.app, ctx.db, ctx.Member

    class CallSession(db.Model):
        id = db.Column(db.Integer, primary_key=True)
        room_name = db.Column(db.String(80), unique=True, nullable=False)
        started_by_id = db.Column(db.Integer, nullable=False)
        started_at = db.Column(db.DateTime, nullable=False, default=ctx.utcnow)
        ended_at = db.Column(db.DateTime, nullable=True)

        @property
        def active(self):
            return self.ended_at is None

    class CallBan(db.Model):
        id = db.Column(db.Integer, primary_key=True)
        call_id = db.Column(db.Integer, nullable=False, index=True)
        member_id = db.Column(db.Integer, nullable=False)
        created_at = db.Column(db.DateTime, nullable=False, default=ctx.utcnow)
        __table_args__ = (db.UniqueConstraint("call_id", "member_id"),)

    with app.app_context():
        db.create_all()

    def config():
        return (os.environ.get("LIVEKIT_URL", "").strip(),
                os.environ.get("LIVEKIT_API_KEY", "").strip(),
                os.environ.get("LIVEKIT_API_SECRET", "").strip())

    def configured():
        return all(config())

    def is_admin(member):
        return member.role in ("admin", "super_admin")

    def current_call():
        return CallSession.query.filter_by(ended_at=None).order_by(
            CallSession.started_at.desc()).first()

    def room_identity(member_id):
        return f"member-{member_id}"

    def member_for_identity(identity):
        match = re.fullmatch(r"member-(\d+)", identity or "")
        if not match:
            return None
        return db.session.get(Member, int(match.group(1)))

    async def with_livekit(callback):
        """Run something against LiveKit's server API (may be blocked)."""
        url, key, secret = config()
        if not all((url, key, secret)):
            raise RuntimeError("Group calls are not configured yet.")
        timeout = aiohttp.ClientTimeout(total=8)
        try:
            async with aiohttp.ClientSession(trust_env=True,
                                             timeout=timeout) as session:
                async with api.LiveKitAPI(url, key, secret,
                                          session=session) as lk:
                    return await callback(lk)
        except aiohttp.ClientHttpProxyError as error:
            if error.status == 403:
                raise HostingBlocked() from error
            raise

    @app.after_request
    def call_security_policy(response):
        # Only the call pages may load the LiveKit browser library and talk
        # to the LiveKit host. Every other page keeps the strict site policy.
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
        livekit_url = os.environ.get("LIVEKIT_URL", "").strip()
        if livekit_url:
            parts = urlsplit(livekit_url)
            if parts.scheme in ("wss", "https") and parts.netloc:
                directives.setdefault("connect-src", ["'self'"]).append(
                    f"{parts.scheme}://{parts.netloc}")
        directives.setdefault("media-src", ["'self'"]).append("blob:")
        directives.setdefault("worker-src", ["'self'"]).append("blob:")
        response.headers["Content-Security-Policy"] = "; ".join(
            " ".join([name] + list(dict.fromkeys(values)))
            for name, values in directives.items())
        return response

    @app.route("/calls")
    @ctx.login_required
    def calls_home():
        active_call = current_call()
        banned = bool(active_call and CallBan.query.filter_by(
            call_id=active_call.id, member_id=g.member.id).first())
        return render_template("calls.html", call=active_call,
                               is_admin=is_admin(g.member),
                               is_configured=configured(), banned=banned)

    @app.route("/calls/status")
    @ctx.login_required
    def calls_status():
        return jsonify(active=current_call() is not None)

    @app.route("/calls/start", methods=["POST"])
    @ctx.admin_required
    def calls_start():
        if not configured():
            return jsonify(error="Add the LiveKit connection settings "
                                 "before starting a call."), 503
        if current_call():
            return jsonify(error="A group call is already active.",
                           url="/calls"), 409
        # The room is created automatically when the first person joins.
        db.session.add(CallSession(room_name=ROOM_PREFIX + uuid4().hex[:18],
                                   started_by_id=g.member.id))
        ctx.log_action("Started group call")
        db.session.commit()
        return jsonify(ok=True, url="/calls"), 201

    @app.route("/calls/end", methods=["POST"])
    @ctx.admin_required
    def calls_end():
        call = current_call()
        if call is None:
            return jsonify(error="There is no active call."), 404

        async def delete(lk):
            rooms = await lk.room.list_rooms(api.ListRoomsRequest(
                names=[call.room_name]))
            if rooms.rooms:
                await lk.room.delete_room(
                    api.DeleteRoomRequest(room=call.room_name))

        try:
            asyncio.run(with_livekit(delete))
        except HostingBlocked:
            pass  # the call page tells everyone to leave
        except Exception:
            app.logger.exception("Unable to end LiveKit call")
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
        if not configured():
            return jsonify(error="Group calls are not configured yet."), 503

        url, key, secret = config()
        try:
            token = (api.AccessToken(key, secret)
                     .with_identity(room_identity(g.member.id))
                     .with_name(g.member.name)
                     .with_metadata(json.dumps({"role": g.member.role}))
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
        return jsonify(url=url, token=token,
                       identity=room_identity(g.member.id),
                       name=g.member.name, role=g.member.role,
                       isAdmin=is_admin(g.member))

    @app.route("/calls/moderation-info", methods=["POST"])
    @ctx.admin_required
    def calls_moderation_info():
        """Which of these people may this admin moderate? (No LiveKit needed.)"""
        data = request.get_json(silent=True) or {}
        identities = data.get("identities", [])
        result = {}
        if isinstance(identities, list):
            for identity in identities[:MAX_PARTICIPANTS]:
                if not isinstance(identity, str):
                    continue
                target = member_for_identity(identity)
                result[identity] = bool(
                    target and ctx.can_manage(g.member, target))
        return jsonify(result=result)

    @app.route("/calls/participants")
    @ctx.admin_required
    def calls_participants():
        call = current_call()
        if call is None:
            return jsonify(participants=[]), 200

        async def list_people(lk):
            result = await lk.room.list_participants(
                api.ListParticipantsRequest(room=call.room_name))
            return result.participants

        try:
            participants = asyncio.run(with_livekit(list_people))
        except HostingBlocked:
            return jsonify(participants=[], limited=True,
                           notice=BLOCKED_MESSAGE), 200
        except Exception:
            app.logger.exception("Unable to list LiveKit call participants")
            return jsonify(error="Could not refresh call participants."), 502
        result = []
        for participant in participants:
            target = member_for_identity(participant.identity)
            result.append({
                "identity": participant.identity,
                "isMuted": all(t.muted for t in participant.tracks
                               if t.type == AUDIO_TRACK),
                "canModerate": bool(target and
                                    ctx.can_manage(g.member, target)),
            })
        return jsonify(participants=result)

    @app.route("/calls/moderate", methods=["POST"])
    @ctx.admin_required
    def calls_moderate():
        call = current_call()
        if call is None:
            return jsonify(error="There is no active call."), 404
        data = request.get_json(silent=True) or {}
        action = data.get("action")
        identity = data.get("identity", "")
        if action not in ("mute", "mute_all", "remove"):
            return jsonify(error="Unknown moderation action."), 400

        target = None
        if action != "mute_all":
            target = member_for_identity(identity)
            if target is None or target.id == g.member.id:
                return jsonify(
                    error="Choose another participant in the call."), 400
            if not ctx.can_manage(g.member, target):
                return jsonify(error="You cannot moderate that member."), 403

        if action == "remove":
            # No LiveKit connection needed: they cannot get a new ticket.
            if not CallBan.query.filter_by(call_id=call.id,
                                           member_id=target.id).first():
                db.session.add(CallBan(call_id=call.id, member_id=target.id))
            ctx.log_action("Removed member from call", target.name)
            db.session.commit()

        async def moderate(lk):
            participants = (await lk.room.list_participants(
                api.ListParticipantsRequest(room=call.room_name))).participants
            if action == "mute_all":
                for participant in participants:
                    for track in participant.tracks:
                        if track.type == AUDIO_TRACK and not track.muted:
                            await lk.room.mute_published_track(
                                api.MuteRoomTrackRequest(
                                    room=call.room_name,
                                    identity=participant.identity,
                                    track_sid=track.sid, muted=True))
                return
            participant = next((p for p in participants
                                if p.identity == identity), None)
            if participant is None:
                return
            if action == "mute":
                for track in participant.tracks:
                    if track.type == AUDIO_TRACK and not track.muted:
                        await lk.room.mute_published_track(
                            api.MuteRoomTrackRequest(
                                room=call.room_name, identity=identity,
                                track_sid=track.sid, muted=True))
            else:
                await lk.room.remove_participant(api.RoomParticipantIdentity(
                    room=call.room_name, identity=identity))

        try:
            asyncio.run(with_livekit(moderate))
        except HostingBlocked:
            if action == "remove":
                return jsonify(ok=True)  # banned; the call page disconnects them
            return jsonify(error=BLOCKED_MESSAGE), 501
        except Exception:
            app.logger.exception("Unable to moderate LiveKit call")
            return jsonify(
                error="That call action could not be completed."), 502
        return jsonify(ok=True)