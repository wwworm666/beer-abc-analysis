"""Регрессии по сверке с iikoOffice. Факты и суммы в примерах искусственные."""
import io
import sys
from datetime import date
from pathlib import Path

import pytest
from openpyxl import load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parent))
from olap_fake_iiko import FACTS, FakeSession  # noqa: E402

from core import olap_catalog as catalog  # noqa: E402
from core import olap_client, olap_constructor as olap, olap_export, olap_saved_reports  # noqa: E402

BASE = dict(report_type='SALES', rows=['Store.Name'], measures=['DishDiscountSumInt'],
            date_from='2026-09-21', date_to='2026-09-23')
NON_ADDITIVE = ('DishAmountInt', 'PayableAmountInt', 'ProductCostBase.ProductCost',
                'ProductCostBase.Profit', 'ItemSaleEventDiscountType.DiscountAmount',
                'IncentiveSumBase.Sum', 'Sum.ResignedSum')


@pytest.fixture(autouse=True)
def fake(monkeypatch):
    for reset in (olap_client.clear_cache, catalog.reset_cache, olap.reset_presets_cache):
        reset()
    FakeSession.log.clear()
    monkeypatch.setattr(catalog, '_save_disk', lambda *_: None)
    olap_client.set_session_factory(FakeSession)
    yield
    olap_client.set_session_factory(None)
    olap_client.clear_cache()
    catalog.reset_cache()
    olap.reset_presets_cache()


def workbook(**overrides):
    data, _ = olap_export.export_report(dict(BASE, **overrides))
    return load_workbook(io.BytesIO(data), read_only=True)


def column(name, kind='MONEY', dimension=False):
    return dict(name=name, type=kind, groupingAllowed=dimension,
                aggregationAllowed=not dimension, filteringAllowed=dimension)


def controlled(monkeypatch, fields, answer):
    def get_catalog(rt):
        return catalog.Catalog(rt, catalog.normalize(fields, rt), 'live', 'test')
    monkeypatch.setattr(olap, 'get_catalog', get_catalog)
    monkeypatch.setattr(olap, 'fetch_olap', lambda bodies: [answer(body) for body in bodies])


@pytest.mark.parametrize('fid', NON_ADDITIVE)
def test_overlapping_sales_and_signed_accounts_use_iiko_for_all_outputs(monkeypatch, fid):
    expected = 70 if fid == 'Sum.ResignedSum' else 100
    def answer(body):
        assert body['buildSummary'] == 'true'
        return {'data': [{'A': 'one', fid: 100}, {'A': 'two', fid: 30}],
                'summary': [[{}, {fid: expected}]]}
    controlled(monkeypatch, {fid: column(fid), 'A': column('A', 'STRING', True)}, answer)
    args = dict(rows=['A'], measures=[fid],
                report_type='TRANSACTIONS' if fid == 'Sum.ResignedSum' else 'SALES')
    assert olap.run_report(dict(BASE, format='pivot', **args))['tree']['t'] == [expected]
    assert olap.run_report(dict(BASE, **args))['totals'] == {fid: expected}
    book = workbook(**args)
    assert list(book['Отчёт'].values)[-1] == ('Итого', expected)
    book.close()


def test_nearest_column_subtotals_and_row_groups_from_single_snapshot():
    args = dict(BASE, rows=['Store.Name', 'OpenDate.Typed'],
                columns=['DishGroup.TopParent', 'DishName'], measures=['UniqOrderId', 'DishDiscountSumInt'])
    pivot = olap.run_report(dict(args, format='pivot'))
    assert not pivot['warnings']
    assert len([e for e in FakeSession.log if e[0] == 'POST']) == 1
    assert pivot['tree']['t'] == [5, 2150]
    group = pivot['columns'].index(['ЕДА'])
    child = pivot['columns'].index(['ЕДА', 'Гренки'])
    assert pivot['column_parents'][child] == group
    assert pivot['column_parents'][group] == -1
    assert pivot['tree']['c'][group] == [2, 600]
    lig = next(n for n in pivot['tree']['ch'] if n['k'] == 'Лиговский')
    assert lig['c'][group] == [1, 300] and lig['t'] == [4, 1600]
    assert lig['ch'][0]['c'][group] == [1, 300]
    assert lig['ch'][1]['c'][group] is None
    cols_only = olap.run_report(dict(args, rows=[], format='pivot'))
    assert cols_only['tree']['c'][group] == [2, 600] and cols_only['tree']['t'] == [5, 2150]
    just_sum = olap.run_report(dict(args, measures=['DishDiscountSumInt'], format='pivot'))
    assert just_sum['tree']['t'] == [2150] and just_sum['tree']['c'][group] == [600]


