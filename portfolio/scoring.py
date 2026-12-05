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


_PRODUCT_NEEDS = {
    'working_capital': ('orders', 'Положительный сигнал по заказам сочетается с ухудшением денежного потока или ликвидности.',
                        'Сверить даты поступлений и платежей по заказам, длительность разрыва и обслуживание действующих долгов.'),
    'leasing': ('equipment', 'Новость об обновлении оборудования даёт основание обсудить финансирование покупки.',
                'Уточнить цену предмета лизинга, источник оплаты, аванс и доступный платёж.'),
    'guarantee': ('tenders', 'Положительный сигнал об участии в закупках даёт повод проверить потребность в обеспечении.',
                  'Проверить требование об обеспечении, сумму и срок гарантии по документации закупки.'),
    'deposit': ('liquidity', 'Ликвидность улучшилась, оценка денежного потока нейтральная или положительная.',
                'По платёжному календарю проверить свободный остаток после обязательных выплат и срок размещения.'),
    'acquiring': ('retail', 'Положительный сигнал о розничных продажах поддерживает обсуждение приёма платежей.',
                  'Уточнить фактические карточные платежи, действующий тариф и долю потока, доступную банку.'),
}


def _need_observed(scores, code):
    """True — есть сигнал спроса; None — ключевого наблюдения пока нет."""
    primary = scores.get(_PRODUCT_NEEDS[code][0])
    if primary is not None and primary <= 0:
        return False
    if code == 'working_capital':
        cash_signals = [scores.get('cash_flow'), scores.get('liquidity')]
        if not any(value is not None and value < 0 for value in cash_signals):
            return None if None in cash_signals else False
    if code == 'deposit':
        cash_flow = scores.get('cash_flow')
        if cash_flow is None:
            return None
        if cash_flow < 0:
            return False
    return True if primary is not None else None


def tentative_product(offers, reasons, next_check):
    """Выбрать по доходу за год. При равенстве сохраняется предметный приоритет кандидатов."""
    ranked = sorted(offers, key=lambda offer: (offer[1] is None, -(offer[1] or 0)))
    product = ranked[0][0]
    estimates = [f'«{candidate.name}» — ' + format(amount, ',').replace(',', ' ') + ' ₽'
                 for candidate, amount in ranked if amount is not None]
    if len(estimates) > 1:
        reasons = [*reasons, 'За первые 12 месяцев при сделке ' + ', '.join(estimates) + '.']
    return product, {'status': 'ambiguous', 'product_code': product.code, 'product_name': product.name,
                     'uncertainty_label': 'Есть сомнения', 'reasons': reasons, 'next_check': next_check}


def _demo_offer(scores, products, turnover=None):
    # Каждый неизвестный сигнал может принимать любое значение от -1 до +1.
    # Границы сохраняют исходную шкалу при пропусках в данных.
    candidates = []
    for product in products:
        if product.code not in _PRODUCT_NEEDS:
            continue
        need = _need_observed(scores, product.code)
        if need is False:
            continue
        weights = product.feature_weights
        total = sum(abs(w) for w in weights.values())
        known = sum(Decimal(str(scores[k])) * w for k, w in weights.items() if scores.get(k) is not None)
        if need is None and not any(scores.get(k) is not None and scores[k] * w > 0
                                    for k, w in weights.items()):
            continue
        unknown = sum(abs(w) for k, w in weights.items() if scores.get(k) is None)
        lower = (Decimal(known) - unknown) / total
        upper = (Decimal(known) + unknown) / total
        if upper > 0:
            candidates.append((product, need, lower, upper))

    advice = {'status': 'insufficient', 'product_code': None, 'product_name': None,
              'reasons': ['В наблюдениях недостаточно положительных продуктовых признаков.'],
              'next_check': 'Уточнить ближайшую закупку, график платежей, свободные остатки и каналы продаж.'}
    for product, need, lower, upper in candidates:
        others = [high for other, _, _, high in candidates if other is not product]
        if need is True and lower > 0 and all(lower > high for high in others):
            reason, check = _PRODUCT_NEEDS[product.code][1:]
            if product.code in ('working_capital', 'leasing', 'guarantee') and (scores.get('payments') or 0) < 0:
                check += ' В новостях есть отрицательный сигнал по платежам. Проверить сроки и возможную просрочку.'
            return product, {'status': 'hypothesis', 'product_code': product.code, 'product_name': product.name,
                             'reasons': [reason], 'next_check': check}
    if candidates:
        supported = [(p, low, high) for p, need, low, high in candidates if need and low > 0]
        if supported:
            best_lower = max(low for _, low, _ in supported)
            contenders = [p for p, _, high in supported if high >= best_lower]
            # В учебном сценарии все суммы пропорциональны одному обороту компании.
            contenders.sort(key=lambda p: (-p.turnover_share * p.bank_rate, p.code))
            offers = [(p, project_income(turnover, p)['amount_rub'] if turnover is not None else None)
                      for p in contenders]
            reasons = [_PRODUCT_NEEDS[p.code][1] for p in contenders]
            return tentative_product(offers, reasons, 'Уточните у клиента приоритетную задачу и объём операции.')
        advice['reasons'] = ['Пропуски в оценках могут изменить выбор продукта.']
        advice['next_check'] = 'Подтвердить недостающие продуктовые признаки и повторить сравнение.'
    return None, advice


