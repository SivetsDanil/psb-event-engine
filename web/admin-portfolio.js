"use strict";

const registryAmounts = {current: "Убыток по сценарию", potential: "Доход банка по сценарию"};
const names = {
  current: {title: "Текущие клиенты", order: "Сначала наибольший ожидаемый убыток банка за 12 месяцев",
            risk: "Риск банкротства", amount: "Прогноз убытка", action: "Рекомендуемая мера"},
  potential: {title: "Возможные клиенты", order: "Сначала наибольший ожидаемый доход банка за 12 месяцев",
              risk: "Риск инвестирования", amount: "Доход от продукта", action: "Рекомендуемый продукт"}
};
let activeRequest = 0;

function appendProductIncome(cell, calc) {
  const rate = percent.format(calc.bank_rate * 100) + " %";
  const share = Number.isFinite(calc.turnover_share) ? " (" + percent.format(calc.turnover_share * 100) + " % от годовой базы)" : "";
  cell.title = calc.volume_label + " " + money(calc.volume_rub) + share + ". " +
    (calc.rate_label || "Ставка дохода банка") + " — " + rate + ".";
}

function balanceLabels(segment, registry) {
  const labels = names[segment];
  return {
    ...labels,
    activity: registry ? "Динамика доходов и расходов" : "Динамика оборота",
    risk: registry ? registryRiskLabel : labels.risk,
    amount: registry ? registryAmounts[segment] : labels.amount,
    action: registry && segment === "potential" ? "Продукт сценария" : labels.action
  };
}

function newCell(tr, label, className = "") {
  const cell = tr.insertCell();
  if (label) cell.dataset.label = label;
  if (className) cell.className = className;
  return cell;
}

function appendAmount(cell, row, segment, registry) {
  if (row.amount_rub === null) {
    cell.textContent = "—";
    return;
  }
  cell.append(element("strong", "", money(row.amount_rub)));
  const calc = row.calculation;
  if (segment === "potential") {
    appendProductIncome(cell, calc);
    return;
  }
  cell.title = "Задолженность " + money(calc.exposure_rub) + " × " +
    percent.format(row.risk_score) + " % × " + percent.format(calc.loss_share * 100) + " %";
  if (registry && Number.isFinite(calc.exposure_rub)) cell.title = "Условная задолженность " + money(calc.exposure_rub) + ". " + cell.title;
}

