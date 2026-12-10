"""
Страница «Сотрудник» (/employee) и её API — исправления 2026-12-10.

1. С выбранным баром смены, часы, опоздания и план брались по всей сети, а
   выручка — только по бару: «выручка в час» и «% плана» на одном баре делились
   на смены всех баров. Теперь кассовые смены считаются только на этом баре.
2. Имя искалось по словам только в сводном отчёте; розлив, фасовка, кухня,
   отмены и карты — точным совпадением. «Петров Иван» вместо «Иван Петров» давал
   выручку без долей, топа и отмен. Теперь одно правило (match_name) везде.
3. Ошибки молчали: iiko не отдал список сотрудников, человек не найден, отчёт
   не ответил — на странице были нули. Теперь в ответе warnings.
4. Доля плана: кроме личных продаж / план — выручка смен / план, как на «Расчёт ЗП».
5. Страница: «Как считается», «Прочее» в долях, лучший — только по качеству,
   имена экранируются.

2026-12-10 (3), просьба владельца: KPI — процент выполнения как множитель ЗП, по
всей сети, тот же расчёт, что на «Расчёт ЗП»; страница открывается на «Сравнении»,
выбраны все, люди — строками, сортировка по колонкам.
"""

import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(rel):
    with open(os.path.join(ROOT, rel), encoding='utf-8') as f:
        return f.read()


# ------------------------------------------------------------ правило имён

def test_match_name_rules():
    from core.employee_analysis import match_name

    names = ['Иван Петров', 'Анна Смирнова', 'Петров Сергей Иванович']
    assert match_name('Иван Петров', names) == ('Иван Петров', 'exact')
    assert match_name('Петров Иван', names) == ('Иван Петров', 'words')
    assert match_name('Смирнова  анна', names) == ('Анна Смирнова', 'words')
    assert match_name('Сергей Петров', names) == ('Петров Сергей Иванович', 'subset')
    assert match_name('Пётр Сидоров', ['Петр Сидоров']) == ('Петр Сидоров', 'words')
    # Одно слово — не подмножество: «Петров» есть у двоих
    assert match_name('Петров', names) == (None, None)
    # Два похожих — не угадываем
    assert match_name('Иван Петров', ['Петров Иван А', 'Петров Иван Б']) == (None, 'ambiguous')
    assert match_name('', names) == (None, None)


def _row(name, dish, rev, qty=1, top='Пиво'):
    return {'WaiterName': name, 'DishName': dish, 'DishDiscountSumInt': rev,
            'DishAmountInt': qty, 'DishGroup.TopParent': top,
            'ProductCostBase.MarkUp': 2.0, 'ProductCostBase.ProductCost': rev / 3}


def test_reversed_name_finds_all_reports():
    """«Петров Иван» находит и сводный отчёт, и розлив, кухню, отмены."""
    from core.employee_analysis import EmployeeMetricsCalculator

    m = EmployeeMetricsCalculator().calculate(
        employee_name='Петров Иван',
        aggregated_data={'Иван Петров': {'UniqOrderId.OrdersCount': 10,
                                         'DishDiscountSumInt': 10000, 'DiscountSum': 0}},
        draft_data={'data': [_row('Иван Петров', 'IPA', 6000, 12)]},
        bottles_data={'data': [_row('Иван Петров', 'Стаут 0,5', 1000)]},
        kitchen_data={'data': [_row('Иван Петров', 'Бургер', 2000, top='ЕДА'),
                               _row('Иван Петров', 'Чай', 1000, top='Чай/Кофе')]},
        cancelled_data={'data': [{'WaiterName': 'Иван Петров', 'OrderNum': 2}]},
    )
    assert m['total_revenue'] == 10000
    assert m['draft_share'] == 60.0
    assert m['bottles_share'] == 10.0
    assert m['kitchen_share'] == 20.0
    assert m['other_share'] == 10.0
    assert m['cancelled_count'] == 2
    assert m['top_beers'][0]['name'] == 'IPA'
    assert m['warnings'] == []


