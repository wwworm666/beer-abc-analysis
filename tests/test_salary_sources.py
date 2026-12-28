"""F02. Настоящие маршруты и сборщики без iiko, Google и рабочего каталога."""
import json
from datetime import date
from itertools import cycle
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
import requests
from flask import Flask, jsonify

import extensions
from core import iiko_api, kpi_calculator, me_snapshot, salary_gsheet, salary_payload, salary_scheduler
from core.olap_reports import OlapReports
from routes import employee, salary


PERIOD = {'date_from': '2026-12-01', 'date_to': '2026-12-31'}
SHIFT = {'responsibleUserId': 'e1', 'pointOfSaleId': 'pos',
         'openDate': '2026-12-04T14:00:00', 'closeDate': '2026-12-04T19:00:00',
         'payOrders': 0, 'payOrdersCash': 0}


def _hours():
    return [{'employee_id': 'e1', 'employee_name': 'Тест', 'day_shifts': 1, 'total_pay': 1500,
             'roles': [{'role_name': 'бармен', 'hours': 5, 'pay': 1500}]}]


def _manual():
    return dict(PERIOD, month='2026-12', kpi_names=[], base_per_kpi=5000,
                roles=[{'name': 'бармен', 'rate': 300}],
                employees=[{'name': 'Тест', 'hours_by_role': {'бармен': 5},
                            'pay_by_role': {'бармен': 1500}, 'shifts_count': 1,
                            'handover_bonus': 0, 'handover_paid_days': 0, 'day_plan_bonus': 0,
                            'kpi_premiums': [], 'late_penalty': 0, 'adjustments': {'vacation': 400}}])


@pytest.fixture
def system(monkeypatch, tmp_path):
    repo = Path(__file__).resolve().parents[1]
    app = Flask('salary_sources', template_folder=str(repo / 'templates'),
                static_folder=str(repo / 'static'))
    app.register_blueprint(employee.employee_bp)
    app.register_blueprint(salary.salary_bp)
    s = SimpleNamespace(app=app, client=app.test_client(), auth=True, shifts=[], hours=_hours(),
                        employees=[{'id': 'e1', 'name': 'Тест'}], writes=[], logouts=0,
                        groups={'pos': 'Лиговский'}, targets=tmp_path / 'targets.json')

    def auth(api):
        if s.auth:
            api.token = 'demo'
        return s.auth

    def logout(api):
        s.logouts += 1
        api.token = None

    def http_get(url, params, **kw):
        assert url.endswith('/v2/cashshifts/list')
        result = s.shifts(params['openDateFrom']) if callable(s.shifts) else s.shifts
        if isinstance(result, Exception):
            raise result
        return SimpleNamespace(status_code=200, json=lambda: result)

    def publish(payload):
        s.writes.append(payload)
        return {'tab': 'учебная', 'url': 'about:blank'}

    monkeypatch.setattr(iiko_api.IikoAPI, 'authenticate', auth)
    monkeypatch.setattr(iiko_api.IikoAPI, 'logout', logout)
    monkeypatch.setattr(iiko_api.IikoAPI, 'get_employees', lambda self: s.employees)
    monkeypatch.setattr(iiko_api.IikoAPI, 'get_groups_with_pos', lambda self: s.groups)
    monkeypatch.setattr(requests, 'get', http_get)
    monkeypatch.setattr(requests, 'post', lambda *a, **kw: pytest.fail('Неожиданный сетевой запрос'))
    monkeypatch.setattr(employee, 'EMPLOYEES_CACHE', {'data': None, 'timestamp': 0})
    monkeypatch.setattr(employee, '_cash_filled_day_keys', lambda *a: set())
    monkeypatch.setattr(employee, '_manual_handover_penalties', lambda *a: ({}, {}))
    monkeypatch.setattr(employee, 'get_daily_plan_for_date', lambda *a: 0)
    monkeypatch.setattr(employee, 'get_employee_plan_by_shifts', lambda *a: 0)
    s.targets.write_text(json.dumps({'months': {month: {'Лиговский': {'kpi1': {'target': 5, 'min': 1}},
                                                        'kpi_config': {'kpi1': {'metric': 'draft_share'}}}
                                            for month in ('2026-11', '2026-12')}}), encoding='utf8')
    monkeypatch.setattr(kpi_calculator, '_reader', kpi_calculator.KpiTargetsReader(str(s.targets)))
    monkeypatch.setattr(extensions, 'shifts_mgr', SimpleNamespace(
        get_hours_by_role_for_period=lambda *a: s.hours,
        get_roles=lambda: [{'name': 'бармен', 'rate_per_hour': 300}]))
    monkeypatch.setattr(me_snapshot, 'snapshot_dir', lambda: str(tmp_path / 'me'))
    monkeypatch.setattr(me_snapshot, '_STATE', dict(me_snapshot._STATE))
    s.fetch_metrics = me_snapshot._fetch_metric_reports
    monkeypatch.setattr(me_snapshot, '_fetch_metric_reports', lambda *a: pytest.fail('Сначала проверить расчёт'))
    monkeypatch.setattr(salary_scheduler, '_app', app)
    monkeypatch.setattr(salary_scheduler, 'months_to_sync', lambda: ['2026-12', '2026-11'])
    s.sync_master = salary_gsheet.sync_to_master
    monkeypatch.setattr(salary_gsheet, 'sync_to_master', publish)
    monkeypatch.setattr(salary, 'export_to_gsheet', publish)
    monkeypatch.setattr(salary, '_audit', lambda *a, **kw: None)
    return s


