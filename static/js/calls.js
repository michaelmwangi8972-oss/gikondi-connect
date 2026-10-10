(function () {
  "use strict";
  var root = document.getElementById("call-page");
  if (!root) return;

  var room = null;
  var csrf = document.querySelector('meta[name="csrf-token"]').content;
  var errorBox = document.getElementById("call-error");
  var inCall = document.getElementById("in-call");
  var audioTracks = document.getElementById("audio-tracks");
  var participantsBox = document.getElementById("participants");
  var chatLog = document.getElementById("chat-log");
  var joinButton = document.getElementById("join-call");
  var micButton = document.getElementById("mic-toggle");
  var isAdmin = root.dataset.admin === "1";
  var me = { identity: "", role: "member", owner: false };
  var locked = false;
  var locks = new Set();
  var asking = new Set();
  var canMod = {};
  var heartbeatTimer = null;
  var leaving = false;
  var lastAsk = 0;
  var encoder = new TextEncoder();
  var decoder = new TextDecoder();

  function showError(message) { errorBox.textContent = message; errorBox.hidden = false; }
  function clearError() { errorBox.textContent = ""; errorBox.hidden = true; }
  async function post(url, body) {
    var response = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
      body: JSON.stringify(body || {})
    });
    var data = await response.json().catch(function () { return {}; });
    if (!response.ok) throw new Error(data.error || "The request could not be completed.");
    return data;
  }
  function button(label, className, action) {
    var el = document.createElement("button");
    el.type = "button";
    el.className = className || "mini";
    el.textContent = label;
    el.addEventListener("click", action);
    return el;
  }
  function addChat(name, message) {
    var row = document.createElement("p");
    row.className = "chat-line";
    var author = document.createElement("b");
    author.textContent = name + ": ";
    var text = document.createElement("span");
    text.textContent = message;
    row.appendChild(author);
    row.appendChild(text);
    chatLog.appendChild(row);
    chatLog.scrollTop = chatLog.scrollHeight;
  }
  function updateCount(count) {
    ["live-count", "call-count"].forEach(function (id) {
      var label = document.getElementById(id);
      if (label) label.textContent = count + " of 50 people";
    });
  }
  function paintMic() {
    if (!micButton || !room) return;
    if (locked) micButton.textContent = "✋ Ask to speak";
    else micButton.textContent = room.localParticipant.isMicrophoneEnabled ? "Mute microphone" : "Unmute microphone";
  }

  // ---------- Who may do what (the sender's role is signed into their ticket) ----------
  function metaOf(participant) {
    try { return JSON.parse((participant && participant.metadata) || "{}"); }
    catch (_) { return {}; }
  }
  function mayMute(sender, target) {
    if (target.owner) return false;
    if (sender.owner || sender.role === "super_admin") return true;
    return sender.role === "admin" && (target.role === "member" || target.role === "admin");
  }
  function mayRemove(sender, target) {
    if (target.owner) return false;
    if (sender.owner) return true;
    if (sender.role === "super_admin") return target.role === "member" || target.role === "admin";
    return sender.role === "admin" && target.role === "member";
  }

  // ---------- Participants list with admin buttons ----------
  function renderParticipants() {
    if (!room || !participantsBox) return;
    participantsBox.replaceChildren();
    var people = [room.localParticipant].concat(Array.from(room.remoteParticipants.values()));
    updateCount(people.length);
    people.forEach(function (person) {
      var row = document.createElement("div");
      row.className = "participant-row";
      var label = document.createElement("span");
      var parts = [person.isMicrophoneEnabled ? "🎙️" : "🔇"];
      if (!person.isLocal && asking.has(person.identity)) parts.push("✋");
      else if (!person.isLocal && locks.has(person.identity)) parts.push("🔒");
      parts.push((person.name || "Member") + (person.isLocal ? " (you)" : ""));
      label.textContent = parts.join(" ");
      row.appendChild(label);
      var allowed = canMod[person.identity];
      if (isAdmin && !person.isLocal && allowed) {
        if (allowed.mute) {
          if (locks.has(person.identity) || asking.has(person.identity)) {
            row.appendChild(button("Allow", "mini", function () { moderate("allow", person.identity); }));
          } else {
            row.appendChild(button("Mute", "mini", function () { moderate("mute", person.identity); }));
          }
        }
        if (allowed.remove) {
          row.appendChild(button("Remove", "mini danger", function () {
            if (window.confirm("Remove " + (person.name || "this member") + " from the call?")) {
              moderate("remove", person.identity);
            }
          }));
        }
      }
      participantsBox.appendChild(row);
    });
  }

  async function refreshModeration() {
    if (!room) return;
    if (isAdmin) {
      var identities = Array.from(room.remoteParticipants.keys());
      if (identities.length) {
        try { canMod = (await post(root.dataset.infoUrl, { identities: identities })).result || {}; }
        catch (_) {}
      }
    }
    renderParticipants();
  }

  // ---------- Messages that carry admin controls ----------
  async function sendControl(message) {
    if (!room) return;
    await room.localParticipant.publishData(
      encoder.encode(JSON.stringify(message)),
      { reliable: true, topic: "call-control" });
  }
  async function lockMyMic() {
    locked = true;
    await room.localParticipant.setMicrophoneEnabled(false);
    addChat("Call", "An admin muted you. Tap “Ask to speak” if you need to talk.");
    paintMic();
  }
  async function leaveWith(message) {
    await disconnect();
    showError(message);
  }
  async function handleControl(message, participant) {
    var sender = metaOf(participant);
    var fromAdmin = sender.role === "admin" || sender.role === "super_admin";
    var action = message.action;
    if (action === "ended") {
      if (fromAdmin || sender.starter) await leaveWith("The call was ended.");
      return;
    }
    if (action === "ask") {
      if (participant) asking.add(participant.identity);
      renderParticipants();
      return;
    }
    if (!fromAdmin) return;
    if (action === "mute_all") {
      room.remoteParticipants.forEach(function (person, id) {
        if (mayMute(sender, metaOf(person))) locks.add(id);
      });
      if (mayMute(sender, me)) await lockMyMic();
    } else if (action === "mute") {
      locks.add(message.target);
      asking.delete(message.target);
      if (message.target === me.identity && mayMute(sender, me)) await lockMyMic();
    } else if (action === "allow") {
      locks.delete(message.target);
      asking.delete(message.target);
      if (message.target === me.identity && mayMute(sender, me)) {
        locked = false;
        addChat("Call", "An admin allowed you to speak. Tap Unmute when you are ready.");
        paintMic();
      }
    } else if (action === "remove") {
      if (message.target === me.identity && mayRemove(sender, me)) {
        await leaveWith("An admin removed you from this call.");
        return;
      }
    }
    renderParticipants();
  }
  async function moderate(action, identity) {
    clearError();
    try {
      if (action === "remove") {
        await post(root.dataset.moderateUrl, { action: "remove", identity: identity });
      }
      if (action === "mute") { locks.add(identity); asking.delete(identity); }
      if (action === "allow") { locks.delete(identity); asking.delete(identity); }
      if (action === "mute_all") {
        room.remoteParticipants.forEach(function (_p, id) { locks.add(id); });
      }
      await sendControl({ action: action, target: identity });
      renderParticipants();
    } catch (error) {
      showError(error.message);
    }
  }

  async function disconnect() {
    leaving = true;
    window.clearInterval(heartbeatTimer);
    heartbeatTimer = null;
    if (room) {
      var current = room;
      room = null;
      await current.disconnect();
    }
    inCall.hidden = true;
    audioTracks.replaceChildren();
    if (joinButton) joinButton.hidden = false;
    locked = false;
    locks.clear();
    asking.clear();
    leaving = false;
  }

  async function heartbeat() {
    if (!room) return;
    try {
      var data = await post(root.dataset.heartbeatUrl, {});
      if (!data.active) await leaveWith("This call has ended.");
    } catch (_) {}
  }

  async function joinCall() {
    clearError();
    var LK = window.LivekitClient;
    if (!LK) {
      showError("The call tools did not load. Check your internet connection and try again.");
      return;
    }
    try {
      var info = await post(root.dataset.tokenUrl, {});
      me = { identity: info.identity, role: info.role, owner: !!info.owner };
      room = new LK.Room({ adaptiveStream: true, dynacast: true });
      room.on(LK.RoomEvent.ParticipantConnected, refreshModeration);
      room.on(LK.RoomEvent.ParticipantDisconnected, renderParticipants);
      room.on(LK.RoomEvent.TrackMuted, renderParticipants);
      room.on(LK.RoomEvent.TrackUnmuted, renderParticipants);
      room.on(LK.RoomEvent.TrackSubscribed, function (track) {
        if (track.kind === LK.Track.Kind.Audio) audioTracks.appendChild(track.attach());
      });
      room.on(LK.RoomEvent.TrackUnsubscribed, function (track) {
        track.detach().forEach(function (el) { el.remove(); });
      });
      room.on(LK.RoomEvent.DataReceived, function (payload, participant, _kind, topic) {
        try {
          var message = JSON.parse(decoder.decode(payload));
          if (topic === "call-chat") {
            if (typeof message.text === "string" && message.text.length <= 500) {
              addChat((participant && participant.name) || "Member", message.text);
            }
          } else if (topic === "call-control") {
            handleControl(message, participant);
          }
        } catch (_) {}
      });
      room.on(LK.RoomEvent.Disconnected, function () {
        if (room) {
          room = null;
          window.clearInterval(heartbeatTimer);
          inCall.hidden = true;
          if (joinButton) joinButton.hidden = false;
          if (!leaving) showError("You left the call or your connection ended.");
        }
      });
      await room.connect(info.url, info.token);
      await room.localParticipant.setMicrophoneEnabled(true);
      inCall.hidden = false;
      if (joinButton) joinButton.hidden = true;
      paintMic();
      refreshModeration();
      heartbeatTimer = window.setInterval(heartbeat, 20000);
    } catch (error) {
      if (room) await disconnect();
      else leaving = false;
      showError(error.message || "Could not join the call. Check microphone access and try again.");
    }
  }

  var startButton = document.getElementById("start-call");
  if (startButton) startButton.addEventListener("click", async function () {
    clearError();
    startButton.disabled = true;
    try {
      var data = await post("/calls/start", {});
      window.location.assign(data.url);
    } catch (error) {
      showError(error.message);
      startButton.disabled = false;
    }
  });
  if (joinButton) joinButton.addEventListener("click", joinCall);
  if (micButton) micButton.addEventListener("click", async function () {
    if (!room) return;
    if (locked) {
      if (Date.now() - lastAsk > 10000) {
        lastAsk = Date.now();
        await sendControl({ action: "ask" });
        addChat("Call", "You asked to speak. An admin can allow you.");
      }
      return;
    }
    await room.localParticipant.setMicrophoneEnabled(!room.localParticipant.isMicrophoneEnabled);
    paintMic();
    renderParticipants();
  });
  var leaveButton = document.getElementById("leave-call");
  if (leaveButton) leaveButton.addEventListener("click", disconnect);
  var muteAll = document.getElementById("mute-all");
  if (muteAll) muteAll.addEventListener("click", function () { moderate("mute_all", ""); });
  var endButton = document.getElementById("end-call");
  if (endButton) endButton.addEventListener("click", async function () {
    if (!window.confirm("End this call for everyone?")) return;
    try {
      await sendControl({ action: "ended" });
      await post("/calls/end", {});
      if (room) await disconnect();
      window.location.reload();
    } catch (error) { showError(error.message); }
  });
  var chatForm = document.getElementById("chat-form");
  if (chatForm) chatForm.addEventListener("submit", async function (event) {
    event.preventDefault();
    if (!room) return;
    var input = document.getElementById("chat-message");
    var text = input.value.trim();
    if (!text) return;
    try {
      await room.localParticipant.publishData(
        encoder.encode(JSON.stringify({ text: text.slice(0, 500) })),
        { reliable: true, topic: "call-chat" });
      addChat(room.localParticipant.name, text.slice(0, 500));
      input.value = "";
    } catch (_) { showError("That message could not be sent."); }
  });
})();