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
  chip.title = (signal.kind === "risk" ? "Риск-сигнал" : "Возможность продаж") + " · сигнал " + signedPoints.format(100 * signal.score) + " по шкале от −100 до +100";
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

// Отметка менеджера о совете.
function feedbackButtons({inn, segment, product, operationVolume, state, onSaved}) {
  const box = el("span", "fb");
  box.setAttribute("role", "group");
  box.setAttribute("aria-label", "Полезна ли рекомендация");
  const yes = el("button", "yes", "Да");
  const no = el("button", "no", "Нет");
  yes.type = no.type = "button";
  yes.title = "Рекомендация полезна";
  no.title = "Рекомендация не полезна";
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
  // Спидометр: светлая дорожка, дуга от зелёного к красному до значения, тонкие деления и стрелка.
  const NS = "http://www.w3.org/2000/svg";
  const node = (tag, attrs, parent = svg) => {
    const item = document.createElementNS(NS, tag);
    for (const key in attrs) item.setAttribute(key, attrs[key]);
    parent.append(item);
    return item;
  };
  svg.replaceChildren();
  svg.setAttribute("viewBox", "0 0 248 146");
  const cx = 124, cy = 122, r = 88;
  const at = (value, radius = r) => {
    const angle = Math.PI * (1 - value / 100);
    return [cx + radius * Math.cos(angle), cy - radius * Math.sin(angle)];
  };
  const fixed = (point) => point.map((n) => n.toFixed(1)).join(" ");
  const arcPath = `M${fixed(at(0))} A${r} ${r} 0 0 1 ${fixed(at(100))}`;
  const defs = node("defs", {});
  const gradient = node("linearGradient", {id: "gauge-heat", gradientUnits: "userSpaceOnUse",
                                           x1: cx - r, y1: 0, x2: cx + r, y2: 0}, defs);
  [["0", "#4f9277"], ["0.42", "#c9a253"], ["0.72", "#c9824a"], ["1", "#b4473a"]].forEach(([offset, color]) =>
    node("stop", {offset, "stop-color": color}, gradient));
  node("path", {d: arcPath, class: "gauge-track", fill: "none", stroke: "#eceff7", "stroke-width": 14,
                "stroke-linecap": "round"});
  for (let value = 0; value <= 100; value += 5) {
    const major = value === 40 || value === 65;
    if (value % 10 && !major) continue;
    const [x0, y0] = at(value, r + 12), [x1, y1] = at(value, r + (major ? 20 : 16));
    node("line", {x1: x0.toFixed(1), y1: y0.toFixed(1), x2: x1.toFixed(1), y2: y1.toFixed(1),
                  stroke: major ? "#6b7394" : "#cdd2e3", "stroke-width": major ? 2 : 1.2, "stroke-linecap": "round"});
  }
  [[40, "40"], [65, "65"]].forEach(([value, label]) => {
    const [x, y] = at(value, r + 30);
    node("text", {x: x.toFixed(1), y: (y + 4).toFixed(1), "text-anchor": "middle", class: "gauge-label"}).textContent = label;
  });
  [[0, "0"], [100, "100"]].forEach(([value, label]) => {
    const [x] = at(value);
    node("text", {x: x.toFixed(1), y: cy + 20, "text-anchor": "middle", class: "gauge-label"}).textContent = label;
  });
  const hasScore = Number.isFinite(score);
  const value = hasScore ? Math.max(0, Math.min(100, score)) : 0;
  const fill = node("path", {d: arcPath, class: "gauge-fill", fill: "none", stroke: "url(#gauge-heat)",
                             "stroke-width": 14, "stroke-linecap": "round", pathLength: 100,
                             "stroke-dasharray": "100 200", "stroke-dashoffset": 100});
  const needle = node("g", {class: "gauge-needle"});
  needle.style.transformOrigin = cx + "px " + cy + "px";
  needle.style.transform = "rotate(-90deg)";
  node("path", {d: `M${cx - 4.5} ${cy} L${cx} ${cy - r + 24} L${cx + 4.5} ${cy} Z`, fill: "#141f5c"}, needle);
  node("circle", {cx, cy, r: 15, fill: "#eef0f7"});
  svg.append(needle);
  node("circle", {cx, cy, r: 9, fill: "#141f5c"});
  node("circle", {cx, cy, r: 3.2, fill: "#fff"});
  if (!hasScore) {
    fill.remove();
    needle.style.opacity = ".25";
    return;
  }
  // Значение выставляется кадром позже, чтобы дуга и стрелка «доехали» до него.
  requestAnimationFrame(() => requestAnimationFrame(() => {
    fill.style.strokeDashoffset = String(100 - value);
    needle.style.transform = `rotate(${(value - 50) * 1.8}deg)`;
  }));
}
