"use strict";

const byId = (id) => document.getElementById(id);
const rub = new Intl.NumberFormat("ru-RU", {maximumFractionDigits: 0});
const percent = new Intl.NumberFormat("ru-RU", {maximumFractionDigits: 2});
const money = (value) => rub.format(value) + " ₽";
const registryRiskLabel = "Индекс риска";
const factorNames = {
  operating_balance: "Доходы и расходы", revenue_sum: "Отчётный доход",
  tax_debt_sum: "Налоговый долг", registry_date: "Срок в реестре", has_grants: "Грант",
  has_disqualified_director: "Дисквалификация руководителя", worker_trend: "Динамика штата",
  news_impact: "Подтверждённые новости"
};
const factorPoints = new Intl.NumberFormat("ru-RU", {maximumFractionDigits: 3, signDisplay: "exceptZero"});
function element(tag, className, content) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (content !== undefined) node.textContent = content;
  return node;
}

function appendRisk(cell, row, registry, {compact = false} = {}) {
  const value = row.risk_score;
  if (Number.isFinite(value)) {
    const band = value >= 65 ? "high" : value >= 40 ? "medium" : "low";
    const score = element("span", "risk " + band, percent.format(value));
    score.append(element("small", "", registry ? "%" : "/ 100"));
    const meter = element("div", "meter " + band);
    meter.setAttribute("aria-hidden", "true");
    const fill = element("i");
    fill.style.width = value + "%";
    meter.append(fill);
    if (compact) {
      const line = element("div", "risk-line");
      line.append(score, meter);
      cell.append(line);
    } else {
      cell.append(score, meter);
    }
    if (registry && row.risk_factors) {
      const details = Object.entries(row.risk_factors)
        .filter(([code, points]) => factorNames[code] && points !== 0)
        .map(([code, points]) => factorNames[code] + " " + factorPoints.format(points) + " п. п.");
      if (details.length) {
        cell.title = details.join("\n");
        cell.setAttribute("aria-description", cell.title);
      }
    }
  } else {
    cell.append(element("span", "unscored", registry ? "Недостаточно данных" : "Оценка готовится"));
  }
  if (Number.isFinite(row.risk_coverage)) {
    const coverage = "Покрытие факторов " + percent.format(row.risk_coverage) + "\u00A0%";
    if (compact) {
      cell.title = cell.title ? coverage + "\n" + cell.title : coverage;
      cell.setAttribute("aria-description", cell.title);
    } else {
      cell.append(element("span", "sub", coverage));
    }
  }
}

function appendChange(cell, direction, label) {
  const trend = element("span", "trend " + direction);
  const arrows = {up: "↑", down: "↓", flat: "→"};
  const directions = {up: "Рост", down: "Снижение", flat: "Без изменений"};
  const arrow = element("span", "arrow", arrows[direction]);
  arrow.setAttribute("aria-hidden", "true");
  trend.append(arrow, element("span", "sr-only", directions[direction] + " "), element("span", "", label));
  cell.append(trend);
}

function appendFinancialTrend(cell, metric) {
  if (metric?.note) cell.title = metric.note;
  if (metric?.kind === "amount_change" && Number.isFinite(metric.amount_rub)) {
    cell.classList.add("amount-change");
    appendChange(cell, metric.direction, money(Math.abs(metric.amount_rub)));
  } else if (Number.isFinite(metric?.percent)) {
    if (metric.kind === "change") {
      appendChange(cell, metric.direction, percent.format(Math.abs(metric.percent)) + "\u00A0п.\u00A0п.");
    } else {
      cell.append(element("strong", "", percent.format(metric.percent) + "\u00A0%"));
    }
  } else {
    cell.append(element("span", "unscored", metric?.label || "Нет отчётности"));
    return;
  }
  if (metric.label) cell.append(element("span", "sub", metric.label));
}

function appendActivity(cell, row, registry) {
  if (registry) {
    appendFinancialTrend(cell, row.financial_trend);
    return;
  }
  const value = row.trend.percent;
  const label = value === null ? "Новый оборот" : percent.format(Math.abs(value)) + "\u00A0%";
  appendChange(cell, row.trend.direction, label);
  cell.title = "Предыдущий период — " + money(row.previous_turnover_rub) + ". Текущий период — " + money(row.turnover_rub) + ".";
}