@pytest.mark.parametrize('field,value', [
    ('auth', False), ('shifts', requests.Timeout()), ('shifts', {}),
    ('shifts', {'response': [], 'error': True}), ('shifts', {'response': None}),
    ('shifts', [SHIFT, {}]), ('shifts', [dict(SHIFT, payOrders='NaN')]),
    ('shifts', [dict(SHIFT, closeDate=None)]), ('groups', {}), ('employees', []),
    ('shifts', {'result': 'ERROR', 'response': []}), ('shifts', [dict(SHIFT, payOrders=None)]),
    ('shifts', [dict(SHIFT, payOrdersCash='NaN')]),
    ('shifts', [dict(SHIFT, closeDate='2026-12-04T10:00:00')]),
    ('shifts', [dict(SHIFT, status='OPEN')]), ('shifts', [dict(SHIFT, responsibleUserId=None)]),
    ('shifts', [dict(SHIFT, openDate='2026-10-01T10:00:00')]),
    ('employees', [{'id': 'other', 'name': 'Другой'}]),
])
def test_unavailable_iiko_keeps_both_months_intact(system, field, value):
    s = system
    s.shifts = [SHIFT]
    setattr(s, field, value)
    for route in ('bonus', 'kpi'):
        res = s.client.post(f'/api/{route}-calculate', json=PERIOD)
        assert res.status_code == 503
        body = res.get_json()
        assert body['source_status'] in ('unavailable', 'incomplete')
        assert body['source'] and body['period']['from'] == PERIOD['date_from']
    assert all('ошибка' in result for result in salary_scheduler.sync_once().values())
    res = s.client.post('/api/salary/export-gsheet', json=_manual())
    assert res.status_code == 503
    assert s.writes == []
    assert s.logouts == (0 if not s.auth else 5)


def test_only_confirmed_empty_keeps_hours_and_no_empty_sheet(system):
    s = system
    s.shifts = {'response': []}
    for route in ('bonus', 'kpi'):
        res = s.client.post(f'/api/{route}-calculate', json=PERIOD)
        assert res.status_code == 404 and res.get_json()['source_status'] == 'empty'
    salary_scheduler.sync_once()
    assert [p['month'] for p in s.writes] == ['2026-12', '2026-11']
    row, = s.writes[0]['employees']
    assert row['hours_by_role'] == {'бармен': 5} and row['pay_by_role'] == {'бармен': 1500}
    assert s.client.post('/api/salary/export-gsheet', json=_manual()).status_code == 200
    assert s.writes[-1]['employees'][0]['adjustments'] == {'vacation': 400}
    s.hours = []
    assert set(salary_scheduler.sync_once().values()) == {'пусто'}
    assert s.client.post('/api/salary/export-gsheet', json=_manual()).status_code == 409
    assert len(s.writes) == 3


