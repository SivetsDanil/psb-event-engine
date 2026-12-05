"use strict";
// Карточка компании для менеджера: без длинных финансовых пояснений, подробности — в админке.

const inn = (query.get("inn") || "").trim();
let feedbackId = null;

function showRisk(company) {
  const score = company.risk_score;
  const level = riskLevel(score);
  drawGauge($("gauge"), score);
  $("risk-value").textContent = Number.isFinite(score) ? (registry ? percentValue(score) : score + " / 100") : "—";
  $("risk-level").replaceChildren(el("span", "lvl " + level, LEVEL_NAMES[level]));
  if (Number.isFinite(score)) {
    const coverage = Number.isFinite(company.risk_coverage) ? " Покрытие факторов " + percentValue(company.risk_coverage) + "." : "";
    $("coverage").textContent = (registry ? "Индекс риска." : "Учебная шкала от 0 до 100.") + coverage;
  } else {
    $("coverage").textContent = registry ? "Для оценки недостаточно данных реестра." : "Оценка готовится.";
  }
  const factors = $("factors");
  const drivers = company.risk_drivers || [];
  if (!drivers.length) {
    factors.append(el("p", "empty", level === "none" ? "Факторы появятся, когда в реестре будет отчётность компании." : "Факторов нет."));
    return;
  }
  const largest = Math.max(1, ...drivers.map((driver) => Math.abs(driver.contribution)));
  for (const driver of drivers) {
    const box = el("details", "factor " + (driver.level || "neutral"));
    const summary = el("summary");
    summary.append(el("span", "f-name", driver.label), el("span", "f-points", signedPoints.format(driver.contribution) + (registry ? " п. п." : " п.")),
                   el("span", "f-tag", FACTOR_TAGS[driver.level] || ""));
    const bar = el("span", "f-bar");
    const fill = el("i");
    fill.style.width = Math.round(100 * Math.abs(driver.contribution) / largest) + "%";
    bar.append(fill);
    summary.append(bar);
    box.append(summary, el("p", "", driver.evidence || "Пояснения нет."));
    factors.append(box);
  }
}

function showAdvice(data) {
  const company = data.company;
  const offer = company.income_scenario;
  const current = segment === "current";
  const automatic = !registry || data.product_code === "auto";
  const tentative = automatic && company.product_advice?.uncertainty_label ? company.product_advice : null;
  const advice = current ? company.recommendation : offer?.product_name || company.recommendation;
  const amount = current ? company.amount_rub : offer?.amount_rub;
  const calc = current ? company.calculation : offer?.calculation;
  $("advice-title").textContent = current ? "Что сделать" : "Что предложить";
  $("advice").textContent = advice || (current ? "Мера пока не определена" : "Уточнить потребность");
  if (current) {
    $("advice-why").textContent = "Мера зависит от уровня риска клиента.";
  } else if (tentative) {
    $("advice-why").textContent = tentative.uncertainty_label + ". " + tentative.next_check;
  } else if (offer?.product_name) {
    $("advice-why").textContent = automatic ? "Продукт подобран по данным компании." : "Продукт выбран для расчёта сценария.";
  }
  $("amount").textContent = Number.isFinite(amount) ? rub(amount) : "—";
  $("amount-label").textContent = current ? "возможный убыток банка за 12 месяцев" : "доход банка за 12 месяцев при сделке";
  $("calc-box").hidden = !Number.isFinite(amount) || !calc;
  if (!$("calc-box").hidden) {
    $("calc").textContent = current ?
      (registry ? "Условная задолженность " : "Задолженность ") + rub(calc.exposure_rub) +
        " × индекс " + percentValue(company.risk_score) + " × доля потерь " + percentValue(calc.loss_share * 100) + "." :
      (calc.volume_label || "Объём продукта") + " " + rub(calc.volume_rub) +
        " × " + percentValue(calc.bank_rate * 100) + ".";
    if (!current && tentative) $("calc").append(" " + tentative.reasons.join(" "));
  }
  if (current && offer?.amount_rub > 0) {
    $("secondary").textContent = offer.product_name + " — возможный доход банка " + shortRub(offer.amount_rub) + " за год.";
    if (tentative) $("secondary").append(" " + tentative.uncertainty_label + ". " + tentative.next_check);
  } else if (!current && !Number.isFinite(amount) && ["guarantee", "acquiring"].includes(offer?.product_code)) {
    $("secondary").textContent = tentative ? tentative.reasons.at(-1) : "Для расчёта дохода нужен объём операции.";
  }

  const feedbackBox = $("feedback").closest(".feedback-box");
  feedbackBox.hidden = !registry || !data.workspace_enabled || !advice;
  if (!feedbackBox.hidden) showFeedback(data);
}

