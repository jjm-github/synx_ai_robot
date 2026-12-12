"use strict";

const $ = (sel) => document.querySelector(sel);

const state = {
  overview: null,
  filter: null,          // {instance, user_id, user}
  settingsLoaded: false,
  configs: {},
};

// ----------------------------------------------------------------- utils --

function fmtNum(n) {
  n = Number(n || 0);
  return n.toLocaleString("ru-RU");
}

function fmtTok(n) {
  n = Number(n || 0);
  if (n >= 1e9) return (n / 1e9).toFixed(2) + "B";
  if (n >= 1e6) return (n / 1e6).toFixed(2) + "M";
  if (n >= 1e4) return (n / 1e3).toFixed(1) + "k";
  return fmtNum(n);
}

function fmtTime(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (isNaN(d)) return String(iso).replace("T", " ").slice(0, 19);
  const now = new Date();
  const sameDay = d.toDateString() === now.toDateString();
  const pad = (x) => String(x).padStart(2, "0");
  const time = `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  if (sameDay) return time;
  return `${pad(d.getDate())}.${pad(d.getMonth() + 1)} ${time}`;
}

async function api(url, opts) {
  const r = await fetch(url, Object.assign({cache: "no-store"}, opts || {}));
  if (!r.ok) throw new Error("HTTP " + r.status + " " + url);
  return r.json();
}

function td(text, cls) {
  const el = document.createElement("td");
  if (cls) el.className = cls;
  el.textContent = text == null ? "" : String(text);
  return el;
}

function openSession(instance, sessionId, title) {
  const py = window.pywebview && window.pywebview.api;
  if (py && py.open_session) {
    py.open_session(instance, sessionId, title || "");
    return;
  }
  const url = `/session?instance=${encodeURIComponent(instance)}` +
              `&session=${encodeURIComponent(sessionId)}`;
  window.open(url, "_blank", "width=1000,height=760");
}

// ------------------------------------------------------------------ tabs --

document.querySelectorAll(".tabs button").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".tabs button").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    const tab = btn.dataset.tab;
    $("#tab-activity").hidden = tab !== "activity";
    $("#tab-settings").hidden = tab !== "settings";
    if (tab === "settings" && !state.settingsLoaded) loadSettings();
  });
});

// ------------------------------------------------------------- rendering --

function renderTotals(o) {
  const t = o.totals || {};
  const chips = [
    ["Воркеры", `${t.workers_online || 0}/${t.instances || 0}`],
    ["Пользователей", fmtNum(t.users)],
    ["Сессий", fmtNum(t.sessions)],
    ["Токены сегодня", fmtTok((t.tokens_today_in || 0) + (t.tokens_today_out || 0))],
    ["Токены всего", fmtTok((t.tokens_in || 0) + (t.tokens_out || 0))],
  ];
  const box = $("#totals");
  box.textContent = "";
  chips.forEach(([label, value], i) => {
    const el = document.createElement("span");
    el.className = "chip" + (i >= 3 ? " accent" : "");
    el.append(label + ": ");
    const b = document.createElement("b");
    b.textContent = value;
    el.append(b);
    box.append(el);
  });
  $("#updated").textContent = "обновлено " + fmtTime(o.now);
}

function renderWorkers(o) {
  const body = $("#workers tbody");
  body.textContent = "";
  (o.workers || []).forEach((w) => {
    const tr = document.createElement("tr");
    const st = document.createElement("td");
    const dot = document.createElement("span");
    dot.className = "dot" + (w.online ? " on" : "");
    dot.title = w.online ? "online" : "offline";
    st.append(dot);
    tr.append(st);
    tr.append(td(w.synx_online ? "online" : "offline",
                 w.synx_online ? "online" : "offline"));
    tr.append(td(w.instance));
    const bot = td(w.bot, "bot-name");
    tr.append(bot);
    tr.append(td(w.port));
    tr.append(td(fmtNum(w.pending), "num"));
    tr.append(td(fmtNum(w.sessions), "num"));
    tr.append(td(fmtTok((w.tokens_today_in || 0) + (w.tokens_today_out || 0)), "num"));
    tr.append(td(fmtTok((w.tokens_in || 0) + (w.tokens_out || 0)), "num"));
    tr.append(td(fmtTime(w.last_at), "time"));
    tr.append(td(w.model || "—"));
    body.append(tr);
  });
  if (!body.children.length) {
    const tr = document.createElement("tr");
    const cell = td("нет воркеров", "empty");
    cell.colSpan = 11;
    tr.append(cell);
    body.append(tr);
  }
}

function renderUsers(o) {
  const body = $("#users tbody");
  body.textContent = "";
  (o.users || []).forEach((u) => {
    const tr = document.createElement("tr");
    if (state.filter && state.filter.instance === u.instance &&
        state.filter.user_id === u.user_id) tr.classList.add("selected");
    tr.append(td(u.user, "user-name"));
    tr.append(td(u.instance));
    tr.append(td(fmtNum(u.sessions), "num"));
    tr.append(td(fmtNum(u.messages), "num"));
    tr.append(td(fmtTok((u.tokens_today_in || 0) + (u.tokens_today_out || 0)), "num"));
    tr.append(td(fmtTok((u.tokens_in || 0) + (u.tokens_out || 0)), "num"));
    tr.append(td(fmtTime(u.last_at), "time"));
    tr.style.cursor = "pointer";
    tr.addEventListener("click", () => {
      if (state.filter && state.filter.instance === u.instance &&
          state.filter.user_id === u.user_id) {
        state.filter = null;
      } else {
        state.filter = {instance: u.instance, user_id: u.user_id, user: u.user};
      }
      renderUsers(state.overview);
      renderSessions(state.overview);
      renderFilter();
    });
    body.append(tr);
  });
  if (!body.children.length) {
    const tr = document.createElement("tr");
    const cell = td("пока никто не писал боту", "empty");
    cell.colSpan = 7;
    tr.append(cell);
    body.append(tr);
  }
}

function renderFilter() {
  const el = $("#filter");
  if (!state.filter) { el.hidden = true; el.textContent = ""; return; }
  el.hidden = false;
  el.textContent = "фильтр: " + state.filter.user + " · " + state.filter.instance + " ";
  const close = document.createElement("button");
  close.textContent = "×";
  close.title = "сбросить";
  close.addEventListener("click", (e) => {
    e.stopPropagation();
    state.filter = null;
    renderUsers(state.overview);
    renderSessions(state.overview);
    renderFilter();
  });
  el.append(close);
}

function renderSessions(o) {
  const body = $("#sessions tbody");
  body.textContent = "";
  let rows = o.sessions || [];
  if (state.filter) {
    rows = rows.filter((s) => s.instance === state.filter.instance &&
                              s.user_id === state.filter.user_id);
  }
  rows.forEach((s) => {
    const tr = document.createElement("tr");
    tr.append(td(fmtTime(s.last_at), "time"));
    tr.append(td(s.user, "user-name"));
    tr.append(td(s.instance));
    tr.append(td(fmtNum(s.messages), "num"));
    tr.append(td(fmtTok((s.tokens_today_in || 0) + (s.tokens_today_out || 0)), "num"));
    tr.append(td(fmtTok((s.tokens_in || 0) + (s.tokens_out || 0)), "num"));
    const prev = td(s.preview || "—", "preview");
    prev.title = s.preview || "";
    tr.append(prev);
    const act = document.createElement("td");
    const btn = document.createElement("button");
    btn.className = "action";
    btn.textContent = "Окно";
    btn.addEventListener("click", () => openSession(
      s.instance, s.session_id, `${s.user} · ${s.instance}`));
    act.append(btn);
    tr.append(act);
    body.append(tr);
  });
  if (!rows.length) {
    const tr = document.createElement("tr");
    const cell = td("нет сессий", "empty");
    cell.colSpan = 8;
    tr.append(cell);
    body.append(tr);
  }
}

function renderDaily(o) {
  const body = $("#daily tbody");
  body.textContent = "";
  (o.daily || []).slice().reverse().forEach((d) => {
    const tr = document.createElement("tr");
    tr.append(td(d.date, "time"));
    tr.append(td(fmtTok(d.in), "num"));
    tr.append(td(fmtTok(d.out), "num"));
    tr.append(td(fmtTok((d.in || 0) + (d.out || 0)), "num"));
    body.append(tr);
  });
  if (!body.children.length) {
    const tr = document.createElement("tr");
    const cell = td("нет данных", "empty");
    cell.colSpan = 4;
    tr.append(cell);
    body.append(tr);
  }
}

function renderAll(o) {
  state.overview = o;
  renderTotals(o);
  renderWorkers(o);
  renderUsers(o);
  renderSessions(o);
  renderDaily(o);
  renderFilter();
}

// -------------------------------------------------------------- settings --

async function loadSettings() {
  if (!state.overview) return;
  const box = $("#settings");
  box.textContent = "";
  const instances = (state.overview.workers || []).map((w) => w.instance);
  for (const name of instances) {
    let cfg;
    try {
      cfg = await api("/api/instance-config?instance=" + encodeURIComponent(name));
    } catch (e) {
      const err = document.createElement("div");
      err.className = "card";
      err.textContent = `Не удалось прочитать настройки ${name}: ${e}`;
      box.append(err);
      continue;
    }
    state.configs[name] = cfg;
    box.append(buildCard(cfg));
  }
  state.settingsLoaded = true;
}

function field(label, input) {
  const wrap = document.createElement("div");
  const l = document.createElement("label");
  l.textContent = label;
  wrap.append(l, input);
  return wrap;
}

function input(type, value, placeholder) {
  const el = document.createElement("input");
  el.type = type;
  if (value !== undefined && value !== null) el.value = value;
  if (placeholder) el.placeholder = placeholder;
  return el;
}

function buildCard(cfg) {
  const card = document.createElement("div");
  card.className = "card";
  const h = document.createElement("h3");
  h.textContent = `${cfg.instance} · ${cfg.model || "—"}`;
  const sub = document.createElement("div");
  sub.className = "sub";
  sub.textContent = `${cfg.synx_base_url || "—"} · ${cfg.projects.length} проектов`;
  card.append(h, sub);

  const provider = input("text", cfg.provider, "https://api.openai.com/v1");
  const model = input("text", cfg.model, "gpt-4.1-mini");
  card.append(field("Провайдер (base_url)", provider));
  card.append(field("Модель", model));

  const temps = document.createElement("div");
  temps.className = "row2";
  const temp = input("number", cfg.temperature);
  temp.step = "0.1";
  const maxTokens = input("number", cfg.max_tokens);
  const timeout = input("number", cfg.timeout);
  temps.append(field("temperature", temp), field("max_tokens", maxTokens),
               field("timeout, с", timeout));
  card.append(temps);

  card.append(field(
    cfg.has_key ? `API-ключ (сохранён ${cfg.key_hint}, пусто — не менять)` : "API-ключ",
    input("password", "", "sk-…")));

  const foot = document.createElement("div");
  foot.className = "foot";
  const restart = document.createElement("input");
  restart.type = "checkbox";
  restart.checked = true;
  const rl = document.createElement("label");
  rl.className = "check";
  rl.append(restart, document.createTextNode("перезапустить воркер"));
  const save = document.createElement("button");
  save.className = "action";
  save.textContent = "Сохранить";
  const status = document.createElement("span");
  status.className = "status";
  foot.append(save, rl, status);
  card.append(foot);

  const projects = document.createElement("div");
  projects.className = "projects";
  projects.textContent = "Проекты: " + (cfg.projects.join(", ") || "—");
  card.append(projects);

  save.addEventListener("click", async () => {
    save.disabled = true;
    status.className = "status";
    status.textContent = "сохраняю…";
    const payload = {
      instance: cfg.instance,
      provider: provider.value.trim(),
      model: model.value.trim(),
      temperature: temp.value,
      max_tokens: maxTokens.value,
      timeout: timeout.value,
      restart: restart.checked,
    };
    const key = card.querySelector("input[type=password]");
    if (key && key.value.trim()) payload.api_key = key.value.trim();
    try {
      const res = await api("/api/instance-config", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify(payload),
      });
      const r = res.restart;
      if (r && !r.ok) {
        status.className = "status err";
        status.textContent = "сохранено, но рестарт не удался: " + (r.output || "").slice(0, 120);
      } else {
        status.className = "status ok";
        status.textContent = r ? "сохранено, воркер перезапущен" : "сохранено";
      }
      key.value = "";
      state.settingsLoaded = false;
      setTimeout(() => { refresh(); if (state.settingsLoaded === false) loadSettings(); }, 4000);
    } catch (e) {
      status.className = "status err";
      status.textContent = String(e);
    } finally {
      save.disabled = false;
    }
  });

  return card;
}

// ------------------------------------------------------------------ loop --

let refreshing = false;

async function refresh() {
  if (refreshing) return;
  refreshing = true;
  try {
    const o = await api("/api/overview");
    renderAll(o);
  } catch (e) {
    $("#updated").textContent = "нет связи: " + e;
  } finally {
    refreshing = false;
  }
}

refresh();
setInterval(() => { if (!document.hidden) refresh(); }, 2000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
