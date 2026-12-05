"""Аудит покрытия и проверка на убытке следующего года. python -m tests.registry_audit"""

import sqlite3
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date
from hashlib import sha256
from math import exp, isfinite, log, sqrt
from statistics import mean, variance

from portfolio.registry import (PRODUCTS, REGISTRY, assess_record, read_registry_records,
                                registry_date, simulated_clients)
from portfolio.registry_income import registry_income
from portfolio.registry_risk import registry_risk
from portfolio.scoring import load_products
from .test_registry_benchmark import roc_auc


def coverage(db, snapshot):
    records = list(read_registry_records(db, snapshot))
    current = simulated_clients(records)
    types = dict(db.execute("SELECT inn, type FROM companies"))
    products = load_products(PRODUCTS)
    has_credit = any(product.code == "working_capital" for product in products)
    counts = defaultdict(Counter)
    for row in records:
        risk = assess_record(row, snapshot)["risk_score"]
        income = row["reported_income_rub"]
        debt = row["tax_debt_sum"]
        if row["has_tax_debt"] == 1 and not debt:
            debt = None
        facts = {"компаний": 1, "риск": risk is not None, "доход в отчёте": income is not None,
                 "есть риск без дохода": risk is not None and income is None,
                 "нет риска при известном доходе": risk is None and income is not None}
        for product in products:
            amount = registry_income(income, row["expense_sum"], debt, product)["amount_rub"]
            facts[product.code] = amount is not None
            facts[product.code + " = 0"] = amount == 0
        segment = "текущие" if row["inn"] in current else "возможные"
        if segment == "текущие":
            facts["сценарий потерь"] = income is not None and risk is not None and has_credit
        for group in ("все", types[row["inn"]], segment):
            counts[group].update(facts)
    for group in ("все", "UL", "IP", "текущие", "возможные"):
        print(group, dict(counts[group]))


def stress_group(revenue, expense):
    """Порог снижения годового дохода при сохранении годовой суммы расходов."""
    if expense > revenue:
        return "Убыток"
    if revenue == 0:
        return "Нулевые доход и расходы"
    if expense == revenue:
        return "Безубыточность при положительном доходе"
    if 10 * (revenue - expense) <= revenue:
        return "Прибыль, запас до 10 % включительно"
    return "Прибыль, запас больше 10 %"


def check_stress_groups(observations):
    groups = defaultdict(list)
    for group, loss, _ in observations:
        groups[group].append(loss)
    for group, losses in sorted(groups.items()):
        print(group, "компаний", len(losses), "с последующим убытком", sum(losses),
              "доля, %", round(100 * mean(losses), 2))

    # Оценку для каждого ИНН строим только по другим четырём частям выборки.
    errors = []
    for fold in range(5):
        counts, events = Counter(), Counter()
        for group, loss, part in observations:
            if part != fold:
                counts[group] += 1
                events[group] += loss
        if not counts:
            print("Для независимой проверки частот нужны ИНН хотя бы в двух частях выборки.")
            return
        base = sum(events.values()) / sum(counts.values())
        for group, loss, part in observations:
            if part == fold:
                rate = events[group] / counts[group] if counts[group] else base
                errors.append((rate - loss) ** 2)
    print("Brier частотной модели по отложенным ИНН", round(mean(errors), 5))


def loss_observations(db):
    metadata = dict(db.execute("SELECT key, value FROM archive.metadata"))
    old_year, new_year = int(metadata["previous_year"]), int(metadata["current_year"])
    if new_year != old_year + 1:
        raise ValueError("Для сравнения нужны два последовательных отчётных года")
    old_end, new_end = date(old_year, 12, 31), date(new_year, 12, 31)
    archive = {inn: (revenue, expense, matched) for inn, revenue, expense, matched in db.execute(
        "SELECT inn, previous, prior_expense, current FROM archive.turnover")}
    rows, stress_observations = [], []
    archive_only = 0
    for record in read_registry_records(db, new_end):
        previous = archive.get(record["inn"])
        if previous is None:
            continue
        revenue, expense, matched = previous
        later_revenue, later_expense = record["reported_income_rub"], record["expense_sum"]
        if registry_date(record["report_date"]) != new_end or later_revenue is None:
            archive_only += matched is not None
            continue
        if later_revenue != matched or not all(isinstance(v, (int, float)) and isfinite(v) and v >= 0
                                               for v in (revenue, expense, later_revenue, later_expense)):
            continue
        entry = registry_date(record["registry_date"])
        age = (old_end - entry).days / 365.2425 if entry and entry <= old_end else None
        score = registry_risk(revenue, expense, None, None, None, None, age_years=age)["risk_score"]
        fold = int.from_bytes(sha256(record["inn"].encode()).digest(), "big") % 5
        rows.append((score, later_expense > later_revenue, expense > revenue, revenue > expense, fold))
        stress_observations.append((stress_group(revenue, expense), later_expense > later_revenue, fold))
    print("Периоды", old_year, new_year, "дополнительных ИНН с доходом только в архиве", archive_only)
    if stress_observations:
        check_stress_groups(stress_observations)
    return rows


