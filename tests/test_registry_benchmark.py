import sqlite3
import tempfile
import unittest
from bisect import bisect_left, bisect_right
from collections import defaultdict
from contextlib import closing
from datetime import date
from fractions import Fraction
from hashlib import sha256
from math import isfinite
from pathlib import Path
from statistics import median
from unittest.mock import patch

from portfolio.registry import (REGISTRY, _CANDIDATES, _report_amounts, assess_record, read_registry_portfolio,
                                read_registry_records, registry_date, simulated_clients)
from portfolio.registry_risk import registry_risk


def document_score(revenue, expense, debt, debt_flag, grant=False, recent_entry=False):
    # Буквальная знаковая сумма документа, в сотых долях. Для остальных
    # критериев нет подтверждений. Вклад расходов пропускается при их сокрытии.
    debt_points = 18 * min(debt / revenue, 1) if revenue > 0 and debt is not None else 8 * (debt_flag == 1)
    return (6 * recent_entry + 8 * (revenue == 0) + 12 * (expense is not None and expense > revenue)
            + debt_points - 6 * grant)


def registry_age(entry, snapshot):
    before_anniversary = (snapshot.month, snapshot.day) < (entry.month, entry.day)
    return snapshot.year - entry.year - before_anniversary


def financial_scenario(revenue, expense, debt):
    # Отбираем явные случаи по отчётности одного периода; порог 10% нужен
    # только для сравнения и не является весом либо порогом скоринга.
    if expense <= revenue and debt == 0:
        return "control"
    significant_loss = (expense - revenue) * 10 >= revenue
    significant_debt = debt * 10 >= revenue
    if significant_loss and debt == 0:
        return "loss"
    if expense <= revenue and significant_debt:
        return "debt"
    if significant_loss and significant_debt:
        return "loss_and_debt"


def comparable_reports(db_path):
    # Один набор подтверждённых фактов для обоих расчётов. Сценарии описывают
    # бухгалтерское положение компаний, фактические исходы кредитов неизвестны.
    query = """
        WITH reports AS (
            SELECT inn, MIN(event_date) AS period FROM raw_documents
            WHERE event_type = 'revenue' GROUP BY inn
            HAVING COUNT(*) = COUNT(NULLIF(TRIM(event_date), '')) AND COUNT(DISTINCT event_date) = 1
        )
        SELECT period, registry_date, revenue_sum, expense_sum, tax_debt_sum, has_tax_debt
        FROM features JOIN companies USING (inn) JOIN reports USING (inn)
        WHERE has_grants = 0 AND has_disqualified_director = 0
          AND inn NOT IN (SELECT inn FROM raw_documents WHERE event_type = 'grant' AND inn IS NOT NULL)
          AND typeof(revenue_sum) IN ('integer', 'real') AND revenue_sum > 0
          AND typeof(expense_sum) IN ('integer', 'real') AND expense_sum >= 0
          AND typeof(tax_debt_sum) IN ('integer', 'real') AND tax_debt_sum >= 0
          AND has_tax_debt = (tax_debt_sum > 0)
    """
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        snapshot = date.fromisoformat(db.execute("SELECT MAX(date(last_updated)) FROM features").fetchone()[0])
        for period, entry, revenue, expense, debt, debt_flag in db.execute(query):
            report_date = registry_date(period)
            entry_date = registry_date(entry)
            if report_date is None or entry_date is None:
                continue
            if registry_age(entry_date, snapshot) < 1 or report_date > snapshot:
                continue
            age_years = (snapshot - entry_date).days / 365.2425
            score = registry_risk(revenue=revenue, expense=expense, tax_debt=debt, has_tax_debt=debt_flag,
                                  disqualified=None, has_grants=False, worker_trend=None, age_years=age_years)
            yield report_date, revenue, expense, debt, debt_flag, score["risk_score"], age_years