def test_ambiguous_name_warns_instead_of_someone_elses_sales():
    from core.employee_analysis import EmployeeMetricsCalculator

    m = EmployeeMetricsCalculator().calculate(
        employee_name='Иван Петров',
        aggregated_data={'Петров Иван А': {'DishDiscountSumInt': 5000},
                         'Петров Иван Б': {'DishDiscountSumInt': 7000}},
        draft_data=None, bottles_data=None, kitchen_data=None, cancelled_data=None)
    assert m['total_revenue'] == 0
    assert any('несколько похожих имён' in w for w in m['warnings'])


def test_lookup_by_name_for_loyalty():
    from core.employee_analysis import lookup_by_name

    assert lookup_by_name({'Иван Петров': 4}, 'Петров Иван') == 4
    assert lookup_by_name({'Иван Петров': 4}, 'Анна Смирнова') == 0
    assert lookup_by_name(None, 'Анна Смирнова') == 0


def test_two_plan_shares():
    from core.employee_analysis import EmployeeMetricsCalculator

    m = EmployeeMetricsCalculator().calculate(
        employee_name='Анна Смирнова',
        aggregated_data={'Анна Смирнова': {'DishDiscountSumInt': 30000}},
        draft_data=None, bottles_data=None, kitchen_data=None, cancelled_data=None,
        plan_revenue=50000, shift_revenue=60000)
    assert m['plan_fact_percent'] == 60.0      # личные продажи / план
    assert m['shift_plan_percent'] == 120.0    # выручка её смен / план, как на /salary
    assert m['shift_revenue'] == 60000


# ------------------------------------------------------------ кассовые смены

def test_iiko_metrics_keep_each_shift():
    from core.iiko_api import IikoAPI

    api = IikoAPI.__new__(IikoAPI)
    api.token = 't'
    api.get_groups_with_pos = lambda: {'p1': 'Лиговский', 'p2': 'Пивная культура'}
    api.get_cash_shifts = lambda a, b, status=None: [
        {'responsibleUserId': 'e1', 'pointOfSaleId': 'p1', 'payOrders': 100, 'payOrdersCash': 20,
         'openDate': '2026-10-02T14:00:00', 'closeDate': '2026-10-02T23:00:00'},
        {'responsibleUserId': 'e1', 'pointOfSaleId': 'p2', 'payOrders': 50, 'payOrdersCash': 0,
         'openDate': '2026-10-03T15:10:00', 'closeDate': '2026-10-03T23:10:00'},
    ]
    shifts = api.get_employee_metrics_from_shifts('2026-10-01', '2026-10-31')['e1']['shifts']
    assert [(s['date'], s['location'], s['is_late']) for s in shifts] == [
        ('2026-10-02', 'Лиговский', False), ('2026-10-03', 'Пивная культура', True)]
    assert shifts[0]['hours'] == 9.0 and shifts[0]['revenue'] == 120.0


def test_shifts_for_bar():
    from routes.employee import _shifts_for_bar

    m = {'shifts_count': 3, 'total_hours': 27.0, 'late_count': 1, 'total_revenue': 900.0,
         'shift_locations': {'2026-10-02': 'Лиговский', '2026-10-03': 'Пивная культура',
                             '2026-10-04': 'Лиговский'},
         'shifts': [
             {'date': '2026-10-02', 'location': 'Лиговский', 'hours': 9.0, 'is_late': True, 'revenue': 300.0},
             {'date': '2026-10-03', 'location': 'Пивная культура', 'hours': 9.0, 'is_late': False, 'revenue': 300.0},
             {'date': '2026-10-04', 'location': 'Лиговский', 'hours': 9.0, 'is_late': False, 'revenue': 300.0},
         ]}
    net = _shifts_for_bar(m, None)
    assert (net['shifts_count'], net['total_hours'], net['late_count']) == (3, 27.0, 1)
    lig = _shifts_for_bar(m, 'ligovskiy')
    assert (lig['shifts_count'], lig['total_hours'], lig['late_count']) == (2, 18.0, 1)
    assert lig['shift_locations'] == {'2026-10-02': 'Лиговский', '2026-10-04': 'Лиговский'}
    assert lig['shift_revenue'] == 600.0 and lig['other_bar_shifts'] == 1
    # «Пивная культура» в кассовых группах — это Кременчугская
    assert _shifts_for_bar(m, 'kremenchugskaya')['shifts_count'] == 1
    assert _shifts_for_bar(None, 'ligovskiy')['shifts_count'] == 0