@pytest.mark.parametrize('review,nightly,writes', [
    (None, '1', '1'), ('0', '1', '1'), ('yes', '1', '1'),
    ('1', '0', '1'), ('1', 'OFF', '1'), ('1', '1', 'false'),
])
def test_nightly_needs_review_and_both_switches(system, monkeypatch, review, nightly, writes):
    if review is None:
        monkeypatch.delenv('SALARY_SYNC_AFTER_REVIEW', raising=False)
    else:
        monkeypatch.setenv('SALARY_SYNC_AFTER_REVIEW', review)
    monkeypatch.setenv('SALARY_SYNC_ENABLED', nightly)
    monkeypatch.setenv('SALARY_GSHEET_WRITES_ENABLED', writes)
    monkeypatch.setattr(salary_scheduler, '_started', False)
    monkeypatch.setattr(salary_scheduler, '_configured', lambda: pytest.fail('Проверка ключа до разрешения'))
    monkeypatch.setattr(salary_scheduler, 'months_to_sync', lambda: pytest.fail('Начался расчёт'))
    salary_scheduler.start_scheduler(salary_scheduler._app)
    assert not salary_scheduler._started
    assert salary_scheduler.sync_once('nightly') == {}
    assert not system.writes


def test_manual_is_independent_and_review_can_restore_nightly(system, monkeypatch):
    monkeypatch.delenv('SALARY_SYNC_AFTER_REVIEW', raising=False)
    monkeypatch.setenv('SALARY_SYNC_ENABLED', '1')
    monkeypatch.setenv('SALARY_GSHEET_WRITES_ENABLED', '1')
    system.shifts = []
    assert system.client.post('/api/salary/export-gsheet', json=_manual()).status_code == 200
    assert [p['month'] for p in system.writes] == ['2026-12']
    monkeypatch.setenv('SALARY_SYNC_AFTER_REVIEW', '1')
    salary_scheduler.sync_once('nightly')
    assert [p['month'] for p in system.writes] == ['2026-12', '2026-12', '2026-11']


@pytest.mark.parametrize('bad_month', ['2026-11', '2026-12'])
def test_month_failures_are_independent(system, bad_month):
    system.shifts = lambda date: requests.Timeout() if date.startswith(bad_month) else []
    results = salary_scheduler.sync_once()
    assert 'ошибка' in results[bad_month]
    assert [p['month'] for p in system.writes] == [m for m in results if m != bad_month]


def test_old_or_mismatched_manual_preview_never_replaces_good_month(system):
    payload = _manual()
    payload['employees'][0]['hours_by_role']['бармен'] = 1
    assert system.client.post('/api/salary/export-gsheet', json=payload).status_code == 409
    assert system.writes == []
    assert system.client.post('/api/salary/export', json=payload).status_code == 200


@pytest.mark.parametrize('status,body', [
    (404, {'error': 'нет данных'}), (200, {'employees': []}),
    (200, {'source_status': 'incomplete', 'employees': []}),
    (200, {'source_status': 'ok', 'employees': [{}], 'period': {'from': '2026-11-01', 'to': '2026-11-30'}}),
    (404, {'source_status': 'empty', 'period': {'from': '2026-11-01', 'to': '2026-11-30'}}),
    (200, {'source_status': 'ok', 'employees': None}),
    (503, {'error': 'недоступно'}),
])
def test_unverified_response_is_not_no_data(system, status, body):
    def response():
        result = jsonify(body)
        result.status_code = status
        return result

    with pytest.raises(RuntimeError):
        salary_payload._call_view(system.app, response, '/api/bonus-calculate', method='POST', json=PERIOD)


@pytest.mark.parametrize('failed', ['get_kpi_olap_data', 'get_cancelled_orders_by_waiter',
                                    'get_new_loyalty_cards_by_waiter', 'get_dish_sales_by_waiter'])