def compare_groups(by_period, comparisons):
    totals = {}
    for scenario, control in comparisons:
        pairs = baseline_wins = model_wins = 0
        for groups in by_period.values():
            controls = groups[control]
            original = sorted(score[0] for score in controls)
            revised = sorted(score[1] for score in controls)
            for baseline, candidate in groups[scenario]:
                pairs += len(controls)
                baseline_wins += bisect_left(original, baseline)
                model_wins += bisect_left(revised, candidate)
        totals[scenario] = (pairs, baseline_wins, model_wins)
    return totals


def benchmark(db_path=REGISTRY, *, match_age=False):
    groups = defaultdict(lambda: defaultdict(list))
    for period, revenue, expense, debt, debt_flag, score, years in comparable_reports(db_path):
        scenario = financial_scenario(revenue, expense, debt)
        if scenario is not None:
            key = (period, years) if match_age else period
            groups[key][scenario].append((document_score(revenue, expense, debt, debt_flag), score))
    return compare_groups(groups, [(s, "control") for s in ("loss", "debt", "loss_and_debt")])


def margin_benchmark(db_path=REGISTRY):
    by_period = defaultdict(lambda: defaultdict(list))
    for period, revenue, expense, debt, _, score, _ in comparable_reports(db_path):
        if debt != 0:
            continue
        profit = revenue - expense
        if 5 * profit >= revenue:
            group = "margin_at_least_20pct"
        elif 0 <= 20 * profit <= revenue:
            group = "margin_0_to_5pct"
        elif 0 < -20 * profit <= revenue:
            group = "loss_up_to_5pct"
        elif -5 * profit >= revenue:
            group = "loss_at_least_20pct"
        else:
            continue
        # Прежний индекс в этой группе учитывал 44 балла наблюдаемых факторов:
        # 6 за дату, 8 за выручку, 12 за убыток и 18 за долг. Менялся лишь признак убытка.
        previous_score = round(100 * 12 * (expense > revenue) / 44, 2)
        by_period[period][group].append((previous_score, score))
    return compare_groups(by_period, [("margin_0_to_5pct", "margin_at_least_20pct"),
                                      ("loss_at_least_20pct", "loss_up_to_5pct")])


def registry_age_benchmark(db_path=REGISTRY):
    # У этих компаний нет долга, гранта или других отличающихся факторов.
    # Сопоставляем только одинаковую рентабельность в одном отчётном периоде.
    matched = defaultdict(lambda: defaultdict(list))
    for period, revenue, expense, debt, debt_flag, score, years in comparable_reports(db_path):
        if debt or years < 1:
            continue
        if years < 3:
            group = "1_to_3_years"
        elif years >= 5:
            group = "over_5_years"
        else:
            continue
        key = (period, Fraction(expense) / Fraction(revenue))
        # По документу обе записи старше года: возрастной вклад равен нулю.
        original = document_score(revenue, expense, debt, debt_flag)
        matched[key][group].append((original, score))
    return compare_groups(matched, [("1_to_3_years", "over_5_years")])


def roc_auc(observations):
    """Доля правильно упорядоченных пар классов, половина балла при равенстве."""
    negatives = sorted(score for loss, score in observations if not loss)
    positives = [score for loss, score in observations if loss]
    if not negatives or not positives:
        raise ValueError("Для ROC AUC нужны компании и с убытком, и без него")
    points = sum(bisect_left(negatives, s) + bisect_right(negatives, s) for s in positives)
    return points / (2 * len(negatives) * len(positives))


