"""Демонстрационная модель. Денежные величины на входе и выходе — в рублях."""

import json
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Dict, Mapping, Optional, Sequence, Union


# Вес новости в риске банкротства текущего клиента и в риске вложений в возможного.
# Все признаки ориентированы одинаково: +1 благоприятно для компании, -1 неблагоприятно.
RISK_WEIGHTS = {
    "demand": (2, 5), "orders": (3, 5), "contracts": (2, 4), "tenders": (1, 2),
    "retail": (1, 2), "repeat_sales": (2, 3), "diversification": (2, 4),
    "output": (2, 3), "equipment": (1, 2), "capacity": (1, 2), "supplies": (2, 3),
    "staff": (1, 2), "service": (1, 2), "delivery": (2, 3), "margin": (4, 4),
    "liquidity": (5, 3), "cash_flow": (5, 3), "leverage": (5, 3),
    "payments": (6, 3), "disputes": (5, 3),
}
LOSS_SHARE = Decimal("0.45")


@dataclass(frozen=True)
class Product:
    code: str
    name: str
    volume_label: str
    turnover_share: Decimal
    bank_rate: Decimal
    feature_weights: Dict[str, int]


def load_products(path: Path) -> Sequence[Product]:
    with path.open(encoding="utf-8") as source:
        items = json.load(source, parse_float=Decimal)
    products = []
    for item in items:
        product = Product(**item)
        if not 0 <= product.turnover_share <= 1 or not 0 <= product.bank_rate <= 1:
            raise ValueError(f"Доли оборота и дохода должны быть от 0 до 1: {product.code}")
        weights = product.feature_weights
        if not sum(abs(weight) for weight in weights.values()) or weights.keys() - RISK_WEIGHTS.keys():
            raise ValueError(f"Проверьте признаки и веса продукта {product.code}")
        products.append(product)
    if not products or len({p.code for p in products}) != len(products):
        raise ValueError("Каталог продуктов пуст или содержит повторные коды")
    return products


def revenue_trend(current: int, previous: int) -> dict:
    if current == previous:
        return {"direction": "flat", "percent": 0.0}
    direction = "up" if current > previous else "down"
    change = round(100 * (current - previous) / previous, 1) if previous else None
    return {"direction": direction, "percent": change}


def risk_score(scores: Mapping[str, float], segment: str) -> int:
    column = 0 if segment == "current" else 1
    total = sum(weights[column] for weights in RISK_WEIGHTS.values())
    balance = sum(scores[code] * weights[column] for code, weights in RISK_WEIGHTS.items())
    return round(50 * (1 - balance / total))


def choose_product(scores: Mapping[str, float], products: Sequence[Product]) -> Product:
    def fit(product: Product) -> float:
        weights = product.feature_weights
        return sum(scores[k] * w for k, w in weights.items()) / sum(abs(w) for w in weights.values())

    # При одинаковой оценке приоритет у более раннего продукта в каталоге.
    return max(products, key=fit)


def _rubles(amount: Decimal) -> int:
    return int(amount.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def project_income(turnover: Union[int, float], product: Product) -> dict:
    """Объём и годовой доход банка по ставке из общего каталога."""
    volume = _rubles(Decimal(str(turnover)) * product.turnover_share)
    return {
        "amount_rub": _rubles(Decimal(volume) * product.bank_rate),
        "calculation": {
            "product_code": product.code, "volume_label": product.volume_label, "volume_rub": volume,
            "turnover_share": float(product.turnover_share), "bank_rate": float(product.bank_rate),
        },
    }


def select_action(risk: int, scores: Mapping[str, float]) -> str:
    if risk >= 65:
        if scores["payments"] < 0:
            return "Согласовать график платежей"
        return "Пересмотреть кредитный лимит"
    if risk >= 40:
        if scores["disputes"] < -0.5:
            return "Проверить судебные обязательства"
        return "Запросить свежую отчётность"
    return "Плановый мониторинг"


def evaluate(segment: str, turnover: int, exposure: int, scores: Mapping[str, Optional[float]],
             products: Sequence[Product]) -> dict:
    if any(scores.get(code) is None for code in RISK_WEIGHTS):
        return {"risk_score": None, "amount_rub": None, "recommendation": None, "calculation": None}

    risk = risk_score(scores, segment)
    if segment == "current":
        # Учебный сценарий потерь по текущей задолженности за следующие 12 месяцев.
        amount = _rubles(Decimal(exposure) * Decimal(risk) / 100 * LOSS_SHARE)
        return {
            "risk_score": risk, "amount_rub": amount, "recommendation": select_action(risk, scores),
            "calculation": {"exposure_rub": exposure, "loss_share": float(LOSS_SHARE)},
        }

    product = choose_product(scores, products)
    return {
        "risk_score": risk, "recommendation": product.name, **project_income(turnover, product),
    }
