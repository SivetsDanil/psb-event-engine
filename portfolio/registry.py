"""Чтение SQLite-выгрузки команды. Суммы отчётности представлены в рублях."""

import logging
import re
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import date
from hashlib import sha256
from math import isfinite
from pathlib import Path
from typing import Optional

from news_mvp.parser import read_portfolio_news

from .database import LIMIT, PRODUCTS, ROOT, SEGMENTS
from .explanations import registry_drivers
from .product_advice import recommend_product, tax_debt_for_offer
from .registry_income import OPERATION_LABELS, registry_income
from .registry_risk import apply_news_to_risk, registry_risk
from .scoring import load_products, product_volume, project_loss, revenue_trend
from .turnover_history import add_historical_trend, financial_trend, load_history
from .workspace import inns_with_trigger_news


REGISTRY = ROOT / "data" / "drones.db"


class UnknownProduct(ValueError):
    """Запрошенный код отсутствует в каталоге."""


SORTS = ("amount", "risk")


def _sort_key(sort: str, descending: bool, current: bool, product_code: str):
    """При любом направлении строки без числа идут после рассчитанных."""
    sign = -1 if descending else 1
    if sort == "risk":
        return lambda row: (row["risk_score"] is None, sign * (row["risk_score"] or 0), -(row["amount_rub"] or 0), row["inn"])

    def amount_key(row):
        amount = row["amount_rub"]
        if amount is None and not current:
            suggested = row["product_advice"]["product_code"]
            relevant = bool(suggested) and product_code in ("auto", suggested)
            return (True, 0, not relevant, 0, row["inn"])
        return (amount is None, sign * (amount or 0), False, -(row["reported_income_rub"] or 0), row["inn"])

    return amount_key


def merge_registry_lists(data, examples, sort, descending):
    """Объединить две уже отфильтрованные выборки с общей сортировкой и лимитом."""
    key = _sort_key(sort, descending, data["segment"] == "current", data["product_code"])
    data["rows"] = sorted(data["rows"] + examples["rows"], key=key)[:data["limit"]]
    for field in ("total", "scored", "with_report", "with_advice", "with_estimate", "matched"):
        if field in data:
            data[field] += examples[field]


# В features только одна сумма на ИНН. Дату можно установить, если по ИНН
# есть документ отчётности и все такие документы указывают один период.
_CANDIDATES = """
    WITH reports AS (
        SELECT inn, MIN(event_date) AS report_date
        FROM raw_documents WHERE event_type = 'revenue'
        GROUP BY inn
        HAVING COUNT(NULLIF(TRIM(event_date), '')) = COUNT(*) AND COUNT(DISTINCT event_date) = 1
    ), grants AS (
        SELECT DISTINCT inn FROM raw_documents WHERE event_type = 'grant'
    ), candidates AS (
        SELECT c.inn, c.name, c.region, c.okved, r.report_date,
               c.registry_date, f.expense_sum, f.has_tax_debt, f.tax_debt_sum,
               f.has_grants, g.inn IS NOT NULL AS grant_document,
               {tender_wins} AS tender_wins_count,
               CASE WHEN r.report_date IS NOT NULL
                          AND typeof(f.revenue_sum) IN ('integer', 'real') AND f.revenue_sum >= 0
                    THEN f.revenue_sum END AS reported_income_rub
        FROM companies AS c
        LEFT JOIN features AS f ON f.inn = c.inn
        LEFT JOIN reports AS r ON r.inn = c.inn
        LEFT JOIN grants AS g ON g.inn = c.inn
    )
    SELECT * FROM candidates
"""


