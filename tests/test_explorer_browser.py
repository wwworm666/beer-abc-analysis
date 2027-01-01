"""Сквозные проверки /explorer. Только Flask test_client и искусственные данные.

py -3 -m pytest -q tests/test_explorer_browser.py
"""
import io
import mimetypes
import os
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tests'))
sys.path.insert(0, str(ROOT))

import test_olap_constructor as fixture  # noqa: E402
from olap_fake_iiko import FACTS, FakeSession  # noqa: E402
from core import olap_catalog, olap_client, olap_saved_reports, scope  # noqa: E402

BASE_URL = 'http://explorer.test/explorer'
DATES = 'date_from=2026-09-21&date_to=2026-09-23'
PERIOD = {'from': '2026-09-21', 'to': '2026-09-23'}
CONFIG = dict(report_type='SALES', rows=['Store.Name', 'DishGroup.TopParent'],
              columns=[], measures=['DishDiscountSumInt', 'UniqOrderId'], period=PERIOD)
ORIGINAL_ID = '12345678-abcd-cdef-9988-776655443322'


@pytest.fixture(scope='module')
def browser():
    sync = pytest.importorskip('playwright.sync_api')
    with sync.sync_playwright() as pw:
        exe = os.environ.get('STOCKS_TEST_CHROMIUM')
        if not exe and Path('/opt/pw-browsers/chromium').is_file():
            exe = '/opt/pw-browsers/chromium'
        if not Path(exe or pw.chromium.executable_path).is_file():
            pytest.skip('Нет тестового Chromium')
        instance = pw.chromium.launch(headless=True, executable_path=exe)
        yield instance
        instance.close()


class LocalSession(FakeSession):
    def get_json(self, path, params=None):
        if path.endswith('/presets'):
            return [{'id': ORIGINAL_ID, 'name': 'Оценки', 'reportType': 'DELIVERIES',
                     'groupByRowFields': ['Store.Name'], 'groupByColFields': [],
                     'aggregateFields': ['DishDiscountSumInt'],
                     'filters': {'Delivery.HasMark': {'filterType': 'IncludeValues', 'values': ['YES']},
                                 'Delivery.IsDelivery': {'filterType': 'IncludeValues', 'values': ['DELIVERY_ORDER']}}}]
        if path.endswith('/byPresetId/' + ORIGINAL_ID):
            return {'data': [{'Store.Name': 'Бар', 'DishDiscountSumInt': 32}],
                    'summary': [[{}, {'DishDiscountSumInt': 32}]]}
        return super().get_json(path, params)


class LocalSite:
    def __init__(self, browser):
        self.client = fixture._client()
        self.page = browser.new_page(viewport={'width': 1400, 'height': 850}, locale='ru-RU',
                                     timezone_id='Europe/Moscow', reduced_motion='reduce',
                                     service_workers='block', accept_downloads=True)
        self.page.set_default_timeout(7000)
        self.page.route('**/*', self.route)
        self.errors = []
        self.page.on('pageerror', lambda e: self.errors.append(str(e)))
        self.events, self.reports, self.exports, self.overrides = [], [], [], {}

    def route(self, route):
        request = route.request
        url = urlparse(request.url)
        path = url.path
        if url.netloc != 'explorer.test':
            return route.abort()
        if path.startswith('/static/'):
            local = (ROOT / path[1:]).resolve()
            if not local.is_relative_to((ROOT / 'static').resolve()) or not local.is_file():
                return route.fulfill(status=404, body='')
            kind = {'.js': 'text/javascript', '.css': 'text/css'}.get(local.suffix)
            return route.fulfill(path=local, content_type=kind or mimetypes.guess_type(local)[0] or 'application/octet-stream')
        if not (path.startswith('/api/explorer/') or path == '/explorer'):
            return route.fulfill(json={})
        self.events.append(path)
        if path == '/api/explorer/report':
            self.reports.append(request.post_data_json)
        if path == '/api/explorer/export':
            self.exports.append(request.post_data_json)
        override = self.overrides.get(path)
        if override is not None:
            return override(route)
        response = self.client.open(path + ('?' + url.query if url.query else ''), method=request.method,
                                    json=request.post_data_json if request.method == 'POST' else None)
        return route.fulfill(status=response.status_code, content_type=response.content_type, body=response.data)

    def visit(self, search=DATES):
        self.page.goto(BASE_URL + '?' + search, wait_until='load')
        self.page.wait_for_function('() => window.__explorer && '
                                    '(__explorer.state.result || document.querySelector("#exMsg.is-error"))')
        self.ready()
        return self.page

    def saved(self, config):
        saved = olap_saved_reports.save_report('Пример', config, 'Тест')
        return 'report=' + saved['id']

    def ready(self):
        self.page.wait_for_function('() => !__explorer.state.building && !__explorer.state.buildTimer')

    def click(self, selector):
        self.page.locator(selector).first.click()


