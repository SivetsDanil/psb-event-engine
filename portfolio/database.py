"""Чтение одного согласованного среза SQLite и ранжирование клиентской группы."""

import sqlite3
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from typing import Optional

from .explanations import demo_drivers
from .scoring import evaluate, income_scenario, load_products, revenue_trend


ROOT = Path(__file__).resolve().parents[1]
DATABASE = ROOT / "data" / "portfolio.sqlite3"
PRODUCTS = ROOT / "data" / "products.json"
SEGMENTS = ("current", "potential")
LIMIT = 100


def read_portfolio(segment: str, db_path: Path = DATABASE, product_path: Path = PRODUCTS,
                   *, inn: Optional[str] = None, has_news: bool = False) -> dict:
    if segment not in SEGMENTS:
        raise ValueError("Неизвестная группа клиентов")
    products = load_products(product_path)
    scores = defaultdict(dict)
    news = {}
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        period_end = db.execute("SELECT period_end FROM snapshot WHERE id = 1").fetchone()[0]
        where = "WHERE c.segment = ?"
        params = (segment,)
        if inn is not None:
            where += " AND c.inn = ?"
            params = (segment, inn)
        companies = db.execute("SELECT * FROM companies c " + where, params).fetchall()
        records = db.execute(
            """SELECT n.inn, n.category_code, n.scaled_score, n.news_text, t.title
               FROM company_news AS n JOIN companies AS c ON c.inn = n.inn
               JOIN categories AS t ON t.code = n.category_code """ + where, params,
        )
        for record in records:
            scores[record["inn"]][record["category_code"]] = record["scaled_score"]
            if inn is not None:
                news[record["category_code"]] = {"title": record["title"], "text": record["news_text"],
                                                 "score": record["scaled_score"]}

    rows = []
    for company in companies:
        if has_news and company["inn"] not in scores:
            continue
        turnover = company["turnover_rub"]
        assessment = evaluate(segment, turnover, company["exposure_rub"], scores[company["inn"]], products)
        row = {
            "inn": company["inn"], "name": company["name"], "activity": company["activity"],
            "turnover_rub": turnover, "previous_turnover_rub": company["previous_turnover_rub"],
            "trend": revenue_trend(turnover, company["previous_turnover_rub"]),
            **assessment,
        }
        if inn is not None:
            code = assessment["product_advice"]["product_code"]
            product = next((p for p in products if p.code == code), None)
            row["income_scenario"] = income_scenario(turnover, product)
            row.update(demo_drivers(segment, news, row["risk_score"], product))
        rows.append(row)

    # В обеих группах сумма показана положительной величиной. У текущих это потери,
    # у возможных — доход. Незавершённые оценки следуют за всеми рассчитанными.
    rows.sort(key=lambda row: (row["amount_rub"] is None, -(row["amount_rub"] or 0), row["inn"]))
    data = {"segment": segment, "period_end": period_end, "total": len(companies),
            "limit": LIMIT, "rows": rows[:LIMIT]}
    if has_news:
        data["matched"] = len(rows)
    return data