def choose_product(scores: Mapping[str, Optional[float]], products: Sequence[Product]) -> Optional[Product]:
    return _demo_offer(scores, products)[0]


def _rubles(amount: Decimal) -> int:
    return int(amount.to_integral_value(rounding=ROUND_HALF_UP))


def product_volume(turnover: Union[int, float], product: Product) -> int:
    return _rubles(Decimal(str(turnover)) * product.turnover_share)


def project_income(turnover: Union[int, float], product: Product) -> dict:
    """Объём и годовой доход банка по ставке из общего каталога."""
    volume = Decimal(str(turnover)) * product.turnover_share
    fee = product.code in ('guarantee', 'acquiring')
    return {
        "amount_rub": _rubles(volume * product.bank_rate),
        "note": ("За первые 12 месяцев при заключении сделки. Учебная доля оборота задаёт объём, "
                 "ставка — комиссию до расходов на обслуживание." if fee else
                 "За первые 12 месяцев при заключении сделки. Учебная доля оборота задаёт средний остаток, "
                 "ставка — процентную маржу после стоимости ресурсов, до потерь и расходов банка."),
        "calculation": {
            "product_code": product.code, "volume_label": product.volume_label, "volume_rub": _rubles(volume),
            "turnover_share": float(product.turnover_share), "bank_rate": float(product.bank_rate),
            "rate_label": 'Сценарная комиссия банка' if fee else 'Сценарная годовая маржа банка',
            "steps": [{'label': 'Учебная доля годового оборота для расчёта объёма',
                       'value': float(100 * product.turnover_share), 'unit': 'percent'}],
        },
    }


def income_scenario(turnover, product: Optional[Product]) -> dict:
    """Годовой доход и его исходные параметры в карточке компании."""
    forecast = (project_income(turnover, product) if turnover is not None and product is not None
                else {"amount_rub": None, "calculation": None})
    return {"product_code": product.code if product else None,
            "product_name": product.name if product else None,
            "turnover_rub": turnover, **forecast}


def project_loss(exposure: int, risk: Union[int, float]) -> dict:
    """Учебный сценарий потерь за 12 месяцев при заданном индексе риска."""
    amount = _rubles(Decimal(exposure) * Decimal(str(risk)) / 100 * LOSS_SHARE)
    return {"amount_rub": amount, "calculation": {"exposure_rub": exposure, "loss_share": float(LOSS_SHARE)}}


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
    risk = risk_score(scores, segment) if all(scores.get(code) is not None for code in RISK_WEIGHTS) else None
    product, advice = _demo_offer(scores, products, turnover)
    empty = {"amount_rub": None, "calculation": None}
    if segment == "current":
        return {"risk_score": risk, "recommendation": select_action(risk, scores) if risk is not None else None,
                "product_advice": advice, **(project_loss(exposure, risk) if risk is not None else empty)}
    return {"risk_score": risk, "recommendation": product.name if product else None, "product_advice": advice,
            **(project_income(turnover, product) if product else empty)}
