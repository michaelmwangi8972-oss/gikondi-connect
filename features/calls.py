"""Audio calls and live in-call chat for Gikondi Connect."""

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

    # app.py creates its tables before feature modules are loaded.
    with app.app_context():
        db.create_all()

    def config():
        url = os.environ.get("LIVEKIT_URL", "").strip()
        key = os.environ.get("LIVEKIT_API_KEY", "").strip()
        secret = os.environ.get("LIVEKIT_API_SECRET", "").strip()
        return url, key, secret

    def configured():
        return all(config())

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

    def member_can_be_moderated(target):
        return target is not None and ctx.can_manage(g.member, target)

    async def with_livekit(callback):
        url, key, secret = config()
        if not all((url, key, secret)):
            raise RuntimeError("Group calls are not configured yet.")
        # PythonAnywhere free accounts route allowed HTTPS traffic through
        # their proxy. trust_env lets aiohttp use that proxy configuration.
        async with aiohttp.ClientSession(trust_env=True) as session:
            async with api.LiveKitAPI(url, key, secret,
                                      session=session) as lk:
                return await callback(lk)

    @app.after_request
    def call_security_policy(response):
        # Keep the existing security policy and allow only the LiveKit SDK CDN
        # plus the configured LiveKit signaling host.
        directives = {}
        for directive in response.headers.get("Content-Security-Policy", "").split(";"):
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
                               is_admin=g.member.role in ("admin", "super_admin"),
                               is_configured=configured(), banned=banned)

    @app.route("/calls/start", methods=["POST"])
    @ctx.admin_required
    def calls_start():
        if not configured():
            return jsonify(error="Add the LiveKit connection settings before starting a call."), 503
        existing = current_call()
        if existing:
            return jsonify(error="A group call is already active.",
                           url="/calls"), 409

        room_name = ROOM_PREFIX + uuid4().hex[:18]

        async def create(lk):
            await lk.room.create_room(api.CreateRoomRequest(
                name=room_name, empty_timeout=600,
                max_participants=MAX_PARTICIPANTS))

        try:
            asyncio.run(with_livekit(create))
        except Exception:
            app.logger.exception("Unable to create LiveKit call room")
            return jsonify(error="The call could not be started. Check the LiveKit settings."), 502

        call = CallSession(room_name=room_name, started_by_id=g.member.id)
        db.session.add(call)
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
        except Exception:
            app.logger.exception("Unable to end LiveKit call")
            return jsonify(error="The call could not be ended. Please try again."), 502
        call.ended_at = ctx.utcnow()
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

        try:
            token = (api.AccessToken(config()[1], config()[2])
                     .with_identity(room_identity(g.member.id))
                     .with_name(g.member.name)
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
        return jsonify(url=config()[0], token=token,
                       identity=room_identity(g.member.id),
                       name=g.member.name,
                       isAdmin=g.member.role in ("admin", "super_admin"))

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
                "canModerate": ctx.can_manage(g.member, target)
                if target else False,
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
            target = member_for_identity(identity)
            if target is None or target.id == g.member.id:
                raise ValueError("Choose another participant in the call.")
            if not member_can_be_moderated(target):
                raise PermissionError("You cannot moderate that member.")
            participant = next((p for p in participants
                                if p.identity == identity), None)
            if participant is None:
                raise LookupError("That person is no longer in the call.")
            if action == "mute":
                for track in participant.tracks:
                    if track.type == AUDIO_TRACK and not track.muted:
                        await lk.room.mute_published_track(
                            api.MuteRoomTrackRequest(
                                room=call.room_name, identity=identity,
                                track_sid=track.sid, muted=True))
            elif action == "remove":
                await lk.room.remove_participant(api.RoomParticipantIdentity(
                    room=call.room_name, identity=identity))
                if not CallBan.query.filter_by(call_id=call.id,
                                               member_id=target.id).first():
                    db.session.add(CallBan(call_id=call.id,
                                           member_id=target.id))
                    db.session.commit()
            else:
                raise ValueError("Unknown moderation action.")

        try:
            asyncio.run(with_livekit(moderate))
        except ValueError as error:
            return jsonify(error=str(error)), 400
        except PermissionError as error:
            return jsonify(error=str(error)), 403
        except LookupError as error:
            return jsonify(error=str(error)), 404
        except Exception:
            app.logger.exception("Unable to moderate LiveKit call")
            return jsonify(error="That call action could not be completed."), 502
        return jsonify(ok=True)


# LiveKit's protocol represents the audio track kind with enum value zero.
AUDIO_TRACK = 0

