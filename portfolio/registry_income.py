"""Доход банка за первые 12 месяцев условной сделки с компанией из реестра."""

from decimal import Decimal, ROUND_DOWN

from .scoring import _rubles


# Ориентир на 22.12.2025, не наблюдаемая ставка фондирования конкретного банка.
FUNDING_RATE = Decimal('0.16')
PAYMENT_COVER = 2
MONTHS = 12

OPERATION_LABELS = {
    'working_capital': 'Запрошенная сумма кредита',
    'leasing': 'Стоимость финансирования после аванса',
    'deposit': 'Средний остаток на депозите в этом банке за 12 месяцев',
    'guarantee': 'Средний гарантированный остаток за первые 12 месяцев',
    'acquiring': 'Карточные платежи через этот банк за 12 месяцев',
}
_BASIS_LABELS = {
    'capacity': 'Ориентир при полном использовании расчётного ресурса',
    'bounded_request': 'Введённый запрос с проверкой бюджета компании',
    'operation': 'Сценарий по введённому объёму операции',
    'insufficient': 'Недостаточно данных для суммы',
}


def _money(value):
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return None
    result = Decimal(str(value))
    return result if result.is_finite() and result >= 0 else None


def _step(label, value, unit='rub'):
    return {'label': label, 'value': _rubles(value) if unit == 'rub' else float(value), 'unit': unit}


def sustainable_surplus(current_result, debt, previous_result=None):
    """Ресурс в Decimal по проверенным годовым результатам и известному долгу."""
    reference = Decimal(str(current_result))
    if previous_result is not None:
        average = (reference + Decimal(str(previous_result))) / 2
        reference = min(reference, average)
    return max(Decimal(0), reference - Decimal(str(debt)))


def financing_capacity(surplus, expense, product):
    """Максимальное тело кредита/лизинга (Decimal, целые рубли) по платёжному бюджету."""
    loan = product.code == 'working_capital'
    if not loan and product.code != 'leasing':
        raise ValueError('Оценка платежей применима только к кредиту и лизингу.')
    term = MONTHS if loan else 36
    rate = FUNDING_RATE + product.bank_rate
    # Первый платёж максимален при равном ежемесячном погашении тела.
    principal = Decimal(str(surplus)) * term / (PAYMENT_COVER * (MONTHS + term * rate))
    if loan:
        principal = min(principal, Decimal(str(expense)) / MONTHS)
    return principal.to_integral_value(rounding=ROUND_DOWN)


def _financing(surplus, expense, product, requested, steps):
    loan = product.code == 'working_capital'
    term = MONTHS if loan else 36
    customer_rate = FUNDING_RATE + product.bank_rate
    monthly_budget = surplus / PAYMENT_COVER / MONTHS
    principal = financing_capacity(surplus, expense, product)
    steps.extend([_step('Бюджет на платежи в месяц (½ ресурса / 12)', monthly_budget),
                  _step('Срок финансирования', term, 'months'),
                  _step('Сценарная ставка для клиента', customer_rate * 100, 'percent')])
    if loan:
        steps.append(_step('Лимит одного месяца обычных расходов', expense / MONTHS))
    if requested is not None:
        principal = min(principal, requested.to_integral_value(rounding=ROUND_DOWN))
        steps.append(_step(OPERATION_LABELS[product.code], requested))
    steps.append(_step('Сумма финансирования в сценарии', principal))
    # Баланс на начало месяца m равен P * (1 - (m-1) / term).
    mean_first_year = principal * (2 * term - (MONTHS - 1)) / (2 * term)
    return mean_first_year


