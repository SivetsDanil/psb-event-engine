"use strict";

const registryAmounts = {current: "Убыток по сценарию", potential: "Доход банка по сценарию"};
const names = {
  current: {title: "Текущие клиенты", order: "Сначала наибольший ожидаемый убыток банка за 12 месяцев",
            risk: "Риск банкротства", amount: "Прогноз убытка", action: "Рекомендуемая мера"},
  potential: {title: "Возможные клиенты", order: "Сначала наибольший доход за 12 месяцев при заключении учебной сделки",
              risk: "Риск инвестирования", amount: "Доход от продукта", action: "Рекомендуемый продукт"}
};
let activeRequest = 0, searchTimer = null;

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
    action: segment === "potential" ? "Продукт для обсуждения" : labels.action,
    scenario: "Продукт сценария"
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
    cell.textContent = segment === "potential" ? "Нет оценки" : "—";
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

function companyRow(row, labels, state, product) {
  const {segment, source} = state;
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
  const params = new URLSearchParams(stateUrl(state));
  params.set("inn", row.inn);
  const scenarioCode = registry ? product : row.calculation?.product_code;
  if (scenarioCode) params.set("product", scenarioCode);
  name.href = "/company?" + params;
  const heading = element("strong");
  heading.append(name);
  company.append(heading);
  if (row.synthetic) company.append(element("span", "sub", "Синтетика"));
  // Реквизиты не дублируем строкой под названием: они в подсказке и в карточке компании.
  company.title = registry ? [fullName, "ИНН " + row.inn, row.region, row.okved && "ОКВЭД " + row.okved].filter(Boolean).join("\n")
    : [fullName, row.activity].filter(Boolean).join("\n");
  appendRisk(newCell(tr, labels.risk, "risk-cell"), row, registry, {compact: true});
  appendAmount(newCell(tr, labels.amount, "amount"), row, segment, registry);
  const action = newCell(tr, labels.action, "action");
  if (segment === "potential") {
    const advice = row.product_advice;
    const reason = advice?.reasons?.join(" ");
    if (reason) action.title = reason;
    if (registry && product && product !== "auto") {
      // Сумма посчитана по выбранному продукту, поэтому он и есть тема строки; метка сверяет его с подбором.
      const match = advice?.product_code === product;
      action.textContent = row.scenario_product;
      action.append(element("span", "fit " + (match ? "match" : "other"),
        match ? "совпадает с подбором" : "подбор: " + (advice?.product_name || "уточнить потребность")));
    } else {
      action.textContent = advice?.product_name || "Уточнить потребность";
      if (advice?.uncertainty_label) action.append(element("span", "sub", advice.uncertainty_label));
    }
  } else {
    action.textContent = row.recommendation || "Ожидаем оценки";
  }
  appendActivity(newCell(tr, labels.activity, "trend-cell"), row, registry);
  return tr;
}

function readState() {
  const params = new URLSearchParams(location.search);
  return {source: params.get("source") === "demo" ? "demo" : "registry",
          segment: params.get("segment") === "current" ? "current" : "potential",
          product: params.get("product") || "", q: params.get("q") || "", hasNews: params.get("has_news") === "1",
          sort: params.get("sort") === "risk" ? "risk" : "amount", order: params.get("order") === "asc" ? "asc" : "desc"};
}

function stateUrl(state) {
  const params = new URLSearchParams({source: state.source, segment: state.segment});
  if (state.source === "demo") return "?" + params;
  if (state.segment === "potential" && state.product) params.set("product", state.product);
  if (state.q) params.set("q", state.q);
  if (state.hasNews) params.set("has_news", "1");
  if (state.sort !== "amount") params.set("sort", state.sort);
  if (state.order !== "desc") params.set("order", state.order);
  return "?" + params;
}

function showSort(state) {
  document.querySelector(".portfolio-table").dataset.sort = state.source === "demo" ? "amount" : state.sort;
  document.querySelectorAll(".sort-btn").forEach((button) => {
    const demo = state.source === "demo";
    const active = button.dataset.sort === (demo ? "amount" : state.sort);
    button.disabled = demo;
    button.closest("th").setAttribute("aria-sort", active ? (demo || state.order === "desc" ? "descending" : "ascending") : "none");
    button.querySelector(".sort-mark").textContent = active ? (demo || state.order === "desc" ? "↓" : "↑") : "↕";
    button.classList.toggle("active", active);
  });
}

function go(state, replace = false) {
  clearTimeout(searchTimer);
  const url = stateUrl(state);
  if (url !== location.search) history[replace ? "replaceState" : "pushState"](null, "", url);
  showSegment();
}