def test_find_employee_id():
    from routes.employee import _find_employee_id

    staff = [{'id': 'old', 'name': 'Иван Петров'}, {'id': 'new', 'name': 'Иван Петров'},
             {'id': 'a', 'name': 'Анна Смирнова'}]
    # Две карточки с одним именем: берём ту, у которой есть смены
    assert _find_employee_id(staff, 'Петров Иван', {'new': {}}) == ('new', None)
    assert _find_employee_id(staff, 'Петров Иван', {'new': {}, 'old': {}}) == (None, 'ambiguous')
    assert _find_employee_id(staff, 'Анна Смирнова', {}) == ('a', None)
    assert _find_employee_id(staff, 'Олег Кузнецов', {}) == (None, 'not_found')
    assert _find_employee_id([], 'Анна Смирнова', {}) == (None, 'no_list')


# ------------------------------------------------------------ маршруты

class _Olap:
    """Отчёты за Лиговский: у Ивана (в отчётах «Иван Петров») 20 000 ₽ за 2 смены."""
    fail = ()

    def connect(self):
        return True

    def disconnect(self):
        pass

    def _maybe(self, key, value):
        return None if key in self.fail else value

    def get_employee_aggregated_metrics(self, a, b, bar):
        return self._maybe('aggregated', {
            'Иван Петров': {'UniqOrderId.OrdersCount': 20, 'DishDiscountSumInt': 20000, 'DiscountSum': 0},
            'Анна Смирнова': {'UniqOrderId.OrdersCount': 10, 'DishDiscountSumInt': 9000, 'DiscountSum': 0}})

    def get_draft_sales_by_waiter_report(self, a, b, bar):
        return self._maybe('draft', {'data': [_row('Иван Петров', 'IPA', 12000, 24),
                                              _row('Анна Смирнова', 'Лагер', 4000, 10)]})

    def get_bottles_sales_by_waiter_report(self, a, b, bar):
        return self._maybe('bottles', {'data': []})

    def get_kitchen_sales_by_waiter_report(self, a, b, bar):
        return self._maybe('kitchen', {'data': []})

    def get_cancelled_orders_by_waiter(self, a, b, bar=None):
        return self._maybe('cancelled', {'data': []})

    def get_new_loyalty_cards_by_waiter(self, a, b, bar=None):
        return self._maybe('loyalty_cards', {'Иван Петров': 3})

    # KPI — по всей сети, без бара (как /api/kpi-calculate): розлив 60 из 100 тыс. ₽
    def get_kpi_olap_data(self, a, b):
        return self._maybe('kpi', {
            'summary': {'Иван Петров': {'total_checks': 40, 'total_revenue': 100000.0,
                                        'discount_sum': 0.0}},
            'categories': {'Иван Петров': [
                {'category': 'Напитки Розлив', 'revenue': 60000.0, 'cost': 0.0, 'markup': 0.0,
                 'checks': 30}]}})