def hidden_expense_benchmark(db_path=REGISTRY):
    all_companies, hash_subset = [], []
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        snapshot = date.fromisoformat(db.execute("SELECT MAX(date(last_updated)) FROM features").fetchone()[0])
        for record in db.execute(_CANDIDATES):
            expense = record["expense_sum"]
            if not isinstance(expense, (int, float)) or not isfinite(expense) or expense < 0:
                continue
            # Сокрытие выполняется до вызова того же адаптера, что обслуживает API.
            score = assess_record({**record, "expense_sum": None}, snapshot)
            revenue = score["reported_income_rub"]
            if revenue is None:
                continue
            entry = registry_date(record["registry_date"])
            recent = entry is not None and registry_age(entry, snapshot) == 0
            grant = record["has_grants"] == 1 and record["grant_document"] == 1
            baseline = document_score(revenue, None, record["tax_debt_sum"], record["has_tax_debt"], grant, recent)
            result = (expense > revenue, baseline, score["risk_score"])
            all_companies.append(result)
            if int.from_bytes(sha256(record["inn"].encode()).digest(), "big") % 5 == 0:
                hash_subset.append(result)

    metrics = {}
    for label, rows in (("Весь срез", all_companies), ("Подвыборка по хешу ИНН", hash_subset)):
        # Обе формулы сравниваются на тех же ИНН с опубликованной оценкой.
        scored = [row for row in rows if row[2] is not None]
        losses = sum(loss for loss, _, _ in scored)
        document_auc = roc_auc([(loss, baseline) for loss, baseline, _ in scored])
        model_auc = roc_auc([(loss, candidate) for loss, _, candidate in scored])
        metrics[label] = (len(rows), len(scored), losses, document_auc, model_auc)
    return metrics


def next_year_loss_benchmark(db_path=REGISTRY):
    history = db_path.with_name("fns_turnover_history.sqlite3")
    if not history.is_file():
        return None
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("ATTACH DATABASE ? AS archive", (history.resolve().as_uri() + "?mode=ro",))
        db.execute("BEGIN")
        metadata = dict(db.execute("SELECT key, value FROM archive.metadata"))
        prior, current = int(metadata["previous_year"]), int(metadata["current_year"])
        if current != prior + 1:
            raise ValueError("Для временной проверки нужны два последовательных годовых отчёта")
        as_of = date(prior, 12, 31)
        texts = defaultdict(list)
        for inn, body in db.execute("SELECT inn, text FROM raw_documents WHERE event_type='revenue' AND event_date=?",
                                    (f"31.12.{current}",)):
            if isinstance(body, str):
                texts[inn].append(body)
        targets = {inn: _report_amounts(bodies) for inn, bodies in texts.items()}
        all_pairs, profitable = [], []
        query = """SELECT h.inn, h.previous, h.prior_expense, h.current, c.registry_date
                   FROM archive.turnover AS h JOIN companies AS c USING (inn)"""
        for inn, revenue, expense, matched_revenue, entry in db.execute(query):
            later_revenue, later_expense = targets.get(inn, (None, None))
            amounts = (revenue, expense, later_revenue, later_expense)
            if not all(isinstance(v, (int, float)) and isfinite(v) and v >= 0 for v in amounts):
                continue
            if later_revenue != matched_revenue:
                continue
            observed_since = registry_date(entry)
            known_entry = observed_since is not None and observed_since <= as_of
            years = (as_of - observed_since).days / 365.2425 if known_entry else None
            recent = known_entry and registry_age(observed_since, as_of) == 0
            # В обоих расчётах сведения о долге, директоре, гранте и штате
            # отсутствуют на дату исходного периода. Позднейшие флаги не читаются.
            baseline = document_score(revenue, expense, debt=None, debt_flag=None, recent_entry=recent)
            candidate = registry_risk(revenue, expense, tax_debt=None, has_tax_debt=None,
                                      disqualified=None, has_grants=None, age_years=years)["risk_score"]
            observed = (later_expense > later_revenue, baseline, candidate)
            all_pairs.append(observed)
            if revenue > expense:
                profitable.append(observed)

    metrics = {}
    for label, rows in (("Все сопоставленные отчёты", all_pairs), (f"Прибыль в {prior}", profitable)):
        losses = sum(loss for loss, _, _ in rows)
        if 0 < losses < len(rows):
            original_auc = roc_auc([(loss, original) for loss, original, _ in rows])
            revised_auc = roc_auc([(loss, score) for loss, _, score in rows])
        else:
            original_auc = revised_auc = None
        metrics[label] = (len(rows), losses, original_auc, revised_auc)
    return prior, current, metrics


