"""Чтение SQLite-выгрузки команды. Суммы отчётности представлены в рублях."""

import sqlite3
from contextlib import closing
from datetime import date
from hashlib import sha256
from pathlib import Path
from typing import Optional

from .database import LIMIT, PRODUCTS, ROOT, SEGMENTS
from .registry_risk import EXPOSURE_SHARE, assess_registry_risk, scenario_exposure
from .scoring import load_products, project_income, project_loss


REGISTRY = ROOT / "data" / "drones.db"


class UnknownProduct(ValueError):
    """Запрошенный код отсутствует в каталоге."""


# В features только одна сумма на ИНН. Дату можно установить, если по ИНН
# есть документ отчётности и все такие документы указывают один период.
_CANDIDATES = """
    WITH reports AS (
        SELECT inn, MIN(event_date) AS report_date
        FROM raw_documents WHERE event_type = 'revenue'
        GROUP BY inn
        HAVING COUNT(NULLIF(TRIM(event_date), '')) = COUNT(*) AND COUNT(DISTINCT event_date) = 1
    ), candidates AS (
        SELECT c.inn, c.name, c.region, c.okved, r.report_date,
               c.registry_date, f.expense_sum, f.has_tax_debt, f.tax_debt_sum,
               f.has_disqualified_director, f.has_grants,
               CASE WHEN r.report_date IS NOT NULL
                          AND typeof(f.revenue_sum) IN ('integer', 'real') AND f.revenue_sum >= 0
                    THEN f.revenue_sum END AS reported_income_rub
        FROM companies AS c
        LEFT JOIN features AS f ON f.inn = c.inn
        LEFT JOIN reports AS r ON r.inn = c.inn
    )
    SELECT * FROM candidates
"""


def simulated_clients(records):
    """Вернуть ровно четверть ИНН с округлением вниз, в порядке стабильного хеша."""
    inns = [row["inn"] for row in records]
    inns.sort(key=lambda inn: sha256(("psb-demo-clients-v1:" + inn).encode()).digest())
    return set(inns[:len(inns) // 4])


def read_registry_portfolio(segment: str, product_code: Optional[str] = None,
                            db_path: Path = REGISTRY, product_path: Path = PRODUCTS) -> dict:
    if segment not in SEGMENTS:
        raise ValueError("Неизвестная группа клиентов")
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA trusted_schema = OFF")
        db.execute("BEGIN")
        updated = db.execute("SELECT MAX(date(last_updated)) FROM features").fetchone()[0]
        records = db.execute(_CANDIDATES).fetchall()

    current = segment == "current"
    current_inns = simulated_clients(records)
    snapshot = date.fromisoformat(updated) if updated else None
    data = {"source": "registry", "segment": segment, "period_end": updated,
            "client_status_available": False, "client_assignment": "simulated",
            "total": 0, "with_report": 0, "limit": LIMIT}
    if not current:
        products = load_products(product_path)
        product = products[0] if product_code is None else next(
            (item for item in products if item.code == product_code), None
        )
        if product is None:
            raise UnknownProduct("Неизвестный продукт")
        data["product_code"] = product.code
        data["products"] = [{"code": p.code, "name": p.name} for p in products]
    rows = []
    for record in records:
        if (record["inn"] in current_inns) != current:
            continue
        income = record["reported_income_rub"]
        risk, factors = assess_registry_risk(record, income, snapshot)
        forecast = {"amount_rub": None, "calculation": None}
        action = None
        if current:
            if income is None:
                action = "Запросить отчётность"
            elif risk >= 40:
                action = "Проверить долговую нагрузку и отчётность"
            else:
                action = "Плановый мониторинг"
            if income is not None:
                forecast = project_loss(scenario_exposure(income), risk)
                forecast["calculation"]["exposure_share"] = float(EXPOSURE_SHARE)
        elif income is not None:
            forecast = project_income(income, product)
        rows.append({
            "inn": record["inn"], "name": record["name"], "region": record["region"],
            "okved": record["okved"], "report_date": record["report_date"],
            "reported_income_rub": income, "trend": None, "risk_score": risk, "risk_factors": factors,
            "recommendation": action, "scenario_product": None if current else product.name, **forecast,
        })
    rows.sort(key=lambda row: (row["amount_rub"] is None, -(row["amount_rub"] or 0),
                               -(row["reported_income_rub"] or 0), row["inn"]))
    data.update(total=len(rows), with_report=sum(row["reported_income_rub"] is not None for row in rows),
                rows=rows[:LIMIT])
    return data