def test_kpi_only_failure_preserves_snapshot_and_blocks_both_writers(system, monkeypatch, failed):
    s = system
    s.shifts = [SHIFT]
    monkeypatch.setattr(employee, '_configured_dishes', lambda cfg: ['Тест'])
    monkeypatch.setattr(OlapReports, 'connect', lambda self: True)
    monkeypatch.setattr(OlapReports, 'disconnect', lambda self: None)
    monkeypatch.setattr(OlapReports, 'get_kpi_olap_data', lambda *a: {'summary': {}, 'categories': {}})
    monkeypatch.setattr(OlapReports, 'get_cancelled_orders_by_waiter', lambda *a: {'data': []})
    monkeypatch.setattr(OlapReports, 'get_new_loyalty_cards_by_waiter', lambda *a: {})
    monkeypatch.setattr(OlapReports, 'get_dish_sales_by_waiter', lambda *a: {})
    monkeypatch.setattr(OlapReports, failed, lambda *a: None)
    assert s.client.post('/api/bonus-calculate', json=PERIOD).status_code == 200
    assert s.client.post('/api/kpi-calculate', json=PERIOD).status_code == 503
    salary_scheduler.sync_once()
    assert s.client.post('/api/salary/export-gsheet', json=_manual()).status_code == 503
    assert s.writes == []
    me_snapshot._write_month('2026-12', {'_refreshed_at': '2026-12-06T04:00:00+03:00', 'employees': {}})
    path = Path(me_snapshot.month_path('2026-12'))
    before = path.read_bytes()
    reports = me_snapshot.run_build(s.app, ['2026-12'])
    assert not reports['2026-12']['written'] and path.read_bytes() == before
    assert 'KPI' in me_snapshot.read_refresh_state()['month_errors']['2026-12']


@pytest.mark.parametrize('first,second', [
    ([SHIFT], []), ([], [SHIFT]), ([SHIFT], [dict(SHIFT, payOrders=1)]),
])
def test_two_shift_reads_must_describe_one_period(system, monkeypatch, first, second):
    responses = cycle((first, second))
    system.shifts = lambda start: next(responses)
    monkeypatch.setattr(requests, 'post', lambda *a, **kw: SimpleNamespace(
        status_code=200, json=lambda: {'data': []}))
    monkeypatch.setattr(salary_scheduler, 'months_to_sync', lambda: ['2026-12'])
    salary_scheduler.sync_once()
    assert system.writes == []
    response = system.client.post('/api/salary/export-gsheet', json=_manual())
    assert response.status_code == 503 and response.get_json()['source_status'] == 'incomplete'
    me_snapshot._write_month('2026-12', {'_refreshed_at': '2026-12-06T04:00:00+03:00', 'employees': {}})
    path = Path(me_snapshot.month_path('2026-12'))
    before = path.read_bytes()
    result = me_snapshot.run_build(system.app, ['2026-12'])['2026-12']
    assert not result['written'] and result['source_status']['olap_metrics'] == 'skipped'
    assert path.read_bytes() == before


def test_shifts_without_kpi_targets_can_be_published(system, monkeypatch):
    system.targets.write_text('{"months":{}}', encoding='utf8')
    system.shifts = [SHIFT]
    monkeypatch.setattr(salary_scheduler, 'months_to_sync', lambda: ['2026-12'])
    salary_scheduler.sync_once()
    assert len(system.writes) == 1 and system.writes[0]['employees'][0]['shifts_count'] == 1


@pytest.mark.parametrize('body', [{}, {'data': None}, {'data': [], 'error': 'failed'},
                                  {'data': [], 'result': 'ERROR'}, {'data': [], 'success': False}])
def test_olap_malformed_envelope_is_not_an_empty_sale(system, monkeypatch, body):
    api = OlapReports()
    api.token = 'demo'
    monkeypatch.setattr(requests, 'post', lambda *a, **kw: SimpleNamespace(status_code=200, json=lambda: body))
    for method, args in [('get_kpi_olap_data', ()), ('get_new_loyalty_cards_by_waiter', ()),
                         ('get_dish_sales_by_waiter', (['Тест'],)), ('get_discount_checks_by_waiter', ()),
                         ('get_cancelled_orders_by_waiter', ())]:
        assert getattr(api, method)('2026-12-01', '2027-01-01', *args) is None


def test_missing_targets_and_unreadable_settings_differ(system):
    system.targets.write_text('{"months":{}}', encoding='utf8')
    res = system.client.post('/api/kpi-calculate', json=PERIOD)
    assert res.status_code == 404 and res.get_json()['source_status'] == 'empty'
    system.targets.write_text('{"months":', encoding='utf8')
    salary_scheduler.sync_once()
    assert system.writes == []