@pytest.fixture
def site(browser, tmp_path, monkeypatch):
    fixture._fresh()
    monkeypatch.setattr(olap_catalog, '_save_disk', lambda *_: None)
    monkeypatch.setattr(scope, '_current_user_id', lambda: 524)
    olap_saved_reports.set_path(str(tmp_path / 'reports.json'))
    facts = [dict(f, SessionNum=5, SessionID='s-' + f['Store.Name'],
                  CashRegisterName='Касса', OrderNum=int(f['UniqOrderId.Id'][1:])) for f in FACTS]
    olap_client.set_session_factory(lambda: LocalSession(facts))
    local = LocalSite(browser)
    try:
        yield local
    finally:
        local.page.close()
        olap_saved_reports.set_path(None)
        fixture.teardown_module(None)
    assert not local.errors


def test_period_priority_type_change_and_mobile(site):
    site.client.set_cookie('kultura_period', '524:2026-08-03_2026-08-05')
    query = site.saved(CONFIG)
    page = site.visit(query)
    assert site.reports[-1]['date_from'] == PERIOD['from']
    site.visit(query + '&date_from=2026-09-22&date_to=2026-09-22')
    assert site.reports[-1]['date_from'] == '2026-09-22'
    site.click('#exOpenBtn')
    site.click('[data-open]')
    site.ready()
    assert site.reports[-1]['date_from'] == PERIOD['from']
    site.click('#exTypeBtn')
    site.click('[data-type="TRANSACTIONS"]')
    site.click('[data-ok]')
    page.wait_for_function("() => __explorer.state.type === 'TRANSACTIONS'")
    assert 'report=' not in page.url
    page.reload()
    page.wait_for_function("() => __explorer.state.type === 'TRANSACTIONS'")
    page.set_viewport_size({'width': 390, 'height': 844})
    site.click('[data-add="rows"]')
    page.locator('#exFieldSearch').fill('Account.Name')
    site.click('#exFieldList [data-id="Account.Name"]')
    site.click('#exListOnly')
    site.ready()
    assert site.reports[-1]['list_only'] and site.reports[-1]['rows'] == ['Account.Name']
    assert page.evaluate('document.body.scrollWidth <= window.innerWidth')


def test_share_view_drilldown_and_excel(site):
    page = site.visit(site.saved(CONFIG))
    site.click('[data-share="col"]')
    assert '18,75%' in page.locator('#exGridWrap').inner_text()
    site.click('#exChart summary')
    page.locator('.ex-chart-row').first.wait_for()
    assert page.locator('.ex-chart-row').count() == 2
    site.click('#exGridWrap tbody tr.is-group [data-drill]')
    site.click('[data-check]')
    page.locator('.ex-check-row').first.wait_for()
    assert 'Гренки' in page.locator('.ex-checks').inner_text()
    site.click('#exModal [data-back]')
    site.click('#exModal [data-close]')
    site.click('th[data-m="0"]')
    site.click('#exCollapse')
    assert page.locator('#exGridWrap tbody tr').count() == 2
    with page.expect_download() as download:
        site.click('#exExcelBtn')
    book = load_workbook(io.BytesIO(download.value.path().read_bytes()), read_only=True)
    rows = list(book['Отчёт'].values)
    assert site.exports[-1]['snapshot_id'] == page.evaluate('__explorer.state.result.meta.snapshot_id')
    assert len(rows) == 4 and rows[1][0] == 'Лиговский' and rows[1][2] == pytest.approx(1600 / 2150)
    book.close()
    site.click('#exSaveBtn')
    site.click('[data-ok]')
    page.locator('#exModal').wait_for(state='hidden')
    page.reload()
    page.locator('#exGridWrap tbody tr').first.wait_for()
    assert page.locator('#exGridWrap tbody tr').count() == 2
    assert '74,42%' in page.locator('#exGridWrap tbody tr').first.inner_text()