def test_iiko_percentages_keep_original_axes_order_and_native_precision(monkeypatch):
    percent = 'PercentOfSummary.ByCol'
    def answer(body):
        assert body['groupByRowFields'] == ['A', 'B'] and body['groupByColFields'] == ['C']
        assert body['aggregateFields'] == ['DishAmountInt', percent]
        def amounts(n, p):
            return {'DishAmountInt': n, percent: p}
        return {'data': [dict(A='x', B='y', C=None, **amounts(2, 0.6667))],
                'summary': [[{}, amounts(10, 1)], [{'C': None}, amounts(10, None)],
                            [{'A': 'x', 'C': None}, amounts(3, 0.3)],
                            [{'A': 'x'}, amounts(3, 0.3)],
                            [{'A': 'x', 'B': 'y'}, amounts(2, 0.6667)]]}
    fields = {k: column(k, 'STRING', True) for k in ('A', 'B', 'C')}
    controlled(monkeypatch, dict(fields, DishAmountInt=column('Qty'), **{percent: column('%', 'PERCENT')}), answer)
    args = dict(rows=['A', 'B'], columns=['C'], measures=['DishAmountInt', percent])
    result = olap.run_report(dict(BASE, format='pivot', **args))
    assert not result['warnings'] and result['columns'] == [[None]]
    assert result['tree']['ch'][0]['ch'][0]['c'][0] == [2, 0.6667]
    assert olap.run_report(dict(BASE, **args))['rows'][0][-1] == 0.6667
    book = workbook(**args)
    assert list(book['Отчёт'].values)[3][3] == 0.6667
    book.close()


def test_missing_server_totals_do_not_become_sums_in_excel(monkeypatch):
    controlled(monkeypatch, {'A': column('a', 'STRING', True), 'DishAmountInt': column('Блюда')},
               lambda _: {'data': [{'A': 1, 'DishAmountInt': 8}], 'summary': [[{}, {}]]})
    args = dict(rows=['A'], measures=['DishAmountInt'])
    assert olap.run_report(dict(BASE, **args))['totals']['DishAmountInt'] is None
    book = workbook(**args)
    assert list(book['Отчёт'].values)[-1] == ('Итого', '—')
    assert any('Блюда' in row[1] for row in book['Параметры'].values if row and row[0] == 'Предупреждение')
    book.close()


def test_extra_wide_excel_keeps_all_data(monkeypatch):
    measures = ['m' + str(i) for i in range(12)]
    fields = {key: column(key) for key in measures}
    fields.update({key: column(key, 'STRING', True) for key in ('A', 'B')})
    controlled(monkeypatch, fields, lambda _: {
        'data': [dict(A='a', B=str(i), **dict.fromkeys(measures, i)) for i in range(1550)]})
    book = workbook(rows=['A'], columns=['B'], measures=measures)
    assert '16 384' in next(book['Отчёт'].values)[0]
    assert len(list(book['Данные'].values)) == 1551
    assert any('18613' in row[1] for row in book['Параметры'].values if row and row[0] == 'Лист «Отчёт»')
    book.close()


def test_measures_parents_and_totals_count_towards_limit():
    cat = catalog.get_catalog('SALES')
    spec = olap.parse_spec(dict(BASE, rows=['Store.Name', 'DishName'], columns=['DishGroup.TopParent'],
                                measures=['DishDiscountSumInt', 'UniqOrderId']), cat)
    answer = FakeSession().post_olap(olap.olap_body(spec, spec.dims, True))
    with pytest.raises(olap.ConstructorError) as err:
        olap.build_pivot(spec, cat, {'main': answer}, max_cells=40)
    assert err.value.code == 'too_many_cells'


@pytest.mark.parametrize('option', ['limit', 'sort', 'order', 'having'])
def test_flat_options_never_silently_disappear_from_pivot_or_xlsx(option):
    for execute in (olap.run_report, olap_export.export_report):
        with pytest.raises(olap.ConstructorError) as err:
            execute(dict(BASE, format='pivot', **{option: 42}))
        assert err.value.code == 'flat_options'
    assert not FakeSession.log