@pytest.mark.parametrize('mismatch', [True, False])
def test_employee_missing_from_list_requires_exact_shift_identity(system, monkeypatch, mismatch):
    employee_id = 'a001ca10-8d1b-4c61-8bb2-070b662b6f1d'
    system.shifts = [dict(SHIFT, responsibleUserId=employee_id)]
    get = requests.get
    lookups = []

    def source(url, **kwargs):
        if '/employees/byId/' not in url:
            return get(url, **kwargs)
        lookups.append(url.split('/')[-1])
        result_id = 'не тот' if mismatch else employee_id
        return SimpleNamespace(status_code=200, text=f'<employee><id>{result_id}</id><name>Смена</name></employee>')

    monkeypatch.setattr(requests, 'get', source)
    response = system.client.post('/api/bonus-calculate', json=PERIOD)
    assert lookups == [employee_id]
    assert response.status_code == (503 if mismatch else 200), response.get_json()
    if not mismatch:
        assert response.get_json()['employees'][0]['name'] == 'Смена'
        assert all(row['id'] != employee_id for row in (employee.EMPLOYEES_CACHE['data'] or []))


@pytest.mark.parametrize('kind', ['summary', 'categories', 'category_key', 'employee_gap', 'numeric'])
def test_kpi_partial_report_blocks_publication(system, monkeypatch, kind):
    system.shifts = [SHIFT]

    def post(url, **kwargs):
        group = kwargs['json']['groupByRowFields']
        row = {'AuthUser': 'Тест', 'UniqOrderId.OrdersCount': 1, 'DishDiscountSumInt': 100,
               'ProductCostBase.ProductCost': 10, 'ProductCostBase.MarkUp': 9, 'DiscountSum': 0}
        if 'DishGroup.TopParent' in group:
            row['DishGroup.TopParent'] = 'ЕДА'
            if kind == 'categories':
                row.pop('AuthUser')
            elif kind == 'category_key':
                row.pop('DishGroup.TopParent')
            elif kind == 'employee_gap':
                row['AuthUser'] = 'Другой'
        elif 'DiscountSum' in kwargs['json']['aggregateFields']:
            if kind == 'summary':
                row.pop('AuthUser')
            elif kind == 'numeric':
                row['DishDiscountSumInt'] = 'NaN'
        else:
            return SimpleNamespace(status_code=200, json=lambda: {'data': []})
        return SimpleNamespace(status_code=200, json=lambda: {'data': [row]})

    monkeypatch.setattr(requests, 'post', post)
    res = system.client.post('/api/kpi-calculate', json=PERIOD)
    assert res.status_code == 503, res.get_json()
    assert system.client.post('/api/salary/export-gsheet', json=_manual()).status_code == 503
    salary_scheduler.sync_once()
    assert not system.writes


@pytest.mark.parametrize('method,args,row', [
    ('get_cancelled_orders_by_waiter', (), {'OrderNum': 1}),
    ('get_dish_sales_by_waiter', (['Тест'],), {'DishName': 'Тест', 'DishDiscountSumInt': 100, 'DishAmountInt': 1}),
    ('get_discount_checks_by_waiter', (), {'ItemSaleEventDiscountType': 'Тест', 'UniqOrderId.OrdersCount': 1}),
    ('get_new_loyalty_cards_by_waiter', (), {'Delivery.CustomerPhone': '000'}),
])
def test_missing_waiter_key_is_not_an_empty_report(system, monkeypatch, method, args, row):
    api = OlapReports()
    api.token = 'demo'
    body = {'data': [row]}
    monkeypatch.setattr(requests, 'post', lambda *a, **kw: SimpleNamespace(status_code=200, json=lambda: body))
    assert getattr(api, method)('2026-12-01', '2027-01-01', *args) is None
    body['data'] = []
    assert getattr(api, method)('2026-12-01', '2027-01-01', *args) is not None


