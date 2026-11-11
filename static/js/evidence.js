// Evidence highlighting on the candidate page. Click any [data-ev-start] element to highlight
// the supporting text in the source pane. Uses text nodes only (never innerHTML) so resume
// content can't inject markup.
(function () {
  "use strict";

  function showSource(docId) {
    document.querySelectorAll("[data-source-doc]").forEach(function (el) {
      el.hidden = el.getAttribute("data-source-doc") !== docId;
    });
    document.querySelectorAll("[data-source-tab]").forEach(function (el) {
      el.classList.toggle("nav-link-active", el.getAttribute("data-source-tab") === docId);
    });
    return document.querySelector('[data-source-doc="' + docId + '"] pre');
  }

  function highlight(pre, start, end) {
    var text = pre.getAttribute("data-text");
    if (text === null) {
      text = pre.textContent;
      pre.setAttribute("data-text", text);
    }
    pre.textContent = "";
    var mark = document.createElement("mark");
    mark.className = "rounded bg-yellow-200 px-0.5";
    mark.textContent = text.slice(start, end);
    pre.append(document.createTextNode(text.slice(0, start)), mark,
               document.createTextNode(text.slice(end)));
    mark.scrollIntoView({ block: "center", behavior: "smooth" });
  }

  document.addEventListener("click", function (event) {
    var tab = event.target.closest("[data-source-tab]");
    if (tab) {
      showSource(tab.getAttribute("data-source-tab"));
      return;
    }
    var el = event.target.closest("[data-ev-start]");
    if (!el) return;
    event.preventDefault();
    var pre = showSource(el.getAttribute("data-ev-doc"));
    if (pre) {
      highlight(pre, parseInt(el.getAttribute("data-ev-start"), 10),
                parseInt(el.getAttribute("data-ev-end"), 10));
    }
  });

  // Toggle inline edit forms: <button data-toggle="#id">
  document.addEventListener("click", function (event) {
    var btn = event.target.closest("[data-toggle]");
    if (!btn) return;
    var target = document.querySelector(btn.getAttribute("data-toggle"));
    if (target) target.hidden = !target.hidden;
  });
})();
