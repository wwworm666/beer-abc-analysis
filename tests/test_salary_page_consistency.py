"""
Страница ЗП, выгрузка и ответы API считают одни и те же деньги (исправления 2026-12-10).

Три расхождения, которые закрывают эти тесты:

1. Такси сотрудника без графика: страница давала 0, а выгрузка (кнопка и ночная)
   брала «Количество смен» из кассовых смен iiko, умножала на 700 и включала в
   ИТОГО — итог в файле был больше, чем на сайте.
2. Нет KPI-целей на месяц: /api/kpi-calculate отвечает 404, и страница не
   показывала ничего (ни часов, ни премий), хотя ночная выгрузка и /me считали
   остальное с KPI = 0. Теперь 404 несёт reason='no_targets', и страница
   считает зарплату с предупреждением.
3. Поле net в /api/bonus-calculate обрезалось до нуля, а страница, /me и лист
   вычитают штраф за опоздания из всей зарплаты — агент по MCP получал не ту сумму.
"""

import os

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(rel):
    with open(os.path.join(ROOT, rel), encoding='utf-8') as f:
        return f.read()


# ------------------------------------------------------------ 1. такси без графика

def test_export_shifts_without_schedule_are_zero():
    """Человек есть в iiko, но не в графике: «Количество смен» (база такси) = 0."""
    from flask import Flask

    import core.salary_payload as sp
    import extensions

    bonus = {'employees': [{
        'name': 'Иванов Пётр', 'employee_id': 'g1', 'bonus': 2000.0, 'penalty': 0,
        'shifts_count': 14, 'shift_handover_bonus': 7000, 'shift_handover_paid_days': 14,
    }]}

    def _fake_call(app_, view, path, **kw):
        if path == '/api/bonus-calculate':
            return bonus
        raise sp.NoDataForPeriod(path)

    class _NoSchedule:
        def get_hours_by_role_for_period(self, a, b):
            return []

        def get_roles(self):
            return [{'name': 'бармен', 'rate_per_hour': 300, 'sort_order': 1}]

    real_call, real_mgr = sp._call_view, extensions.shifts_mgr
    sp._call_view = _fake_call
    extensions.shifts_mgr = _NoSchedule()
    try:
        payload = sp.build_payload_for_month(Flask(__name__), '2026-11')
    finally:
        sp._call_view = real_call
        extensions.shifts_mgr = real_mgr

    emp = payload['employees'][0]
    assert emp['shifts_count'] == 0, 'кассовые смены iiko не должны становиться базой такси'
    assert emp['handover_bonus'] == 7000 and emp['day_plan_bonus'] == 2000

    # В листе: такси расчёт = 0 смен x 700, «Такси оф.» пустая — ИТОГО равен странице
    from core.salary_layout import build_sheet
    sheet = build_sheet(payload)
    by_key = {r.key: r for r in sheet.rows}
    assert by_key['shifts'].cells == [None]
    assert by_key['taxi_official'].cells == [None]


def test_page_export_uses_same_day_shifts_as_page_taxi():
    """Кнопка выгрузки берёт базу такси из того же поля, что такси на странице."""
    src = _read('templates/bonus.html')
    assert 'const shiftsCount = emp.dayShifts || 0;' in src
    assert 'emp.bonus.shifts_count : 0' not in src


# ------------------------------------------------------------ 2. нет целей KPI

class _NoTargetsReader:
    def targets_available(self):
        return True

    def get_targets_for_month(self, month):
        return {}

    def get_kpi_config_for_month(self, month):
        return {}


class _NoTargetsCalc:
    def __init__(self, *a, **kw):
        self.reader = _NoTargetsReader()


@pytest.fixture
def client(monkeypatch):
    from flask import Flask

    import routes
    import routes.employee as emp

    def _no_iiko():
        raise AssertionError('без целей KPI iiko не опрашивается')

    monkeypatch.setattr(emp, 'KpiCalculator', _NoTargetsCalc)
    monkeypatch.setattr(emp, 'IikoAPI', _no_iiko)
    app = Flask('salary_consistency_test')
    routes.register_blueprints(app)
    return app.test_client()