@pytest.mark.parametrize('method', [
    'get_employee_aggregated_metrics', 'get_draft_sales_by_waiter_report',
    'get_bottles_sales_by_waiter_report', 'get_kitchen_sales_by_waiter_report',
])
@pytest.mark.parametrize('bad', [{'error': 'failed'}, {}, {'data': [{'AuthUser': 'Тест'}]}])
def test_me_bad_metric_report_keeps_previous_month(system, monkeypatch, method, bad):
    monkeypatch.setattr(me_snapshot, '_fetch_metric_reports', system.fetch_metrics)
    monkeypatch.setattr(me_snapshot, '_call_source', lambda *a: (
        {'employees': [{'employee_id': 'e1', 'employee_name': 'Тест'}]}, 'ok'))
    for name in ('get_employee_aggregated_metrics', 'get_draft_sales_by_waiter_report',
                 'get_bottles_sales_by_waiter_report', 'get_kitchen_sales_by_waiter_report',
                 'get_cancelled_orders_by_waiter', 'get_new_loyalty_cards_by_waiter'):
        if name != method:
            monkeypatch.setattr(OlapReports, name, lambda *a: {'data': []})
    monkeypatch.setattr(requests, 'post', lambda *a, **kw: SimpleNamespace(status_code=200, json=lambda: bad))
    me_snapshot._write_month('2026-12', {'_refreshed_at': '2026-12-06T04:00:00+03:00', 'employees': {}})
    path = Path(me_snapshot.month_path('2026-12'))
    before = path.read_bytes()
    result = me_snapshot.run_build(system.app, ['2026-12'])['2026-12']
    assert not result['written'] and result['source_status']['olap_metrics'] == 'error'
    assert path.read_bytes() == before


@pytest.mark.parametrize('cash,expected', [('absent', 1500), (None, 1500), (0, 1500), (120, 1620)])
def test_optional_cash_extension_keeps_existing_shift_revenue(system, cash, expected):
    # В кассовых сменах v2 перечислен payOrders. salesCash в сумму второй раз не входит.
    shift = dict(SHIFT, payOrders=1500, salesCash=90, salesCard=1410, status='ACCEPTED')
    if cash == 'absent':
        shift.pop('payOrdersCash')
    else:
        shift['payOrdersCash'] = cash
    system.shifts = [shift]
    r = system.client.post('/api/bonus-calculate', json=PERIOD)
    assert r.status_code == 200, r.get_json()
    assert r.get_json()['employees'][0]['total_revenue'] == expected


def _personal_month(system, monkeypatch):
    from routes import me
    from tests.test_me_routes import _row, _write_snapshot

    system.app.register_blueprint(me.me_bp)
    monkeypatch.setattr(me, 'current_user', lambda: {'employee_iiko_id': 'e1', 'display_name': 'Тест'})
    monkeypatch.setattr(me, '_linked_users', lambda *args: [])
    monkeypatch.setattr(me, '_registry', lambda: [{'id': 'e1', 'name': 'Тест', 'active': True}])
    monkeypatch.setattr(me_snapshot, 'months_to_build', lambda: ['2026-12', '2026-11'])
    folder = Path(me_snapshot.snapshot_dir())
    folder.mkdir(exist_ok=True)
    snap = _write_snapshot(folder, '2026-12', [_row('e1', 'Тест', 1500)])
    system.auth = False
    me_snapshot.run_build(system.app, ['2026-12', '2026-11'])
    return snap


def test_me_retry_removes_error_for_that_month_only(system, monkeypatch):
    snap = _personal_month(system, monkeypatch)
    previous = system.client.get('/api/me?month=2026-12').get_json()
    assert previous['money']['total'] == 1500
    assert previous['snapshot']['refreshed_at'] == snap['_refreshed_at']
    assert previous['refresh']['last_error'].count('Авторизация iiko') == 1
    assert system.client.get('/api/me?month=2026-10').get_json()['refresh']['last_error'] is None

    system.auth = True
    result = me_snapshot.run_build(system.app, ['2026-12'])['2026-12']
    assert result['written'], result
    assert system.client.get('/api/me?month=2026-12').get_json()['refresh']['last_error'] is None
    assert 'iiko' in system.client.get('/api/me?month=2026-11').get_json()['refresh']['last_error']


