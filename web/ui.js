"use strict";
// Общие функции интерфейса менеджера и админки.

const $ = (id) => document.getElementById(id);
const intFormat = new Intl.NumberFormat("ru-RU", {maximumFractionDigits: 0});
const oneDigit = new Intl.NumberFormat("ru-RU", {maximumFractionDigits: 1});
const twoDigits = new Intl.NumberFormat("ru-RU", {minimumFractionDigits: 2, maximumFractionDigits: 2});
const signedPoints = new Intl.NumberFormat("ru-RU", {maximumFractionDigits: 1, signDisplay: "exceptZero"});
const LEVEL_NAMES = {low: "Низкий", medium: "Средний", high: "Высокий", none: "Нет данных"};
const FACTOR_TAGS = {high: "Повышает риск", medium: "Требует внимания", low: "В норме", good: "Снижает риск",
                     neutral: "Без влияния"};

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}

function rub(value) { return intFormat.format(value) + " ₽"; }

function shortRub(value) {
  const size = Math.abs(value);
  if (size >= 1e9) return twoDigits.format(value / 1e9) + " млрд ₽";
  if (size >= 1e6) return twoDigits.format(value / 1e6) + " млн ₽";
  if (size >= 1e4) return intFormat.format(value / 1e3) + " тыс. ₽";
  return rub(value);
}

function percent(value) { return oneDigit.format(value) + " %"; }

function riskLevel(score) {
  if (!Number.isFinite(score)) return "none";
  return score >= 65 ? "high" : score >= 40 ? "medium" : "low";
}

function riskChip(score) {
  const level = riskLevel(score);
  const chip = el("span", "lvl " + level, LEVEL_NAMES[level]);
  if (level !== "none") chip.append(el("small", "", percent(score)));
  chip.title = level === "none" ? "Для индекса недостаточно отчётности" : "Индекс риска " + percent(score);
  return chip;
}

function shortName(name) {
  return (name || "Название отсутствует")
    .replace(/^ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ\s+/iu, "ООО ")
    .replace(/^НЕПУБЛИЧНОЕ АКЦИОНЕРНОЕ ОБЩЕСТВО\s+/iu, "АО ")
    .replace(/^ПУБЛИЧНОЕ АКЦИОНЕРНОЕ ОБЩЕСТВО\s+/iu, "ПАО ")
    .replace(/^АКЦИОНЕРНОЕ ОБЩЕСТВО\s+/iu, "АО ")
    .replace(/^ИНДИВИДУАЛЬНЫЙ ПРЕДПРИНИМАТЕЛЬ\s+/iu, "ИП ");
}

function signalChip(signal) {
  const chip = el("span", "sig " + signal.kind, signal.title);
  chip.title = (signal.kind === "risk" ? "Риск-сигнал" : "Возможность продаж") + " · оценка " + signedPoints.format(signal.score);
  return chip;
}

function dateText(value) {
  if (!value) return "—";
  const stamp = new Date(value);
  if (Number.isNaN(stamp.getTime())) return value;
  const day = stamp.toLocaleDateString("ru-RU");
  return value.length <= 10 ? day : day + " " + stamp.toLocaleTimeString("ru-RU", {hour: "2-digit", minute: "2-digit"});
}

async function getJSON(url) {
  const response = await fetch(url, {cache: "no-store"});
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || "Сервер ответил ошибкой " + response.status);
  return data;
}

async function postJSON(url, body) {
  const response = await fetch(url, {method: "POST", headers: {"Content-Type": "application/json"},
                                      body: JSON.stringify(body)});
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || "Сервер ответил ошибкой " + response.status);
  return data;
}

// Кнопки «совет полезен / не полезен». Отметка сохраняется в data/app.sqlite3, таблица feedback.
function feedbackButtons({inn, segment, product, operationVolume, state, onSaved}) {
  const box = el("span", "fb");
  box.setAttribute("role", "group");
  box.setAttribute("aria-label", "Полезен ли совет");
  const yes = el("button", "yes", "✓ Полезно");
  const no = el("button", "no", "✗ Не полезно");
  yes.type = no.type = "button";
  yes.title = "Совет полезен";
  no.title = "Совет не полезен";
  const show = (useful) => {
    yes.setAttribute("aria-pressed", String(useful === true));
    no.setAttribute("aria-pressed", String(useful === false));
  };
  show(state ? state.useful : null);
  const send = async (useful, event) => {
    event.stopPropagation();
    yes.disabled = no.disabled = true;
    try {
      const payload = {inn, segment, product, useful};
      if (operationVolume != null) payload.operation_volume = operationVolume;
      const saved = await postJSON("/api/feedback", payload);
      show(useful);
      if (onSaved) onSaved(saved);
    } catch (error) {
      box.title = error.message;
      if (onSaved) onSaved(null, error);
    } finally {
      yes.disabled = no.disabled = false;
    }
  };
  yes.addEventListener("click", (event) => send(true, event));
  no.addEventListener("click", (event) => send(false, event));
  box.append(yes, no);
  return box;
}

// Полукруглая шкала индекса: зелёная зона до 40 %, жёлтая до 65 %, красная выше.
function drawGauge(svg, score) {
  const NS = "http://www.w3.org/2000/svg";
  const node = (tag, attrs) => {
    const item = document.createElementNS(NS, tag);
    for (const key in attrs) item.setAttribute(key, attrs[key]);
    svg.append(item);
    return item;
  };
  svg.replaceChildren();
  const cx = 110, cy = 112, r = 86;
  const at = (value, radius = r) => {
    const angle = Math.PI * (1 - value / 100);
    return [cx + radius * Math.cos(angle), cy - radius * Math.sin(angle)];
  };
  const arc = (from, to, color) => {
    const [x0, y0] = at(from), [x1, y1] = at(to);
    node("path", {d: `M${x0.toFixed(1)} ${y0.toFixed(1)} A${r} ${r} 0 0 1 ${x1.toFixed(1)} ${y1.toFixed(1)}`,
                  fill: "none", stroke: color, "stroke-width": 18});
  };
  arc(0, 39.4, "#cfe8db");
  arc(40.6, 64.4, "#f6dfb4");
  arc(65.6, 100, "#f2c9c2");
  [[0, "0"], [40, "40"], [65, "65"], [100, "100"]].forEach(([value, label]) => {
    const [x, y] = at(value, r + 17);
    const text = node("text", {x: x.toFixed(1), y: (y + 4).toFixed(1), "text-anchor": "middle",
                               "font-size": 11, fill: "#6b7b90"});
    text.textContent = label;
  });
  if (Number.isFinite(score)) {
    const value = Math.max(0, Math.min(100, score));
    const colors = {low: "#24724f", medium: "#c27c16", high: "#ad3f33"};
    const [x, y] = at(value, r - 22);
    node("line", {x1: cx, y1: cy, x2: x.toFixed(1), y2: y.toFixed(1), stroke: "#17283e", "stroke-width": 4,
                  "stroke-linecap": "round"});
    const [mx, my] = at(value);
    node("circle", {cx: mx.toFixed(1), cy: my.toFixed(1), r: 9, fill: colors[riskLevel(score)], stroke: "#fff",
                    "stroke-width": 3});
  }
  node("circle", {cx, cy, r: 7, fill: "#17283e"});
}