class _Iiko:
    """Иван открыл 3 смены: 2 на Лиговском (одна с опозданием) и 1 на Кременчугской."""
    staff = [{'id': 'e1', 'name': 'Иван Петров'}, {'id': 'e2', 'name': 'Анна Смирнова'}]

    def authenticate(self):
        return True

    def logout(self):
        pass

    def get_employees(self):
        return self.staff

    def get_employee_metrics_from_shifts(self, date_from, date_to):
        sh = [
            {'date': '2026-10-02', 'location': 'Лиговский', 'hours': 10.0, 'is_late': True, 'revenue': 30000.0},
            {'date': '2026-10-03', 'location': 'Пивная культура', 'hours': 8.0, 'is_late': False, 'revenue': 40000.0},
            {'date': '2026-10-04', 'location': 'Лиговский', 'hours': 10.0, 'is_late': False, 'revenue': 30000.0},
        ]
        return {'e1': {'shifts_count': 3, 'total_hours': 28.0, 'late_count': 1, 'total_revenue': 100000.0,
                       'shift_locations': {s['date']: s['location'] for s in sh}, 'shifts': sh}}


# Цели KPI октября 2026 на всех точках: доля розлива 60 % (мин 40 %) и новые карты
# 2 за смену (мин 0). У Ивана по сети розлив 60 % -> ×1, карты 3 / 3 смены = 1 -> ×0,5:
# выполнение (1 + 0,5) / 2 = 75 %.
KPI_LOCS = ['Кременчугская', 'Варшавская', 'Лиговский', 'Большой пр В.О.']
KPI_OCT = {
    'kpi_config': {'kpi1': {'metric': 'draft_share', 'name': 'Доля розлива (%)'},
                   'kpi2': {'metric': 'loyalty_cards_count', 'name': 'Новые карты (шт)',
                            'per_shift': True}},
    **{loc: {'kpi1': {'target': 60, 'min': 40}, 'kpi2': {'target': 2, 'min': 0}}
       for loc in KPI_LOCS},
}


def _kpi_targets(monkeypatch, tmp_path, months):
    import json

    import core.kpi_calculator as kc
    path = tmp_path / 'kpi_targets.json'
    path.write_text(json.dumps({'defaults': {'norm_shifts': 15, 'kpi_pool': 15000,
                                             'base_premium': 5000, 'max_ratio': 2},
                                'months': months}, ensure_ascii=False), encoding='utf-8')
    monkeypatch.setattr(kc, '_reader', kc.KpiTargetsReader(str(path)))
    monkeypatch.setattr(kc, 'clear_kpi_cache', lambda: None)
    import routes.employee as emp
    monkeypatch.setattr(emp, 'clear_kpi_cache', lambda: None)


def _client(monkeypatch, olap=_Olap, iiko=_Iiko, months=None):
    from flask import Flask

    import routes
    import routes.employee as emp
    import tempfile
    from pathlib import Path

    _kpi_targets(monkeypatch, Path(tempfile.mkdtemp()),
                 {'2026-10': KPI_OCT} if months is None else months)

    monkeypatch.setattr(emp, 'OlapReports', olap)
    monkeypatch.setattr(emp, 'IikoAPI', iiko)
    monkeypatch.setattr(emp, 'EMPLOYEES_CACHE', {'data': None, 'timestamp': 0})
    # План бара — 25 000 ₽ в день смены
    monkeypatch.setattr(emp, 'get_employee_plan_by_shifts', lambda locs: 25000.0 * len(locs))
    app = Flask('employee_page_test')
    routes.register_blueprints(app)
    return app.test_client()


BODY = {'date_from': '2026-10-01', 'date_to': '2026-10-31'}


