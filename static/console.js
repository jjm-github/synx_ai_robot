(function () {
  "use strict";

  var body = document.getElementById("console-body");
  var status = document.getElementById("console-status");
  var since = 0;
  var timer = null;
  var stopping = false;

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c];
    });
  }

  function clock(ts) {
    var v = Number(ts || 0);
    return v > 0 ? new Date(v * 1000).toLocaleTimeString("ru-RU", {hour12: false}) : "";
  }

  function lineHtml(evt) {
    var kind = String((evt && evt.kind) || "info").replace(/[^a-z0-9_-]/gi, "");
    return '<div class="console-line ' + kind + '">' +
      '<span class="console-time">' + esc(clock(evt && evt.ts)) + '</span>' +
      '<span class="console-text">' + esc((evt && evt.text) || "") + '</span></div>';
  }

  async function refresh(reset) {
    if (stopping) return;
    if (reset) {
      body.innerHTML = "";
      since = 0;
    }
    var data;
    try {
      var r = await fetch("/api/console?since=" + since + "&limit=3000", {cache: "no-store"});
      if (!r.ok) throw new Error("HTTP " + r.status);
      data = await r.json();
    } catch (e) {
      status.textContent = "нет связи: " + e.message;
      return;
    }
    if (Number(data.last || 0) < since) {
      body.innerHTML = "";
      since = 0;
      try {
        var r2 = await fetch("/api/console?since=0&limit=3000", {cache: "no-store"});
        data = await r2.json();
      } catch (e2) {
        status.textContent = "нет связи: " + e2.message;
        return;
      }
    }
    var events = data.events || [];
    var nearBottom = body.scrollHeight - body.scrollTop - body.clientHeight < 70;
    if (events.length) {
      body.insertAdjacentHTML("beforeend", events.map(lineHtml).join(""));
      var last = events[events.length - 1];
      since = Number(last.seq || since);
      if (reset || nearBottom) body.scrollTop = body.scrollHeight;
      status.textContent = "последнее событие " + clock(last.ts);
    } else {
      since = Math.max(since, Number(data.last || 0));
      if (status.textContent === "нет событий" || !status.textContent) {
        status.textContent = "ожидание событий";
      }
    }
    while (body.children.length > 4000) body.removeChild(body.firstChild);
  }

  function schedule() {
    if (timer) clearTimeout(timer);
    if (stopping) return;
    timer = setTimeout(async function () {
      await refresh(false);
      schedule();
    }, 700);
  }

  function closeConsole() {
    stopping = true;
    if (timer) clearTimeout(timer);
    if (window.pywebview && window.pywebview.api && window.pywebview.api.close_console) {
      window.pywebview.api.close_console().catch(function () { window.close(); });
    } else {
      window.close();
    }
  }

  document.getElementById("console-clear").addEventListener("click", function () {
    body.innerHTML = "";
    status.textContent = "ожидание событий";
  });
  document.getElementById("console-close").addEventListener("click", closeConsole);
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape" ||
        (e.code === "Backquote" && !e.ctrlKey && !e.metaKey && !e.altKey && !e.shiftKey)) {
      e.preventDefault();
      closeConsole();
    }
  });

  refresh(true).then(schedule);
})();
