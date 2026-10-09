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
  var isAdmin = root.dataset.admin === "1";
  var refreshTimer = null;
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
    var label = document.getElementById("live-count");
    if (label) label.textContent = count + " of 50 people";
    label = document.getElementById("call-count");
    if (label) label.textContent = count + " of 50 people";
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
      var muted = person.isLocal ? !person.isMicrophoneEnabled :
        (person._gcRemoteMuted === true || !person.isMicrophoneEnabled);
      var mic = muted ? "🔇" : "🎙️";
      label.textContent = mic + " " + person.name + (person.isLocal ? " (you)" : "");
      row.appendChild(label);
      if (isAdmin && !person.isLocal && person._gcCanModerate) {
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
  async function refreshParticipants() {
    if (!room) return;
    if (isAdmin) {
      try {
        var response = await fetch(root.dataset.peopleUrl, { cache: "no-store" });
        if (response.ok) {
          var data = await response.json();
          var status = new Map(data.participants.map(function (p) {
            return [p.identity, p];
          }));
          room.remoteParticipants.forEach(function (p, identity) {
            var current = status.get(identity) || {};
            p._gcRemoteMuted = current.isMuted;
            p._gcCanModerate = current.canModerate;
          });
        }
      } catch (_) {}
    } else {
      room.remoteParticipants.forEach(function (p) { p._gcCanModerate = false; });
    }
    renderParticipants();
  }
  async function moderate(action, identity) {
    clearError();
    try {
      await post(root.dataset.moderateUrl, { action: action, identity: identity });
      window.setTimeout(refreshParticipants, 300);
    } catch (error) {
      showError(error.message);
    }
  }
  async function disconnect() {
    leaving = true;
    window.clearInterval(refreshTimer);
    refreshTimer = null;
    if (room) {
      await room.disconnect();
      room = null;
    }
    inCall.hidden = true;
    audioTracks.replaceChildren();
    leaving = false;
  }
  async function joinCall() {
    clearError();
    if (!window.LivekitClient) {
      showError("The call tools did not load. Check your internet connection and try again.");
      return;
    }
    try {
      var info = await post(root.dataset.tokenUrl, {});
      room = new window.LivekitClient.Room({ adaptiveStream: true, dynacast: true });
      room.on(window.LivekitClient.RoomEvent.ParticipantConnected, renderParticipants);
      room.on(window.LivekitClient.RoomEvent.ParticipantDisconnected, renderParticipants);
      room.on(window.LivekitClient.RoomEvent.TrackSubscribed, function (track) {
        if (track.kind === window.LivekitClient.Track.Kind.Audio) {
          audioTracks.appendChild(track.attach());
        }
      });
      room.on(window.LivekitClient.RoomEvent.TrackUnsubscribed, function (track) {
        track.detach().forEach(function (el) { el.remove(); });
      });
      room.on(window.LivekitClient.RoomEvent.DataReceived, function (payload, participant, _kind, topic) {
        if (topic !== "call-chat") return;
        try {
          var message = JSON.parse(decoder.decode(payload));
          if (typeof message.text === "string" && message.text.length <= 500) {
            addChatMessage((participant && participant.name) || "Member", message.text);
          }
        } catch (_) {}
      });
      room.on(window.LivekitClient.RoomEvent.Disconnected, function () {
        if (room) {
          room = null;
          window.clearInterval(refreshTimer);
          inCall.hidden = true;
          if (!leaving) showError("You left the call or your connection ended.");
        }
      });
      await room.connect(info.url, info.token);
      await room.localParticipant.setMicrophoneEnabled(true);
      inCall.hidden = false;
      document.getElementById("join-call").hidden = true;
      renderParticipants();
      if (isAdmin) {
        refreshParticipants();
        refreshTimer = window.setInterval(refreshParticipants, 5000);
      } else {
        renderParticipants();
      }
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
  var joinButton = document.getElementById("join-call");
  if (joinButton) joinButton.addEventListener("click", joinCall);
  document.getElementById("mic-toggle")?.addEventListener("click", async function () {
    if (!room) return;
    await room.localParticipant.setMicrophoneEnabled(!room.localParticipant.isMicrophoneEnabled);
    this.textContent = room.localParticipant.isMicrophoneEnabled ? "Mute microphone" : "Unmute microphone";
    renderParticipants();
  });
  document.getElementById("leave-call")?.addEventListener("click", disconnect);
  document.getElementById("mute-all")?.addEventListener("click", function () {
    moderate("mute_all", "");
  });
  document.getElementById("end-call")?.addEventListener("click", async function () {
    if (!window.confirm("End this call and disconnect everyone?")) return;
    try {
      await post("/calls/end", {});
      window.location.reload();
    } catch (error) { showError(error.message); }
  });
  document.getElementById("chat-form")?.addEventListener("submit", async function (event) {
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