def test_analytics_counts_shifts_on_selected_bar_only(monkeypatch):
    resp = _client(monkeypatch).post('/api/employee-analytics', json=dict(
        BODY, employee_name='Петров Иван', bar='ligovskiy'))
    assert resp.status_code == 200, resp.get_data(as_text=True)
    m = resp.get_json()
    assert m['bar'] == 'Лиговский'
    assert m['shifts_count'] == 2 and m['work_hours'] == 20.0 and m['late_count'] == 1
    assert m['other_bar_shifts'] == 1
    assert m['revenue_per_shift'] == 10000.0            # 20 000 ₽ / 2 смены бара
    assert m['revenue_per_hour'] == 1000.0
    assert m['plan_revenue'] == 50000.0                 # два дня на Лиговском
    assert m['plan_fact_percent'] == 40.0               # личные 20 000 / 50 000
    assert m['shift_revenue'] == 60000.0
    assert m['shift_plan_percent'] == 120.0             # смены 60 000 / 50 000
    assert m['draft_share'] == 60.0                     # имя наоборот — розлив найден
    assert m['loyalty_cards_count'] == 3
    assert m['employee_found'] is True and m['warnings'] == []


def test_analytics_whole_network(monkeypatch):
    m = _client(monkeypatch).post('/api/employee-analytics', json=dict(
        BODY, employee_name='Иван Петров')).get_json()
    assert m['shifts_count'] == 3 and m['work_hours'] == 28.0 and m['other_bar_shifts'] == 0
    assert m['plan_revenue'] == 75000.0


def test_analytics_warns_when_not_found_or_report_failed(monkeypatch):
    class _Broken(_Olap):
        fail = ('bottles',)

    m = _client(monkeypatch, olap=_Broken).post('/api/employee-analytics', json=dict(
        BODY, employee_name='Анна Смирнова')).get_json()
    assert m['employee_found'] is True          # Анна в iiko есть, смен нет — не ошибка
    assert m['shifts_count'] == 0
    assert any('фасовка' in w for w in m['warnings'])

    m = _client(monkeypatch).post('/api/employee-analytics', json=dict(
        BODY, employee_name='Олег Кузнецов')).get_json()
    assert m['employee_found'] is False
    assert any('нет в списке сотрудников iiko' in w for w in m['warnings'])

    class _NoIiko(_Iiko):
        def authenticate(self):
            return False

    m = _client(monkeypatch, iiko=_NoIiko).post('/api/employee-analytics', json=dict(
        BODY, employee_name='Иван Петров')).get_json()
    assert any('Список сотрудников iiko не загрузился' in w for w in m['warnings'])
    assert m['total_revenue'] == 20000          # продажи OLAP при этом есть


def test_compare_uses_the_same_card(monkeypatch):
    client = _client(monkeypatch)
    one = client.post('/api/employee-analytics', json=dict(
        BODY, employee_name='Иван Петров', bar='Лиговский')).get_json()
    cmp_ = client.post('/api/employee-compare', json=dict(
        BODY, employee_names=['Иван Петров', 'Анна Смирнова'], bar='Лиговский')).get_json()
    ivan = cmp_['employees'][0]
    assert ivan['name'] == 'Иван Петров'
    for key in ('shifts_count', 'work_hours', 'plan_revenue', 'shift_plan_percent',
                'revenue_per_hour', 'draft_share', 'other_bar_shifts'):
        assert ivan[key] == one[key], key
    assert cmp_['bar'] == 'Лиговский' and cmp_['warnings'] == []
    assert ivan['kpi'] == {k: one['kpi'][k] for k in ('status', 'percent', 'premium')} | {
        'months': [{k: v for k, v in m.items() if k != 'result'} for m in one['kpi']['months']]}
    assert cmp_['employees'][1]['kpi']['status'] == 'no_shifts'


# ------------------------------------------------------------ KPI

def test_kpi_percent_is_salary_multiplier():
    from routes.employee import kpi_percent
    # множители 1 и 0,5 -> 75 %; потолок ×2 -> 200 %; KPI без цели — 0
    assert kpi_percent({'kpis': {'a': {'capped_ratio': 1.0}, 'b': {'capped_ratio': 0.5}}}) == 75.0
    assert kpi_percent({'kpis': {'a': {'capped_ratio': 2.0}}}) == 200.0
    assert kpi_percent({'kpis': {'a': {'capped_ratio': 1.0}, 'b': {'capped_ratio': 0.0,
                                                                  'no_targets': True}}}) == 50.0
    assert kpi_percent({'kpis': {}}) is None and kpi_percent(None) is None


