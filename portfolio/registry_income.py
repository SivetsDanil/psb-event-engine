"""Условный доход за 12 месяцев при заключении сделки с МСП."""

from decimal import Decimal, ROUND_DOWN
from math import isfinite

from .scoring import _rubles


# Ориентир на конец отчётного 2025 года. Стоимость ресурсов конкретного банка неизвестна.
FUNDING_RATE = Decimal('0.16')
PAYMENT_COVER = 2
GUARANTEE_SHARE = Decimal('0.05')


def _step(label, value, unit='rub'):
    return {'label': label, 'value': _rubles(value) if unit == 'rub' else float(value), 'unit': unit}


def _financing(surplus, expense, product, steps):
    loan = product.code == 'working_capital'
    term = 12 if loan else 36
    # Начальные остатки в месяцы 1..12 при ежемесячном погашении равных долей тела кредита.
    mean_balance_share = 1 - Decimal(11) / (2 * term)
    customer_rate = FUNDING_RATE + product.bank_rate
    payment_budget = surplus / PAYMENT_COVER
    # Ограничиваем платежи по телу и процентам за первый год, самый дорогой для заёмщика.
    affordable = payment_budget / (Decimal(12) / term + customer_rate * mean_balance_share)
    principal = min(affordable, expense / 12) if loan else affordable
    principal = principal.to_integral_value(rounding=ROUND_DOWN)
    steps.extend([_step('Бюджет на платежи за год (½ остатка)', payment_budget),
                  _step('Срок финансирования', term, 'months'),
                  _step('Ставка для клиента в сценарии', customer_rate * 100, 'percent')])
    if loan:
        steps.append(_step('Потребность на месяц обычных расходов', expense / 12))
    steps.append(_step('Сумма финансирования по сценарию', principal))
    return principal * mean_balance_share


def registry_income(revenue, expense, tax_debt, product):
    result = {'product_code': product.code if product else None, 'product_name': product.name if product else None,
              'amount_rub': None, 'calculation': None, 'note': None}
    if product is None or revenue is None:
        result['note'] = 'Для сценария нужны продукт и годовой финансовый отчёт.'
        return result
    income = Decimal(str(revenue))
    steps = []
    rate_label = 'Комиссия банка'
    if product.code in ('working_capital', 'leasing', 'deposit'):
        if not all(isinstance(amount, (int, float)) and isfinite(amount) and amount >= 0
                   for amount in (expense, tax_debt)):
            result['note'] = 'Для оценки нужны сопоставимые расходы и сумма налоговой задолженности.'
            return result
        cost, debt = Decimal(str(expense)), Decimal(str(tax_debt))
        profit = income - cost
        surplus = max(Decimal(0), profit - debt)
        steps = [_step('Доходы за вычетом расходов', profit), _step('Резерв под налоговый долг', debt)]
        if product.code == 'deposit':
            volume = surplus / 4
            steps.append(_step('К размещению за год (½ остатка)', surplus / 2))
            rate_label = 'Маржа размещения сверх ставки вклада'
            note = ('Сценарий предполагает, что половина остатка нужна компании, а вторая половина '
                    'равномерно накапливается на депозите с нулевого начального остатка. '
                    'Фактические остатки на счетах неизвестны.')
        else:
            volume = _financing(surplus, cost, product, steps)
            rate_label = 'Маржа после стоимости фондирования'
            note = ('На погашение тела и процентов выделена половина положительного результата после резерва '
                    'под налоговый долг. Вторая половина остаётся на другие обязательства фирмы. '
                    'Основной долг погашается равными частями каждый месяц. Стоимость фондирования в сценарии — '
                    f'{float(FUNDING_RATE * 100):g} % годовых по ориентиру на конец 2025 года. '
                    'Денежный поток и платежи по другим кредитам неизвестны.')
            if product.code == 'leasing':
                note += ' Объём ограничен доступным платежом при покупке оборудования на три года.'
        if surplus == 0:
            note += ' По отчётности средств на эту сделку в сценарии не остаётся.'
    elif product.code == 'guarantee':
        contract = income / 12
        volume = contract * GUARANTEE_SHARE
        steps.extend([_step('Расчётная цена одного контракта', contract),
                      _step('Гарантия как доля цены контракта', GUARANTEE_SHARE * 100, 'percent')])
        note = ('Один условный контракт размером со среднемесячный доход компании. '
                'Гарантия на год покрывает 5 % его цены. Договор и размер обеспечения в реестре отсутствуют.')
    elif product.code == 'acquiring':
        volume = income / 12
        note = ('В пилотном сценарии за 12 месяцев через эквайринг этого банка проходит сумма, равная '
                'одному среднемесячному доходу компании. Комиссия применяется только к этим платежам. '
                'Фактическая доля карточных продаж неизвестна. Сумма указана до расходов на обработку платежей.')
    else:
        result['note'] = 'Для этого продукта пока не заданы условия сделки.'
        return result
    volume_rub = _rubles(volume)
    calc = {'product_code': product.code, 'volume_label': product.volume_label, 'volume_rub': volume_rub,
            'bank_rate': float(product.bank_rate), 'rate_label': rate_label, 'steps': steps}
    result.update(amount_rub=_rubles(Decimal(volume_rub) * product.bank_rate), calculation=calc, note=note)
    return result