@pytest.mark.parametrize('width', [390, 1280])
def test_me_browser_last_good_values(system, monkeypatch, width):
    from core import scope
    from routes import me
    from tests.first_cycle_browser import activate, browser_context, check_notice

    monkeypatch.setattr(scope.periods.msk_time, 'business_today', lambda: date(2026, 12, 15))
    monkeypatch.setattr(scope, '_current_user_id', lambda: 7)
    monkeypatch.setattr(me, '_iiko_configured', lambda: (True, None))
    monkeypatch.setattr(me_snapshot, 'cooldown_left_sec', lambda: 0)
    scope.init_scope(system.app)
    system.app.context_processor(lambda: {'current_user': me.current_user()})
    _personal_month(system, monkeypatch)
    updates, errors = [], []

    def handle(route):
        url = urlsplit(route.request.url)
        if url.netloc != 'salary.test':
            return route.abort()
        if url.path == '/api/me/refresh':
            system.auth = True
            updates.append(me_snapshot.run_build(system.app, ['2026-12'])['2026-12'])
            return route.fulfill(status=202, json={'ok': True})
        if url.path == '/api/me/refresh-status':
            return route.fulfill(json={'progress': {'running': False}})
        if url.path.startswith('/api/') and url.path != '/api/me':
            return route.fulfill(json=[])
        with system.client.get(url.path + '?' + url.query) as response:
            route.fulfill(status=response.status_code, body=response.data, content_type=response.content_type)

    with browser_context(width, salary=True) as context:
        page = context.new_page()
        page.route('**/*', handle)
        page.on('pageerror', lambda exc: errors.append(str(exc)))
        page.goto('http://salary.test/me')
        button = page.locator('#meRefresh')
        button.wait_for()
        assert 'повторить' in button.inner_text().lower()
        assert '07:42' in page.inner_text('#meSnapTs')
        assert '1500' in ''.join(page.inner_text('#meMoney').split())
        assert 'Авторизация iiko' in page.inner_text('#meSnapNotice')
        check_notice(page, page.locator('#meSnapNotice'))
        activate(page, button)
        page.wait_for_function("document.getElementById('meRefresh').textContent === 'обновить'")
        assert 'Авторизация' not in page.inner_text('#meSnapNotice')
        assert len(updates) == 1 and updates[0]['written'] and not errors


def test_salary_through_session_and_staff_mcp(system):
    from core.mcp.spec import allowed_in_mode
    from core.mcp.tools import staff
    from tests.test_mcp_bridge import Env

    system.auth = False
    with Env() as env:
        env.app.register_blueprint(employee.employee_bp)
        env.app.register_blueprint(salary.salary_bp)
        url = '/api/salary/export-gsheet'
        assert env.app.test_client().post(url, json=_manual()).status_code == 401
        for user in (env.owner, env.bob):
            client = env.app.test_client()
            with client.session_transaction() as session:
                session['user_id'] = user['id']
            assert client.post(url, json=_manual()).status_code == 503
        tools = {tool.name: tool for tool in staff.TOOLS}
        publish = tools['staff_salary_export_gsheet']
        sync = tools['staff_salary_sync_gsheet']
        assert not any(allowed_in_mode(t, 'read') for t in (publish, sync))
        result = env.run(publish, _manual(), connector='staff')
        assert result.http_status == 503, result.text_value
        assert env.run(sync, {}, connector='staff').http_status == 200
        assert system.writes == []
        system.auth = True
        result = env.run(publish, _manual(), connector='staff')
        assert result.http_status == 200, result.text_value
        assert len(system.writes) == 1