@pytest.mark.parametrize('period_type,expected', [('CURRENT_YEAR', 'this_year'), ('CURRENT_MONTH', 'this_month'),
                                                  ('LAST_WEEK', 'last_week'), ('LAST_MONTH', 'last_month')])
def test_business_day_alias_keeps_dynamic_period_through_new_year(period_type, expected):
    config = olap.convert_preset({'reportType': 'SALES', 'groupByRowFields': ['Store.Name'],
                                  'aggregateFields': ['DishDiscountSumInt'],
                                  'filters': {'SessionID.OperDay': {'filterType': 'DateRange',
                                                                   'periodType': period_type,
                                                                   'from': '2022-05-01', 'to': '2022-06-01'}}})['config']
    assert config['period'] == {'preset': expected} and not config['filters']
    assert olap.resolve_period(expected, date(2027, 1, 1))[0] == {
        'last_month': date(2026, 12, 1), 'last_week': date(2026, 12, 21),
        'this_month': date(2027, 1, 1), 'this_year': date(2027, 1, 1)}[expected]


def test_strict_dates_custom_bounds_and_milliseconds():
    custom = {'from': '2026-09-01T00:00:00.000', 'to': '2026-09-10', 'includeLow': False, 'includeHigh': False}
    assert olap._preset_period(custom) == ({'from': '2026-09-02', 'to': '2026-09-09'}, None)
    for end in ('2026-09-02', '2026-08-31', '2026-09-30T06:00:00'):
        period, note = olap._preset_period(dict(custom, to=end))
        assert not period and note
    def normalized(high):
        flt = {'field': 'OpenTime', 'op': 'date_range', 'from': '2026-09-21', 'to': high}
        config = olap_saved_reports.validate_config(dict(BASE, filters=[flt]))
        return olap.parse_spec(dict(BASE, **config), catalog.get_catalog('SALES')).filters[0].high
    assert normalized('2026-09-21T23:59:59.999') == '2026-09-21T23:59:59.999'
    assert normalized('2026-09-21T23:59:12.2') == '2026-09-21T23:59:12.200'
    assert normalized('2026-09-21T23:59') == '2026-09-21T23:59:59.999'
    for suffix in ('Z', '+03:00', 'garbage', '.0001'):
        with pytest.raises(olap.ConstructorError):
            normalized('2026-09-21T23:59:59' + suffix)


@pytest.mark.parametrize('changes', [
    {'rows': ['Store.Name', 'Store.Name']}, {'columns': ['Store.Name']}, {'columns': 'not a list'},
    {'filters': [{'field': 'DishName', 'op': 'in', 'values': []}]},
    {'filters': [{'field': 'DishName', 'op': 'in', 'values': [None] * 501}]},
    {'filters': [{'field': 'DishName', 'op': 'in', 'values': ['a']}] * 2},
    {'filters': [{'field': 'OrderNum', 'op': 'range', 'from': 2, 'to': 1}]},
    {'filters': [{'field': 'OrderNum', 'op': 'range', 'from': 2, 'to': 2, 'include_low': False}]},
    {'measures': ['PercentOfSummary.ByRow']}, {'list_only': True}, {'include_deleted': 1},
])
def test_save_and_report_reject_same_invalid_layout_without_network(changes):
    payload = dict(BASE, **changes)
    with pytest.raises(olap.ConstructorError):
        olap_saved_reports.validate_config(payload)
    assert not FakeSession.log
    with pytest.raises(olap.ConstructorError):
        olap.run_report(payload)
    assert not [item for item in FakeSession.log if item[0] == 'POST']


def test_list_of_combinations_with_eight_column_dimensions_and_excel():
    fields = ['DishName', 'Store.Name', 'OpenDate.Typed', 'DishGroup.TopParent',
              'OrderNum', 'OrderDeleted', 'AuthUser', 'DeletedWithWriteoff']
    args = dict(rows=[], columns=fields, list_only=True, measures=[])
    saved = olap_saved_reports.validate_config(dict(BASE, **args))
    assert saved['list_only'] and saved['columns'] == fields
    result = olap.run_report(dict(BASE, **args, format='pivot'))
    assert len(result['list_rows']) == 6 and len(result['list_rows'][0]) == 8
    assert not result.get('tree') and result['list_only']
    body = next(item[1] for item in FakeSession.log if item[0] == 'POST')
    assert body['aggregateFields'] == [] and body['buildSummary'] == 'false'
    assert body['groupByRowFields'] == [] and body['groupByColFields'] == fields
    flat = olap.run_report(dict(BASE, **args, sort='DishName'))
    assert flat['returned'] == 6 and flat['totals'] == {}
    book = workbook(**args, view={'sort': {'type': 'list', 'dir': -1, 'field': 'DishName'}})
    rows = list(book['Отчёт'].values)
    assert len(rows) == 7 and len(rows[0]) == 8 and rows[-1][0] != 'Итого'
    book.close()


