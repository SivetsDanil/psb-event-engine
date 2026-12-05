"""Подбор темы разговора с МСП по наблюдаемым признакам реестра."""

import re
from datetime import date
from decimal import Decimal
from math import isfinite

from .registry_income import MONTHS, financing_capacity, registry_income, sustainable_surplus
from .scoring import tentative_product


_RETAIL_STORE = re.compile(r"47\.[1-7]\d?(?:\.\d{1,2})?")


def _amount(record, key):
    value = record.get(key)
    if type(value) in (int, float) and isfinite(value) and value >= 0:
        return Decimal(str(value))
    return None


def tax_debt_for_offer(record):
    """Расчёт сделки использует согласованные сумму и признак задолженности."""
    debt = _amount(record, "tax_debt_sum")
    flag = record.get("has_tax_debt")
    if debt is None or flag not in (None, 0, 1):
        return None
    if flag is not None and bool(flag) != (debt > 0):
        return None
    return debt


def _year_end(value):
    if not isinstance(value, str) or not re.fullmatch(r"31\.12\.\d{4}", value):
        return None
    year = int(value[-4:])
    return date(year, 12, 31) if year else None


def _rubles(value):
    return f"{value:,.0f}".replace(",", " ") + " ₽"


def _advice(status, reasons, next_check, product=None):
    return {"status": status, "product_code": product.code if product else None,
            "product_name": product.name if product else None, "reasons": reasons, "next_check": next_check}