def print_score_audit(db_path=REGISTRY):
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        snapshot = date.fromisoformat(db.execute("SELECT MAX(date(last_updated)) FROM features").fetchone()[0])
        records = {row["inn"]: row for row in read_registry_records(db, snapshot)}
    current = simulated_clients(records.values())
    assessed = {inn: assess_record(row, snapshot) for inn, row in records.items()}
    factors = {"operating_balance", "tax_debt_sum", "registry_date", "has_grants"}
    comparable = {inn for inn, row in assessed.items()
                  if (row["reported_income_rub"] or 0) > 0 and row["risk_factors"].keys() == factors}
    print("Положительный доход и одинаковые факторы | сопоставимы / всего | прибыль | убыток | долг"
          " | новая запись | грант | медиана покрытия, % | медиана индекса, %")
    for segment, pool in (("current", comparable & current), ("potential", comparable - current)):
        top = {r["inn"] for r in read_registry_portfolio(segment, db_path=db_path)["rows"]}
        for label, selection in (("Сегмент " + segment, pool), ("Топ " + segment, top)):
            ids = selection & comparable
            if not ids:
                print(label, f"0 / {len(selection)}", sep=" | ")
                continue
            group = [records[i] for i in ids]
            scores = [assessed[i] for i in ids]
            profits = sum(r["reported_income_rub"] > r["expense_sum"] for r in group)
            losses = sum(r["reported_income_rub"] < r["expense_sum"] for r in group)
            debts = sum(r["tax_debt_sum"] > 0 for r in group)
            recent = sum(registry_age(registry_date(r["registry_date"]), snapshot) == 0 for r in group)
            grants = sum(r["grant_document"] for r in group)
            print(label, f"{len(ids)} / {len(selection)}", profits, losses, debts, recent, grants,
                  median(row["risk_coverage"] for row in scores), median(row["risk_score"] for row in scores), sep=" | ")
        fixed_top = [records[i] for i in top & comparable]
        if fixed_top:
            print("Чувствительность на тех же ИНН", segment, len(fixed_top), sep=" | ")
            masked = [assess_record({**r, "has_tax_debt": None, "tax_debt_sum": None}, snapshot)["risk_score"]
                      for r in fixed_top]
            print("Медиана при неизвестном долге", f"{median(masked):.2f}", sep=" | ")
            for periods, months in ((24, 0.5), (12, 1), (6, 2)):
                # Подмена изолирована этой проверкой; фиксируем исходные ИНН, порядок и веса.
                with patch("portfolio.registry_risk.MONTHS_IN_YEAR", periods):
                    alternative = [assess_record(r, snapshot)["risk_score"] for r in fixed_top]
                print("Ориентир в месяцах", months, f"{median(alternative):.2f}", sep=" | ")


