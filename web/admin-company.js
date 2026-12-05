"use strict";

function showCompany(data) {
  const row = data.company;
  $("company-name").textContent = row.name;
  document.title = row.name + " · ПСБ";
  const group = segment === "current" ? "Текущие клиенты" : "Возможные клиенты";
  $("detail-scope").textContent = (registry ? "Реестр команды · " : "Учебный портфель · ") + group +
    (registry ? " (сценарий)" : "");
  $("company-info").textContent = ["ИНН " + row.inn, row.activity, row.region,
    row.okved && "ОКВЭД " + row.okved, registryTenure(row.risk_evidence),
    data.period_end && "Срез " + data.period_end.split("-").reverse().join(".")]
    .filter(Boolean).join(" · ");
  if (!registry) $("risk-title").textContent = segment === "current" ? "Риск банкротства" : "Риск инвестирования";
  if (registry) {
    $("detail-risk").append(riskChip(row.risk_score));
  } else {
    $("detail-risk").append(el("strong", "risk", Number.isFinite(row.risk_score) ? row.risk_score + " / 100" : "Оценка готовится"));
  }
  if (Number.isFinite(row.risk_coverage)) {
    $("detail-risk").append(el("p", "detail-note", "Покрытие факторов " + percentValue(row.risk_coverage)));
  }
  showDrivers($("risk-drivers"), row.risk_drivers, true);
  $("risk-baseline").textContent = registry ?
    "Вклады указаны в процентных пунктах индекса. Запас прибыли и долговая нагрузка сопоставляются с месячным ориентиром. " +
    "Срок в реестре МСП входит в оценку как нижняя граница возраста компании." :
    "Вклад каждой новости измеряется в пунктах относительно нейтральной оценки 50 из 100.";
  showIncome(data);
  if (registry) showNews(row.news);
  if (segment === "current") showLoss(row);
  $("detail").hidden = false;
  $("detail-status").hidden = true;
}

async function loadCompany() {
  $("back-link").href = "/admin?" + portfolioParams();
  $("manager-link").href = "/company?" + companyParams();
  try {
    const response = await fetch("/api/company?" + companyParams(), {cache: "no-store"});
    if (response.status === 404) {
      $("detail-status").textContent = "Компания не найдена в указанной группе.";
      return;
    }
    if (!response.ok) throw new Error(String(response.status));
    showCompany(await response.json());
  } catch (error) {
    $("detail-status").textContent = "Не удалось открыть карточку. Проверьте ссылку и обновите страницу.";
  }
}

loadCompany();