def simulated_clients(records):
    """Вернуть ровно четверть ИНН с округлением вниз, в порядке стабильного хеша."""
    inns = [row["inn"] for row in records]
    inns.sort(key=lambda inn: sha256(("psb-demo-clients-v1:" + inn).encode()).digest())
    return set(inns[:len(inns) // 4])


def registry_date(value):
    """Даты событий ФНС и включения в реестр имеют формат ДД.ММ.ГГГГ."""
    if not isinstance(value, str) or len(value) != 10 or value[2] != "." or value[5] != ".":
        return None
    try:
        return date.fromisoformat("-".join(reversed(value.split("."))))
    except ValueError:
        return None


_REPORT_AMOUNT = re.compile(
    r"\b(Доход|Расход):\s*(-?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]{1,2})?)\s+руб\.",
    re.IGNORECASE,
)


def _report_amounts(texts):
    """Сумма подтверждена, если все её числовые наблюдения за период совпадают."""
    amounts = {"доход": set(), "расход": set()}
    for text in texts:
        for label, amount in _REPORT_AMOUNT.findall(text):
            number = float(amount.replace(",", ""))
            if isfinite(number):
                amounts[label.lower()].add(number)
    return tuple(next(iter(values)) if len(values) == 1 else None for values in amounts.values())


def _financial_history(record, periods):
    history = {"report_count": len(periods), "previous_report_date": None, "previous_turnover_rub": None,
               "previous_expense_rub": None, "trend": None, "trend_unavailable_reason": None,
               "_missing_previous_report": False}
    if not periods:
        return {**history, "reported_income_rub": None, "expense_sum": None, "report_date": None,
                "trend_unavailable_reason": "Нет датированного финансового отчёта на дату среза."}

    year_ends = {period.year: period for period in periods if (period.month, period.day) == (12, 31)}
    if not year_ends:
        return {**history, "reported_income_rub": None, "expense_sum": None, "report_date": None,
                "trend_unavailable_reason": "Нет годовой отчётности на 31 декабря."}
    latest = max(year_ends.values())
    texts = periods[latest]
    stamp = latest.strftime("%d.%m.%Y")
    if not texts and record["report_date"] == stamp:
        # Старые выгрузки содержат даты документов без текста. У агрегата features
        # есть однозначный период только при единственной дате всех документов по ИНН.
        income, expense = record["reported_income_rub"], record["expense_sum"]
    else:
        income, expense = _report_amounts(texts)
    income = income if isinstance(income, (int, float)) and isfinite(income) and income >= 0 else None
    expense = expense if isinstance(expense, (int, float)) and isfinite(expense) else None
    history.update(reported_income_rub=income, expense_sum=expense, report_date=stamp)
    history["_missing_previous_report"] = income is not None and latest.year - 1 not in year_ends
    if income is None:
        history["trend_unavailable_reason"] = "За последний период нет однозначной суммы дохода."
    elif len(periods) == 1:
        history["trend_unavailable_reason"] = "В реестре есть отчёт только за один период."
    else:
        previous = year_ends.get(latest.year - 1)
        if previous is None:
            history["trend_unavailable_reason"] = "Нет годового отчёта за предыдущий календарный год."
        else:
            previous_income, previous_expense = _report_amounts(periods[previous])
            if previous_income is None or previous_income < 0:
                history["trend_unavailable_reason"] = "За предыдущий год нет однозначной суммы дохода."
            else:
                history.update(previous_report_date=previous.strftime("%d.%m.%Y"), previous_expense_rub=previous_expense,
                               previous_turnover_rub=previous_income, trend=revenue_trend(income, previous_income))
    return history


def read_registry_records(db, snapshot, *, selected_inn=None):
    """Привязать доход и расходы к датам первичных документов в открытом срезе."""
    columns = {row["name"] for row in db.execute("PRAGMA table_info(raw_documents)")}
    document_text = "text" if "text" in columns else "NULL"
    query = f"SELECT inn, event_date, {document_text} FROM raw_documents WHERE event_type = 'revenue'"
    feature_columns = {row["name"] for row in db.execute("PRAGMA table_info(features)")}
    candidates = _CANDIDATES.format(tender_wins="f.tender_wins_count" if "tender_wins_count" in feature_columns else "NULL")
    params = ()
    if selected_inn is not None:
        query += " AND inn = ?"
        candidates += " WHERE inn = ?"
        params = (selected_inn,)
    documents = db.execute(query, params)
    reports = defaultdict(lambda: defaultdict(list))
    for inn, event_date, body in documents:
        period = registry_date(event_date)
        if period is not None and (snapshot is None or period <= snapshot):
            texts = reports[inn][period]
            if isinstance(body, str) and body.strip():
                texts.append(body)
    for record in db.execute(candidates, params):
        yield {**record, **_financial_history(record, reports.get(record["inn"], {}))}


def assess_record(record, snapshot, *, include_evidence=False):
    report = registry_date(record["report_date"])
    income = record["reported_income_rub"]
    if report is None or (snapshot is not None and report > snapshot) or income is None or not isfinite(income):
        income = None
    expense = record["expense_sum"] if income is not None else None

    entry = registry_date(record["registry_date"])
    age_years = None
    age_months = None
    if entry is not None and snapshot is not None and entry <= snapshot:
        age_years = (snapshot - entry).days / 365.2425
        age_months = (snapshot.year - entry.year) * 12 + snapshot.month - entry.month - (snapshot.day < entry.day)
    grant = record["grant_document"] if record["grant_document"] == record["has_grants"] else None
    debt, debt_flag = record["tax_debt_sum"], record["has_tax_debt"]
    if income is None:
        # По компаниям без отчёта видны отдельные положительные наблюдения,
        # но дефолтные нули выгрузки не подтверждают отсутствие долга или гранта.
        debt = None if debt == 0 else debt
        debt_flag = None if debt_flag == 0 else debt_flag
        grant = None if grant == 0 else grant
    # История штата не содержит дат двух наблюдений. Источника проверки
    # дисквалификаций в этой выгрузке также нет.
    result = registry_risk(income, expense, debt, debt_flag,
                           disqualified=None, has_grants=grant, age_years=age_years)
    if include_evidence:
        result["risk_evidence"] = {
            "revenue_rub": income,
            "expense_rub": expense if isinstance(expense, (int, float)) and isfinite(expense) and expense >= 0 else None,
            "tax_debt_rub": debt if isinstance(debt, (int, float)) and isfinite(debt) and debt >= 0 else None,
            "has_tax_debt": bool(debt_flag) if debt_flag in (0, 1) else None,
            "registry_date": record["registry_date"] if age_years is not None else None,
            "registry_age_years": age_months // 12 if age_months is not None else None,
            "registry_age_months": age_months, "has_grant": bool(grant) if grant is not None else None,
            "worker_trend": None, "disqualified": None,
        }
    return {"report_date": record["report_date"] if income is not None else None,
            "reported_income_rub": income, **result}


def company_names(inns=None, db_path: Path = REGISTRY) -> dict:
    """ИНН → наименование из выгрузки. Без списка ИНН возвращаются все компании."""
    if not db_path.is_file():
        return {}
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if inns is None:
            return dict(db.execute("SELECT inn, name FROM companies"))
        wanted, names = list(dict.fromkeys(inns)), {}
        for start in range(0, len(wanted), 500):
            chunk = wanted[start:start + 500]
            names.update(db.execute("SELECT inn, name FROM companies WHERE inn IN (%s)" % ",".join("?" * len(chunk)),
                                    chunk))
        return names


def read_registry_portfolio(segment: str, product_code: Optional[str] = None,
                            db_path: Path = REGISTRY, product_path: Path = PRODUCTS, *,
                            inn=None, operation_volume=None, query: Optional[str] = None, news_path=None,
                            sort: str = "amount", descending: bool = True,
                            has_news: bool = False, workspace_path: Optional[Path] = None,
                            news_on: Optional[date] = None) -> dict:
    if segment not in SEGMENTS:
        raise ValueError("Неизвестная группа клиентов")
    if sort not in SORTS:
        raise ValueError("Неизвестная сортировка")
    current = segment == "current"
    products = load_products(product_path)
    available = db_path.is_file()
    data = {"source": "registry", "segment": segment, "period_end": None, "available": available,
            "client_status_available": False, "client_assignment": "simulated",
            "total": 0, "with_report": 0, "scored": 0, "limit": LIMIT, "rows": []}
    catalog = {p.code: p for p in products}
    mode = product_code or "auto"
    if mode != "auto" and mode not in catalog:
        raise UnknownProduct("Неизвестный продукт")
    if operation_volume is not None and (inn is None or mode == "auto"):
        raise ValueError("Для параметра сделки выберите компанию и продукт")
    data.update(product_code=mode, products=[{"code": p.code, "name": p.name,
                                              "operation_label": OPERATION_LABELS.get(p.code)} for p in products],
                with_advice=0, with_estimate=0)
    needle = (query or "").strip().casefold()
    if needle or has_news:
        data["matched"] = 0
    if not available:
        return data
    # Условную задолженность считаем по параметрам оборотного кредита из каталога.
    credit = catalog.get("working_capital")
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA trusted_schema = OFF")
        db.execute("BEGIN")
        updated = db.execute("SELECT MAX(date(last_updated)) FROM features").fetchone()[0]
        snapshot = date.fromisoformat(updated) if updated else None
        history = load_history(db, db_path.with_name("fns_turnover_history.sqlite3"), inn)
        records = list(read_registry_records(db, snapshot, selected_inn=inn))
        for record in records:
            add_historical_trend(record, history)
        # Членство в группе определяется всем реестром, даже при прямом переходе по ИНН.
        current_inns = simulated_clients(records if inn is None else db.execute("SELECT inn FROM companies"))
    data["period_end"] = updated
    try:
        signals, news_card = read_portfolio_news(news_path or db_path.with_name("news.sqlite3"),
                                                inn=inn, on_date=news_on or date.today())
    except (OSError, sqlite3.Error, ValueError) as error:
        logging.getLogger(__name__).warning("Ошибка чтения новостной базы: %s", error)
        signals, news_card = {}, {"status": "unavailable", "items": [], "as_of": None}
    data["news_as_of"] = news_card["as_of"]
    rows = []
    for record in records:
        if (record["inn"] in current_inns) != current:
            continue
        assessment = assess_record(record, snapshot, include_evidence=inn is not None)
        apply_news_to_risk(assessment, signals.get(record["inn"]))
        income = assessment["reported_income_rub"]
        risk = assessment["risk_score"]
        forecast = {"amount_rub": None, "calculation": None}
        action = None
        if current:
            if income is None or risk is None:
                action = "Запросить отчётность"
            elif risk >= 40:
                action = "Проверить долговую нагрузку и отчётность"
            else:
                action = "Плановый мониторинг"
            if income is not None and risk is not None and credit is not None:
                forecast = project_loss(product_volume(income, credit), risk)
                forecast["calculation"]["exposure_share"] = float(credit.turnover_share)
        advice = recommend_product(record, products, as_of=snapshot)
        data["with_advice"] += bool(advice["product_code"])
        product = None
        if not current or inn is not None:
            product = catalog.get(advice["product_code"] if mode == "auto" else mode)
            offer = registry_income(income, record["expense_sum"], tax_debt_for_offer(record), product,
                                    previous_revenue=record["previous_turnover_rub"],
                                    previous_expense=record["previous_expense_rub"],
                                    operation_volume=operation_volume)
            if not current:
                forecast = {key: offer[key] for key in ("amount_rub", "calculation")}
                action = advice["product_name"]
                data["with_estimate"] += offer["amount_rub"] is not None
        if inn is not None:
            assessment["news"] = news_card
            assessment["income_scenario"] = offer
            assessment["risk_drivers"] = registry_drivers(assessment["risk_factors"], assessment["risk_evidence"])
            assessment["risk_baseline"] = 0
            assessment["product_drivers"] = []
        rows.append({
            "inn": record["inn"], "name": record["name"], "region": record["region"],
            "okved": record["okved"], "turnover_rub": income, "previous_turnover_rub": record["previous_turnover_rub"],
            "previous_report_date": record["previous_report_date"], "report_count": record["report_count"],
            "financial_trend": financial_trend(record),
            "trend": record["trend"], "trend_unavailable_reason": record["trend_unavailable_reason"], **assessment,
            "recommendation": action, "scenario_product": product.name if product else None,
            "product_advice": advice, **forecast,
        })
    # Сортировка всей группы выполняется до отбора первых строк.
    rows.sort(key=_sort_key(sort, descending, current, mode))
    data.update(total=len(rows), with_report=sum(row["reported_income_rub"] is not None for row in rows),
                scored=sum(row["risk_score"] is not None for row in rows))
    if has_news:
        # Даже нейтральная публикация имеет ключ ИНН в signals.
        news_inns = set(signals)
        if workspace_path is not None:
            news_inns.update(inns_with_trigger_news(workspace_path))
        rows = [row for row in rows if row["inn"] in news_inns]
    if needle:
        # Поиск по ИНН или названию применяется после ранжирования всей группы.
        rows = [row for row in rows if needle in row["inn"] or needle in (row["name"] or "").casefold()]
    if needle or has_news:
        data["matched"] = len(rows)
    data["rows"] = rows[:LIMIT]
    return data