def test_saved_view_matches_shares_collapsed_paths_and_sort_order_in_excel():
    view = {'shares': 'col', 'default_open': False,
            'expanded': [{'path': ['Лиговский'], 'open': True}],
            'sort': {'type': 'measure', 'measure': 'DishDiscountSumInt', 'column': None, 'dir': -1}}
    args = dict(rows=['Store.Name', 'DishGroup.TopParent'], view=view)
    assert olap_saved_reports.validate_config(dict(BASE, **args))['view'] == view
    book = workbook(**args)
    values = list(book['Отчёт'].values)
    assert values[1][0] == 'Лиговский' and values[1][2] == pytest.approx(1600 / 2150)
    assert values[2][1] == 'Напитки Розлив' and values[2][2] == pytest.approx(1250 / 1600)
    assert values[-2][0] == 'Варшавская' and len(values) == 7
    assert sum(row[-1] for row in list(book['Данные'].values)[1:]) == 2150
    book.close()


def test_share_in_row_uses_parent_column_and_zero_denominator_is_missing():
    args = dict(rows=['Store.Name'], columns=['DishGroup.TopParent', 'DishName'], view={'shares': 'row'})
    book = workbook(**args)
    values = list(book['Отчёт'].values)
    labels = values[0]
    group = labels.index('Напитки Розлив · Итого')
    ipa = labels.index('Напитки Розлив · IPA 0,5')
    row = next(r for r in values if r[0] == 'Лиговский')
    assert row[ipa] == pytest.approx(800 / 1250) and row[group] == pytest.approx(1250 / 1600)
    book.close()
    zero = [dict(FACTS[0], DishDiscountSumInt=0)]
    olap_client.set_session_factory(lambda: FakeSession(zero))
    olap_client.clear_cache()
    book = workbook(**args)
    assert list(book['Отчёт'].values)[2][1] == '—'
    book.close()


def test_default_delivery_explicit_override_and_refresh():
    facts = [dict(FACTS[0], **{'Delivery.IsDelivery': 'DELIVERY_ORDER'}),
             dict(FACTS[1], **{'Delivery.IsDelivery': 'ORDER_WITHOUT_DELIVERY'})]
    olap_client.set_session_factory(lambda: FakeSession(facts))
    args = dict(BASE, report_type='DELIVERIES')
    assert olap.run_report(args)['totals']['DishDiscountSumInt'] == 400
    assert olap.run_report(dict(args, include_non_delivery=True))['totals']['DishDiscountSumInt'] == 700
    explicit = [{'field': 'Delivery.IsDelivery', 'op': 'in', 'values': ['ORDER_WITHOUT_DELIVERY']}]
    assert olap.run_report(dict(args, filters=explicit))['totals']['DishDiscountSumInt'] == 300
    facts[0]['DishDiscountSumInt'] = 999
    assert olap.run_report(args)['totals']['DishDiscountSumInt'] == 400
    assert olap.run_report(dict(args, refresh=True))['totals']['DishDiscountSumInt'] == 999
    assert olap.run_report(args)['totals']['DishDiscountSumInt'] == 999


