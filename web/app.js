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

function appendProductIncome(cell, calc) {
  const rate = percent.format(calc.bank_rate * 100) + " %";
  cell.title = calc.volume_label + " " + money(calc.volume_rub) + " (" +
    percent.format(calc.turnover_share * 100) + " % от годовой базы). Доход банка " + rate + " от объёма.";
  cell.append(element("span", "sub", money(calc.volume_rub) + " × " + rate));
}

function registryRow(row) {
  const tr = element("tr");
  const reported = tr.insertCell();
  reported.dataset.label = "Доход по отчётности";
  if (row.reported_income_rub === null) {
    reported.textContent = "Нет суммы за период";
  } else {
    reported.append(element("strong", "", money(row.reported_income_rub)),
                    element("span", "sub", "На " + row.report_date));
  }
  const company = tr.insertCell();
  company.append(element("strong", "", row.name), element("span", "sub", "ИНН " + row.inn),
                 element("span", "sub", [row.region, row.okved && "ОКВЭД " + row.okved].filter(Boolean).join(" · ")));
  const risk = tr.insertCell();
  risk.dataset.label = names.potential.risk;
  risk.className = "unscored";
  risk.textContent = "Нет оценки";
  const amount = tr.insertCell();
  amount.className = "amount";
  amount.dataset.label = "Доход банка по сценарию";
  if (row.amount_rub === null) amount.textContent = "—";
  else {
    amount.append(element("strong", "", money(row.amount_rub)));
    appendProductIncome(amount, row.calculation);
  }
  const product = tr.insertCell();
  product.className = "action";
  product.dataset.label = "Продукт сценария";
  product.textContent = row.scenario_product;
  return tr;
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
    appendProductIncome(amount, calc);
  } else {
    amount.title = "Задолженность " + money(calc.exposure_rub) + " × " + row.risk_score +
      "/100 × " + percent.format(calc.loss_share * 100) + " %";
  }
  action.textContent = row.recommendation;
  return tr;
}

function pageUrl(segment, source, product) {
  const params = new URLSearchParams({segment, source});
  if (source === "registry" && product) params.set("product", product);
  return "?" + params.toString();
}

async function showSegment() {
  const params = new URLSearchParams(location.search);
  const segment = params.get("segment") === "current" ? "current" : "potential";
  const source = params.get("source") === "demo" ? "demo" : "registry";
  const registry = source === "registry";
  const scenario = registry && segment === "potential";
  const product = params.get("product");
  const labels = names[segment];
  const requestId = ++activeRequest;
  byId("source").value = source;
  byId("scenario").hidden = !scenario;
  byId("product").disabled = true;
  document.querySelectorAll("nav a").forEach(link => {
    link.href = pageUrl(link.dataset.segment, source, product);
    if (link.dataset.segment === segment) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  });
  byId("scope").textContent = registry ? "Компании из реестра МСП" : "Гражданские беспилотные системы · учебные данные";
  byId("list-title").textContent = registry && !scenario ? "Текущие клиенты ПСБ" :
    "Топ-100 · " + (segment === "current" ? "прогноз убытка" : "доход от продукта");
  byId("caption").textContent = labels.title;
  byId("trend-head").textContent = scenario ? "Доход по отчётности" : "Динамика оборота";
  byId("risk-head").textContent = labels.risk;
  byId("amount-head").textContent = (scenario ? "Доход банка по сценарию" : labels.amount) + " ↓";
  byId("action-head").textContent = scenario ? "Продукт сценария" : labels.action;
  byId("order").textContent = scenario ? "Сначала наибольший расчётный доход банка за 12 месяцев. Статус клиента ПСБ требует сверки." :
    registry ? "" : labels.order;
  byId("note").textContent = scenario ?
    "Сценарий использует доход по отчётности как оценку оборота. Ставки и доли учебные. Для динамики нужен второй период, для персонального подбора продукта — оценки новостей." :
    registry ? "" : "Динамика оборота — к предыдущим 12 месяцам. Риск — учебная оценка от 0 до 100 баллов.";
  byId("rows").replaceChildren();
  byId("count").textContent = "";
  byId("date").textContent = "—";
  const message = byId("message");
  message.hidden = false;
  message.textContent = "Загрузка портфеля…";
  try {
    const query = new URLSearchParams({source});
    if (scenario && product) query.set("product", product);
    const response = await fetch("/api/portfolio/" + segment + "?" + query, {cache: "no-store"});
    if (!response.ok) throw new Error(String(response.status));
    const data = await response.json();
    if (requestId !== activeRequest) return;
    if (scenario) {
      byId("product").replaceChildren(...data.products.map(p => new Option(p.name, p.code)));
      byId("product").value = data.product_code;
      byId("product").disabled = false;
    }
    byId("rows").replaceChildren(...data.rows.map(row => registry ? registryRow(row) : companyRow(row, segment)));
    if (!registry || scenario) {
      byId("count").textContent = "Показано " + data.rows.length + " из " + rub.format(data.total) +
        (scenario ? " · с отчётностью " + rub.format(data.with_report) : "");
    }
    if (data.period_end) byId("date").textContent = data.period_end.split("-").reverse().join(".");
    message.hidden = data.rows.length > 0;
    if (registry && !scenario) {
      message.textContent = "В реестре нет списка клиентов ПСБ и их задолженности перед банком. ";
      const demoLink = element("a", "", "Посмотреть учебный пример");
      demoLink.href = pageUrl("current", "demo");
      message.append(demoLink);
    } else {
      message.textContent = "В этой группе пока нет компаний.";
    }
  } catch (error) {
    if (requestId === activeRequest) message.textContent = "Не удалось загрузить портфель. Проверьте сервер и обновите страницу.";
  }
}

function navigate(url) {
  if (new URL(url, location.href).href !== location.href) history.pushState(null, "", url);
  showSegment();
}

document.querySelector("nav").addEventListener("click", event => {
  const link = event.target.closest("a[data-segment]");
  if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  navigate(link.href);
});
byId("source").addEventListener("change", event => {
  const segment = document.querySelector("nav [aria-current]").dataset.segment;
  navigate(pageUrl(segment, event.target.value));
});
byId("product").addEventListener("change", event => navigate(pageUrl("potential", "registry", event.target.value)));
window.addEventListener("popstate", showSegment);
showSegment();
