"use strict";

const params = new URLSearchParams(location.search);
const INSTANCE = params.get("instance") || "";
const SESSION = params.get("session") || "";

const $ = (id) => document.getElementById(id);
let lastId = 0;
let totalIn = 0;
let totalOut = 0;

function fmtNum(n) {
  return Number(n || 0).toLocaleString("ru-RU");
}
function fmtTok(n) {
  n = Number(n || 0);
  if (n >= 1e6) return (n / 1e6).toFixed(2) + "M";
  if (n >= 1e4) return (n / 1e3).toFixed(1) + "k";
  return fmtNum(n);
}
function fmtTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (isNaN(d)) return String(iso).replace("T", " ").slice(0, 19);
  const pad = (x) => String(x).padStart(2, "0");
  return `${pad(d.getDate())}.${pad(d.getMonth() + 1)} ` +
         `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

function who(role) {
  return role === "user" ? "Пользователь" : role === "assistant" ? "Робот" : role;
}

function addMessage(msg) {
  const wrap = document.createElement("div");
  wrap.className = "msg " + (msg.role || "tool");

  const head = document.createElement("div");
  head.className = "head";
  const w = document.createElement("span");
  w.className = "who";
  w.textContent = who(msg.role);
  const t = document.createElement("span");
  t.className = "time";
  t.textContent = fmtTime(msg.created_at);
  head.append(w, t);

  const tok = msg.tokens_in + msg.tokens_out;
  if (tok) {
    const chip = document.createElement("span");
    chip.className = "tok";
    chip.textContent = `${fmtTok(msg.tokens_in)} → ${fmtTok(msg.tokens_out)}`;
    head.append(chip);
  }
  wrap.append(head);

  const body = msg.content || "";
  if (msg.role === "user" && body.startsWith("[Контекст")) {
    const det = document.createElement("details");
    det.className = "ctx";
    const sum = document.createElement("summary");
    sum.textContent = "контекст synx";
    const pre = document.createElement("pre");
    pre.textContent = body;
    det.append(sum, pre);
    wrap.append(det);
  } else {
    const content = document.createElement("div");
    content.className = "content";
    content.textContent = body;
    wrap.append(content);
  }
  $("messages").append(wrap);
}

function nearBottom() {
  const doc = document.documentElement;
  return doc.scrollHeight - doc.scrollTop - doc.clientHeight < 160;
}

async function refresh(first) {
  if (!INSTANCE || !SESSION) return;
  let data;
  try {
    const r = await fetch(
      `/api/session?instance=${encodeURIComponent(INSTANCE)}` +
      `&session=${encodeURIComponent(SESSION)}`,
      {cache: "no-store"});
    if (!r.ok) throw new Error("HTTP " + r.status);
    data = await r.json();
  } catch (e) {
    $("meta").textContent = "нет связи: " + e;
    return;
  }

  document.title = `${data.user} · ${data.instance}`;
  $("title").textContent = data.user + (data.full_name ? ` (${data.full_name})` : "");
  $("meta").textContent = [
    data.instance,
    data.bot,
    data.role ? "роль: " + data.role : "",
    data.session_id,
  ].filter(Boolean).join(" · ");

  const stay = first || nearBottom();
  for (const msg of data.messages || []) {
    if (msg.id > lastId) {
      addMessage(msg);
      lastId = msg.id;
    }
  }
  totalIn = (data.messages || []).reduce((s, m) => s + (m.tokens_in || 0), 0);
  totalOut = (data.messages || []).reduce((s, m) => s + (m.tokens_out || 0), 0);
  const chips = $("tokens");
  chips.textContent = "";
  [["сообщений", (data.messages || []).length],
   ["токены", `${fmtTok(totalIn)} → ${fmtTok(totalOut)}`]].forEach(([k, v]) => {
    const el = document.createElement("span");
    el.className = "chip" + (k === "токены" ? " accent" : "");
    el.append(k + ": ");
    const b = document.createElement("b");
    b.textContent = v;
    el.append(b);
    chips.append(el);
  });

  if (data.memory) {
    $("memory").hidden = false;
    $("memory-text").textContent = data.memory;
  } else {
    $("memory").hidden = true;
  }
  $("empty").hidden = (data.messages || []).length > 0;

  if (stay) window.scrollTo(0, document.documentElement.scrollHeight);
}

refresh(true);
setInterval(() => { if (!document.hidden) refresh(false); }, 2000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(false); });