def test_original_delivery_is_locked_to_known_exact_preset_without_dates():
    identifier = '00aabbcc-aabb-0044-9900-a01122334455'
    source = {'id': identifier, 'name': 'Оценка', 'reportType': 'DELIVERIES',
              'groupByRowFields': ['Store.Name'], 'aggregateFields': ['DishDiscountSumInt'],
              'filters': {'Delivery.HasMark': {'filterType': 'IncludeValues', 'values': ['YES']}}}
    calls = []

    class Original(FakeSession):
        def get_json(self, path, params=None):
            if path.endswith('/presets'):
                return [source]
            if path.endswith('/byPresetId/' + identifier):
                calls.append(params)
                return {'data': [{'Store.Name': 'Бар', 'DishDiscountSumInt': 18}],
                        'summary': [[{}, {'DishDiscountSumInt': 18}]]}
            return super().get_json(path, params)

        def post_olap(self, body):
            raise AssertionError('Вместо оригинала ушёл изменённый отчёт')

    olap_client.set_session_factory(Original)
    preset = olap.iiko_presets()['presets'][0]
    assert not preset['supported'] and preset['native_available']
    assert preset['config']['filters'][0]['field'] == 'Delivery.HasMark'
    request = dict(BASE, **preset['config'], source_preset=identifier)
    result = olap.run_report(dict(request, format='pivot'))
    assert result['tree']['t'] == [18] and result['meta']['requests'][0]['method'] == 'GET'
    assert olap.run_report(request)['rows'] == [['Бар', 18]]
    book = workbook(**request)
    assert list(book['Отчёт'].values)[-1] == ('Итого', 18)
    book.close()
    assert len(calls) == 3 and calls[0]['dateTo'] == '2026-09-24T00:00:00'
    for changes in ({'filters': []}, {'measures': ['UniqOrderId']}, {'report_type': 'TRANSACTIONS'},
                    {'source_preset': 'abc'}, {'source_preset': '00aabbcc-aabb-0044-9900-a01122334466'}):
        with pytest.raises(olap.ConstructorError):
            olap.run_report(dict(request, **changes))
    source['filters']['OpenDate.Typed'] = {'filterType': 'DateRange', 'periodType': 'LAST_MONTH'}
    with pytest.raises(olap.ConstructorError):
        olap.run_report(request)
    with pytest.raises(olap.ConstructorError):
        olap_saved_reports.validate_config(request)
    assert len(calls) == 3


def test_saved_visibility_authorization_and_shared_copies(tmp_path):
    path = tmp_path / 'reports.json'
    olap_saved_reports.set_path(str(path))
    try:
        private = olap_saved_reports.save_report('Личный', BASE, 'Автор', user_id=51, visibility='private')
        shared = olap_saved_reports.save_report('Общий', BASE, 'Автор', user_id=51)
        assert private['can_edit'] and private['visibility'] == 'private' and 'owner_id' not in private
        assert shared['can_edit'] and shared['visibility'] == 'shared'
        assert len(olap_saved_reports.list_reports(user_id=51)) == 2
        assert olap_saved_reports.get_report(private['id'], user_id=52) is None
        visible = olap_saved_reports.list_reports(user_id=52)
        assert len(visible) == 1 and not visible[0]['can_edit'] and 'owner_id' not in visible[0]
        for record, status in ((private, 404), (shared, 403)):
            with pytest.raises(olap.ConstructorError) as err:
                olap_saved_reports.save_report('Подмена', BASE, 'Автор', record['id'], user_id=52)
            assert err.value.status == status
            with pytest.raises(olap.ConstructorError) as err:
                olap_saved_reports.delete_report(record['id'], user_id=52)
            assert err.value.status == status
        personal_copy = olap_saved_reports.save_report('Копия', shared['config'], 'Читатель',
                                                       user_id=52, visibility='private')
        assert personal_copy['id'] != shared['id']
        assert olap_saved_reports.get_report(personal_copy['id'], user_id=51) is None
        updated = olap_saved_reports.save_report('Личный 2', BASE, 'Автор', private['id'], user_id=51)
        assert updated['visibility'] == 'private'
        olap_saved_reports.delete_report(private['id'], user_id=51)
        assert olap_saved_reports.list_reports(user_id=51)[0]['name'] == 'Общий'
        assert len(olap_saved_reports.list_reports(user_id=52)) == 2
    finally:
        olap_saved_reports.set_path(None)


def test_user_id_from_session_only(tmp_path, monkeypatch):
    from routes import explorer
    import test_olap_constructor as fixture
    client = fixture._client()
    olap_saved_reports.set_path(str(tmp_path / 'reports.json'))
    try:
        user = {'id': 8, 'login': 'reader'}
        monkeypatch.setattr(explorer, 'current_user', lambda: user)
        res = client.post('/api/explorer/saved', json={
            'name': 'Мой', 'config': BASE, 'visibility': 'private', 'owner_id': 9})
        assert res.status_code == 200 and res.get_json()['report']['can_edit']
        assert len(client.get('/api/explorer/saved').get_json()['reports']) == 1
        user['id'] = 9
        assert not client.get('/api/explorer/saved').get_json()['reports']
        report_id = res.get_json()['report']['id']
        assert client.delete('/api/explorer/saved/' + report_id).status_code == 404
    finally:
        olap_saved_reports.set_path(None)