def test_month_segments():
    from routes.employee import _month_segments
    assert _month_segments('2026-11-28', '2026-12-03') == [
        ('2026-11-28', '2026-11-30', '2026-11'), ('2026-12-01', '2026-12-03', '2026-12')]
    assert _month_segments('2026-12-01', '2026-12-31') == [('2026-12-01', '2026-12-31', '2026-12')]
    assert len(_month_segments('2026-01-15', '2026-04-02')) == 4


def test_kpi_is_network_wide_and_same_as_salary(monkeypatch):
    client = _client(monkeypatch)
    on_bar = client.post('/api/employee-analytics', json=dict(
        BODY, employee_name='Иван Петров', bar='ligovskiy')).get_json()
    network = client.post('/api/employee-analytics', json=dict(
        BODY, employee_name='Иван Петров')).get_json()
    for m in (on_bar, network):
        assert m['kpi']['status'] == 'ok'
        assert m['kpi']['percent'] == 75.0          # бар полосы KPI не меняет
        # премия = (1 + 0,5) × 7 500 ₽ × 3 смены / 15 = 2 250 ₽
        assert m['kpi']['premium'] == 2250.0
        assert m['kpi_meta']['scope'] == 'network'
    detail = network['kpi']['months'][0]['result']
    assert detail['kpis']['kpi1']['capped_ratio'] == 1.0
    assert detail['kpis']['kpi2']['capped_ratio'] == 0.5
    assert 'available_metrics' in network['kpi_meta']

    # тот же месяц на «Расчёт ЗП» — та же премия и те же множители
    sal = client.post('/api/kpi-calculate', json=BODY).get_json()
    ivan = next(e for e in sal['employees'] if e['employee_id'] == 'e1')
    assert ivan['total_premium'] == 2250.0
    assert {k: r['capped_ratio'] for k, r in ivan['kpis'].items()} == {'kpi1': 1.0, 'kpi2': 0.5}


def test_kpi_months_without_targets_and_long_periods(monkeypatch):
    class _TwoMonths(_Iiko):
        def get_employee_metrics_from_shifts(self, date_from, date_to):
            sh = [
                {'date': '2026-10-30', 'location': 'Лиговский', 'hours': 10.0, 'is_late': False,
                 'revenue': 30000.0},
                {'date': '2026-11-01', 'location': 'Лиговский', 'hours': 10.0, 'is_late': False,
                 'revenue': 30000.0},
            ]
            return {'e1': {'shifts_count': 2, 'total_hours': 20.0, 'late_count': 0,
                           'total_revenue': 60000.0,
                           'shift_locations': {s['date']: s['location'] for s in sh}, 'shifts': sh}}

    client = _client(monkeypatch, iiko=_TwoMonths)
    m = client.post('/api/employee-analytics', json={
        'date_from': '2026-10-30', 'date_to': '2026-11-02', 'employee_name': 'Иван Петров'}).get_json()
    october, november = m['kpi']['months']
    assert october['status'] == 'ok' and november['status'] == 'no_targets'
    # октябрь: одна смена, 3 карты -> 3 за смену -> ×1,5; розлив ×1 -> 125 %
    assert october['percent'] == 125.0 and m['kpi']['percent'] == 125.0
    assert any('Нет KPI-целей за ноябрь 2026' in w for w in m['warnings'])

    m = client.post('/api/employee-analytics', json={
        'date_from': '2026-06-01', 'date_to': '2026-10-31', 'employee_name': 'Иван Петров'}).get_json()
    assert m['kpi'] is None
    assert any('KPI считается помесячно' in w for w in m['warnings'])


