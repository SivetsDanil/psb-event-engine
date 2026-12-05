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
    summary.append(el("span", "f-name", driver.label), el("span", "f-points", factorPoints.format(driver.contribution) + (registry ? " п. п." : " п.")),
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

function showFeedback(data) {
  const company = data.company;
  const advice = segment === "current" ? company.recommendation : company.scenario_product || company.recommendation;
  if (!advice) return;
  $("feedback-panel").hidden = false;
  $("feedback-advice").textContent = advice;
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

function showSignals(company) {
  $("signals-panel").hidden = false;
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
    $("company-info").textContent = ["ИНН " + company.inn, company.activity, company.region,
      company.okved && "ОКВЭД " + company.okved, registryTenure(company.risk_evidence),
      data.period_end && "Срез " + dateText(data.period_end)].filter(Boolean).join(" · ");
    showRisk(company);
    $("advice-title").textContent = "Продукт для обсуждения";
    showIncome(data);
    if (segment === "current") showLoss(company);
    if (registry) showNews(company.news);
    if (registry && data.workspace_enabled) {
      showSignals(company);
      showFeedback(data);
    }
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
