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

function showDealForm(data) {
  const field = byId("deal-product");
  field.replaceChildren(new Option("По данным компании", "auto"),
    ...data.products.map(p => new Option(p.name, p.code)));
  field.value = data.product_code;
  byId("deal-inn").value = data.company.inn;
  byId("deal-segment").value = segment;
  function showVolume() {
    const label = data.products.find(p => p.code === field.value)?.operation_label;
    byId("volume-field").hidden = !label;
    byId("volume-label").textContent = label ? label + ", ₽" : "";
    byId("deal-volume").disabled = !label;
  }
  showVolume();
  byId("deal-volume").value = query.get("operation_volume") || "";
  field.addEventListener("change", () => {
    byId("deal-volume").value = "";
    showVolume();
  });
  byId("deal-form").hidden = false;
}

function showIncome(data) {
  const row = data.company;
  const offer = row.income_scenario;
  const advice = row.product_advice;
  byId("advice-name").textContent = advice?.product_name || "Уточнить потребность";
  for (const reason of advice?.reasons || []) {
    byId("advice-reasons").append(element("li", "", reason));
  }
  byId("advice-next").textContent = advice?.next_check || "";
  const facts = byId("income-facts");
  if (registry) showDealForm(data);
  byId("scenario-name").textContent = offer?.product_name ?
    (registry && data.product_code !== "auto" ? "Выбранный вручную сценарий · " : "") + offer.product_name : "";
  byId("product-origin").textContent = offer?.basis_label || "";
  if (offer?.calculation && Number.isFinite(offer.amount_rub)) {
    const calc = offer.calculation;
    for (const step of calc.steps || []) {
      const format = incomeStepFormats[step.unit] || stepNumber.format;
      fact(facts, step.label, Number.isFinite(step.value) ? format(step.value) : "Нет данных");
    }
    fact(facts, calc.volume_label || "Объём продукта", money(calc.volume_rub));
    fact(facts, calc.rate_label || "Ставка дохода банка", percentValue(calc.bank_rate * 100));
    fact(facts, offer.income_label || "Доход по сценарию", money(offer.amount_rub), true);
  }
  const note = offer?.note || (!Number.isFinite(offer?.amount_rub) && "Недостаточно данных для расчёта дохода банка.");
  if (note) {
    byId("income-note").textContent = note;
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

function newsLink(title, url) {
  try {
    const parsed = new URL(url);
    if (["https:", "http:"].includes(parsed.protocol) && !parsed.username && !parsed.password) {
      const link = element("a", "company-link", title);
      link.href = parsed.href;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      return link;
    }
  } catch {
    // У публикации может отсутствовать корректный адрес.
  }
  return element("span", "", title);
}

function showNews(news) {
  byId("news-panel").hidden = false;
  const status = byId("news-status");
  if (!news || news.status !== "ready") {
    const messages = {
      pending: "Для этой компании пока нет готовых оценок. Обработка новостей ожидает запуска или ещё идёт.",
      empty: "За последние 12 месяцев по этой компании нет публикаций с подтверждённой связью и готовой оценкой.",
      unavailable: "Не удалось прочитать новостную базу. Обновите страницу позднее."
    };
    status.textContent = messages[news?.status] || messages.unavailable;
    return;
  }
  const date = value => value.split("-").reverse().join(".");
  status.textContent = (news.as_of ? "Публикации за 12 месяцев по " + date(news.as_of) + " включительно. " : "") +
    (news.model ? "Модель оценки — " + news.model + ". " : "") +
    "Влияние на бизнес измеряется от −1 до +1. Ранг 1 даёт источнику наибольший вес. " +
    "Финансовый индекс рассчитан отдельно по данным реестра.";
  const list = byId("news-items");
  const scopes = {direct: "О компании", group: "О группе компаний", global: "Общая мера"};
  for (const item of news.items) {
    const entry = element("li");
    const title = element("h3");
    title.append(newsLink(item.title, item.url));
    const context = [item.published_at && date(item.published_at), item.source,
      item.source_rank && "Ранг доверия " + item.source_rank, scopes[item.scope]].filter(Boolean).join(" · ");
    const assessment = element("div", "news-assessment");
    if (Number.isFinite(item.impact)) {
      const direction = item.impact > 0 ? "Положительное влияние" :
        item.impact < 0 ? "Отрицательное влияние" : "Нейтральное влияние";
      const style = item.impact > 0 ? "up" : item.impact < 0 ? "down" : "flat";
      assessment.append(element("strong", style, direction + " " + factorPoints.format(item.impact)));
    } else {
      assessment.append(element("strong", "flat", "Влияние пока не определено"));
    }
    if (Number.isFinite(item.raw_impact) && Number.isFinite(item.source_weight)) {
      assessment.append(element("span", "detail-note", "Оценка модели " +
        factorPoints.format(item.raw_impact) + " × вес источника " + stepNumber.format(item.source_weight)));
    }
    entry.append(title, element("p", "detail-note", context), assessment);
    if (item.excerpt) entry.append(element("blockquote", "", item.excerpt));
    list.append(entry);
  }
  list.hidden = false;
}

function showCompany(data) {
  const row = data.company;
  byId("company-name").textContent = row.name;
  document.title = row.name + " · ПСБ";
  const group = segment === "current" ? "Текущие клиенты" : "Возможные клиенты";
  byId("detail-scope").textContent = (registry ? "Реестр команды · " : "Учебный портфель · ") + group +
    (registry ? " (сценарий)" : "");
  byId("company-info").textContent = ["ИНН " + row.inn, row.activity, row.region,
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
  showIncome(data);
  if (segment === "current") showLoss(row);
  if (registry) showNews(row.news);
  byId("detail").hidden = false;
  byId("detail-status").hidden = true;
}

async function loadCompany() {
  const back = new URLSearchParams();
  if (source) back.set("source", source);
  if (segment) back.set("segment", segment);
  if (registry && query.get("product")) back.set("product", query.get("product"));
  byId("back-link").href = "/?" + back;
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