def test_equal_display_names_keep_each_column_group_contiguous():
    custom = [dict(FACTS[i], DishName=child, **{'Store.Name': name})
              for i, (name, child) in enumerate([('Бар 01', 'А'), ('бар 1', 'Б'), ('Бар 01', 'В')])]
    olap_client.set_session_factory(lambda: FakeSession(custom))
    pivot = olap.run_report(dict(BASE, format='pivot', rows=[], columns=['Store.Name', 'DishName']))
    assert pivot['columns'] == [['Бар 01', 'А'], ['Бар 01', 'В'], ['Бар 01'], ['бар 1', 'Б'], ['бар 1']]
    assert pivot['column_parents'] == [2, 2, -1, 4, -1]
    assert pivot['tree']['t'] == [1100]


def test_long_filter_in_excel_preserves_complete_request():
    import json
    values = ['=Блюдо' + str(i) + 'ю' * 95 for i in range(500)]
    book = workbook(filters=[{'field': 'DishName', 'op': 'in', 'values': values}])
    parts = [row[1] for row in book['Параметры'].values if row and row[0] and
             row[0].startswith('POST /v2/reports/olap')]
    assert len(parts) > 1
    assert json.loads(''.join(parts))['filters']['DishName']['values'] == values
    book.close()


def test_old_delivery_config_keeps_its_scope_without_rewriting_history(tmp_path):
    import json
    path = tmp_path / 'reports.json'
    olap_saved_reports.set_path(str(path))
    try:
        config = dict(BASE, report_type='DELIVERIES')
        old = {'id': '000000000001', 'config': config, 'name': 'Архив'}
        path.write_text(json.dumps({'version': 1, 'reports': [old]}), encoding='utf-8')
        original = path.read_bytes()
        restored = olap_saved_reports.get_report(old['id'])
        assert restored['config']['include_non_delivery'] is True
        assert path.read_bytes() == original
        fresh = olap_saved_reports.save_report('Новый', config, 'Иван', user_id=1)
        assert not olap_saved_reports.get_report(fresh['id'])['config']['include_non_delivery']
        assert olap_saved_reports.get_report(old['id'])['config']['include_non_delivery']
    finally:
        olap_saved_reports.set_path(None)


def test_save_and_excel_mcp_share_the_same_view_schema():
    from core.mcp import schema_check
    from core.mcp.tools import analytics
    tools = {t.name: t.input_schema for t in analytics.TOOLS}
    for sort in (None, {'type': 'measure', 'measure': 'DishDiscountSumInt', 'dir': 1, 'column': None},
                 {'type': 'measure', 'measure': 'DishDiscountSumInt', 'dir': -1, 'column': ['Суп']}):
        view = {'bar_field': 'auto', 'shares': 'col', 'sort': sort, 'default_open': True,
                'expanded': [{'path': ['Лиговский'], 'open': False}]}
        request = dict(BASE, rows=['Store.Name', 'OpenDate.Typed'], columns=['DishName'], view=view)
        saved = {'name': 'Личный', 'visibility': 'private', 'config': olap_saved_reports.validate_config(request)}
        assert not schema_check.check(tools['analytics_explorer_saved_save'], saved)
        assert not schema_check.check(tools['analytics_explorer_export'], request)
        assert schema_check.check(tools['analytics_explorer_report'], request)


def test_excel_checks_the_rendered_snapshot_and_refreshes_a_stale_worker(monkeypatch):
    state = {'amount': 100, 'cached': False}
    calls = []

    def data(bodies, refresh=False):
        calls.append(refresh)
        return [{'data': [{'Store.Name': 'Бар', 'DishDiscountSumInt': 100 if refresh else state['amount']}],
                 'cached': state['cached'] and not refresh}]

    monkeypatch.setattr(olap, 'fetch_olap', data)
    snapshot = olap.run_report(dict(BASE, format='pivot'))['meta']['snapshot_id']
    assert len(snapshot) == 64
    state.update(amount=50, cached=True)
    book = workbook(snapshot_id=snapshot, view={'shares': 'col'})
    assert list(book['Данные'].values)[1][-1] == 100
    assert list(book['Отчёт'].values)[1][-1] == 1
    assert calls == [False, False, True]
    book.close()
    state.update(amount=120, cached=False)
    with pytest.raises(olap.ConstructorError) as err:
        workbook(snapshot_id=snapshot)
    assert err.value.code == 'snapshot_changed' and err.value.status == 409
    with pytest.raises(olap.ConstructorError):
        workbook(snapshot_id='invalid')
    assert calls == [False, False, True, False]


