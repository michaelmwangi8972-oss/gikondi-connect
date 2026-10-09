// Runs before the page is drawn, so there is no flash of the wrong colours.
(function () {
  var saved = null;
  try { saved = localStorage.getItem("gc-theme"); } catch (e) {}
  var dark = saved
    ? saved === "dark"
    : !!(window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches);
  document.documentElement.setAttribute("data-theme", dark ? "dark" : "light");
  var meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute("content", dark ? "#0e1513" : "#1f8a70");
})();