def test_salary_browser_to_sheet_then_stale_hours(system, monkeypatch, tmp_path):
    """В браузере считаем из тех же маршрутов, которые потом перепроверит сервер."""
    from tests.first_cycle_browser import browser_context
    from core import scope, storage_paths
    from tests import test_salary_batch as batch

    monkeypatch.setattr(scope.periods.msk_time, 'business_today', lambda: date(2026, 12, 15))
    monkeypatch.setattr(scope, '_current_user_id', lambda: 7)
    scope.init_scope(system.app)
    from routes.pages import salary_page
    monkeypatch.setattr(salary_scheduler, '_started', False)
    system.app.add_url_rule('/salary', 'salary', salary_page)
    system.shifts = [dict(SHIFT, payOrders=100)]
    system.hours[0]['total_hours'] = 5

    def olap(url, **kwargs):
        group = kwargs['json']['groupByRowFields']
        row = {'AuthUser': 'Тест', 'UniqOrderId.OrdersCount': 1, 'DishDiscountSumInt': 100,
               'ProductCostBase.ProductCost': 10, 'ProductCostBase.MarkUp': 9, 'DiscountSum': 0}
        if 'DishGroup.TopParent' in group:
            row['DishGroup.TopParent'] = 'ЕДА'
        elif 'DiscountSum' not in kwargs['json']['aggregateFields']:
            return SimpleNamespace(status_code=200, json=lambda: {'data': []})
        return SimpleNamespace(status_code=200, json=lambda: {'data': [row]})

    monkeypatch.setattr(requests, 'post', olap)
    monkeypatch.setattr(batch, 'TITLE', batch.auto_sheet_title('2026-12'))
    api = batch.Sheets()
    monkeypatch.setattr(salary, 'export_to_gsheet', salary_gsheet.export_to_gsheet)
    monkeypatch.setattr(salary_gsheet, 'sync_to_master', system.sync_master)
    monkeypatch.setattr(salary_gsheet, '_service', lambda: api)
    monkeypatch.setattr(storage_paths, 'get_data_path', lambda name: str(tmp_path / name))
    monkeypatch.setenv('SALARY_SHEET_ID', 'demo')
    monkeypatch.delenv('SALARY_GSHEET_WRITES_ENABLED', raising=False)
    exports, errors = [], []

    def handle(route):
        url = urlsplit(route.request.url)
        if url.netloc != 'salary.test':
            return route.abort()
        if url.path == '/api/schedule/hours-by-role':
            return route.fulfill(json={'employees': system.hours})
        if url.path == '/api/schedule/roles':
            return route.fulfill(json=extensions.shifts_mgr.get_roles())
        if url.path in ('/api/bonus-calculate', '/api/kpi-calculate', '/api/salary/export-gsheet'):
            response = system.client.post(url.path, json=route.request.post_data_json)
            if url.path == '/api/salary/export-gsheet':
                exports.append((response.status_code, response.get_json()))
            return route.fulfill(status=response.status_code, json=response.get_json())
        if url.path.startswith('/api/'):
            return route.fulfill(json={'months': {}, 'status': 'connected'})
        with system.client.get(url.path) as response:
            route.fulfill(status=response.status_code, body=response.data, content_type=response.content_type)

    with browser_context(1280, salary=True) as context:
        page = context.new_page()
        page.route('**/*', handle)
        page.add_init_script("window.open = url => { window.openedSheet = url; }")
        page.on('pageerror', lambda exc: errors.append(str(exc)))
        page.goto('http://salary.test/salary')
        page.wait_for_selector('#results.active, #salary-retry:visible')
        assert page.is_visible('#results'), page.inner_text('#salary-source-message')
        assert 'Ночная выгрузка отключена' in page.inner_text('#salary-sync-info')
        button = page.locator('#export-gsheet-btn')
        with page.expect_response('**/api/salary/export-gsheet'):
            button.click()
        assert exports[0][0] == 200, exports
        assert exports[0][1]['tab'] == batch.TITLE
        page.wait_for_function('!!window.openedSheet')
        assert len(api.calls) == 1 and api.clears == 0 and api.tabs[0] == api.manual
        assert api.tabs[1]['developerMetadata']
        system.hours[0].update(total_hours=6, total_pay=1800)
        system.hours[0]['roles'][0].update(hours=6, pay=1800)
        button.click()
        page.wait_for_selector('#salary-retry')
        assert exports[-1][0] == 409 and button.is_disabled()
        assert 'изменились' in page.inner_text('#salary-source-message')
        assert len(api.calls) == 1 and not errors

        monkeypatch.setenv('SALARY_GSHEET_WRITES_ENABLED', '0')
        page.reload()
        page.wait_for_selector('#results.active')
        assert 'приостановлена' in page.inner_text('#salary-sync-info')
        assert button.is_disabled() and page.locator('[data-export="export-gsheet-btn"]').is_disabled()
        assert page.locator('#export-btn').is_enabled()
        assert len(api.calls) == 1 and not errors
