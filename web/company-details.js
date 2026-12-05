"use strict";

const query = new URLSearchParams(location.search);
const source = query.get("source") || "registry";
const segment = query.get("segment") || "potential";
const registry = source === "registry";
const percentValue = value => value.toLocaleString("ru-RU", {maximumFractionDigits: 2}) + "\u00A0%";
const years = new Intl.NumberFormat("ru-RU", {style: "unit", unit: "year", unitDisplay: "long"});
const months = new Intl.NumberFormat("ru-RU", {style: "unit", unit: "month", unitDisplay: "long"});
const factorPoints = new Intl.NumberFormat("ru-RU", {maximumFractionDigits: 3, signDisplay: "exceptZero"});
const stepNumber = new Intl.NumberFormat("ru-RU", {maximumFractionDigits: 4});
const incomeStepFormats = {rub, percent: percentValue, months: months.format, number: stepNumber.format};

function registryTenure(evidence) {
  if (!evidence?.registry_date) return null;
  const age = evidence.registry_age_months;
  if (!Number.isInteger(age) || age < 0) return "В реестре МСП с " + evidence.registry_date;
  const duration = [age >= 12 && years.format(Math.floor(age / 12)),
    age % 12 > 0 && months.format(age % 12)].filter(Boolean).join(" ");
  return "В реестре МСП " + (duration || "менее месяца") + " (с " + evidence.registry_date + ")";
}

function fact(list, label, value, total = false) {
  const pair = el("div", total ? "fact-total" : "");
  pair.append(el("dt", "", label), el("dd", "", value));
  list.append(pair);
}

function showDrivers(target, drivers, risk) {
  if (!drivers || !drivers.length) {
    target.append(el("p", "detail-note", risk ?
      "Для выделения факторов недостаточно наблюдений." : "Данные о признаках подбора отсутствуют."));
    return;
  }
  const ranked = [...drivers].sort((a, b) => Math.abs(b.contribution) - Math.abs(a.contribution));
  const maximum = Math.abs(ranked[0].contribution);
  const tied = ranked.filter(driver => Math.abs(driver.contribution) === maximum).length > 1;
  const list = el("ol", "drivers");
  for (const driver of ranked.slice(0, 3)) {
    const item = el("li");
    const heading = el("div", "driver-heading");
    heading.append(el("strong", "", driver.label));
    const direction = driver.contribution > 0 ? (risk ? "Повышает риск" : "Повышает соответствие") :
      driver.contribution < 0 ? (risk ? "Снижает риск" : "Снижает соответствие") : "Без влияния";
    const effect = el("span", "driver-points", factorPoints.format(driver.contribution) + (risk && registry ? " п. п." : " п."));
    effect.title = direction;
    heading.append(effect);
    item.append(heading);
    const top = maximum > 0 && Math.abs(driver.contribution) === maximum;
    const rank = top ? (tied ? "Один из ведущих · " : "Ведущий фактор · ") : "";
    item.append(el("span", "driver-direction", rank + direction));
    if (driver.evidence) item.append(el("p", "", driver.evidence));
    list.append(item);
  }
  target.append(list);
}

function showDealForm(data) {
  const field = $("deal-product");
  field.replaceChildren(new Option("По данным компании", "auto"),
    ...data.products.map(p => new Option(p.name, p.code)));
  field.value = data.product_code;
  $("deal-inn").value = data.company.inn;
  $("deal-segment").value = segment;
  function showVolume() {
    const label = data.products.find(p => p.code === field.value)?.operation_label;
    $("volume-field").hidden = !label;
    $("volume-label").textContent = label ? label + ", ₽" : "";
    $("deal-volume").disabled = !label;
  }
  showVolume();
  $("deal-volume").value = query.get("operation_volume") || "";
  field.addEventListener("change", () => {
    $("deal-volume").value = "";
    showVolume();
  });
  $("deal-form").hidden = false;
}