async function showSegment() {
  const state = readState();
  const {segment, source, product} = state;
  const registry = source === "registry";
  const scenario = registry && segment === "potential";
  byId("search-wrap").hidden = !registry;
  byId("has-news").checked = registry && state.hasNews;
  if (byId("search").value !== state.q) byId("search").value = state.q;
  showSort(state);
  const labels = balanceLabels(segment, registry);
  const requestId = ++activeRequest;
  byId("source").value = source;
  byId("scenario").hidden = !scenario;
  byId("product").disabled = true;
  document.querySelectorAll("nav a").forEach(link => {
    link.href = stateUrl({...state, segment: link.dataset.segment, q: ""});
    if (link.dataset.segment === segment) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  });
  byId("scope").textContent = registry ? "Кому предложить продукт и у кого растёт риск" : "Гражданские беспилотные системы · учебные данные";
  byId("caption").textContent = labels.title;
  byId("trend-head").textContent = labels.activity;
  byId("risk-label").textContent = labels.risk;
  byId("amount-label").textContent = labels.amount;
  byId("action-head").textContent = labels.action;
  byId("order").textContent = registry ? (scenario ?
    "Доход за первый год при заключении сделки. Продукт для обсуждения подбирается по данным каждой компании." :
    "Сценарный убыток банка за 12 месяцев. Четверть ИНН условно отнесена к текущим клиентам.") : labels.order;
  byId("note").textContent = registry ?
    "Для индекса запас прибыли сравнивается с месячными расходами, убыток и налоговый долг — с месячным доходом. " +
    "Срок в реестре МСП входит в оценку как нижняя граница возраста компании. " +
    "Подтверждённые новости за год могут сдвинуть индекс максимум на 24 п. п. в каждую сторону. Покрытие показывает долю известных весов реестра. " +
    "Для двух лет показано изменение маржи по отчётным доходам в процентных пунктах, а при нулевом доходе — изменение финансового результата в рублях. По одному отчёту показана маржа за год." :
    "Динамика оборота — к предыдущим 12 месяцам. Риск — учебная оценка от 0 до 100 баллов.";
  byId("rows").replaceChildren();
  byId("count").textContent = "";
  byId("scenario-note").hidden = true;
  document.querySelector(".table-wrap").hidden = false;
  byId("date").textContent = "—";
  const message = byId("message");
  message.hidden = false;
  message.textContent = "Загрузка портфеля…";
  try {
    const query = new URLSearchParams({source});
    if (scenario && product) query.set("product", product);
    if (registry) {
      if (state.q) query.set("q", state.q);
      if (state.hasNews) query.set("has_news", "1");
      query.set("sort", state.sort);
      query.set("order", state.order);
    }
    const response = await fetch("/api/portfolio/" + segment + "?" + query, {cache: "no-store"});
    if (!response.ok) throw new Error(String(response.status));
    const data = await response.json();
    if (requestId !== activeRequest) return;
    let noEstimate = false;
    if (scenario) {
      byId("product").replaceChildren(new Option("По данным компании", "auto"),
        ...data.products.map(p => new Option(p.name, p.code)));
      byId("product").value = data.product_code;
      byId("product").disabled = data.available === false;
      const manual = data.products.find(p => p.code === data.product_code);
      byId("action-head").textContent = manual ? labels.scenario : labels.action;
      if (manual) {
        byId("order").textContent = "Доход банка за первый год, если компания возьмёт «" + manual.name +
          "». Метка под продуктом показывает, предлагает ли его подбор по данным компании.";
        noEstimate = !data.with_estimate;
        showScenarioNote(manual, data, state, noEstimate);
      }
    }
    const scenarioCode = registry && scenario ? data.product_code : null;
    if (data.period_end) byId("date").textContent = data.period_end.split("-").reverse().join(".");
    if (noEstimate && !state.hasNews) {
      document.querySelector(".table-wrap").hidden = true;
      message.hidden = true;
      return;
    }
    byId("rows").replaceChildren(...data.rows.map(row => companyRow(row, labels, state, scenarioCode)));
    if (data.available !== false && registry && (state.q || state.hasNews)) {
      byId("count").textContent = "Найдено " + rub.format(data.matched) +
        (data.matched > data.rows.length ? ", показаны первые " + data.rows.length : "");
    }
    message.hidden = data.rows.length > 0;
    if (registry && data.available === false) {
      message.textContent = "Файл реестра data/drones.db отсутствует. ";
      const demoLink = element("a", "", "Посмотреть учебный пример");
      demoLink.href = stateUrl({...state, source: "demo"});
      message.append(demoLink);
    } else if (registry && state.hasNews) {
      message.textContent = state.q ? "По запросу нет компаний с новостями." : "В этой группе пока нет компаний с новостями.";
    } else {
      message.textContent = registry && state.q ? "По запросу не найдено компаний." : "В этой группе пока нет компаний.";
    }
  } catch (error) {
    if (requestId === activeRequest) message.textContent = "Не удалось загрузить портфель. Проверьте сервер и обновите страницу.";
  }
}

function showScenarioNote(product, data, state, empty) {
  // Выбор продукта — не фильтр, а расчёт «что если» для всех компаний с отчётностью. Говорим это прямо над списком.
  const note = byId("scenario-note");
  const back = element("button", "link-btn", "Показать подбор по данным компании");
  back.type = "button";
  back.addEventListener("click", () => go({...state, product: "auto"}));
  if (empty) {
    // Для части продуктов в реестре нет объёма операций: вместо сотни строк «Нет оценки» объясняем и предлагаем вернуться.
    note.replaceChildren("По сценарию «" + product.name + "» доход пока не рассчитать: в отчётности нет объёма таких операций. ", back);
  } else {
    const matched = data.rows.filter((row) => row.product_advice?.product_code === product.code).length;
    const fit = matched
      ? "Совпадение с подбором по данным компании — " + matched + " из " + data.rows.length + " в списке. "
      : "Подбор по данным компании не предлагает этот продукт никому из списка, поэтому суммы — оценка потенциала, а не повод для звонка. ";
    note.replaceChildren(element("strong", "", "Расчёт «что если». "),
      "Сумма — доход банка, если компания возьмёт «" + product.name + "» в объёме, рассчитанном по её отчётности. " + fit, back);
  }
  note.classList.toggle("info", !empty);
  note.hidden = false;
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
byId("source").addEventListener("change", (event) => {
  go({segment: readState().segment, source: event.target.value, q: "", product: "", sort: "amount", order: "desc"});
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
byId("has-news").addEventListener("change", (event) => {
  go({...readState(), q: byId("search").value.trim(), hasNews: event.target.checked});
});
window.addEventListener("popstate", () => {
  clearTimeout(searchTimer);
  showSegment();
});
showSegment();
