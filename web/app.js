"use strict";
// Список компаний менеджера: прежняя таблица реестра, поиск и выбор продукта.

const LABELS = {
  potential: {caption: "Возможные клиенты", amount: "Доход банка по сценарию", action: "Продукт сценария"},
  current: {caption: "Текущие клиенты", amount: "Убыток по сценарию", action: "Рекомендуемая мера"},
};
let activeRequest = 0, searchTimer = null;

function readState() {
  const params = new URLSearchParams(location.search);
  return {segment: params.get("segment") === "current" ? "current" : "potential",
          product: params.get("product") || "", q: params.get("q") || "",
          sort: params.get("sort") === "risk" ? "risk" : "amount", order: params.get("order") === "asc" ? "asc" : "desc"};
}

function stateUrl(state) {
  const params = new URLSearchParams({segment: state.segment});
  if (state.segment === "potential" && state.product) params.set("product", state.product);
  if (state.q) params.set("q", state.q);
  if (state.sort !== "amount") params.set("sort", state.sort);
  if (state.order !== "desc") params.set("order", state.order);
  return "?" + params;
}

function showSort(state) {
  document.querySelectorAll(".sort-btn").forEach((button) => {
    const active = button.dataset.sort === state.sort;
    button.closest("th").setAttribute("aria-sort", active ? (state.order === "desc" ? "descending" : "ascending") : "none");
    button.querySelector(".sort-mark").textContent = active ? (state.order === "desc" ? "↓" : "↑") : "↕";
    button.classList.toggle("active", active);
  });
}

function go(state, replace = false) {
  const url = stateUrl(state);
  if (url !== location.search) history[replace ? "replaceState" : "pushState"](null, "", url);
  load();
}

function newCell(tr, label, className = "") {
  const cell = tr.insertCell();
  if (label) cell.dataset.label = label;
  if (className) cell.className = className;
  return cell;
}

function appendAmount(cell, row, segment) {
  if (row.amount_rub === null) {
    cell.textContent = "—";
    return;
  }
  cell.append(element("strong", "", money(row.amount_rub)));
  const calc = row.calculation;
  if (segment === "potential") {
    const rate = percent.format(calc.bank_rate * 100) + " %";
    cell.title = calc.volume_label + " " + money(calc.volume_rub) + ". " + (calc.rate_label || "Ставка дохода банка") + " — " + rate + ".";
    cell.append(element("span", "sub", money(calc.volume_rub) + " × " + rate));
    return;
  }
  cell.title = "Задолженность " + money(calc.exposure_rub) + " × " + percent.format(row.risk_score) + " % × " +
    percent.format(calc.loss_share * 100) + " %";
  cell.append(element("span", "sub", "Условная задолженность " + money(calc.exposure_rub)));
}

function companyRow(row, state, product) {
  const labels = LABELS[state.segment];
  const tr = element("tr");
  appendActivity(newCell(tr, "Динамика доходов и расходов"), row, true);
  const company = newCell(tr);
  const fullName = row.name || "Название отсутствует";
  const name = element("a", "company-link", fullName
    .replace(/^ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ\s+/iu, "ООО ")
    .replace(/^АКЦИОНЕРНОЕ ОБЩЕСТВО\s+/iu, "АО "));
  if (name.textContent !== fullName) {
    name.title = fullName;
    name.setAttribute("aria-label", fullName);
  }
  const params = new URLSearchParams({segment: state.segment, inn: row.inn});
  if (product) params.set("product", product);
  name.href = "/company?" + params;
  const heading = element("strong");
  heading.append(name);
  company.append(heading, element("span", "sub", ["ИНН " + row.inn, row.region, row.okved && "ОКВЭД " + row.okved]
    .filter(Boolean).join(" · ")));
  appendRisk(newCell(tr, "Индекс риска"), row, true);
  appendAmount(newCell(tr, labels.amount, "amount"), row, state.segment);
  newCell(tr, labels.action, "action").textContent = row.scenario_product || row.recommendation || "—";
  return tr;
}

async function load() {
  const state = readState();
  const labels = LABELS[state.segment];
  const requestId = ++activeRequest;
  document.querySelectorAll("nav a[data-segment]").forEach((link) => {
    link.href = stateUrl({...state, segment: link.dataset.segment, q: ""});
    if (link.dataset.segment === state.segment) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  });
  byId("product-wrap").hidden = state.segment !== "potential";
  byId("caption").textContent = labels.caption;
  byId("amount-label").textContent = labels.amount;
  byId("action-head").textContent = labels.action;
  showSort(state);
  if (byId("search").value !== state.q) byId("search").value = state.q;
  const message = byId("message");
  message.hidden = false;
  message.textContent = "Загрузка портфеля…";
  byId("rows").replaceChildren();
  byId("count").textContent = "";

  const query = new URLSearchParams({source: "registry"});
  if (state.segment === "potential" && state.product) query.set("product", state.product);
  if (state.q) query.set("q", state.q);
  query.set("sort", state.sort);
  query.set("order", state.order);
  try {
    const response = await fetch("/api/portfolio/" + state.segment + "?" + query, {cache: "no-store"});
    if (!response.ok) throw new Error(String(response.status));
    const data = await response.json();
    if (requestId !== activeRequest) return;
    if (data.available === false) {
      message.textContent = "Файл реестра data/drones.db не найден.";
      return;
    }
    const product = state.segment === "potential" ? data.product_code : null;
    if (state.segment === "potential") {
      const select = byId("product");
      select.replaceChildren(...data.products.map((item) => new Option(item.name, item.code)));
      select.value = data.product_code;
      select.disabled = false;
    }
    byId("rows").replaceChildren(...data.rows.map((row) => companyRow(row, state, product)));
    byId("count").textContent = state.q
      ? "Найдено " + rub.format(data.matched) + (data.matched > data.rows.length ? ", показаны первые " + data.rows.length : "")
      : "Показано " + data.rows.length + " из " + rub.format(data.total);
    if (data.period_end) byId("date").textContent = data.period_end.split("-").reverse().join(".");
    message.hidden = data.rows.length > 0;
    message.textContent = "Компаний не найдено.";
  } catch (error) {
    if (requestId === activeRequest) message.textContent = "Не удалось загрузить портфель. Проверьте сервер и обновите страницу.";
  }
}

byId("rows").addEventListener("click", (event) => {
  if (event.target.closest("a") || window.getSelection()?.toString()) return;
  const link = event.target.closest("tr")?.querySelector(".company-link");
  if (!link) return;
  if (event.ctrlKey || event.metaKey || event.shiftKey) window.open(link.href, "_blank", "noopener");
  else location.assign(link.href);
});
document.querySelector("nav").addEventListener("click", (event) => {
  const link = event.target.closest("a[data-segment]");
  if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  go({...readState(), segment: link.dataset.segment, q: ""});
});
byId("product").addEventListener("change", (event) => go({...readState(), product: event.target.value}));
document.querySelectorAll(".sort-btn").forEach((button) => button.addEventListener("click", () => {
  const state = readState();
  // Повторный клик по той же колонке меняет направление, новая колонка начинается с наибольших значений.
  const order = state.sort === button.dataset.sort && state.order === "desc" ? "asc" : "desc";
  go({...state, sort: button.dataset.sort, order});
}));
byId("search").addEventListener("input", (event) => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => go({...readState(), q: event.target.value.trim()}, true), 300);
});
window.addEventListener("popstate", load);
load();