def test_snapshot_is_optional_for_direct_export_and_specific_to_the_period():
    import test_olap_constructor as fixture
    client = fixture._client()
    response = client.post('/api/explorer/report', json=dict(BASE, format='pivot'))
    snapshot = response.get_json()['meta']['snapshot_id']
    payload = dict(BASE, snapshot_id=snapshot)
    assert client.post('/api/explorer/export', json=payload).status_code == 200
    assert client.post('/api/explorer/report', json=payload).status_code == 400
    res = client.post('/api/explorer/export', json=dict(payload, date_from='2026-09-20'))
    assert res.status_code == 409 and res.get_json()['code'] == 'snapshot_changed'
    assert client.post('/api/explorer/export', json=BASE).status_code == 200


@pytest.mark.parametrize('column_id', ['Account.Name', 'Department'])
def test_only_explicit_turnover_copy_can_run_for_a_cashflow_report(column_id):
    source = {'reportType': 'TRANSACTIONS', 'groupByRowFields': ['CashFlowCategory.Type'] +
              ['CashFlowCategory.HierarchyLevel' + str(i) for i in range(1, 4)],
              'groupByColFields': [column_id],
              'aggregateFields': ['StartBalance.Money', 'Sum.Incoming', 'Sum.Outgoing', 'FinalBalance.Money'],
              'filters': {'Account.IsCashFlowAccount': {'filterType': 'IncludeValues', 'values': ['YES']}}}
    preset = olap.convert_preset(source)
    cat = catalog.get_catalog('TRANSACTIONS')
    olap._check_preset(preset, cat)
    assert preset['status'] == 'unavailable' and not preset['supported']
    assert preset['config']['measures'] == source['aggregateFields']
    assert 'native_available' not in preset
    copy = preset['turnover_config']
    assert copy['rows'] == source['groupByRowFields'] and copy['columns'] == [column_id]
    assert copy['filters'] == preset['config']['filters']
    assert copy['measures'] == ['Sum.Incoming', 'Sum.Outgoing']
    with pytest.raises(olap.ConstructorError) as err:
        olap.parse_spec(dict(BASE, **preset['config']), cat)
    assert err.value.code == 'blocked_field'
    olap.parse_spec(dict(BASE, **copy), cat)
    broken = olap.convert_preset(dict(source, groupByRowFields=['Missing']))
    olap._check_preset(broken, cat)
    assert 'turnover_config' not in broken


@pytest.mark.parametrize('flt', [
    {'filterType': 'Range', 'from': 10, 'to': 20, 'includeHigh': 'false'},
    {'filterType': 'IncludeValues', 'values': 'a'},
])
def test_bad_original_filter_never_runs_as_a_compatible_preset(flt):
    preset = olap.convert_preset({'reportType': 'SALES', 'groupByRowFields': ['Store.Name'],
                                  'aggregateFields': ['DishDiscountSumInt'], 'filters': {'OrderNum': flt}})
    olap._check_preset(preset, catalog.get_catalog('SALES'))
    assert not preset['supported'] and preset['notes'] and not preset.get('native_available')


def test_explorer_page_and_session_specific_responses_are_never_cached(tmp_path, monkeypatch):
    from routes import explorer
    import test_olap_constructor as fixture
    client = fixture._client()
    monkeypatch.setattr(explorer, 'current_user', lambda: {'id': 42, 'login': 'reader'})
    olap_saved_reports.set_path(str(tmp_path / 'reports.json'))
    try:
        for response in (client.get('/explorer'), client.get('/api/explorer/saved'),
                         client.post('/api/explorer/report', json=BASE),
                         client.post('/api/explorer/export', json=BASE)):
            assert response.status_code == 200
            assert response.cache_control.no_store and response.cache_control.private
            assert 'Cookie' in response.vary
    finally:
        olap_saved_reports.set_path(None)