def test_catalog_retry_and_late_report(site):
    site.overrides['/api/explorer/columns'] = lambda route: route.fulfill(status=502, json={'error': 'Нет каталога'})
    page = site.visit()
    assert page.locator('[data-retry]').is_visible()
    site.overrides.clear()
    site.click('[data-retry]')
    page.locator('#exGridWrap tfoot').wait_for()
    assert site.events.count('/api/explorer/columns') == 2 and len(site.reports) == 1
    pending = []
    site.overrides['/api/explorer/report'] = pending.append
    site.click('[data-zone=measures][data-index="1"] [data-act="remove"]')
    with page.expect_request('**/api/explorer/report'):
        site.click('#exRefresh')
    site.click('[data-zone=measures][data-index="0"] [data-act="remove"]')
    site.overrides.clear()
    assert pending
    site.route(pending[0])
    site.ready()
    assert not page.locator('#exResult').is_visible()
    assert 'Соберите отчёт' in page.locator('#exMsg').inner_text()


def test_original_partial_copy_and_catalog_rollback(site):
    page = site.visit()
    site.overrides['/api/explorer/columns'] = lambda route: route.fulfill(status=502, json={'error': 'Нет каталога'})
    site.click('#exOpenBtn')
    site.click('[data-tab="iiko"]')
    site.click('[data-preset]')
    page.locator('[data-retry]').wait_for()
    assert page.evaluate('__explorer.state.type') == 'SALES' and page.locator('#exResult').is_visible()
    site.overrides.clear()
    site.click('[data-retry]')
    page.wait_for_function("() => __explorer.state.type==='DELIVERIES'")
    assert len(site.reports) == 1
    assert 'Delivery.HasMark' in page.locator('#exMsg').inner_text()
    assert page.locator('.ex-chip[data-id="Delivery.HasMark"]').is_visible()
    site.click('#exOpenBtn')
    site.click('[data-tab="iiko"]')
    site.click('[data-original]')
    page.locator('#exGridWrap tfoot').wait_for()
    site.ready()
    assert site.reports[-1]['source_preset'] == ORIGINAL_ID
    assert '32,00' in page.locator('#exGridWrap').inner_text()
    assert page.locator('#exSaveBtn').is_disabled()
    site.click('#exCopyNative')
    site.click('.ex-chip[data-id="Delivery.HasMark"] [data-act="remove"]')
    assert len(site.reports) == 2
    site.click('[data-accept]')
    site.ready()
    assert 'source_preset' not in site.reports[-1] and len(site.reports) == 3


def test_search_beyond_2000_selection_limits_and_sessions(site):
    page = site.visit()
    site.click('#exSessions')
    page.locator('[data-key]').first.wait_for()
    assert 'смена № 5' in page.locator('[data-list]').inner_text()
    site.click('[data-key]')
    site.click('[data-apply]')
    site.click('#exRefresh')
    site.ready()
    assert site.reports[-1]['filters'][-1]['field'] == 'SessionID'
    assert site.reports[-1]['filters'][-1]['values'][0].startswith('s-')

    def values(route):
        q = parse_qs(urlparse(route.request.url).query).get('q', [''])[0]
        matches = [dict(value='item' + str(i), label='item' + str(i)) for i in range(2001) if q in 'item' + str(i)]
        return route.fulfill(json={'values': matches[:2000], 'total': len(matches),
                                   'truncated': len(matches) > 2000, 'has_empty': False})

    site.overrides['/api/explorer/values'] = values
    page.locator('#exFieldSearch').fill('DishName')
    site.click('#exFieldList [data-id="DishName"]')
    site.click('#exPop [data-add="filters"]')
    page.locator('[data-key]').first.wait_for()
    site.click('[data-all]')
    assert '500' in page.locator('[data-limit]').inner_text() and page.locator('[data-apply]').is_disabled()
    site.click('[data-key]')
    page.locator('[data-q]').fill('item2000')
    page.locator('[data-list]').get_by_text('item2000', exact=True).wait_for()
    site.click('[data-key]')
    site.click('[data-apply]')
    site.click('#exRefresh')
    site.ready()
    assert site.reports[-1]['filters'][-1]['values'] == ['item0', 'item2000']


