/* Progressive enhancements only — every page works without this file. */
(function () {
  "use strict";

  /* ---------------------------------------------------------------- tables
     A wide statement table scrolls inside a labelled region, so keyboard
     users can reach it and screen readers announce what it is. */
  function wrapTables(root) {
    (root || document).querySelectorAll("table").forEach(function (table) {
      if (table.closest(".table-wrap")) return;
      var wrap = document.createElement("div");
      wrap.className = "table-wrap";
      wrap.setAttribute("role", "region");
      wrap.setAttribute("tabindex", "0");

      var caption = table.querySelector("caption");
      var heading = table.previousElementSibling;
      while (heading && !/^H[1-6]$/.test(heading.tagName)) {
        heading = heading.previousElementSibling;
      }
      var label = (caption && caption.textContent.trim()) ||
                  (heading && heading.textContent.trim()) ||
                  table.getAttribute("aria-label") ||
                  "Data table";
      wrap.setAttribute("aria-label", label + " (scrollable)");

      table.parentNode.insertBefore(wrap, table);
      wrap.appendChild(table);
    });
  }

  /* ------------------------------------------------------ review filtering
     Keeps the selected state, the free-text search and the per-statement
     "nothing matches" notice in sync. */
  function filterRows() {
    var stateEl = document.getElementById("rowfilter");
    var queryEl = document.getElementById("rowsearch");
    var state = stateEl ? stateEl.value : "all";
    var q = queryEl ? queryEl.value.trim().toLowerCase() : "";
    var shown = 0;
    var total = 0;

    document.querySelectorAll("tr[data-state]").forEach(function (tr) {
      total += 1;
      var st = tr.dataset.state;
      var open = st !== "confirmed" && st !== "excluded";
      var stateOk = state === "all" || st === state || (state === "open" && open);
      var textOk = !q || tr.textContent.toLowerCase().indexOf(q) !== -1;
      var visible = stateOk && textOk;
      tr.hidden = !visible;
      if (visible) shown += 1;
    });

    document.querySelectorAll(".table-wrap").forEach(function (wrap) {
      var rows = wrap.querySelectorAll("tbody tr[data-state]");
      if (!rows.length) return;
      var visible = Array.prototype.filter.call(rows, function (tr) {
        return !tr.hidden;
      }).length;
      var note = wrap.parentNode.querySelector(".no-rows");
      if (note) note.hidden = visible !== 0;
    });

    var counter = document.querySelector("[data-filter-count]");
    if (counter) {
      counter.textContent = shown + " of " + total + " row" + (total === 1 ? "" : "s");
    }
  }

  window.filterRows = filterRows;

  function initFilters(root) {
    var stateEl = (root || document).querySelector("#rowfilter");
    var queryEl = (root || document).querySelector("#rowsearch");
    if (stateEl && !stateEl.dataset.bound) {
      stateEl.dataset.bound = "1";
      stateEl.addEventListener("change", filterRows);
    }
    if (queryEl && !queryEl.dataset.bound) {
      queryEl.dataset.bound = "1";
      queryEl.addEventListener("input", filterRows);
    }
    if (stateEl || queryEl) filterRows();
  }

  /* ------------------------------------------------------ step navigator
     On a narrow screen the steps scroll sideways; start with the active
     step in view instead of leaving it just off the edge. */
  function revealActiveStep() {
    var nav = document.querySelector(".steps");
    var active = nav && nav.querySelector("li.active");
    if (!nav || !active || nav.scrollWidth <= nav.clientWidth) return;
    var navRect = nav.getBoundingClientRect();
    var aRect = active.getBoundingClientRect();
    nav.scrollLeft += (aRect.left - navRect.left) -
                      (nav.clientWidth - aRect.width) / 2;
  }

  /* --------------------------------------------------------- login toggle */
  function initPasswordToggles(root) {
    (root || document).querySelectorAll("[data-password-toggle]").forEach(function (btn) {
      if (btn.dataset.bound) return;
      btn.dataset.bound = "1";
      btn.addEventListener("click", function () {
        var input = document.getElementById(btn.getAttribute("data-password-toggle"));
        if (!input) return;
        var show = input.type === "password";
        input.type = show ? "text" : "password";
        btn.setAttribute("aria-pressed", show ? "true" : "false");
        btn.textContent = show ? "Hide" : "Show";
        input.focus();
      });
    });
  }

  function enhance(root) {
    wrapTables(root);
    initPasswordToggles(root);
    initFilters(root);
    if (root === document) revealActiveStep();
  }

  /* ------------------------------------------------------ open filing
     A plain form post names the filing its page was drawn for, so a tab
     left open on the other filing (standalone / consolidated) is refused
     instead of writing into this one. htmx posts send it as X-Filing. */
  document.addEventListener("submit", function (evt) {
    var form = evt.target;
    var token = document.body.getAttribute("data-filing");
    if (!token || (form.method || "").toLowerCase() !== "post" ||
        form.querySelector('input[name="filing"]')) return;
    var input = document.createElement("input");
    input.type = "hidden";
    input.name = "filing";
    input.value = token;
    form.appendChild(input);
  }, true);

  document.addEventListener("DOMContentLoaded", function () { enhance(document); });
  document.addEventListener("htmx:afterSwap", function (evt) { enhance(evt.target); });
})();
