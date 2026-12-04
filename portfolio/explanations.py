"""Факторы, определившие оценку конкретной компании, в единицах модели."""

from math import isfinite

from .scoring import RISK_WEIGHTS


REGISTRY_LABELS = {
    "operating_balance": "Запас прибыли или убыток",
    "revenue_sum": "Доход по отчётности",
    "tax_debt_sum": "Налоговая задолженность",
    "registry_date": "Срок нахождения в реестре",
    "has_grants": "Подтверждённый грант",
    "has_disqualified_director": "Дисквалификация руководителя",
    "worker_trend": "Динамика численности",
}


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
    return _leading([{"code": code, "label": label, "contribution": factors[code],
                      "evidence": facts.get(code, "")} for code, label in REGISTRY_LABELS.items()
                     if code in factors])


def news_drivers(news, weights, scale):
    """Вклад относительно нейтральной оценки. Знак и шкалу задаёт модель."""
    total = sum(abs(w) for w in weights.values())
    return _leading([{"code": code, "label": news[code]["title"],
                      "contribution": round(scale * news[code]["score"] * weight / total, 3),
                      "evidence": news[code]["text"]}
                     for code, weight in weights.items()])


def demo_drivers(segment, news, risk, selected_product):
    column = 0 if segment == "current" else 1
    risk_weights = {code: weights[column] for code, weights in RISK_WEIGHTS.items()}
    if risk is None:
        known = sum(w for code, w in risk_weights.items() if code in news and news[code]["score"] is not None)
        return {"risk_baseline": 50, "risk_coverage": round(100 * known / sum(risk_weights.values()), 2),
                "risk_drivers": [], "product_drivers": []}
    return {
        "risk_baseline": 50, "risk_coverage": 100,
        "risk_drivers": news_drivers(news, risk_weights, -50),
        "product_drivers": (news_drivers(news, selected_product.feature_weights, 100)
                            if segment == "potential" and selected_product is not None else []),
    }