def recommend_product(record, products, *, as_of=None):
    """Вернуть гипотезу о потребности. Спорные варианты сравниваются по доходу банка за год.

    record содержит датированные годовые суммы после сверки с источниками. Один
    месяц расходов — экспертная граница существенности с тем же горизонтом,
    что у сценария оборотного финансирования. Вероятность сделки не оценивается.
    """
    catalog = {p.code: p for p in products}
    latest = _year_end(record.get("report_date"))
    recent = latest is not None and (as_of is None or
                                      (latest <= as_of and as_of.year - latest.year <= 2))
    income = _amount(record, "reported_income_rub")
    tender_wins = _amount(record, "tender_wins_count")
    specific = []
    if "guarantee" in catalog and tender_wins and tender_wins == int(tender_wins):
        specific.append(("guarantee", f"Количество выигранных закупок по сведениям реестра — {int(tender_wins)}.",
                         "Уточнить действующий тендер или контракт, требование обеспечения, сумму и срок."))
    okved = str(record.get("okved") or "")
    if "acquiring" in catalog and recent and income and _RETAIL_STORE.fullmatch(okved):
        specific.append(("acquiring", f"Основной ОКВЭД {okved} относится к розничной торговле в магазинах. "
                         f"В отчёте за {latest.year} год есть положительный доход.",
                         "Уточнить оборот в точках продаж, способы оплаты и долю платежей, доступную банку."))
    # Связь с конкретным каналом платежей или закупками предметнее финансовой динамики.
    if len(specific) == 1:
        code, reason, check = specific[0]
        return _advice("hypothesis", [reason], check, catalog[code])
    if len(specific) > 1:
        # Выигранная закупка подтверждает операцию, ОКВЭД розницы указывает только на возможный канал.
        _, advice = tentative_product([(catalog[code], None) for code, _, _ in specific],
                                      [item[1] for item in specific] + [
                                          "Доход по обоим продуктам пока неизвестен. Гарантия предложена по факту выигранной закупки."],
                                      "Уточните сумму и срок гарантии и ожидаемый объём карточных платежей через банк.")
        return advice

    previous = _year_end(record.get("previous_report_date"))
    cost = _amount(record, "expense_sum")
    old_income = _amount(record, "previous_turnover_rub")
    old_cost = _amount(record, "previous_expense_rub")
    if (not recent or previous is None or latest.year != previous.year + 1
            or any(v is None or v == 0 for v in (income, cost, old_income, old_cost))):
        return _advice("insufficient", ["Для оценки финансовой динамики нужны два последовательных годовых "
                                        "отчёта с положительными доходами и расходами и актуальный срез."],
                       "Запросить недостающие данные и уточнить цель — оборотные платежи, покупка оборудования, "
                       "обеспечение контракта, приём оплаты или размещение свободных денег.")
    debt = tax_debt_for_offer(record)
    if debt is None:
        return _advice("insufficient", ["Не удалось установить согласованную сумму налогового долга."],
                       "Уточнить задолженность и остаток денег после обязательных платежей.")
    result, old_result = income - cost, old_income - old_cost
    resource = sustainable_surplus(result, debt, old_result)
    if resource == 0:
        return _advice("insufficient", [f"Годовые результаты — {_rubles(old_result)} и {_rubles(result)}. "
                                        f"После сверки со средним за два года и резерва под налоговый долг "
                                        f"({_rubles(debt)}) расчётный ресурс равен нулю."],
                       "Запросить выписку, график платежей и сведения о текущих обязательствах.")

    monthly_cost = cost / MONTHS
    cost_growth = cost - old_cost
    stable_margin = cost / income <= old_cost / old_income
    loan = catalog.get("working_capital")
    deposit = catalog.get("deposit")
    credit_capacity = financing_capacity(resource, cost, loan) if loan else 0
    working_signal = credit_capacity > 0 and income > old_income and cost_growth >= monthly_cost
    deposit_signal = (deposit is not None and resource > monthly_cost
                      and old_result > old_cost / MONTHS and result >= old_result and stable_margin)
    if working_signal and not deposit_signal:
        return _advice("hypothesis", [
            f"За {previous.year}–{latest.year} гг. доход вырос с {_rubles(old_income)} до {_rubles(income)}, "
            f"расходы — с {_rubles(old_cost)} до {_rubles(cost)}.",
            f"Прирост годовых расходов — {_rubles(cost_growth)}, при среднемесячных расходах "
            f"{_rubles(monthly_cost)}.",
            f"Расчётный ресурс с учётом двух лет и налогового долга составляет {_rubles(resource)}."],
            "По выписке и дебиторской задолженности проверить, есть ли временной разрыв между закупками и оплатой "
            "покупателей. Уточнить, как рост себестоимости и текущие долги влияют на погашение.",
            loan)
    if deposit_signal and not working_signal:
        return _advice("hypothesis", [
            f"В {previous.year} году превышение доходов над расходами составило {_rubles(old_result)}, "
            f"в {latest.year} году — {_rubles(result)}. Маржа сохранилась или выросла.",
            f"В обоих годах результат превышает один месяц расходов. Расчётный ресурс после сверки "
            f"со средним за два года и резерва под налоговый долг — {_rubles(resource)}."],
            "По выписке подтвердить свободный остаток и срок до ближайших крупных платежей или покупки оборудования.",
            deposit)

    candidates = []
    # При равном доходе первым обсуждаем размещение уже имеющихся средств.
    if deposit and old_result > 0 and resource >= monthly_cost:
        candidates.append((deposit, f"Оба годовых результата положительны. Ресурс после резерва — {_rubles(resource)}, "
                                    f"среднемесячные расходы — {_rubles(monthly_cost)}."))
    if credit_capacity > 0 and (cost_growth > 0 or (not stable_margin and resource < monthly_cost)):
        if cost_growth > 0:
            reason = f"Годовые расходы выросли на {_rubles(cost_growth)}. Сроки оплаты закупок предстоит уточнить."
        else:
            reason = (f"Маржа снизилась. Ресурс после резерва — {_rubles(resource)} "
                      f"при среднемесячных расходах {_rubles(monthly_cost)}. Возможен кассовый разрыв.")
        candidates.append((loan, reason))

    offers, reasons = [], []
    for candidate, reason in candidates:
        amount = registry_income(income, cost, debt, candidate, previous_revenue=old_income,
                                 previous_expense=old_cost)["amount_rub"]
        if amount is not None and (amount > 0 or (working_signal and deposit_signal)):
            offers.append((candidate, amount))
            reasons.append(reason)
    if offers:
        if len(offers) > 1:
            check = "Сверьте с клиентом даты платежей и поступлений, чтобы выбрать между кредитом и депозитом."
        elif offers[0][0] == loan:
            check = "Проверьте по выписке, есть ли кассовый разрыв и хватит ли поступлений на погашение кредита."
        else:
            check = "Уточните свободный остаток и дату ближайших обязательных платежей."
        _, advice = tentative_product(offers, reasons, check)
        return advice
    return _advice("insufficient", ["Динамика отчётности не даёт достаточно оснований выбрать кредит или депозит."],
                   "Уточнить конкретную операцию. Для лизинга нужны предмет покупки и его цена, для гарантии — "
                   "обеспечиваемое обязательство, для эквайринга — продажи через точки приёма платежей.")
