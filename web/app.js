"use strict";

const byId = (id) => document.getElementById(id);
const rub = new Intl.NumberFormat("ru-RU", {maximumFractionDigits: 0});
const percent = new Intl.NumberFormat("ru-RU", {maximumFractionDigits: 2});
const money = (value) => rub.format(value) + " ₽";
const names = {
  current: {title: "Текущие клиенты", order: "Сначала наибольший ожидаемый убыток банка за 12 месяцев",
            risk: "Риск банкротства", amount: "Прогноз убытка", action: "Рекомендуемая мера"},
  potential: {title: "Возможные клиенты", order: "Сначала наибольший ожидаемый доход банка за 12 месяцев",
              risk: "Риск инвестирования", amount: "Доход от продукта", action: "Рекомендуемый продукт"}
};
let activeRequest = 0;

function element(tag, className, content) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (content !== undefined) node.textContent = content;
  return node;
}

function companyRow(row, segment) {
  const labels = names[segment];
  const tr = element("tr");
  const trendCell = tr.insertCell();
  const trend = element("span", "trend " + row.trend.direction);
  const arrows = {up: "↑", down: "↓", flat: "→"};
  const value = row.trend.percent;
  trend.append(element("span", "arrow", arrows[row.trend.direction]),
               document.createTextNode(value === null ? "Новый оборот" : percent.format(Math.abs(value)) + " %"));
  trend.title = "Оборот: " + money(row.previous_turnover_rub) + " → " + money(row.turnover_rub);
  trendCell.append(trend);
  const company = tr.insertCell();
  company.append(element("strong", "", row.name), element("span", "sub", row.activity));
  const risk = tr.insertCell();
  risk.dataset.label = labels.risk;
  const amount = tr.insertCell();
  amount.className = "amount";
  amount.dataset.label = labels.amount;
  const action = tr.insertCell();
  action.className = "action";
  action.dataset.label = labels.action;

  if (row.risk_score === null) {
    risk.textContent = "Оценка готовится";
    amount.textContent = "—";
    action.textContent = "Ожидаем оценки новостей";
    return tr;
  }
  const score = element("span", "risk", row.risk_score);
  score.append(element("small", "", "/ 100"));
  const band = row.risk_score >= 65 ? "high" : row.risk_score >= 40 ? "medium" : "low";
  const meter = element("div", "meter " + band);
  meter.setAttribute("aria-hidden", "true");
  const fill = element("i");
  fill.style.width = row.risk_score + "%";
  meter.append(fill);
  risk.append(score, meter);
  amount.append(element("strong", "", money(row.amount_rub)));
  const calc = row.calculation;
  if (segment === "potential") {
    const rate = percent.format(calc.bank_rate * 100) + " %";
    amount.title = calc.volume_label + ": " + money(calc.volume_rub) + " (" +
      percent.format(calc.turnover_share * 100) + " % оборота). Доход банка: " + rate + " от объёма.";
    amount.append(element("span", "sub", money(calc.volume_rub) + " × " + rate));
  } else {
    amount.title = "Задолженность " + money(calc.exposure_rub) + " × " + row.risk_score +
      "/100 × " + percent.format(calc.loss_share * 100) + " %";
  }
  action.textContent = row.recommendation;
  return tr;
}

async function showSegment() {
  const input = new URLSearchParams(location.search).get("segment");
  const segment = input === "potential" ? "potential" : "current";
  const labels = names[segment];
  const requestId = ++activeRequest;
  document.querySelectorAll("nav a").forEach(link => {
    if (link.dataset.segment === segment) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  });
  byId("list-title").textContent = "Топ-100 · " + (segment === "current" ? "прогноз убытка" : "доход от продукта");
  byId("caption").textContent = labels.title;
  byId("risk-head").textContent = labels.risk;
  byId("amount-head").textContent = labels.amount + " ↓";
  byId("action-head").textContent = labels.action;
  byId("order").textContent = labels.order;
  byId("rows").replaceChildren();
  byId("count").textContent = "";
  const message = byId("message");
  message.hidden = false;
  message.textContent = "Загрузка портфеля…";
  try {
    const response = await fetch("/api/portfolio/" + segment, {cache: "no-store"});
    if (!response.ok) throw new Error(String(response.status));
    const data = await response.json();
    if (requestId !== activeRequest) return;
    byId("rows").replaceChildren(...data.rows.map(row => companyRow(row, segment)));
    byId("count").textContent = "Показано " + data.rows.length + " из " + data.total;
    byId("date").textContent = data.period_end.split("-").reverse().join(".");
    message.hidden = data.rows.length > 0;
    message.textContent = "В этой группе пока нет компаний.";
  } catch (error) {
    if (requestId === activeRequest) message.textContent = "Не удалось загрузить портфель. Проверьте сервер и обновите страницу.";
  }
}

document.querySelector("nav").addEventListener("click", event => {
  const link = event.target.closest("a[data-segment]");
  if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  if (location.href !== link.href) history.pushState(null, "", link.href);
  showSegment();
});
window.addEventListener("popstate", showSegment);
showSegment();