def sigmoid(value):
    t = exp(-abs(value))
    return 1 / (1 + t) if value >= 0 else t / (1 + t)


def paired_auc_interval(rows, difference):
    """Парный нормальный 95%-й интервал DeLong для разницы AUC на одних ИНН."""
    variance_parts = []
    for outcome in (True, False):
        own = [r for r in rows if r[1] == outcome]
        other = [r for r in rows if r[1] != outcome]
        ranks = []
        for col in (0, 2):
            values = sorted(r[col] for r in other)
            ranks.append([(bisect_left(values, r[col]) + bisect_right(values, r[col])) / (2 * len(other))
                          for r in own])
        # Для отрицательного класса меняется знак разности вкладов, а дисперсия та же.
        variance_parts.append(variance(a - b for a, b in zip(*ranks)) / len(own))
    radius = 1.96 * sqrt(sum(variance_parts))
    return difference - radius, difference + radius


def fit_logistic(train):
    """Логистическая калибровка одного индекса методом Ньютона, только для аудита."""
    rate = mean(outcome for _, outcome in train)
    if rate in (0, 1):
        raise ValueError("В обучающей части должны присутствовать оба исхода")
    intercept, slope = log(rate / (1 - rate)), 0.0
    for _ in range(60):
        g0 = g1 = h00 = h01 = h11 = 0.0
        for score, outcome in train:
            x = (score - 50) / 50
            p = sigmoid(intercept + slope * x)
            variance = p * (1 - p)
            g0 += outcome - p
            g1 += (outcome - p) * x
            h00 += variance
            h01 += variance * x
            h11 += variance * x * x
        det = h00 * h11 - h01 * h01
        if det <= 1e-12:
            raise ValueError("В выборке недостаточно вариации для логистической калибровки")
        da, db = (g0 * h11 - g1 * h01) / det, (h00 * g1 - h01 * g0) / det
        intercept += da
        slope += db
        if max(abs(da), abs(db)) < 1e-9:
            return intercept, slope
    raise ValueError("Логистическая калибровка не сошлась")


def check_predictions(rows):
    for label, subset in (("Все", rows), ("Исходно прибыльные", [r for r in rows if r[3]])):
        model = roc_auc([(r[1], r[0]) for r in subset])
        baseline = roc_auc([(r[1], r[2]) for r in subset])
        print(label, "компаний", len(subset), "с убытком", sum(r[1] for r in subset),
              "AUC индекса", round(model, 4), "AUC прошлого убытка", round(baseline, 4),
              "95% интервал разницы", tuple(round(x, 4) for x in paired_auc_interval(subset, model - baseline)))
    errors = defaultdict(list)
    for fold in range(5):
        train = [(score, outcome) for score, outcome, _, _, group in rows if group != fold]
        intercept, slope = fit_logistic(train)
        base = mean(outcome for _, outcome in train)
        for score, outcome, _, _, group in rows:
            if group == fold:
                calibrated = sigmoid(intercept + slope * (score - 50) / 50)
                for label, p in (("доля в обучении", base), ("индекс / 100", score / 100),
                                 ("логистическая калибровка", calibrated)):
                    errors[label].append((outcome - p) ** 2)
    print("Brier по отложенным ИНН", {key: round(mean(values), 5) for key, values in errors.items()})


if __name__ == "__main__":
    with closing(sqlite3.connect(REGISTRY.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("ATTACH DATABASE ? AS archive", (
            REGISTRY.with_name("fns_turnover_history.sqlite3").as_uri() + "?mode=ro",))
        db.execute("BEGIN")
        snapshot = date.fromisoformat(db.execute("SELECT MAX(date(last_updated)) FROM features").fetchone()[0])
        coverage(db, snapshot)
        check_predictions(loss_observations(db))
