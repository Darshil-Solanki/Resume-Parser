// Colour theme: "system" (default), "light" or "dark". Loaded synchronously in <head> (not
// deferred) so the right theme is applied before first paint. CSP forbids inline scripts.
(function () {
  "use strict";
  var KEY = "theme";
  var root = document.documentElement;
  var media = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;

  function stored() {
    try {
      var v = window.localStorage.getItem(KEY);
      return v === "light" || v === "dark" ? v : "system";
    } catch (e) {
      return "system";
    }
  }

  function apply(pref) {
    var dark = pref === "dark" || (pref === "system" && !!media && media.matches);
    root.classList.toggle("dark", dark);
    root.setAttribute("data-theme", pref);
  }

  apply(stored());
  if (media && media.addEventListener) {
    media.addEventListener("change", function () {
      if (stored() === "system") apply("system");
    });
  }

  var ORDER = ["system", "light", "dark"];
  var LABEL = { system: "System", light: "Light", dark: "Dark" };

  function label(btn, pref) {
    var next = ORDER[(ORDER.indexOf(pref) + 1) % ORDER.length];
    btn.setAttribute("title", "Theme: " + LABEL[pref] + " (click for " + LABEL[next] + ")");
    btn.setAttribute(
      "aria-label", "Colour theme: " + LABEL[pref] + ". Click to switch to " + LABEL[next] + "."
    );
  }

  // One round button cycles System -> Light -> Dark. CSS shows the matching icon.
  document.addEventListener("DOMContentLoaded", function () {
    var buttons = document.querySelectorAll("[data-theme-toggle]");
    buttons.forEach(function (btn) {
      label(btn, stored());
      btn.addEventListener("click", function () {
        var current = root.getAttribute("data-theme") || stored();
        var pref = ORDER[(ORDER.indexOf(current) + 1) % ORDER.length];
        try {
          if (pref === "system") window.localStorage.removeItem(KEY);
          else window.localStorage.setItem(KEY, pref);
        } catch (e) { /* storage blocked: theme applies to this page only */ }
        apply(pref);
        buttons.forEach(function (other) { label(other, pref); });
      });
    });
  });
})();