function showFeedback(data) {
  const company = data.company;
  feedbackId = company.feedback?.id ?? null;
  if (company.feedback?.comment) $("comment").value = company.feedback.comment;
  $("comment-box").hidden = !company.feedback;
  $("feedback").append(feedbackButtons({
    inn, segment, product: segment === "potential" ? data.product_code : null, state: company.feedback,
    operationVolume: segment === "potential" && query.has("operation_volume") ? Number(query.get("operation_volume")) : null,
    onSaved: (saved, error) => {
      const status = $("feedback-status");
      status.classList.toggle("error", Boolean(error));
      if (error) { status.textContent = "Не сохранилось: " + error.message; return; }
      feedbackId = saved.id;
      $("comment").value = "";
      $("comment-box").hidden = false;
      status.textContent = saved.useful ? "Спасибо, отмечено как полезное." : "Спасибо, отмечено как неполезное. Расскажите, почему?";
    },
  }));
}

function newsDetails(item) {
  const details = el("details");
  details.append(el("summary", "", item.title + " · влияние " + factorPoints.format(item.impact)));
  if (item.excerpt) details.append(el("p", "", item.excerpt));
  const source = el("p");
  source.append(newsLink([item.source, dateText(item.published_at)].filter(Boolean).join(" · "), item.url));
  details.append(source);
  return details;
}

function showSignals(company) {
  const box = $("signals");
  const signals = company.signals || [];
  const news = company.news;
  const items = news?.items || [];
  if (!signals.length && !items.length) {
    const message = !registry ? "Новостные факторы учебного портфеля показаны в блоке риска." :
      news?.status === "unavailable" ? "Оценки новостей временно недоступны." : "Подтверждённых сигналов пока нет.";
    box.append(el("p", "empty", message));
    return;
  }
  if (items.length) {
    const row = el("div", "signal");
    const details = newsDetails(items[0]);
    if (items.length > 1) {
      const earlier = el("details");
      earlier.append(el("summary", "", "Предыдущие оценки (" + (items.length - 1) + ")"));
      for (const item of items.slice(1)) earlier.append(newsDetails(item));
      details.append(earlier);
    }
    row.append(details);
    box.append(row);
  }
  for (const signal of signals) {
    const row = el("div", "signal");
    row.append(signalChip({...signal, title: signal.kind === "risk" ? "риск" : "возможность"}), el("b", "", signal.title));
    if (signal.action) row.append(el("span", "action", "→ " + signal.action));
    if (signal.news) {
      const details = el("details");
      details.append(el("summary", "", "Новость от " + dateText(signal.news.published_at || signal.news.received_at)));
      const text = el("p", "", signal.news.text);
      details.append(text);
      if (signal.news.source_url) {
        const link = newsLink("Источник", signal.news.source_url);
        const source = el("p");
        source.append(link);
        details.append(source);
      }
      row.append(details);
    }
    box.append(row);
  }
}

async function load() {
  $("back-link").href = "/?" + portfolioParams();
  $("admin-link").href = "/admin/company?" + companyParams();
  const status = $("detail-status");
  if (!inn) { status.textContent = "В ссылке нет ИНН компании."; return; }
  try {
    const data = await getJSON("/api/company?" + companyParams());
    const company = data.company;
    document.title = shortName(company.name) + " · ПСБ";
    $("segment-chip").textContent = segment === "potential" ? "Возможный клиент" : "Текущий клиент (сценарий)";
    $("segment-chip").classList.add(segment);
    $("company-name").textContent = shortName(company.name);
    $("company-name").title = company.name || "";
    const age = company.risk_evidence?.registry_age_months;
    const tenure = Number.isInteger(age) && (age < 12 ? "В реестре МСП меньше года" :
      "В реестре МСП " + years.format(Math.floor(age / 12)));
    $("company-info").textContent = ["ИНН " + company.inn, company.region || company.activity,
      company.okved && "ОКВЭД " + company.okved, tenure].filter(Boolean).join(" · ");
    showRisk(company);
    showAdvice(data);
    showSignals(company);
    $("detail").hidden = false;
    status.hidden = true;
  } catch (error) {
    status.textContent = "Не удалось открыть карточку: " + error.message;
  }
}

$("comment-save").addEventListener("click", async () => {
  const status = $("feedback-status");
  if (feedbackId === null) return;
  try {
    await postJSON("/api/feedback", {id: feedbackId, comment: $("comment").value});
    status.classList.remove("error");
    status.textContent = "Комментарий сохранён.";
  } catch (error) {
    status.classList.add("error");
    status.textContent = "Не сохранилось: " + error.message;
  }
});
load();
