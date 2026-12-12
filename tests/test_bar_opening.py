"""Новый бар: до даты открытия (таблица баров, поле opened) плана нет.

Решение 2026-12-12 (бар «Марата» открылся 11.12.2026): дни до открытия весят 0 во всех
расчётах плана — месяц и период (core/plans_manager), дневные планы смен
(core/daily_plans_generator), страница «Планы по дням» (routes/dashboard). Правило живёт в
core/day_weight_overrides.opening_overrides и в файле override не хранится.

Что проверяем (бар-пример «newbar», открыт 11.12.2026, план декабря 2 100 000 руб.):
1. opening_overrides: дни месяца до открытия -> 0.0; месяц после открытия и бар без даты -> {}.
2. get_for_venue_month: записанный override после открытия на месте, до открытия — 0 (сильнее).
3. set_override на день до открытия -> ValueError с датой открытия; файл не меняется.
4. Разбивка месяца: 1–10 декабря по 0 руб., сумма дней = месячный план.
5. План периода: 1–10 декабря — 0 руб., 11–31 декабря — весь план, ноябрь — 0 руб.
6. Страница «Планы по дням»: before_opening у дней до открытия, opened в ответе; в сети
   эти дни не помечены «особыми».
"""
import json
from unittest.mock import patch

import pytest

# Модули сайта импортируются ДО подмены таблицы баров: при импорте они строят свои словари
# и заводят точки графика (core/shifts_manager) — бар-пример туда попасть не должен.
from core import day_weight_overrides as dwo
from core import venues_config as vc
from core.day_weights import month_breakdown
from core.plans_manager import PlansManager
from routes import dashboard

PLAN = {
    'revenue': 2100000.0, 'checks': 1000, 'averageCheck': 2100.0,
    'draftShare': 45.0, 'packagedShare': 30.0, 'kitchenShare': 25.0,
    'revenueDraft': 945000.0, 'revenuePackaged': 630000.0, 'revenueKitchen': 525000.0,
    'markupPercent': 200.0, 'profit': 1050000.0,
    'markupDraft': 250.0, 'markupPackaged': 180.0, 'markupKitchen': 150.0,
    'loyaltyWriteoffs': 50000.0, 'tapActivity': 80.0,
}


@pytest.fixture
def newbar(monkeypatch):
    """Таблица баров с новым баром, открытым 11.12.2026."""
    row = dict(vc.SITE_BARS[0], key='newbar', bar_id='bar99', name='Новый', opened='2026-12-11')
    monkeypatch.setattr(vc, 'SITE_BARS', vc.SITE_BARS + [row])
    return row


@pytest.fixture
def overrides(tmp_path, newbar):
    with patch.object(dwo.DayWeightOverridesManager, '_regenerate', lambda *a, **k: None):
        yield dwo.DayWeightOverridesManager(data_file=str(tmp_path / 'day_weight_overrides.json'))


def test_opening_overrides(newbar):
    ov = dwo.opening_overrides('newbar', 2026, 12)
    assert ov == {'2026-12-%02d' % d: 0.0 for d in range(1, 11)}
    assert dwo.opening_overrides('newbar', 2027, 1) == {}
    assert len(dwo.opening_overrides('newbar', 2026, 11)) == 30          # весь месяц до открытия
    assert dwo.opening_overrides(vc.PHYSICAL_VENUES[0], 2026, 12) == {}  # давно работающий бар
    assert dwo.opening_overrides('нет такого', 2026, 12) == {}


def test_written_overrides_and_opening(overrides):
    overrides.set_override('newbar', '2026-12-31', 5.0)
    month = overrides.get_for_venue_month('newbar', 2026, 12)
    assert month['2026-12-31'] == 5.0 and month['2026-12-10'] == 0.0 and '2026-12-11' not in month
    # Запись до открытия (например, сделанная до появления даты) не сильнее правила.
    data = json.loads(open(overrides.data_file, encoding='utf-8').read())
    data['overrides']['newbar']['2026-12-05'] = 3.0
    with open(overrides.data_file, 'w', encoding='utf-8') as fh:
        json.dump(data, fh)
    assert overrides.get_for_venue_month('newbar', 2026, 12)['2026-12-05'] == 0.0


def test_set_override_before_opening_rejected(overrides):
    with pytest.raises(ValueError, match='11.12.2026'):
        overrides.set_override('newbar', '2026-12-10', 2.0)
    assert overrides.get_all() == {}
    assert overrides.set_override('newbar', '2026-12-11', 3.0)['stored'] is True


def test_month_breakdown_puts_plan_after_opening(newbar):
    days = month_breakdown(2026, 12, PLAN['revenue'], dwo.opening_overrides('newbar', 2026, 12))
    assert all(d['daily_plan'] == 0 for d in days[:10])
    assert all(d['daily_plan'] > 0 for d in days[10:])
    assert abs(sum(d['daily_plan'] for d in days) - PLAN['revenue']) <= 1.0


def test_period_plan_before_and_after_opening(tmp_path, overrides):
    path = tmp_path / 'plansdashboard.json'
    path.write_text(json.dumps({'plans': {'newbar_2026-12': PLAN, 'newbar_2026-11': PLAN},
                                'metadata': {'version': '1.0'}}), encoding='utf-8')
    with patch('core.daily_plans_generator.ensure_daily_plans_current', return_value=False):
        pm = PlansManager(data_file=str(path))
    pm._overrides_mgr = overrides
    assert pm.calculate_plan_for_period('newbar', '2026-12-01', '2026-12-10')['revenue'] == 0.0
    assert pm.calculate_plan_for_period('newbar', '2026-12-11', '2026-12-31')['revenue'] == PLAN['revenue']
    assert pm.calculate_plan_for_period('newbar', '2026-12-01', '2026-12-31')['revenue'] == PLAN['revenue']
    assert pm.calculate_plan_for_period('newbar', '2026-11-01', '2026-11-30')['revenue'] == 0.0


def test_daily_breakdown_page_marks_days_before_opening(overrides, monkeypatch):
    monkeypatch.setattr(dashboard, 'day_weight_overrides_manager', overrides)
    monkeypatch.setattr(dashboard.plans_manager, 'get_monthly_plan',
                        lambda venue, y, m: PLAN if venue == 'newbar' else None)
    payload = dashboard._daily_breakdown_payload('newbar', 2026, 12)
    assert payload['opened'] == '2026-12-11' and payload['sum_check']
    assert [d['before_opening'] for d in payload['days']] == [True] * 10 + [False] * 21
    # Сеть: бар-пример не в REAL_VENUES этого модуля, подставляем его к реальным барам.
    monkeypatch.setattr(dashboard, 'REAL_VENUES', list(dashboard.REAL_VENUES) + ['newbar'])
    network = dashboard._daily_breakdown_payload('all', 2026, 12)
    assert not any(d['is_override'] for d in network['days'][:10]), 'дни до открытия — не «особые»'
    assert abs(network['monthly_revenue'] - PLAN['revenue']) <= 1.0
