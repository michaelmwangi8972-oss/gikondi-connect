(function () {
  "use strict";

  // ---------- Light / dark switch ----------
  var root = document.documentElement;
  var toggle = document.getElementById("theme-toggle");

  function currentTheme() {
    return root.getAttribute("data-theme") === "dark" ? "dark" : "light";
  }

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
      try { localStorage.setItem("gc-theme", next); } catch (e) {}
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

  // ---------- Service worker (makes the site installable) ----------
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

  // ---------- "Install the app" pop-up for signed-in members ----------
  var deferredPrompt = null;
  var banner = null;

  function isInstalled() {
    return window.matchMedia("(display-mode: standalone)").matches ||
      window.navigator.standalone === true;
  }
  function isSnoozed() {
    try { return Date.now() < Number(localStorage.getItem("gc-install-snooze") || 0); }
    catch (e) { return false; }
  }
  function snooze(days) {
    try { localStorage.setItem("gc-install-snooze", String(Date.now() + days * 86400000)); }
    catch (e) {}
  }
  function removeBanner() {
    if (banner && banner.parentNode) banner.parentNode.removeChild(banner);
    banner = null;
  }
  function make(tag, className, text) {
    var el = document.createElement(tag);
    if (className) el.className = className;
    if (text) el.textContent = text;
    return el;
  }

  function showBanner() {
    if (banner || !document.body.hasAttribute("data-member")) return;
    if (isInstalled() || isSnoozed()) return;
    var ios = /iphone|ipad|ipod/i.test(navigator.userAgent);
    if (!deferredPrompt && !ios) return;

    banner = make("div", "install-banner");
    banner.setAttribute("role", "dialog");
    banner.setAttribute("aria-label", "Install Gikondi Connect");

    var text = make("div", "ib-text");
    text.appendChild(make("b", "", "📲 Install Gikondi Connect"));
    text.appendChild(make("span", "", deferredPrompt
      ? "Add it to your home screen and open it like an app."
      : "Tap the Share button, then \"Add to Home Screen\"."));

    var actions = make("div", "ib-actions");
    if (deferredPrompt) {
      var yes = make("button", "mini", "Install");
      yes.type = "button";
      yes.addEventListener("click", function () {
        var promptEvent = deferredPrompt;
        deferredPrompt = null;
        removeBanner();
        promptEvent.prompt();
        promptEvent.userChoice.then(function (choice) {
          if (choice.outcome !== "accepted") snooze(3);
        });
      });
      actions.appendChild(yes);
    }
    var later = make("button", "mini ghost", deferredPrompt ? "Not now" : "Got it");
    later.type = "button";
    later.addEventListener("click", function () {
      snooze(deferredPrompt ? 3 : 14);
      removeBanner();
    });
    actions.appendChild(later);

    banner.appendChild(text);
    banner.appendChild(actions);
    document.body.appendChild(banner);
  }

  window.addEventListener("beforeinstallprompt", function (event) {
    event.preventDefault();
    deferredPrompt = event;
    showBanner();
  });
  window.addEventListener("appinstalled", function () {
    removeBanner();
    snooze(3650);
  });
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", showBanner);
  } else {
    showBanner();
  }
})();
