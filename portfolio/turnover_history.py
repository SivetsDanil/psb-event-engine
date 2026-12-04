"""Сопоставление годовых доходов и расходов ФНС по одному ИНН."""

from math import isfinite

from .scoring import revenue_trend


def load_history(db, path, inn=None):
    if not path.is_file():
        return None
    db.execute('ATTACH DATABASE ? AS historical', (path.resolve().as_uri() + '?mode=ro',))
    metadata = dict(db.execute('SELECT key, value FROM historical.metadata'))
    old_year, year = int(metadata['previous_year']), int(metadata['current_year'])
    if year != old_year + 1:
        raise ValueError('Годы в архиве должны быть последовательными')
    query = 'SELECT inn, previous, prior_expense FROM historical.turnover'
    values = db.execute(query) if inn is None else db.execute(query + ' WHERE inn = ?', (inn,))
    return year, old_year, {key: (income, cost) for key, income, cost in values}


def add_historical_trend(record, history):
    if history is None or not record['_missing_previous_report']:
        return
    year, old_year, facts = history
    if record['report_date'] != f'31.12.{year}' or record['inn'] not in facts:
        return
    old, expense = facts[record['inn']]
    record.update(previous_turnover_rub=old, previous_expense_rub=expense, previous_report_date=f'31.12.{old_year}',
                  report_count=record['report_count'] + 1, trend_unavailable_reason=None,
                  trend=revenue_trend(record['reported_income_rub'], old))


def financial_trend(record):
    income, expense = record['reported_income_rub'], record['expense_sum']
    if income is None or expense is None or not isfinite(expense) or expense < 0:
        return {'kind': 'missing', 'percent': None, 'label': 'Нет сопоставимых доходов и расходов'}
    year = record['report_date'][-4:]
    old, old_cost = record['previous_turnover_rub'], record['previous_expense_rub']
    two_results = old is not None and old_cost is not None and isfinite(old_cost) and old_cost >= 0
    if two_results and (old == 0 or income == 0):
        diff = (income - expense) - (old - old_cost)
        previous_year = record['previous_report_date'][-4:]
        return {'kind': 'amount_change', 'amount_rub': diff, 'percent': None,
                'direction': 'up' if diff > 0 else 'down' if diff < 0 else 'flat',
                'label': f'Изменение результата · {previous_year}–{year}',
                'note': 'За один из лет доход равен нулю. Показано изменение разницы между доходами и расходами в рублях.'}
    if income == 0:
        label = 'Расходы при нулевом доходе' if expense else 'Нет доходов и расходов'
        return {'kind': 'balance', 'percent': None, 'label': label, 'note': f'Отчёт за {year} год. При нулевом доходе маржа не определяется.'}
    margin = 100 * ((income - expense) / income)
    if two_results:
        past_margin = 100 * ((old - old_cost) / old)
        change = round(margin - past_margin, 2)
        previous_year = record['previous_report_date'][-4:]
        return {'kind': 'change', 'direction': 'up' if change > 0 else 'down' if change < 0 else 'flat',
                'percent': change, 'label': f'Изменение маржи · {previous_year}–{year}',
                'note': f'Маржа за {previous_year} год — {past_margin:.2f} %, за {year} год — {margin:.2f} %'.replace('.', ',') + '.'}
    return {'kind': 'balance', 'percent': round(margin, 2), 'label': f'Маржа за {year}',
            'note': 'Доходы за вычетом расходов в процентах годового дохода. Для сравнения во времени нужны две определённые годовые маржи.'}
