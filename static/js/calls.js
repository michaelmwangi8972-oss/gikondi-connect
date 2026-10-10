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
  var myRole = "member";
  var myIdentity = "";
  var canModerate = {};
  var statusTimer = null;
  var leaving = false;
  var encoder = new TextEncoder();
  var decoder = new TextDecoder();

  function showError(message) {
    errorBox.textContent = message;
    errorBox.hidden = false;
  }
  function clearError() {
    errorBox.textContent = "";
    errorBox.hidden = true;
  }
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
  function addChatMessage(name, message) {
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
  function paintMicButton() {
    if (!micButton || !room) return;
    micButton.textContent = room.localParticipant.isMicrophoneEnabled
      ? "Mute microphone" : "Unmute microphone";
  }

  function renderParticipants() {
    if (!room || !participantsBox) return;
    participantsBox.replaceChildren();
    var people = [room.localParticipant].concat(Array.from(room.remoteParticipants.values()));
    updateCount(people.length);
    people.forEach(function (person) {
      var row = document.createElement("div");
      row.className = "participant-row";
      var label = document.createElement("span");
      var muted = !person.isMicrophoneEnabled;
      label.textContent = (muted ? "🔇 " : "🎙️ ") + (person.name || "Member") +
        (person.isLocal ? " (you)" : "");
      row.appendChild(label);
      if (isAdmin && !person.isLocal && canModerate[person.identity]) {
        row.appendChild(button("Mute", "mini", function () {
          moderate("mute", person.identity);
        }));
        row.appendChild(button("Remove", "mini danger", function () {
          if (window.confirm("Remove " + person.name + " from this call?")) {
            moderate("remove", person.identity);
          }
        }));
      }
      participantsBox.appendChild(row);
    });
  }

  // Ask the server which people this admin is allowed to moderate.
  async function refreshModeration() {
    if (!room) return;
    if (isAdmin) {
      var identities = Array.from(room.remoteParticipants.keys());
      if (identities.length) {
        try {
          var data = await post(root.dataset.infoUrl, { identities: identities });
          canModerate = data.result || {};
        } catch (_) {}
      }
    }
    renderParticipants();
  }

  // ---------- Admin controls, sent to the other phones inside the call ----------
  async function sendControl(message) {
    if (!room) return;
    await room.localParticipant.publishData(
      encoder.encode(JSON.stringify(message)),
      { reliable: true, topic: "call-control" });
  }
  function senderRole(participant) {
    try {
      return JSON.parse((participant && participant.metadata) || "{}").role || "member";
    } catch (_) {
      return "member";
    }
  }
  function mayControl(sender) {
    return sender === "super_admin" || (sender === "admin" && myRole === "member");
  }
  async function leaveWith(message) {
    await disconnect();
    showError(message);
  }
  async function handleControl(message, participant) {
    var from = senderRole(participant);
    if (message.action === "ended") {
      if (from === "admin" || from === "super_admin") {
        await leaveWith("The call was ended by an admin.");
      }
      return;
    }
    if (!mayControl(from)) return;
    if (message.action === "mute_all" ||
        (message.action === "mute" && message.target === myIdentity)) {
      await room.localParticipant.setMicrophoneEnabled(false);
      addChatMessage("Call", "An admin muted your microphone.");
      paintMicButton();
      renderParticipants();
    } else if (message.action === "remove" && message.target === myIdentity) {
      await leaveWith("An admin removed you from this call.");
    }
  }
  async function moderate(action, identity) {
    clearError();
    try {
      if (action === "remove") {
        // The server records the ban so they cannot rejoin.
        await post(root.dataset.moderateUrl, { action: "remove", identity: identity });
      }
      await sendControl({ action: action, target: identity });
      renderParticipants();
    } catch (error) {
      showError(error.message);
    }
  }

  async function disconnect() {
    leaving = true;
    window.clearInterval(statusTimer);
    statusTimer = null;
    if (room) {
      var current = room;
      room = null;
      await current.disconnect();
    }
    inCall.hidden = true;
    audioTracks.replaceChildren();
    if (joinButton) joinButton.hidden = false;
    leaving = false;
  }

  async function checkStatus() {
    if (!room) return;
    try {
      var response = await fetch(root.dataset.statusUrl, { cache: "no-store" });
      if (response.ok) {
        var data = await response.json();
        if (!data.active) await leaveWith("This call has ended.");
      }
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
      myRole = info.role || "member";
      myIdentity = info.identity || "";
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
              addChatMessage((participant && participant.name) || "Member", message.text);
            }
          } else if (topic === "call-control") {
            handleControl(message, participant);
          }
        } catch (_) {}
      });
      room.on(LK.RoomEvent.Disconnected, function () {
        if (room) {
          room = null;
          window.clearInterval(statusTimer);
          inCall.hidden = true;
          if (joinButton) joinButton.hidden = false;
          if (!leaving) showError("You left the call or your connection ended.");
        }
      });
      await room.connect(info.url, info.token);
      await room.localParticipant.setMicrophoneEnabled(true);
      inCall.hidden = false;
      if (joinButton) joinButton.hidden = true;
      paintMicButton();
      refreshModeration();
      statusTimer = window.setInterval(checkStatus, 10000);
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
    await room.localParticipant.setMicrophoneEnabled(!room.localParticipant.isMicrophoneEnabled);
    paintMicButton();
    renderParticipants();
  });
  var leaveButton = document.getElementById("leave-call");
  if (leaveButton) leaveButton.addEventListener("click", disconnect);
  var muteAll = document.getElementById("mute-all");
  if (muteAll) muteAll.addEventListener("click", function () {
    moderate("mute_all", "");
  });
  var endButton = document.getElementById("end-call");
  if (endButton) endButton.addEventListener("click", async function () {
    if (!window.confirm("End this call and disconnect everyone?")) return;
    try {
      await post("/calls/end", {});
      await sendControl({ action: "ended" });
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
      await room.localParticipant.publishData(encoder.encode(JSON.stringify({
        text: text.slice(0, 500)
      })), { reliable: true, topic: "call-chat" });
      addChatMessage(room.localParticipant.name, text.slice(0, 500));
      input.value = "";
    } catch (_) { showError("That message could not be sent."); }
  });
})();