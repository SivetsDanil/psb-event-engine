"""Индекс подтверждённых признаков риска в выгрузке МСП. Шкала от 0 до 100 %."""

from math import isfinite


# Относительные веса из таблицы критериев, в сотых долях. Налоговый долг —
# один фактор: его сумму и признак наличия складывать нельзя.
WEIGHTS = {
    "registry_date": 6,
    "revenue_sum": 8,
    "expense_sum": 12,
    "tax_debt_sum": 18,
    "has_disqualified_director": 13,
    "worker_trend": 4,
}
DEBT_FLAG_WEIGHT = 8
GRANT_CREDIT = 6
# A maximum confirmed event can move the index by almost one medium risk
# band (40–65). This is an expert scenario limit on the 100-point scale.
NEWS_LIMIT_PP = 24
MONTHS_IN_YEAR = 12
OPERATING_WEIGHT = WEIGHTS["revenue_sum"] + WEIGHTS["expense_sum"]


def _amount(value):
    return value if isinstance(value, (int, float)) and isfinite(value) and value >= 0 else None


def _operating_points(revenue, expense):
    """Запас прибыли в месяцах расходов или дефицит в месяцах выручки."""
    if revenue is None:
        return None, 0
    no_income = WEIGHTS["revenue_sum"] if revenue == 0 else 0
    if expense is None:
        return no_income, WEIGHTS["revenue_sum"]
    if revenue == expense == 0:
        return no_income, OPERATING_WEIGHT
    scale = max(revenue, expense)
    balance = (revenue - expense) / scale
    monthly_flow = (min(revenue, expense) / scale) / MONTHS_IN_YEAR
    # В точке безубыточности нагрузка равна 1/2. Запас на месяц
    # расходов даёт 1/4, дефицит в месяц выручки — 3/4.
    pressure = (1 - balance / (abs(balance) + monthly_flow)) / 2
    return OPERATING_WEIGHT * pressure, OPERATING_WEIGHT


def registry_risk(revenue, expense, tax_debt, has_tax_debt, disqualified, has_grants,
                  worker_trend=None, age_years=None):
    """Вернуть индекс, покрытие и знаковые вклады в процентных пунктах.

    None обозначает отсутствие наблюдения. worker_trend передаётся только для
    сопоставимых замеров: -1 при сокращении, 0 при стабильности, +1 при росте.
    age_years — подтверждённый срок в годах на дату среза, включая долю года.
    При использовании даты включения в реестр это нижняя граница срока деятельности.
    """
    revenue, expense, tax_debt = map(_amount, (revenue, expense, tax_debt))
    debt_recorded = (tax_debt is not None and tax_debt > 0) or has_tax_debt == 1
    debt_weight_known = WEIGHTS["tax_debt_sum"]
    if debt_recorded and (revenue is None or not tax_debt):
        # Наличие долга подтверждено, но для его величины нет базы сравнения.
        debt_points = DEBT_FLAG_WEIGHT
        debt_weight_known = DEBT_FLAG_WEIGHT
    elif debt_recorded:
        # Один месяц средней выручки в долге даёт половину веса.
        share = 1 / (1 + (revenue / tax_debt) / MONTHS_IN_YEAR)
        debt_points = WEIGHTS["tax_debt_sum"] * share
    elif tax_debt == 0 or has_tax_debt == 0:
        debt_points = 0
    else:
        debt_points = None

    age = None if isinstance(age_years, bool) else _amount(age_years)
    signals = {
        # Один год наблюдений уменьшает исходный максимум вдвое. После пяти
        # лет остаётся один балл из шести. Вес меняется плавно между годовщинами.
        "registry_date": 1 / (1 + age) if age is not None else None,
        "has_disqualified_director": disqualified,
        "worker_trend": -worker_trend if worker_trend in (-1, 0, 1) else None,
    }
    points = {code: WEIGHTS[code] * signal for code, signal in signals.items()
              if signal is not None}
    if debt_points is not None:
        points["tax_debt_sum"] = debt_points
    budget = sum(WEIGHTS[code] for code in points)
    operating, operating_budget = _operating_points(revenue, expense)
    if operating is not None:
        points["operating_balance" if expense is not None else "revenue_sum"] = operating
        budget += operating_budget
    known = budget
    if debt_points is not None:
        known -= WEIGHTS["tax_debt_sum"] - debt_weight_known
    if has_grants is not None:
        # Поддержка смягчает только измеренную операционную нагрузку.
        # Суммы гранта для погашения долга в выгрузке нет.
        credit = GRANT_CREDIT * operating / OPERATING_WEIGHT if has_grants and operating is not None else 0
        points["has_grants"] = -credit
        known += GRANT_CREDIT
    coverage = round(100 * known / (sum(WEIGHTS.values()) + GRANT_CREDIT), 2)

    # Без измеримого финансового результата оценка возможна только при прямом
    # неблагоприятном факте. Одна положительная выручка при неизвестных расходах
    # не подтверждает, что компания покрывает расходы.
    reported_result = revenue is not None and (expense is not None or revenue == 0)
    if not reported_result and not debt_recorded and disqualified != 1:
        return {"risk_score": None, "risk_coverage": coverage, "risk_factors": {}}
    score = 100 * sum(points.values()) / budget
    return {
        "risk_score": round(max(0, min(100, score)), 2),
        "risk_coverage": coverage,
        "risk_factors": {code: round(100 * value / budget, 3) for code, value in points.items()},
    }


def apply_news_to_risk(assessment, signals):
    """Apply at most one adverse and one favorable effect to a published financial index."""
    base = assessment["risk_score"]
    assessment["risk_base_score"] = base
    assessment["risk_news_delta_pp"] = None if base is None else 0
    if base is None or signals is None:
        return
    factors = assessment["risk_factors"]
    adverse = -NEWS_LIMIT_PP * signals["negative"]["impact"] if "negative" in signals else 0
    favorable = NEWS_LIMIT_PP * signals["positive"]["impact"] if "positive" in signals else 0
    grant_credit = abs(factors.get("has_grants", 0))
    grant = NEWS_LIMIT_PP * signals["grant"]["impact"] if "grant" in signals else 0
    extra_grant = max(0, grant - grant_credit)
    relief = max(favorable, extra_grant)
    adjusted = max(0, min(100, base + adverse - relief))
    assessment["risk_score"] = round(adjusted, 2)
    assessment["risk_news_delta_pp"] = round(assessment["risk_score"] - base, 2)
    factors["news_impact"] = round(adjusted - base, 3)
    if "risk_evidence" in assessment:
        contributing = []
        if adverse:
            contributing.append(signals["negative"])
        if favorable and favorable >= extra_grant:
            contributing.append(signals["positive"])
        elif grant:
            contributing.append(signals["grant"])
        evidence = assessment["risk_evidence"]
        evidence["news_sources"] = [{"title": item["title"], "url": item["url"], "source": item["source"],
                                     "impact": item["impact"]} for item in contributing]
        evidence["news_grant_overlap_pp"] = min(grant_credit, grant) if grant > 0 and extra_grant >= favorable else 0
