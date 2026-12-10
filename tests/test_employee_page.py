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

    def get_cancelled_orders_by_waiter(self, a, b, bar):
        return self._maybe('cancelled', {'data': []})

    def get_new_loyalty_cards_by_waiter(self, a, b, bar):
        return self._maybe('loyalty_cards', {'Иван Петров': 3})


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


def _client(monkeypatch, olap=_Olap, iiko=_Iiko):
    from flask import Flask

    import routes
    import routes.employee as emp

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
    block = re.search(r'const COMPARE_ROWS = \[(.*?)\];', js, re.S).group(1)
    rows = dict(re.findall(r"key: '(\w+)'[^}]*?best: (-?\w+)", block))
    for volume in ('total_revenue', 'total_checks', 'shifts_count', 'work_hours',
                   'draft_share', 'bottles_share', 'kitchen_share'):
        assert rows.get(volume) == 'null', volume
    for quality in ('avg_check', 'revenue_per_hour', 'shift_plan_percent'):
        assert rows.get(quality) == '1', quality
    assert rows.get('late_count') == '-1'           # опозданий лучше меньше (доля смен)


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
