"use strict";
// Карточка компании для менеджера: без длинных финансовых пояснений, подробности — в админке.

const query = new URLSearchParams(location.search);
const segment = query.get("segment") === "current" ? "current" : "potential";
const inn = (query.get("inn") || "").trim();
const product = segment === "potential" ? query.get("product") : null;
let feedbackId = null;

function years(evidence) {
  const months = evidence?.registry_age_months;
  if (!Number.isInteger(months)) return null;
  if (months < 12) return "в реестре МСП меньше года";
  const full = Math.floor(months / 12);
  const word = full % 10 === 1 && full % 100 !== 11 ? "год" : [2, 3, 4].includes(full % 10) && ![12, 13, 14].includes(full % 100) ? "года" : "лет";
  return "в реестре МСП " + full + " " + word;
}

function showRisk(company) {
  const score = company.risk_score;
  const level = riskLevel(score);
  drawGauge($("gauge"), score);
  $("risk-value").textContent = Number.isFinite(score) ? percent(score) : "—";
  $("risk-level").replaceChildren(riskChip(score));
  $("coverage").textContent = Number.isFinite(score)
    ? "Индекс от 0 до 100 %. Подтверждено " + percent(company.risk_coverage) + " возможных факторов."
    : "Для оценки нет годовой отчётности или подтверждённого долга.";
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
    summary.append(el("span", "f-name", driver.label), el("span", "f-points", signedPoints.format(driver.contribution) + " п. п."),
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

function showAdvice(company) {
  const offer = company.income_scenario;
  const calc = offer?.calculation;
  if (segment === "potential") {
    $("advice-title").textContent = "Что предложить";
    $("advice").textContent = offer?.product_name || "Продукт не определён";
    $("advice-why").textContent = "Продукт выбран в списке. Сумма — доход банка за первые 12 месяцев, если сделка состоится.";
    if (Number.isFinite(offer?.amount_rub)) {
      $("amount").textContent = rub(offer.amount_rub);
      $("amount-label").textContent = "доход банка за год";
      if (offer.amount_rub === 0) $("secondary").textContent = "По отчётности на эту сделку средств не остаётся — продукт лучше не предлагать.";
      $("calc").textContent = (calc.volume_label || "Объём") + " " + rub(calc.volume_rub) + " × " + percent(calc.bank_rate * 100) +
        " = " + rub(offer.amount_rub) + ". Подробный расчёт — в админке.";
    } else {
      $("amount").textContent = "—";
      $("amount-label").textContent = "нет отчётности для расчёта";
      $("calc-box").hidden = true;
    }
  } else {
    $("advice-title").textContent = "Что сделать";
    $("advice").textContent = company.recommendation || "Мера не определена";
    $("advice-why").textContent = "Мера зависит от уровня риска. Сумма — возможный убыток банка за 12 месяцев по сценарию.";
    if (Number.isFinite(company.amount_rub)) {
      $("amount").textContent = rub(company.amount_rub);
      $("amount-label").textContent = "убыток по сценарию";
      $("calc").textContent = "Условная задолженность " + rub(company.calculation.exposure_rub) + " × индекс " +
        percent(company.risk_score) + " × доля потерь " + percent(company.calculation.loss_share * 100) + ". Подробнее — в админке.";
    } else {
      $("amount").textContent = "—";
      $("amount-label").textContent = "нет данных для расчёта";
      $("calc-box").hidden = true;
    }
    if (Number.isFinite(offer?.amount_rub) && offer.amount_rub > 0) {
      $("secondary").textContent = "Если предложить оборотный кредит — доход банка " + shortRub(offer.amount_rub) + " за год.";
    }
  }
  const advice = segment === "potential" ? offer?.product_name : company.recommendation;
  if (!advice) {
    $("feedback").append(el("p", "empty", "Совета нет — отмечать нечего."));
    return;
  }
  feedbackId = company.feedback?.id ?? null;
  if (company.feedback?.comment) $("comment").value = company.feedback.comment;
  $("comment-box").hidden = !company.feedback;
  $("feedback").append(feedbackButtons({
    inn, segment, product: query.get("product"), state: company.feedback,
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

function showSignals(company) {
  const box = $("signals");
  const signals = company.signals || [];
  if (!signals.length) {
    box.append(el("p", "empty", "Новостей по компании пока нет. Сигнал появится, когда новость пройдёт обработку."));
    return;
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
        const link = el("a", "", "Источник");
        link.href = signal.news.source_url;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        const source = el("p");
        source.append(link);
        details.append(source);
      }
      row.append(details);
    }
    box.append(row);
  }
}

function showNumbers(company) {
  const evidence = company.risk_evidence || {};
  const tiles = [];
  const tile = (label, value, tone = "") => {
    const node = el("div", "num-tile " + tone);
    node.append(el("span", "", label), el("strong", "", value));
    tiles.push(node);
  };
  const revenue = evidence.revenue_rub, expense = evidence.expense_rub;
  tile("Выручка за год", Number.isFinite(revenue) ? shortRub(revenue) : "нет отчёта");
  if (Number.isFinite(revenue) && Number.isFinite(expense)) {
    const result = revenue - expense;
    const margin = revenue > 0 ? " · " + percent(100 * result / revenue) : "";
    tile(result >= 0 ? "Прибыль" : "Убыток", shortRub(Math.abs(result)) + margin, result >= 0 ? "good" : "bad");
  } else {
    tile("Прибыль", "нет данных");
  }
  tile("Налоговый долг", Number.isFinite(evidence.tax_debt_rub) && evidence.tax_debt_rub > 0 ? shortRub(evidence.tax_debt_rub)
       : evidence.has_tax_debt ? "есть, сумма неизвестна" : "не зафиксирован",
       evidence.tax_debt_rub > 0 || evidence.has_tax_debt ? "bad" : "good");
  tile("Грант", evidence.has_grant ? "получал" : "нет данных");
  $("numbers").replaceChildren(...tiles);
}

async function load() {
  const back = new URLSearchParams({segment});
  if (query.get("product")) back.set("product", query.get("product"));
  $("back-link").href = "/?" + back;
  $("admin-link").href = "/admin/company?" + new URLSearchParams({source: "registry", segment, inn, ...(product ? {product} : {})});
  const status = $("detail-status");
  if (!inn) { status.textContent = "В ссылке нет ИНН компании."; return; }
  try {
    const params = new URLSearchParams({source: "registry", segment, inn});
    if (product) params.set("product", product);
    const data = await getJSON("/api/company?" + params);
    const company = data.company;
    document.title = shortName(company.name) + " · ПСБ";
    $("segment-chip").textContent = segment === "potential" ? "Возможный клиент" : "Текущий клиент (сценарий)";
    $("segment-chip").classList.add(segment);
    $("company-name").textContent = shortName(company.name);
    $("company-name").title = company.name || "";
    $("company-info").textContent = ["ИНН " + company.inn, company.region, company.okved && "ОКВЭД " + company.okved,
      years(company.risk_evidence)].filter(Boolean).join(" · ");
    showRisk(company);
    showAdvice(company);
    showSignals(company);
    showNumbers(company);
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