def registry_income(revenue, expense, tax_debt, product, *, previous_revenue=None,
                    previous_expense=None, operation_volume=None):
    """Сумма до расходов и потерь, условно на заключение сделки.

    operation_volume задаётся в рублях. Для кредита/лизинга это запрошенное
    финансирование, для депозита/гарантии — средний остаток за 12 месяцев,
    для эквайринга — годовые платежи через этот банк. None означает неизвестное.
    Предыдущий отчёт можно передавать только за сопоставимый календарный год.
    """
    code = product.code if product else None
    kind = None
    if code in OPERATION_LABELS:
        kind = 'commission' if code in ('guarantee', 'acquiring') else 'margin'
    income_labels = {'commission': 'Комиссионный доход до расходов и потерь',
                     'margin': 'Маржа после стоимости ресурсов, до расходов и потерь'}
    result = {'product_code': code, 'product_name': product.name if product else None,
              'amount_rub': None, 'calculation': None, 'note': None, 'income_kind': kind,
              'income_label': income_labels.get(kind), 'basis': 'insufficient',
              'basis_label': _BASIS_LABELS['insufficient']}
    if code not in OPERATION_LABELS:
        result['note'] = 'Для расчёта нужен продукт с заданными условиями сделки.'
        return result

    requested = _money(operation_volume)
    if operation_volume is not None and requested is None:
        result['note'] = 'Введите конечную неотрицательную сумму операции в рублях.'
        return result

    steps = []
    rate_label = 'Сценарная годовая маржа'
    if kind == 'commission' or (code == 'deposit' and requested is not None):
        if requested is None:
            result['note'] = {
                'guarantee': 'Нужны сумма гарантии и срок действия. Укажите средний гарантированный остаток '
                             'за 12 месяцев с учётом времени действия обеспечения.',
                'acquiring': 'Укажите ожидаемую сумму карточных платежей именно через этот банк '
                             'за первые 12 месяцев. В реестре нет разбивки платежей по каналам.',
            }[code]
            return result
        basis = 'operation'
        volume = requested
        steps.append(_step(OPERATION_LABELS[code], volume))
        if code == 'guarantee':
            rate_label = 'Сценарная годовая комиссия от среднего остатка'
            note = ('Остаток взвешивается по времени действия гарантии в первом году. '
                    'Сценарий использует пропорциональную комиссию, условия договора могут отличаться.')
        elif code == 'acquiring':
            rate_label = 'Сценарная комиссия с платежей'
            note = ('Комиссия берётся с указанного потока оплат. Расходы банка на проведение '
                    'карточных операций и обслуживание терминалов потребуют отдельного расчёта.')
        else:
            note = 'Доход рассчитан по введённому среднему остатку и марже сверх ставки депозита.'
    else:
        income, cost, debt = map(_money, (revenue, expense, tax_debt))
        if income is None or cost is None or debt is None:
            result['note'] = 'Для оценки ресурса нужны годовые доходы, сопоставимые расходы и сумма налогового долга.'
            if code == 'deposit':
                result['note'] += ' Можно ввести известный средний остаток вклада за 12 месяцев.'
            return result
        previous_income, previous_cost = map(_money, (previous_revenue, previous_expense))
        latest = income - cost
        steps.append(_step('Результат последнего года (доходы минус расходы)', latest))
        previous = None
        if previous_income is not None and previous_cost is not None:
            previous = previous_income - previous_cost
            steps.append(_step('Результат предыдущего года', previous))
            steps.append(_step('Средний результат за два года', (latest + previous) / 2))
        surplus = sustainable_surplus(latest, debt, previous)
        steps.extend([_step('Резерв под известный налоговый долг', debt),
                      _step('Положительный ресурс после резерва', surplus)])
        basis = 'capacity' if requested is None else 'bounded_request'
        periods = ('Доступен один сопоставимый год.'
                   if previous_income is None or previous_cost is None else
                   'Для двух полных лет взят меньший из результата последнего года и двухлетнего среднего.')
        if code == 'deposit':
            volume = surplus / 4
            steps.append(_step('Годовые пополнения вклада (½ ресурса)', surplus / 2))
            note = ('Условно половина ресурса остаётся на нужды бизнеса. Вторая половина накапливается '
                    'равномерно с нуля, поэтому средний дополнительный остаток равен четверти ресурса. '
                    'Фактические остатки на счетах неизвестны.')
        else:
            volume = _financing(surplus, cost, product, requested, steps)
            note = ('Половина ресурса остаётся на другие обязательства. Расчёт предполагает равномерные '
                    'поступления, погашение тела равными частями и проверяет самый большой — первый — платёж. '
                    'Ориентир стоимости ресурсов 16% зафиксирован на 22.12.2025.')
            if requested is not None:
                note += ' Введённая сумма ограничена доступным бюджетом.'
            if code == 'leasing':
                if requested is None:
                    note += ' Для уточнения нужна цена оборудования за вычетом аванса.'
                note += ' Маржа относится к финансированию банком лизинговой сделки. При передаче заявки партнёру нужны условия вознаграждения.'
        note = periods + ' ' + note
        note += ' Результат по отчётности приближённо заменяет денежный поток.'
        if surplus == 0:
            note += ' Ресурс по этому сценарию равен нулю.'

    # Обе суммы отображаем в рублях. Комиссию считаем до округления базы.
    calc = {'product_code': code, 'volume_label': product.volume_label, 'volume_rub': _rubles(volume),
            'bank_rate': float(product.bank_rate), 'rate_label': rate_label, 'steps': steps}
    result.update(amount_rub=_rubles(volume * product.bank_rate), calculation=calc, note=note,
                  basis=basis, basis_label=_BASIS_LABELS[basis])
    return result