function showIncome(data) {
  const row = data.company;
  const offer = row.income_scenario;
  const advice = row.product_advice;
  $("advice-name").textContent = advice?.product_name || "Уточнить потребность";
  for (const reason of advice?.reasons || []) {
    $("advice-reasons").append(el("li", "", reason));
  }
  $("advice-next").textContent = advice?.next_check || "";
  const facts = $("income-facts");
  const amount = $("income-total");
  if (amount) amount.textContent = Number.isFinite(offer?.amount_rub) ? rub(offer.amount_rub) : "Недостаточно данных";
  const calculation = $("income-calculation");
  if (calculation) calculation.hidden = !Number.isFinite(offer?.amount_rub);
  if (registry) showDealForm(data);
  $("scenario-name").textContent = offer?.product_name ?
    (registry && data.product_code !== "auto" ? "Выбранный вручную сценарий · " : "") + offer.product_name : "";
  $("product-origin").textContent = offer?.basis_label || "";
  if (offer?.calculation && Number.isFinite(offer.amount_rub)) {
    const calc = offer.calculation;
    for (const step of calc.steps || []) {
      const format = incomeStepFormats[step.unit] || stepNumber.format;
      fact(facts, step.label, Number.isFinite(step.value) ? format(step.value) : "Нет данных");
    }
    fact(facts, calc.volume_label || "Объём продукта", rub(calc.volume_rub));
    fact(facts, calc.rate_label || "Ставка дохода банка", percentValue(calc.bank_rate * 100));
    fact(facts, offer.income_label || "Доход по сценарию", rub(offer.amount_rub), true);
  }
  const note = offer?.note || (!Number.isFinite(offer?.amount_rub) && "Недостаточно данных для расчёта дохода банка.");
  if (note) {
    $("income-note").textContent = note;
    $("income-note").hidden = false;
  }
  if (row.product_drivers?.length) {
    $("product-explanation").hidden = false;
    showDrivers($("product-drivers"), row.product_drivers, false);
    $("product-drivers").append(el("p", "detail-note", "Вклады указаны в пунктах соответствия продукта на шкале от −100 до +100."));
  }
}

function showLoss(row) {
  $("loss-panel").hidden = false;
  const calc = row.calculation;
  const facts = $("loss-facts");
  if (Number.isFinite(row.amount_rub) && calc) {
    fact(facts, registry ? "Условная задолженность" : "Задолженность банку", rub(calc.exposure_rub));
    fact(facts, "Множитель риска", percentValue(row.risk_score));
    fact(facts, "Доля потерь", percentValue(calc.loss_share * 100));
    fact(facts, "Сценарный убыток за 12 месяцев", rub(row.amount_rub), true);
  } else {
    facts.after(el("p", "detail-note", "Недостаточно данных для расчёта убытка."));
  }
  $("recommendation").textContent = row.recommendation || "Ожидаем оценки";
}

function newsLink(title, url) {
  try {
    const parsed = new URL(url);
    if (["https:", "http:"].includes(parsed.protocol) && !parsed.username && !parsed.password) {
      const link = el("a", "company-link", title);
      link.href = parsed.href;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      return link;
    }
  } catch {
    // У публикации может отсутствовать корректный адрес.
  }
  return el("span", "", title);
}

function showNews(news) {
  $("news-panel").hidden = false;
  const status = $("news-status");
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
  const list = $("news-items");
  const scopes = {direct: "О компании", group: "О группе компаний", global: "Общая мера"};
  for (const item of news.items) {
    const entry = el("li");
    const title = el("h3");
    title.append(newsLink(item.title, item.url));
    const context = [item.published_at && date(item.published_at), item.source,
      item.source_rank && "Ранг доверия " + item.source_rank, scopes[item.scope]].filter(Boolean).join(" · ");
    const assessment = el("div", "news-assessment");
    if (Number.isFinite(item.impact)) {
      const direction = item.impact > 0 ? "Положительное влияние" :
        item.impact < 0 ? "Отрицательное влияние" : "Нейтральное влияние";
      const style = item.impact > 0 ? "up" : item.impact < 0 ? "down" : "flat";
      assessment.append(el("strong", style, direction + " " + factorPoints.format(item.impact)));
    } else {
      assessment.append(el("strong", "flat", "Влияние пока не определено"));
    }
    if (Number.isFinite(item.raw_impact) && Number.isFinite(item.source_weight)) {
      assessment.append(el("span", "detail-note", "Оценка модели " +
        factorPoints.format(item.raw_impact) + " × вес источника " + stepNumber.format(item.source_weight)));
    }
    entry.append(title, el("p", "detail-note", context), assessment);
    if (item.excerpt) entry.append(el("blockquote", "", item.excerpt));
    list.append(entry);
  }
  list.hidden = false;
}

function companyParams() {
  const params = new URLSearchParams(query);
  params.set("source", source);
  params.set("segment", segment);
  return params;
}

function portfolioParams() {
  const params = new URLSearchParams({source, segment});
  if (registry && query.get("product")) params.set("product", query.get("product"));
  return params;
}