def test_kpi_failure_does_not_break_the_card(monkeypatch):
    class _NoKpi(_Olap):
        fail = ('kpi',)

    m = _client(monkeypatch, olap=_NoKpi).post('/api/employee-analytics', json=dict(
        BODY, employee_name='Иван Петров')).get_json()
    assert m['total_revenue'] == 20000 and m['kpi']['status'] == 'error'
    assert any('KPI за октябрь 2026 не посчитан' in w for w in m['warnings'])


# ------------------------------------------------------------ страница

def _page():
    return _read('templates/employee.html') + _read('static/js/employee/employee.js')


def test_page_explains_calculations_in_details():
    src = _page()
    assert src.count('Как считается') >= 3
    assert 'av-how' in src
    assert '14:30' in src and '14:35' not in src


def test_page_shows_other_share_and_warnings():
    js = _read('static/js/employee/employee.js')
    assert 'other_share' in js and 'Прочее' in js
    assert 'warnings' in js
    assert 'shift_plan_percent' in js


def test_compare_best_only_for_quality_metrics():
    js = _read('static/js/employee/employee.js')
    block = re.search(r'const COMPARE_COLS = \[(.*?)\];', js, re.S).group(1)
    cols = dict(re.findall(r"key: '(\w+)'[^}]*?best: (-?\w+)", block))
    for volume in ('total_revenue', 'total_checks', 'shifts_count', 'loyalty_cards_count',
                   'draft_share', 'discount_percent', 'cancelled_count'):
        assert cols.get(volume) == 'null', volume
    for quality in ('kpi', 'avg_check', 'revenue_per_hour', 'shift_plan_percent', 'avg_markup'):
        assert cols.get(quality) == '1', quality
    assert cols.get('late_count') == '-1'           # опозданий лучше меньше (доля смен)
    assert list(cols)[0] == 'kpi'                   # KPI — первая колонка


def test_page_opens_on_compare_with_everyone_selected():
    html = _read('templates/employee.html')
    js = _read('static/js/employee/employee.js')
    # «Сравнение» — первая вкладка и открыта; «Сотрудник» скрыт до ссылки с ?employee=
    assert html.index('id="emTabCmp"') < html.index('id="emTabOne"')
    assert re.search(r'id="emTabCmp"[^>]*aria-selected="true"', html, re.S)
    assert re.search(r'id="emPanelOne"[^>]*hidden', html)
    assert "let activeTab = urlEmployee ? 'analysis' : 'compare';" in js
    assert 'let compareAll = true;' in js
    assert "let cmpSort = { key: 'kpi', dir: -1 };" in js
    assert 'id="emCmpAll"' in html and 'id="emCmpNone"' in html
    # бар и период — только общая полоса сверху
    assert 'kultura_strip(' in html and 'type="date"' not in html


def test_page_shows_kpi_with_the_salary_breakdown():
    html = _read('templates/employee.html')
    js = _read('static/js/employee/employee.js')
    css = _read('static/employee/employee.css')
    assert '/static/js/shared/kpi_breakdown.js' in html
    assert '/static/shared/kpi_breakdown.css' in html
    assert 'KpiBreakdown.render' in js
    assert 'body.employee-page .kb' in css           # токены блока — в палитре страницы
    assert 'по всей сети' in js


def test_page_escapes_names():
    js = _read('static/js/employee/employee.js')
    # Имена и названия из iiko — только через esc()
    for raw in ('${data.employee_name}', '${beer.name}', '${e.name}', '${name}'):
        assert raw not in js, raw
    assert 'function esc(' in js


def test_page_has_no_chartjs_and_no_inline_styles():
    html = _read('templates/employee.html')
    assert 'chart.umd' not in html
    assert '<style' not in html
    assert '/static/employee/employee.css' in html
    assert '/static/js/employee/employee.js' in html