class RegistryBenchmarkTests(unittest.TestCase):
    def test_next_year_scores_use_only_prior_finances(self):
        # У исходно прибыльных компаний одинаковый балл документа; новая формула
        # различает их маржу. У одной исходно убыточной компании результат улучшился.
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "registry.sqlite3"
            cases = [("a", 10, 50), ("b", 99, 101), ("c", 120, 300), ("d", 110, 50)]
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("CREATE TABLE companies(inn, registry_date)")
                db.execute("CREATE TABLE raw_documents(inn, event_type, event_date, text)")
                for inn, _, later in cases:
                    db.execute("INSERT INTO companies VALUES (?, '01.01.2020')", (inn,))
                    db.execute("INSERT INTO raw_documents VALUES (?, 'revenue', '31.12.2025', ?)",
                               (inn, f"Доход: 100 руб., Расход: {later} руб."))
            with closing(sqlite3.connect(path.with_name("fns_turnover_history.sqlite3"))) as db, db:
                db.execute("CREATE TABLE metadata(key, value)")
                db.executemany("INSERT INTO metadata VALUES (?, ?)", [("previous_year", "2024"), ("current_year", "2025")])
                db.execute("CREATE TABLE turnover(inn, previous, prior_expense, current)")
                db.executemany("INSERT INTO turnover VALUES (?, 100, ?, 100)", [(i, e) for i, e, _ in cases])
            _, _, result = next_year_loss_benchmark(path)
        self.assertEqual(result["Все сопоставленные отчёты"], (4, 2, 0.5, 0.75))
        self.assertEqual(result["Прибыль в 2024"], (2, 1, 0.5, 1.0))

    def test_loss_scenarios_across_all_observed_ages(self):
        results = benchmark()
        for scenario in ("loss", "loss_and_debt"):
            pairs, document_wins, model_wins = results[scenario]
            with self.subTest(scenario=scenario):
                self.assertGreater(pairs, 0)
                self.assertEqual(document_wins, pairs)
                self.assertEqual(model_wins, pairs)

    def test_financial_scenarios_with_the_same_length_of_observation(self):
        for scenario, (pairs, document_wins, model_wins) in benchmark(match_age=True).items():
            with self.subTest(scenario=scenario):
                self.assertGreater(pairs, 0)
                self.assertEqual(document_wins, pairs)
                self.assertGreaterEqual(model_wins, document_wins)

    def test_auc_counts_ties_as_half(self):
        self.assertEqual(roc_auc([(False, 1), (False, 2), (True, 2)]), 0.75)

    def test_age_orders_financially_matched_companies(self):
        for pairs, original_wins, model_wins in registry_age_benchmark().values():
            self.assertGreater(pairs, 0)
            self.assertEqual(original_wins, 0)
            self.assertEqual(model_wins, pairs)

    def test_orders_companies_with_different_positive_margins_and_loss_depths(self):
        for scenario, (pairs, previous_wins, model_wins) in margin_benchmark().items():
            with self.subTest(scenario=scenario):
                self.assertGreater(pairs, 0)
                self.assertEqual(previous_wins, 0)
                self.assertEqual(model_wins, pairs)


if __name__ == "__main__":
    print("Сравнение с контрольной группой | пары | верно по документу | верно по модели")
    for scenario, counts in benchmark().items():
        print(scenario, *counts, sep=" | ")
    print("Те же финансовые признаки, совпадающий срок наблюдения | пары | верно по документу | верно по модели")
    for scenario, counts in benchmark(match_age=True).items():
        print(scenario, *counts, sep=" | ")
    print("Маржа при нулевом долге | пары | верно по прежнему индексу | верно по модели")
    for scenario, counts in margin_benchmark().items():
        print(scenario, *counts, sep=" | ")
    print("Срок в реестре при одинаковой марже без долга и гранта | пары | верно по документу | верно по модели")
    for scenario, counts in registry_age_benchmark().items():
        print(scenario, *counts, sep=" | ")
    print("Скрытые расходы, цель — бухгалтерский убыток | исходный объём | с оценкой | из них убыточные"
          " | ROC AUC документа | ROC AUC модели")
    for label, (size, scored, losses, document_auc, model_auc) in hidden_expense_benchmark().items():
        print(label, size, scored, losses, f"{document_auc:.4f}", f"{model_auc:.4f}", sep=" | ")
    forward = next_year_loss_benchmark()
    if forward is None:
        print("Проверка по двум годам ожидает архив ФНС.")
    else:
        prior, current, metrics = forward
        print(f"Признаки за {prior}, убыток за {current} | компании | убыточные | доля | ROC AUC документа | ROC AUC модели")
        for label, (size, losses, original, revised) in metrics.items():
            rate = f"{losses / size:.2%}" if size else "—"
            estimates = [f"{value:.4f}" if value is not None else "—" for value in (original, revised)]
            print(label, size, losses, rate, *estimates, sep=" | ")
    print_score_audit()
