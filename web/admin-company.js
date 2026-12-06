"use strict";

const query = new URLSearchParams(location.search);
const source = query.get("source");
const segment = query.get("segment");
const registry = source === "registry";
const percentValue = value => percent.format(value) + "\u00A0%";
const years = new Intl.NumberFormat("ru-RU", {style: "unit", unit: "year", unitDisplay: "long"});
const months = new Intl.NumberFormat("ru-RU", {style: "unit", unit: "month", unitDisplay: "long"});
const stepNumber = new Intl.NumberFormat("ru-RU", {maximumFractionDigits: 4});
const incomeStepFormats = {rub: money, percent: percentValue, months: months.format, number: stepNumber.format};

function registryTenure(evidence) {
  if (!evidence?.registry_date) return null;
  const age = evidence.registry_age_months;
  if (!Number.isInteger(age) || age < 0) return "В реестре МСП с " + evidence.registry_date;
  const duration = [age >= 12 && years.format(Math.floor(age / 12)),
    age % 12 > 0 && months.format(age % 12)].filter(Boolean).join(" ");
  return "В реестре МСП " + (duration || "менее месяца") + " (с " + evidence.registry_date + ")";
}

function fact(list, label, value, total = false) {
  const pair = element("div", total ? "fact-total" : "");
  pair.append(element("dt", "", label), element("dd", "", value));
  list.append(pair);
}

function showDrivers(target, drivers, risk) {
  if (!drivers || !drivers.length) {
    target.append(element("p", "detail-note", risk ?
      "Для выделения факторов недостаточно наблюдений." : "Данные о признаках подбора отсутствуют."));
    return;
  }
  const ranked = [...drivers].sort((a, b) => Math.abs(b.contribution) - Math.abs(a.contribution));
  const maximum = Math.abs(ranked[0].contribution);
  const tied = ranked.filter(driver => Math.abs(driver.contribution) === maximum).length > 1;
  const list = element("ol", "drivers");
  for (const driver of ranked.slice(0, 3)) {
    const item = element("li");
    const heading = element("div", "driver-heading");
    heading.append(element("strong", "", driver.label));
    const direction = driver.contribution > 0 ? (risk ? "Повышает риск" : "Повышает соответствие") :
      driver.contribution < 0 ? (risk ? "Снижает риск" : "Снижает соответствие") : "Без влияния";
    const effect = element("span", "driver-points", factorPoints.format(driver.contribution) + (risk && registry ? " п. п." : " п."));
    effect.title = direction;
    heading.append(effect);
    item.append(heading);
    const top = maximum > 0 && Math.abs(driver.contribution) === maximum;
    const rank = top ? (tied ? "Один из ведущих · " : "Ведущий фактор · ") : "";
    item.append(element("span", "driver-direction", rank + direction));
    if (driver.evidence) item.append(element("p", "", driver.evidence));
    list.append(item);
  }
  target.append(list);
}

function showIncome(row, automatic) {
  // Наверху — продукт, итоговая сумма и короткий вывод; шаги расчёта раскрываются по «Подробнее о расчёте».
  const offer = row.income_scenario;
  const facts = byId("income-facts");
  if (registry) byId("income-title").textContent = "Доход банка за 12 месяцев при заключении сделки";
  byId("scenario-name").textContent = offer?.product_name || "Продукт пока не определён";
  const advice = row.product_advice;
  const calc = offer?.calculation && Number.isFinite(offer.amount_rub) ? offer.calculation : null;
  const reasons = (automatic && advice?.reasons) || [];
  if (automatic && advice?.uncertainty_label) {
    const short = [advice.uncertainty_label + ".", ...(calc ? [] : reasons), advice.next_check];
    byId("product-origin").textContent = short.filter(Boolean).join(" ");
  } else {
    byId("product-origin").textContent = automatic ? "Подбор по данным компании." : "Продукт выбран для расчёта сценария.";
  }
  if (calc) {
    byId("income-amount").textContent = money(offer.amount_rub);
    byId("income-total").hidden = false;
    if (reasons.length) {
      byId("income-reasons").textContent = reasons.join(" ");
      byId("income-reasons").hidden = false;
    }
    for (const step of calc.steps || []) {
      const format = incomeStepFormats[step.unit] || stepNumber.format;
      fact(facts, step.label, Number.isFinite(step.value) ? format(step.value) : "Нет данных");
    }
    fact(facts, calc.volume_label || "Объём продукта", money(calc.volume_rub));
    fact(facts, calc.rate_label || "Ставка дохода банка", percentValue(calc.bank_rate * 100));
    fact(facts, "Объём продукта × ставка", money(offer.amount_rub), true);
    if (offer.note) {
      byId("income-method").textContent = offer.note;
      byId("income-method").hidden = false;
    }
    byId("income-more").hidden = false;
  } else {
    byId("income-note").textContent = offer?.note || "Недостаточно данных для расчёта дохода банка.";
    byId("income-note").hidden = false;
  }
  if (row.product_drivers?.length) {
    byId("product-explanation").hidden = false;
    showDrivers(byId("product-drivers"), row.product_drivers, false);
    byId("product-drivers").append(element("p", "detail-note", "Вклады указаны в пунктах соответствия продукта на шкале от −100 до +100."));
  }
}