def test_bar_on_profit_and_max_filters(site):
    page = site.visit(site.saved(dict(CONFIG, report_type='TRANSACTIONS', rows=['Account.Type', 'Account.Name'],
                                      columns=['Store'], measures=['Sum.ResignedSum'])))
    page.evaluate("KStrip.setBar('ligovskiy')")
    site.ready()
    assert site.reports[-1]['filters'][-1]['field'] == 'Store'
    page.locator('#exBarField').select_option('Account.Name')
    site.ready()
    assert site.reports[-1]['filters'][-1]['field'] == 'Account.Name'
    page.evaluate("KStrip.setBar('')")
    site.ready()
    fields = olap_catalog.get_catalog('SALES').fields
    filters = [{'field': f.id, 'op': 'in', 'values': ['a']} for f in fields
               if f.filter_op == 'values' and f.id != 'Store.Name'][:30]
    site.visit(site.saved(dict(CONFIG, filters=filters, include_deleted=True)))
    count = len(site.reports)
    page.evaluate("KStrip.setBar('ligovskiy')")
    site.ready()
    assert len(site.reports) == count and '30 фильтров' in page.locator('#exMsgBody').inner_text()


def test_saved_dynamic_period_refresh_during_pause_and_manual_dates(site):
    page = site.visit(site.saved(dict(CONFIG, period={'preset': 'this_month'})))
    assert site.reports[-1]['period'] == 'this_month' and 'date_to' not in site.reports[-1]
    assert page.evaluate('__explorer.currentConfig().period') == {'preset': 'this_month'}
    assert 'date_from=' not in page.url
    page.reload()
    page.wait_for_function('() => __explorer.state.result !== null && !__explorer.state.building')
    assert site.reports[-1]['period'] == 'this_month'
    page.evaluate("KStrip.setBar('ligovskiy')")
    site.ready()
    assert site.reports[-1]['period'] == 'this_month'
    site.click('#exPause')
    count = len(site.reports)
    page.evaluate("KStrip.setPeriod(KPeriod.fromBounds(KPeriod.fromISO('2026-09-21'), "
                  "KPeriod.fromISO('2026-09-23')))")
    site.ready()
    assert len(site.reports) == count
    assert page.evaluate('__explorer.state.result') is None
    site.click('#exRefresh')
    site.ready()
    assert site.reports[-1]['refresh'] and site.reports[-1]['date_to'] == '2026-09-23'
    assert 'period' not in site.reports[-1]
    site.click('#exPause')
    site.ready()
    assert len(site.reports) == count + 1 and not page.evaluate('__explorer.state.paused')


def test_column_groups_on_mobile_and_private_save(site, monkeypatch):
    from routes import explorer
    monkeypatch.setattr(explorer, 'current_user', lambda: {'id': 524, 'login': 'tester'})
    page = site.visit(site.saved(dict(CONFIG, rows=['OpenDate.Typed'],
                                      columns=['Store.Name', 'DishGroup.TopParent'],
                                      measures=['DishDiscountSumInt'])))
    page.set_viewport_size({'width': 390, 'height': 844})
    site.click('[data-share="row"]')
    table = page.locator('#exGridWrap')
    assert table.locator('thead tr').count() == 3
    assert '72,73%' in table.locator('tbody tr').first.inner_text()
    assert '74,42%' in table.locator('tfoot').inner_text()
    assert page.evaluate('document.body.scrollWidth <= window.innerWidth')
    with page.expect_download() as download:
        site.click('#exExcelBtn')
    book = load_workbook(io.BytesIO(download.value.path().read_bytes()), read_only=True)
    rows = list(book['Отчёт'].values)
    assert rows[2][5] == pytest.approx(800 / 1100)
    assert rows[-1][-2] == pytest.approx(1600 / 2150)
    book.close()
    site.click('#exSaveBtn')
    assert page.evaluate("document.elementFromPoint(90, 100).closest('#exModalBack, #exModal') !== null")
    page.locator('input[data-private]').check()
    page.locator('input[data-name]').fill('Личный вид')
    site.click('[data-ok]')
    page.locator('#exModal').wait_for(state='hidden')
    assert page.evaluate("document.activeElement.id === 'exSaveBtn'")
    assert not page.evaluate("localStorage.getItem('explorer.draft.v1.524')")
    assert olap_saved_reports.list_reports(user_id=524)[0]['visibility'] == 'private'
    assert not olap_saved_reports.list_reports(user_id=525)