def test_kpi_without_targets_says_why(client):
    resp = client.post('/api/kpi-calculate',
                       json={'date_from': '2026-12-01', 'date_to': '2026-12-31'})
    assert resp.status_code == 404
    data = resp.get_json()
    assert data['reason'] == 'no_targets'
    assert data['source_status'] == 'empty'
    assert data['period'] == {'from': '2026-12-01', 'to': '2026-12-31'}
    assert data['month'] == '2026-12'
    assert 'Нет KPI-целей за месяц 2026-12' in data['error']


def test_page_counts_salary_when_kpi_targets_missing():
    """Страница не падает на 404 «нет целей», а считает с KPI = 0 и предупреждает."""
    src = _read('templates/bonus.html')
    assert "kpiRes.status === 404 && kData.reason === 'no_targets'" in src
    assert "kData = { employees: [] };" in src
    assert 'id="kpi-notice"' in src
    assert 'showKpiNotice(' in src and 'hideKpiNotice();' in src


# ------------------------------------------------------------ 3. net без обрезки

class _LateIiko:
    """Две смены ниже плана и три опоздания: премии за план нет, штраф 1 500."""

    def authenticate(self):
        return True

    def logout(self):
        pass

    def get_employees(self):
        return [{'id': 'e1', 'name': 'Анна Смирнова'}]

    def get_employee_metrics_from_shifts(self, date_from, date_to):
        days = {'2026-10-02': 10000, '2026-10-05': 12000}
        return {'e1': {'shift_locations': {d: 'Лиговский' for d in days},
                       'shift_revenues': days, 'shift_times': {}, 'shifts_count': 2,
                       'late_count': 3, 'late_dates': list(days), 'total_hours': 0.0}}


def test_bonus_net_is_not_clamped(monkeypatch):
    from flask import Flask

    import routes
    import routes.employee as emp

    monkeypatch.setattr(emp, 'IikoAPI', _LateIiko)
    monkeypatch.setattr(emp, 'EMPLOYEES_CACHE', {'data': None, 'timestamp': 0})
    monkeypatch.setattr(emp, 'get_daily_plan_for_date', lambda d, v: 50000.0)
    monkeypatch.setattr(emp, '_cash_filled_day_keys', lambda *a: None)
    monkeypatch.setattr(emp, '_manual_handover_penalties', lambda *a: ({}, {}))
    app = Flask('salary_net_test')
    routes.register_blueprints(app)

    resp = app.test_client().post('/api/bonus-calculate',
                                  json={'date_from': '2026-10-01', 'date_to': '2026-10-31'})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    data = resp.get_json()
    anna = data['employees'][0]
    assert anna['bonus'] == 0
    assert anna['penalty'] == 1500                       # 250 + 500 + 750
    assert anna['net'] == -1500, 'штраф вычитается из всей ЗП, как на странице'
    assert data['total_net'] == -1500


# ------------------------------------------------------------ тексты страницы

def test_calc_help_is_collapsed_next_to_summary():
    """Пояснение — раскрывашка «Как считается» у сводки, а не отдельный блок внизу."""
    src = _read('templates/bonus.html')
    summary = src.index('id="summary"')
    help_at = src.index('<details class="calc-help">')
    cards = src.index('id="emp-cards"')
    assert summary < help_at < cards
    assert '<summary>Как считается</summary>' in src
    assert 'toggleFormula' not in src and 'formula-content' not in src


def test_page_texts_match_code():
    src = _read('templates/bonus.html')
    # Премия за план — только при выручке СТРОГО выше плана (day_over > 0)
    assert 'выручка >= плана' not in src
    assert 'выручка выше плана ТТ' in src
    # Кнопки «Рассчитать» нет с 2026-11-01 — подсказки на неё тоже
    assert '«Рассчитать»' not in src