function showLoss(row) {
  byId("loss-panel").hidden = false;
  const calc = row.calculation;
  const facts = byId("loss-facts");
  if (Number.isFinite(row.amount_rub) && calc) {
    fact(facts, registry ? "Условная задолженность" : "Задолженность банку", money(calc.exposure_rub));
    fact(facts, "Множитель риска", percentValue(row.risk_score));
    fact(facts, "Доля потерь", percentValue(calc.loss_share * 100));
    fact(facts, "Сценарный убыток за 12 месяцев", money(row.amount_rub), true);
  } else {
    facts.after(element("p", "detail-note", "Недостаточно данных для расчёта убытка."));
  }
  byId("recommendation").textContent = row.recommendation || "Ожидаем оценки";
}

function showCompany(data) {
  const row = data.company;
  byId("company-name").textContent = row.name;
  document.title = row.name + " · ПСБ";
  const group = segment === "current" ? "Текущие клиенты" : "Возможные клиенты";
  byId("detail-scope").textContent = (registry ? "Реестр команды · " : "Учебный портфель · ") + group +
    (registry ? " (сценарий)" : "");
  byId("company-info").textContent = [row.synthetic && "Синтетика", "ИНН " + row.inn, row.activity, row.region,
    row.okved && "ОКВЭД " + row.okved, registryTenure(row.risk_evidence),
    data.period_end && "Срез " + data.period_end.split("-").reverse().join(".")]
    .filter(Boolean).join(" · ");
  if (!registry) byId("risk-title").textContent = segment === "current" ? "Риск банкротства" : "Риск инвестирования";
  appendRisk(byId("detail-risk"), row, registry);
  showDrivers(byId("risk-drivers"), row.risk_drivers, true);
  byId("risk-baseline").textContent = registry ?
    "Вклады указаны в процентных пунктах индекса. Запас прибыли и долговая нагрузка сопоставляются с месячным ориентиром. " +
    "Срок в реестре МСП входит в оценку как нижняя граница возраста компании." :
    "Вклад каждой новости измеряется в пунктах относительно нейтральной оценки 50 из 100.";
  if (registry && row.risk_factors?.news_impact !== undefined) {
    byId("risk-baseline").textContent = "По реестру " + percentValue(row.risk_base_score) + ". Новости " +
      factorPoints.format(row.risk_news_delta_pp) + " п. п. на " + row.news.as_of.split("-").reverse().join(".") + ".";
  }
  showIncome(row, !registry || data.product_code === "auto");
  if (segment === "current") showLoss(row);
  byId("detail").hidden = false;
  byId("detail-status").hidden = true;
}

async function loadCompany() {
  const back = new URLSearchParams();
  if (source) back.set("source", source);
  if (segment) back.set("segment", segment);
  if (registry && query.get("product")) back.set("product", query.get("product"));
  byId("back-link").href = "/admin?" + back;
  const manager = new URLSearchParams({segment: segment || "potential", inn: query.get("inn") || ""});
  if (query.get("product")) manager.set("product", query.get("product"));
  byId("manager-link").href = "/company?" + manager;
  byId("manager-link").hidden = !registry;
  try {
    const response = await fetch("/api/company?" + query, {cache: "no-store"});
    if (response.status === 404) {
      byId("detail-status").textContent = "Компания не найдена в указанной группе.";
      return;
    }
    if (!response.ok) throw new Error(String(response.status));
    showCompany(await response.json());
  } catch (error) {
    byId("detail-status").textContent = "Не удалось открыть карточку. Проверьте ссылку и обновите страницу.";
  }
}

loadCompany();