function companyRow(row, labels, segment, source, product) {
  const tr = element("tr");
  const registry = source === "registry";
  const company = newCell(tr, "", "company-cell");
  const fullName = row.name || "Название отсутствует";
  const name = element("a", "company-link", fullName
    .replace(/^ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ\s+/iu, "ООО ")
    .replace(/^АКЦИОНЕРНОЕ ОБЩЕСТВО\s+/iu, "АО "));
  if (name.textContent !== fullName) {
    name.title = fullName;
    name.setAttribute("aria-label", fullName);
  }
  const params = new URLSearchParams({source, segment, inn: row.inn});
  const scenarioCode = registry ? product : row.calculation?.product_code;
  if (scenarioCode) params.set("product", scenarioCode);
  name.href = "/admin/company?" + params;
  const heading = element("strong");
  heading.append(name);
  company.append(heading);
  if (row.synthetic) company.append(element("span", "sub", "Синтетика"));
  // Как в списке менеджера: реквизиты и расчёты — в подсказках, динамика — у правого края.
  company.title = registry ? [fullName, "ИНН " + row.inn, row.region, row.okved && "ОКВЭД " + row.okved].filter(Boolean).join("\n")
    : [fullName, row.activity].filter(Boolean).join("\n");
  appendRisk(newCell(tr, labels.risk, "risk-cell"), row, registry, {compact: true});
  appendAmount(newCell(tr, labels.amount, "amount"), row, segment, registry);
  const action = newCell(tr, labels.action, "action");
  action.textContent = segment === "current" ? row.recommendation || "Ожидаем оценки" :
    row.scenario_product || row.product_advice?.product_name || "Уточнить потребность";
  const advice = row.product_advice;
  if (segment === "potential" && advice?.reasons?.length) action.title = advice.reasons.join(" ");
  if (segment === "potential" && registry && product && product !== "auto") {
    const match = advice?.product_code === product;
    action.append(element("span", "fit " + (match ? "match" : "other"),
      match ? "совпадает с подбором" : "подбор: " + (advice?.product_name || "уточнить потребность")));
  } else if (segment === "potential" && advice?.uncertainty_label) {
    action.append(element("span", "sub", advice.uncertainty_label));
  }
  appendActivity(newCell(tr, labels.activity, "trend-cell"), row, registry);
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
  const labels = balanceLabels(segment, registry);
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
  byId("list-title").textContent = "Топ-100 · " + (segment === "current" ? "прогноз убытка" : "доход от продукта");
  byId("caption").textContent = labels.title;
  byId("trend-head").textContent = labels.activity;
  byId("risk-head").textContent = labels.risk;
  byId("amount-head").textContent = labels.amount + " ↓";
  byId("action-head").textContent = labels.action;
  byId("order").textContent = registry ?
    "Сначала наибольший " + (scenario ? "расчётный доход" : "сценарный убыток") +
    " банка за 12 месяцев. Четверть ИНН условно отнесена к текущим клиентам." : labels.order;
  byId("note").textContent = registry ?
    "Для индекса запас прибыли сравнивается с месячными расходами, убыток и налоговый долг — с месячным доходом. " +
    "Срок в реестре МСП входит в оценку как нижняя граница возраста компании. " +
    "Подтверждённые новости за год могут сдвинуть индекс максимум на 24 п. п. в каждую сторону. Покрытие показывает долю известных весов реестра. " +
    "Для двух лет показано изменение маржи по отчётным доходам в процентных пунктах, а при нулевом доходе — изменение финансового результата в рублях. По одному отчёту показана маржа за год." :
    "Динамика оборота — к предыдущим 12 месяцам. Риск — учебная оценка от 0 до 100 баллов.";
  byId("rows").replaceChildren();
  byId("scenario-note").hidden = true;
  document.querySelector(".table-wrap").hidden = false;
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
      byId("product").replaceChildren(new Option("По данным компании", "auto"),
        ...data.products.map(p => new Option(p.name, p.code)));
      byId("product").value = data.product_code;
      byId("product").disabled = data.available === false;
    }
    const scenarioCode = scenario ? data.product_code : null;
    if (data.period_end) byId("date").textContent = data.period_end.split("-").reverse().join(".");
    const manual = scenario && data.products.find(p => p.code === data.product_code);
    if (manual && !data.with_estimate) {
      const back = element("a", "link-btn", "Показать подбор по данным компании");
      back.href = pageUrl("potential", "registry", "auto");
      byId("scenario-note").replaceChildren("По сценарию «" + manual.name +
        "» доход пока не рассчитать: в отчётности нет объёма таких операций. ", back);
      byId("scenario-note").hidden = false;
      document.querySelector(".table-wrap").hidden = true;
      return;
    }
    byId("rows").replaceChildren(...data.rows.map(row => companyRow(row, labels, segment, source, scenarioCode)));
    if (data.available !== false) {
      byId("count").textContent = "Показано " + data.rows.length + " из " + rub.format(data.total) +
        (registry ? " · с отчётностью " + rub.format(data.with_report) : "");
    }
    if (data.period_end) byId("date").textContent = data.period_end.split("-").reverse().join(".");
    message.hidden = data.rows.length > 0;
    if (registry && data.available === false) {
      message.textContent = "Файл реестра data/drones.db отсутствует. ";
      const demoLink = element("a", "", "Посмотреть учебный пример");
      demoLink.href = pageUrl(segment, "demo");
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

byId("rows").addEventListener("click", event => {
  if (event.target.closest("a") || window.getSelection()?.toString()) return;
  const link = event.target.closest("tr")?.querySelector(".company-link");
  if (!link) return;
  if (event.ctrlKey || event.metaKey || event.shiftKey) window.open(link.href, "_blank", "noopener");
  else location.assign(link.href);
});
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