def test_no_loss_of_seconds_after_reopening_filter(site):
    flt = {'field': 'OpenTime', 'op': 'date_range', 'from': '2026-09-21T00:00:00.010',
           'to': '2026-09-23T00:00:00.000', 'include_high': True}
    page = site.visit(site.saved(dict(CONFIG, filters=[flt])))
    site.click('.ex-chip[data-id="OpenTime"] .ex-chip-t')
    page.locator('input[data-il]').uncheck()
    site.click('[data-apply]')
    site.ready()
    assert site.reports[-1]['filters'][0] == dict(flt, include_low=False)


def test_list_sort_uses_the_same_order_for_mixed_scripts_in_xlsx(site):
    page = site.visit(site.saved(dict(CONFIG, rows=['DishName'], measures=[], list_only=True)))
    site.click('[data-list-field="DishName"]')
    site.click('[data-list-field="DishName"]')
    screen = page.locator('#exGridWrap tbody td').all_inner_texts()
    assert screen == ['Сбор', 'Гренки', 'Stout 0,5', 'IPA 0,5', 'Bottle']
    with page.expect_download() as download:
        site.click('#exExcelBtn')
    book = load_workbook(io.BytesIO(download.value.path().read_bytes()), read_only=True)
    assert [row[0] for row in list(book['Отчёт'].values)[1:]] == screen
    book.close()


def test_save_is_not_repeated_by_double_click(site):
    page = site.visit()
    site.click('#exSaveBtn')
    page.locator('input[data-name]').fill('Один отчёт')
    with page.expect_response('**/api/explorer/saved'):
        page.locator('#exModal [data-ok]').evaluate('(button) => { button.click(); button.click(); }')
    page.locator('#exModal').wait_for(state='hidden')
    assert len(olap_saved_reports.list_reports()) == 1
    assert site.events.count('/api/explorer/saved') == 1


def test_selecting_turnovers_is_explicit_and_never_asks_for_balances(site):
    from core import olap_constructor as olap
    preset = olap.convert_preset({
        'name': 'Движение денег', 'reportType': 'TRANSACTIONS',
        'groupByRowFields': ['CashFlowCategory.Type'], 'groupByColFields': ['Account.Name'],
        'aggregateFields': ['StartBalance.Money', 'Sum.Incoming', 'Sum.Outgoing', 'FinalBalance.Money'],
        'filters': {'Account.IsCashFlowAccount': {'filterType': 'IncludeValues', 'values': ['YES']}}})
    olap._check_preset(preset, olap_catalog.get_catalog('TRANSACTIONS'))
    site.overrides['/api/explorer/presets'] = lambda route: route.fulfill(json={'presets': [preset]})
    page = site.visit()
    count = len(site.reports)
    site.click('#exOpenBtn')
    site.click('[data-tab="iiko"]')
    page.locator('[data-turnover]').wait_for()
    assert page.locator('[data-preset]').is_disabled()
    assert len(site.reports) == count
    site.click('[data-turnover]')
    page.wait_for_function("() => __explorer.state.type === 'TRANSACTIONS'")
    site.ready()
    assert site.reports[-1]['measures'] == ['Sum.Incoming', 'Sum.Outgoing']
    assert site.reports[-1]['filters'] == preset['config']['filters']
    assert 'без остатков' in page.locator('#exContext').inner_text()
