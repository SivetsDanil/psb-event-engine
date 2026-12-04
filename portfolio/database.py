"""Чтение одного согласованного среза SQLite и ранжирование клиентской группы."""

import sqlite3
from collections import defaultdict
from contextlib import closing
from pathlib import Path

from .scoring import evaluate, load_products, revenue_trend


ROOT = Path(__file__).resolve().parents[1]
DATABASE = ROOT / "data" / "portfolio.sqlite3"
PRODUCTS = ROOT / "data" / "products.json"
SEGMENTS = ("current", "potential")
LIMIT = 100


def read_portfolio(segment: str, db_path: Path = DATABASE, product_path: Path = PRODUCTS) -> dict:
    if segment not in SEGMENTS:
        raise ValueError("Неизвестная группа клиентов")
    products = load_products(product_path)
    scores = defaultdict(dict)
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        period_end = db.execute("SELECT period_end FROM snapshot WHERE id = 1").fetchone()[0]
        companies = db.execute("SELECT * FROM companies WHERE segment = ?", (segment,)).fetchall()
        records = db.execute(
            """SELECT n.inn, n.category_code, n.scaled_score
               FROM company_news AS n JOIN companies AS c ON c.inn = n.inn
               WHERE c.segment = ?""", (segment,),
        )
        for record in records:
            scores[record["inn"]][record["category_code"]] = record["scaled_score"]

    rows = []
    for company in companies:
        inn = company["inn"]
        turnover = company["turnover_rub"]
        assessment = evaluate(segment, turnover, company["exposure_rub"], scores[inn], products)
        rows.append({
            "inn": inn, "name": company["name"], "activity": company["activity"],
            "turnover_rub": turnover, "previous_turnover_rub": company["previous_turnover_rub"],
            "trend": revenue_trend(turnover, company["previous_turnover_rub"]),
            **assessment,
        })

    # В обеих группах сумма показана положительной величиной. У текущих это потери,
    # у возможных — доход. Незавершённые оценки следуют за всеми рассчитанными.
    rows.sort(key=lambda row: (row["amount_rub"] is None, -(row["amount_rub"] or 0), row["inn"]))
    return {"segment": segment, "period_end": period_end, "total": len(rows),
            "limit": LIMIT, "rows": rows[:LIMIT]}
