"""Факторы, определившие оценку конкретной компании, в единицах модели."""

from math import isfinite

from .registry_risk import NEWS_LIMIT_PP
from .scoring import RISK_WEIGHTS


REGISTRY_LABELS = {
    "operating_balance": "Запас прибыли или убыток",
    "revenue_sum": "Доход по отчётности",
    "tax_debt_sum": "Налоговая задолженность",
    "registry_date": "Срок нахождения в реестре",
    "has_grants": "Подтверждённый грант",
    "has_disqualified_director": "Дисквалификация руководителя",
    "worker_trend": "Динамика численности",
    "news_impact": "Подтверждённые новости",
}


# Максимум баллов фактора в индексе реестра. Грант лишь смягчает результат и в знаменатель не входит.
MAX_POINTS = {"operating_balance": 20, "revenue_sum": 8, "tax_debt_sum": 18, "registry_date": 6,
              "has_disqualified_director": 13, "worker_trend": 4}


def factor_levels(factors):
    """Насколько фактор близок к своему максимуму: high от половины, medium от четверти.

    Вклады приходят в процентных пунктах индекса. Знаменатель индекса — сумма максимумов
    наблюдаемых факторов, поэтому баллы фактора восстанавливаются без пересчёта формулы.
    """
    budget = sum(MAX_POINTS[code] for code in factors if code in MAX_POINTS)
    levels = {}
    for code, contribution in factors.items():
        if contribution < 0:
            levels[code] = "good"
        elif code == "news_impact" and contribution:
            share = contribution / NEWS_LIMIT_PP
            levels[code] = "high" if share >= 0.5 else "medium" if share >= 0.25 else "low"
        elif code not in MAX_POINTS:
            levels[code] = "neutral"
        else:
            share = contribution * budget / 100 / MAX_POINTS[code]
            levels[code] = "high" if share >= 0.5 else "medium" if share >= 0.25 else "low"
    return levels


def _rubles(value):
    number = f"{value:,.2f}".rstrip("0").rstrip(".")
    return number.replace(",", " ").replace(".", ",") + " ₽"


def _leading(drivers):
    # При равенстве вкладов сохраняется стабильный порядок критериев.
    return sorted(drivers, key=lambda x: -abs(x["contribution"]))[:3]


def registry_drivers(factors, evidence):
    revenue = evidence.get("revenue_rub")
    expense = evidence.get("expense_rub")
    debt = evidence.get("tax_debt_rub")
    facts = {}
    if revenue is not None:
        facts["revenue_sum"] = "За год отражён положительный доход." if revenue else "За год отражён нулевой доход."
        if expense is not None and expense >= 0:
            facts["operating_balance"] = f"Разница доходов и расходов за год — {_rubles(revenue - expense)}."
            if revenue > 0:
                margin = (revenue - expense) / revenue * 100
                if isfinite(margin):
                    margin_text = f"{margin:.2f}".replace(".", ",")
                    facts["operating_balance"] += f" Финансовый результат — {margin_text} % дохода."
    if debt is not None and debt > 0:
        facts["tax_debt_sum"] = f"В реестре зафиксирован долг {_rubles(debt)}."
        if revenue is not None and revenue > 0:
            months = f"{12 * debt / revenue:.2f}".replace(".", ",")
            facts["tax_debt_sum"] += f" Отношение долга к среднемесячному доходу — {months}."
    elif evidence.get("has_tax_debt"):
        facts["tax_debt_sum"] = "Зафиксирован налоговый долг без подтверждённой суммы."
    else:
        facts["tax_debt_sum"] = "В выгрузке налоговый долг не зафиксирован."
    if evidence.get("registry_date"):
        facts["registry_date"] = f"Дата включения в реестр — {evidence['registry_date']}."
    facts["has_grants"] = ("Получение гранта подтверждено документом."
                           if evidence.get("has_grant") else "В выгрузке нет документа о гранте.")
    if "news_impact" in factors:
        sources = evidence.get("news_sources", [])
        details = []
        for item in sources:
            impact = f"{100 * item['impact']:+.3f}".rstrip("0").rstrip(".").replace(".", ",")
            details.append(f"«{item['title']}». Сигнал с учётом источника {impact} по шкале от −100 до +100.")
        facts["news_impact"] = " ".join(details) or "Подтверждённая нейтральная оценка."
        if evidence.get("news_grant_overlap_pp", 0) > 0:
            facts["news_impact"] += " Часть эффекта гранта уже учтена по документу реестра."
    levels = factor_levels(factors)
    return _leading([{"code": code, "label": label, "contribution": factors[code], "level": levels[code],
                      "evidence": facts.get(code, "")} for code, label in REGISTRY_LABELS.items()
                     if code in factors])


def news_drivers(news, weights, scale):
    """Вклад относительно нейтральной оценки. Знак и шкалу задаёт модель."""
    total = sum(abs(w) for w in weights.values())
    return _leading([{"code": code, "label": news[code]["title"],
                      "contribution": round(scale * news[code]["score"] * weight / total, 3),
                      "evidence": news[code]["text"]}
                     for code, weight in weights.items() if code in news and news[code]["score"] is not None])


def demo_drivers(segment, news, risk, selected_product):
    column = 0 if segment == "current" else 1
    risk_weights = {code: weights[column] for code, weights in RISK_WEIGHTS.items()}
    known = sum(w for code, w in risk_weights.items() if code in news and news[code]["score"] is not None)
    return {
        "risk_baseline": 50, "risk_coverage": round(100 * known / sum(risk_weights.values()), 2),
        "risk_drivers": news_drivers(news, risk_weights, -50) if risk is not None else [],
        "product_drivers": (news_drivers(news, selected_product.feature_weights, 100)
                            if selected_product is not None else []),
    }
