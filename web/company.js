"use strict";
// Карточка компании для менеджера: без длинных финансовых пояснений, подробности — в админке.

const inn = (query.get("inn") || "").trim();

function showRisk(company) {
  const score = company.risk_score;
  const level = riskLevel(score);
  drawGauge($("gauge"), score);
  $("risk-value").dataset.level = level;
  $("risk-value").textContent = Number.isFinite(score) ? (registry ? percentValue(score) : score + " / 100") : "—";
  $("risk-level").replaceChildren(el("span", "lvl " + level, LEVEL_NAMES[level]));
  if (Number.isFinite(score)) {
    const coverage = Number.isFinite(company.risk_coverage) ?
      (registry ? " Покрытие факторов реестра " : " Покрытие факторов ") + percentValue(company.risk_coverage) + "." : "";
    const basis = registry && company.risk_factors?.news_impact !== undefined ?
      "По реестру " + percentValue(company.risk_base_score) + ". Новости " +
      factorPoints.format(company.risk_news_delta_pp) + " п. п." : registry ? "Индекс риска." : "Учебная шкала от 0 до 100.";
    $("coverage").textContent = basis + coverage;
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
    const news = driver.code === "news_impact";
    const points = news ? factorPoints.format(company.risk_news_delta_pp) : signedPoints.format(driver.contribution);
    const tag = news && driver.contribution > 0 ? "Повышает риск" : FACTOR_TAGS[driver.level] || "";
    summary.append(el("span", "f-name", driver.label), el("span", "f-points", points + (registry ? " п. п." : " п.")),
                   el("span", "f-tag", tag));
    const bar = el("span", "f-bar");
    const fill = el("i");
    fill.style.width = Math.round(100 * Math.abs(driver.contribution) / largest) + "%";
    bar.append(fill);
    summary.append(bar);
    box.append(summary, el("p", "", driver.evidence || "Пояснения нет."));
    if (news) {
      for (const item of company.risk_evidence?.news_sources || []) {
        const source = el("p");
        source.append(newsLink(item.source || "Источник публикации", item.url));
        box.append(source);
      }
    }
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

  const feedbackBox = $("feedback-box");
  feedbackBox.hidden = !registry || !data.workspace_enabled || !advice;
  if (!feedbackBox.hidden) {
    $("feedback").replaceChildren(feedbackButtons({
      inn, segment, product: current ? null : data.product_code, state: company.feedback,
      operationVolume: !current && query.has("operation_volume") ? Number(query.get("operation_volume")) : null,
      onSaved: (_saved, error) => {
        const status = $("feedback-status");
        status.classList.toggle("error", Boolean(error));
        status.textContent = error ? "Не удалось сохранить ответ: " + error.message : "Ответ сохранён.";
      },
    }));
  }
}

function newsDetails(item) {
  const details = el("details");
  details.append(el("summary", "", item.title + " · сигнал " + factorPoints.format(100 * item.impact)));
  if (item.excerpt) details.append(el("p", "", item.excerpt));
  details.append(el("p", "", "Исходная оценка события " + factorPoints.format(100 * item.raw_impact) + " по шкале от −100 до +100" +
    " · ранг источника " + item.source_rank + " · вес " + percentValue(100 * item.source_weight) + "."));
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
    const summary = Number.isFinite(company.risk_news_delta_pp)
      ? "Новости изменили индекс на " + factorPoints.format(company.risk_news_delta_pp) + " п. п."
      : "Для расчёта изменения индекса нужны финансовые данные.";
    box.append(el("p", "", summary));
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
    $("company-info").textContent = [company.synthetic && "Синтетика · срез " + dateText(data.period_end),
      "ИНН " + company.inn, company.region || company.activity,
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

load();
