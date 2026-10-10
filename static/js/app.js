(function () {
  "use strict";

  var signedIn = document.body.hasAttribute("data-member");
  var csrfTag = document.querySelector('meta[name="csrf-token"]');
  var csrf = csrfTag ? csrfTag.content : "";
  var root = document.documentElement;
  var isIOS = /iphone|ipad|ipod/i.test(navigator.userAgent);

  function make(tag, className, text) {
    var el = document.createElement(tag);
    if (className) el.className = className;
    if (text) el.textContent = text;
    return el;
  }
  function remember(key, value) { try { localStorage.setItem(key, value); } catch (e) {} }
  function recall(key) { try { return localStorage.getItem(key); } catch (e) { return null; } }
  function isSnoozed(key) { return Date.now() < Number(recall(key) || 0); }
  function snooze(key, days) { remember(key, String(Date.now() + days * 86400000)); }
  function isInstalled() {
    return window.matchMedia("(display-mode: standalone)").matches ||
      window.navigator.standalone === true;
  }
  function postJSON(url, body) {
    return fetch(url, {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
      body: JSON.stringify(body || {})
    }).then(function (response) {
      return response.json().catch(function () { return {}; }).then(function (data) {
        return { ok: response.ok, data: data };
      });
    });
  }

  // ---------- Light / dark switch ----------
  var toggle = document.getElementById("theme-toggle");
  function currentTheme() { return root.getAttribute("data-theme") === "dark" ? "dark" : "light"; }
  function paintToggle() {
    if (!toggle) return;
    var dark = currentTheme() === "dark";
    toggle.textContent = dark ? "☀️" : "🌙";
    toggle.setAttribute("aria-label", dark ? "Switch to light mode" : "Switch to dark mode");
  }
  if (toggle) {
    toggle.addEventListener("click", function () {
      var next = currentTheme() === "dark" ? "light" : "dark";
      root.setAttribute("data-theme", next);
      remember("gc-theme", next);
      var meta = document.querySelector('meta[name="theme-color"]');
      if (meta) meta.setAttribute("content", next === "dark" ? "#0e1513" : "#1f8a70");
      paintToggle();
    });
  }
  paintToggle();

  // ---------- Stop members choosing files that are too big ----------
  document.addEventListener("change", function (event) {
    var input = event.target;
    if (!input.matches || !input.matches('input[type="file"][data-max-mb]')) return;
    var megabytes = Number(input.getAttribute("data-max-mb"));
    var file = input.files && input.files[0];
    if (file && file.size > megabytes * 1024 * 1024) {
      alert("That file is too large. Please choose one under " + megabytes + " MB.");
      input.value = "";
    }
  });

  // ---------- Service worker ----------
  if ("serviceWorker" in navigator) {
    window.addEventListener("load", function () {
      navigator.serviceWorker.getRegistrations().then(function (registrations) {
        registrations.forEach(function (registration) {
          if (new URL(registration.scope).pathname !== "/") registration.unregister();
        });
      }).catch(function () {});
      navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(function () {});
    });
  }

  // ---------- Bottom pop-ups: install first, then notifications ----------
  var deferredPrompt = null;
  var bottomBanner = null;

  function removeBottom() {
    if (bottomBanner && bottomBanner.parentNode) bottomBanner.parentNode.removeChild(bottomBanner);
    bottomBanner = null;
  }
  function showBottom(title, text, buttons) {
    removeBottom();
    bottomBanner = make("div", "install-banner");
    bottomBanner.setAttribute("role", "dialog");
    bottomBanner.setAttribute("aria-label", title);
    var message = make("div", "ib-text");
    message.appendChild(make("b", "", title));
    message.appendChild(make("span", "", text));
    var actions = make("div", "ib-actions");
    buttons.forEach(function (item) {
      var el = make("button", item.className, item.label);
      el.type = "button";
      el.addEventListener("click", item.action);
      actions.appendChild(el);
    });
    bottomBanner.appendChild(message);
    bottomBanner.appendChild(actions);
    document.body.appendChild(bottomBanner);
  }

  function showInstallBanner() {
    if (bottomBanner || !signedIn || isInstalled() || isSnoozed("gc-install-snooze")) return;
    if (!deferredPrompt && !isIOS) return;
    if (deferredPrompt) {
      showBottom("📲 Install Gikondi Connect", "Add it to your home screen and open it like an app.", [
        { label: "Install", className: "mini", action: function () {
          var promptEvent = deferredPrompt;
          deferredPrompt = null;
          removeBottom();
          promptEvent.prompt();
          promptEvent.userChoice.then(function (choice) {
            if (choice.outcome !== "accepted") snooze("gc-install-snooze", 3);
          });
        } },
        { label: "Not now", className: "mini ghost", action: function () {
          snooze("gc-install-snooze", 3);
          removeBottom();
          showPushBanner();
        } }
      ]);
    } else {
      showBottom("📲 Install Gikondi Connect", "Tap the Share button, then \"Add to Home Screen\".", [
        { label: "Got it", className: "mini ghost", action: function () {
          snooze("gc-install-snooze", 14);
          removeBottom();
        } }
      ]);
    }
  }

  // ---------- Phone notifications ----------
  var pushSupported = "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;

  function keyBytes(base64) {
    var padded = (base64 + "=".repeat((4 - base64.length % 4) % 4)).replace(/-/g, "+").replace(/_/g, "/");
    var raw = window.atob(padded);
    var bytes = new Uint8Array(raw.length);
    for (var i = 0; i < raw.length; i++) bytes[i] = raw.charCodeAt(i);
    return bytes;
  }
  function sameKey(subscription, bytes) {
    var existing = subscription.options && subscription.options.applicationServerKey;
    if (!existing) return true;
    var current = new Uint8Array(existing);
    if (current.length !== bytes.length) return false;
    for (var i = 0; i < bytes.length; i++) if (current[i] !== bytes[i]) return false;
    return true;
  }
  async function subscribePush() {
    var response = await fetch("/push/public-key", { credentials: "same-origin" });
    var key = response.ok ? (await response.json()).key : null;
    if (!key) throw new Error("Notifications are not switched on for this site yet.");
    var bytes = keyBytes(key);
    var registration = await navigator.serviceWorker.ready;
    var subscription = await registration.pushManager.getSubscription();
    if (subscription && !sameKey(subscription, bytes)) {
      await subscription.unsubscribe();
      subscription = null;
    }
    if (!subscription) {
      subscription = await registration.pushManager.subscribe({
        userVisibleOnly: true, applicationServerKey: bytes });
    }
    var saved = await postJSON("/push/subscribe", subscription.toJSON());
    if (!saved.ok) throw new Error(saved.data.error || "Could not save your notification settings.");
    return subscription;
  }
  async function enablePush() {
    var permission = await Notification.requestPermission();
    if (permission !== "granted") {
      throw new Error("Notifications are blocked. You can allow them in your phone's settings for this site.");
    }
    return subscribePush();
  }
  async function ensurePush() {
    if (!signedIn || !pushSupported || Notification.permission !== "granted") return;
    try {
      if (window.sessionStorage.getItem("gc-push-synced")) return;
      await subscribePush();
      window.sessionStorage.setItem("gc-push-synced", "1");
    } catch (e) {}
  }
  function showPushBanner() {
    if (bottomBanner || !signedIn || !pushSupported) return;
    if (Notification.permission !== "default" || isSnoozed("gc-push-snooze")) return;
    if (isIOS && !isInstalled()) return;          // iPhone only allows it for the installed app
    if (!isInstalled() && deferredPrompt) return; // install comes first
    showBottom("🔔 Turn on notifications", "Get a buzz for announcements, events, calls and posts that match what you do.", [
      { label: "Turn on", className: "mini", action: function () {
        removeBottom();
        enablePush().catch(function (error) { window.alert(error.message); });
      } },
      { label: "Not now", className: "mini ghost", action: function () {
        snooze("gc-push-snooze", 3);
        removeBottom();
      } }
    ]);
  }

  window.addEventListener("beforeinstallprompt", function (event) {
    event.preventDefault();
    deferredPrompt = event;
    showInstallBanner();
  });
  window.addEventListener("appinstalled", function () {
    removeBottom();
    snooze("gc-install-snooze", 3650);
    window.setTimeout(showPushBanner, 800);
  });

  // ---------- The notifications page controls ----------
  function setupPushControls() {
    var status = document.getElementById("push-status");
    if (!status) return;
    var on = document.getElementById("push-on");
    var off = document.getElementById("push-off");
    var test = document.getElementById("push-test");
    async function paint() {
      on.hidden = off.hidden = test.hidden = true;
      if (!pushSupported) {
        status.textContent = isIOS && !isInstalled()
          ? "On iPhone, add Gikondi Connect to your home screen first, then open it from there."
          : "This browser cannot show phone notifications.";
        return;
      }
      if (Notification.permission === "denied") {
        status.textContent = "Notifications are blocked. Allow them in your phone's settings for this site.";
        return;
      }
      var registration = await navigator.serviceWorker.ready;
      var subscription = await registration.pushManager.getSubscription();
      if (Notification.permission === "granted" && subscription) {
        status.textContent = "Phone notifications are on for this phone. ✅";
        off.hidden = test.hidden = false;
      } else {
        status.textContent = "Phone notifications are off for this phone.";
        on.hidden = false;
      }
    }
    on.addEventListener("click", function () {
      enablePush().then(paint).catch(function (error) { window.alert(error.message); });
    });
    off.addEventListener("click", async function () {
      var registration = await navigator.serviceWorker.ready;
      var subscription = await registration.pushManager.getSubscription();
      if (subscription) {
        await postJSON("/push/unsubscribe", { endpoint: subscription.endpoint });
        await subscription.unsubscribe();
      }
      window.sessionStorage.removeItem("gc-push-synced");
      paint();
    });
    test.addEventListener("click", async function () {
      var result = await postJSON("/push/test", {});
      status.textContent = result.data.sent
        ? "Test sent. It should arrive in a few seconds."
        : "Nothing was sent. Try turning notifications off and on again.";
    });
    paint();
  }

  // ---------- Live call banner (repeats every 20 seconds until you join) ----------
  var callBanner = null;
  var lastCallId = null;
  var callAlerts = 0;

  function removeCallBanner() {
    if (callBanner && callBanner.parentNode) callBanner.parentNode.removeChild(callBanner);
    callBanner = null;
  }
  function showCallBanner(call) {
    removeCallBanner();
    callBanner = make("div", "call-banner");
    callBanner.setAttribute("role", "alert");
    var message = make("div", "ib-text");
    message.appendChild(make("b", "", "📞 Community call is live"));
    message.appendChild(make("span", "", call.starter + " started a call · " + call.count + " in it now"));
    var actions = make("div", "ib-actions");
    var join = make("button", "mini", "Join");
    join.type = "button";
    join.addEventListener("click", function () { window.location.assign("/calls"); });
    var later = make("button", "mini ghost", "Not now");
    later.type = "button";
    later.addEventListener("click", function () {
      postJSON("/calls/dismiss", {});
      callAlerts = 99;
      removeCallBanner();
    });
    actions.appendChild(join);
    actions.appendChild(later);
    callBanner.appendChild(message);
    callBanner.appendChild(actions);
    document.body.appendChild(callBanner);
    if (navigator.vibrate) { try { navigator.vibrate([200, 100, 200]); } catch (e) {} }
  }
  async function pollCall() {
    if (!signedIn || document.hidden || document.getElementById("call-page")) return;
    var call;
    try {
      var response = await fetch("/calls/status", { cache: "no-store", credentials: "same-origin" });
      if (!response.ok) return;
      call = await response.json();
    } catch (e) { return; }
    if (!call.active || call.joined || call.dismissed) { removeCallBanner(); return; }
    if (call.id !== lastCallId) { lastCallId = call.id; callAlerts = 0; }
    if (callAlerts >= 6) { removeCallBanner(); return; }
    callAlerts += 1;
    showCallBanner(call);
  }

  function start() {
    showInstallBanner();
    window.setTimeout(function () {
      showInstallBanner();
      showPushBanner();
      ensurePush();
    }, 1800);
    setupPushControls();
    if (signedIn) {
      window.setTimeout(pollCall, 3000);
      window.setInterval(pollCall, 20000);
    }
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();