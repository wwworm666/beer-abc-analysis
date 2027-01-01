"""Пользовательские сценарии конструктора на локальной копии и вымышленных чеках."""
import io
import sys
from pathlib import Path

from openpyxl import load_workbook

sys.path.insert(0, str(Path(__file__).parent))
import test_explorer_browser as harness

from core import olap_saved_reports

# Используем те же фикстуры Flask и Playwright, что и у исходных сценариев.
browser, site = harness.browser, harness.site
CONFIG, PERIOD = harness.CONFIG, harness.PERIOD

GROUP, STORE, DISH, DAY = 'DishGroup.TopParent', 'Store.Name', 'DishName', 'OpenDate.Typed'
MONEY, CHECKS = CONFIG['measures']
FOOD = dict(CONFIG, rows=[GROUP, DISH])
CUBE = dict(CONFIG, rows=[STORE, DAY], columns=[GROUP, DISH])


def filters(site):
    return {f['field']: f['values'] for f in site.reports[-1]['filters']}


def totals(page):
    return page.evaluate('__explorer.state.result.tree.t')


def test_only_food_from_table_preserves_bar_and_period_and_undo(site):
    p = site.visit(site.saved(FOOD))
    assert totals(p) == [2150, 5]
    p.evaluate("KStrip.setBar('ligovskiy')")
    site.ready()
    before = filters(site)
    assert before[STORE] == ['Лиговский'] and totals(p) == [1600, 4]
    first = len(site.reports)
    row = p.locator('tbody tr[data-level="1"]').filter(has_text='ЕДА')
    row.locator('.ex-tog').click()
    assert not p.get_by_role('button', name='Фильтр по значению Гренки').is_visible()
    assert len(site.reports) == first and totals(p) == [1600, 4]
    row.locator('[data-only]').click()
    site.ready()
    assert len(site.reports) == first + 1 and totals(p) == [300, 1]
    assert filters(site) == {**before, GROUP: ['ЕДА']}
    assert site.reports[-1]['date_from'] == PERIOD['from'] and site.reports[-1]['date_to'] == PERIOD['to']
    assert p.locator('#exActiveFilter').is_visible()
    assert p.locator('tbody tr').count() == 1
    site.click('#exUndo')
    site.ready()
    assert filters(site) == before and totals(p) == [1600, 4]
    p.keyboard.press('Control+Shift+z')
    site.ready()
    assert totals(p) == [300, 1] and filters(site)[GROUP] == ['ЕДА']
    site.click('#exActiveFilter')
    site.ready()
    assert totals(p) == [1600, 4] and filters(site) == before


def test_only_from_rows_field_multiple_and_empty_group(site):
    p = site.visit(site.saved(FOOD))
    site.click(f'.ex-chip[data-zone=rows][data-id="{GROUP}"] [data-act=filter]')
    site.click('[data-pick-only][aria-label="Только ЕДА"]')
    site.ready()
    assert totals(p) == [600, 2] and filters(site)[GROUP] == ['ЕДА']
    site.click('tbody [data-member]')
    site.click('[data-member-action=edit]')
    p.locator('.ex-value').filter(has_text='Напитки Розлив').locator('input').check()
    site.click('[data-apply]')
    site.ready()
    assert set(filters(site)[GROUP]) == {'ЕДА', 'Напитки Розлив'}
    p.locator('tbody [data-member]').filter(has_text='ЕДА').click()
    site.click('[data-member-action=exclude]')
    site.ready()
    assert filters(site)[GROUP] == ['Напитки Розлив'] and totals(p) == [1250, 3]
    assert next(f for f in site.reports[-1]['filters'] if f['field'] == GROUP)['op'] == 'in'
    site.click('#exUndo')
    site.ready()
    assert set(filters(site)[GROUP]) == {'ЕДА', 'Напитки Розлив'}
    site.click('#exActiveFilter')
    site.ready()
    p.locator('tbody [data-member]').filter(has_text='(пусто)').click()
    site.click('[data-member-action=only]')
    site.ready()
    assert filters(site)[GROUP] == [None] and totals(p) == [50, 1]


def test_exclude_from_column_and_context_menu(site):
    p = site.visit(site.saved(CUBE))
    p.locator('thead [data-column-member]').filter(has_text='ЕДА').click()
    site.click('[data-member-action=exclude]')
    site.ready()
    assert totals(p) == [1550, 5] and filters(site)[GROUP] == ['ЕДА']
    assert next(f for f in site.reports[-1]['filters'] if f['field'] == GROUP)['op'] == 'not_in'
    p.locator('tbody tr[data-level="1"] td[data-drill]').first.click(button='right')
    assert p.locator('[data-member-action=only]').is_visible()
    p.keyboard.press('Escape')
    assert not p.locator('#exPop').is_visible()
    site.click('#exFilters')
    p.locator('.ex-filter-line').filter(has_text='ЕДА').locator('[data-clear-filter]').click()
    site.ready()
    assert totals(p) == [2150, 5]


def test_paused_result_stays_readable_but_never_exports_or_opens_old_details(site):
    p = site.visit(site.saved(FOOD))
    first = len(site.reports)
    site.click('#exPause')
    site.click('.ex-chip[data-zone=measures] [data-act=remove]')
    site.ready()
    assert p.locator('#exGridWrap').is_visible() and p.locator('#exStale').is_visible()
    assert 'Гренки' in p.locator('#exGridWrap').inner_text() and not p.locator('#exMsg').is_visible()
    assert p.locator('#exExcelBtn').is_disabled() and p.locator('table.ex-grid').evaluate('t => t.inert')
    assert len(site.reports) == first
    site.click('#exUndo')
    site.ready()
    assert len(site.reports) == first and totals(p) == [2150, 5] and not p.locator('#exStale').is_visible()
    site.click('#exRedo')
    site.click('#exApply')
    site.ready()
    assert len(site.reports) == first + 1 and totals(p) == [5]
    assert p.locator('#exExcelBtn').is_enabled() and not p.locator('#exStale').is_visible()
    assert p.evaluate('__explorer.state.paused')


def test_view_does_not_query_iiko_and_roundtrips_with_xlsx_and_drill(site):
    p = site.visit(site.saved(CUBE))
    first = len(site.reports)
    key = p.evaluate('__explorer.state.result.meta.snapshot_id')
    p.locator('#exRowsLevel').select_option('1')
    p.locator('#exColsLevel').select_option('1')
    site.click('[data-metric="1"]')
    assert p.locator('tbody tr').count() == 2 and p.locator('tbody tr').first.locator('td.ex-num').count() == 5
    assert p.locator('tfoot td.ex-num').last.inner_text() == '5'
    p.locator('thead [data-col-toggle][aria-label="Развернуть ЕДА"]').click()
    assert p.locator('tbody tr').first.locator('td.ex-num').count() == 6
    raw = p.evaluate("__explorer.state.result.columns.findIndex(k=>k.length===2 && k[1]==='Гренки')")
    assert raw >= 0 and len(site.reports) == first
    site.click(f'tbody td[data-drill="{raw}"]')
    site.click('[data-check]')
    p.locator('.ex-check-row').first.wait_for()
    assert 'Гренки' in p.locator('.ex-checks').inner_text()
    site.click('#exModal [data-close]')
    site.click('th[data-col="-1"][data-m="1"]')
    # Два дополнительных запроса — список чеков и содержимое выбранного чека.
    assert len(site.reports) == first + 2
    assert all(request['format'] == 'flat' for request in site.reports[first:])
    with p.expect_download() as download:
        site.click('#exExcelBtn')
    book = load_workbook(io.BytesIO(download.value.path().read_bytes()), read_only=True)
    try:
        table = list(book['Отчёт'].values)
        assert len(table) == 5 and len(table[0]) == 8
        assert 'ЕДА · Гренки' in table[0] and 'Напитки Розлив · IPA 0,5' not in table[0]
        assert table[-1][-1] == 5 and table[2][0] == 'Лиговский'
        assert len(next(book['Данные'].values)) == 6
    finally:
        book.close()
    assert site.exports[-1]['snapshot_id'] == key
    view = site.exports[-1]['view']
    assert view['visible_measures'] == [CHECKS] and view['row_depth'] == view['column_depth'] == 1
    assert view['column_expanded'] == [{'path': ['ЕДА'], 'open': True}]
    assert view['sort']['measure'] == CHECKS and view['sort']['column'] is None
    site.click('#exSaveBtn')
    site.click('[data-ok]')
    p.locator('#exModal').wait_for(state='hidden')
    p.reload()
    p.locator('#exGridWrap tbody tr').first.wait_for()
    assert p.evaluate('__explorer.currentConfig().view') == view
    assert p.locator('tbody tr').first.locator('td.ex-num').count() == 6


def test_find_in_collapsed_branches_and_resize_without_requests(site):
    p = site.visit(site.saved(CUBE))
    count = len(site.reports)
    site.click('#exCollapse')
    p.keyboard.press('/')
    p.keyboard.type('2026')
    p.locator('#exGridWrap tr.is-found').wait_for()
    assert p.locator('#exFindCount').inner_text() == '1/3'
    p.keyboard.press('Enter')
    assert p.locator('#exFindCount').inner_text() == '2/3'
    p.keyboard.press('Escape')
    assert not p.locator('tr.is-found').count()
    handle = p.locator('.ex-resize')
    width = p.locator('th.ex-rh').bounding_box()['width']
    handle.press('ArrowRight')
    assert p.locator('th.ex-rh').bounding_box()['width'] > width
    site.click('#exMetricEdit')
    p.locator('[data-show="0"]').uncheck()
    site.click('[data-choose]')
    assert p.locator('[data-metric="1"]').get_attribute('aria-pressed') == 'true'
    site.click('[data-metric="all"]')
    assert p.locator('tfoot td.ex-num').last.inner_text() == '5'
    assert len(site.reports) == count and totals(p) == [2150, 5]
    site.click('#exEditorToggle')
    assert not p.locator('#exEditor').is_visible()
    site.click('#exEditorToggle')
    assert p.locator('#exFieldSearch').is_visible()


def test_library_search_pins_and_recent_do_not_mix_ids(site, monkeypatch):
    from routes import explorer
    monkeypatch.setattr(explorer, 'current_user', lambda: {'id': 524, 'login': 'tester'})
    p = site.visit(site.saved(FOOD))
    second = olap_saved_reports.save_report('Обед по чекам', CUBE, 'Тест')
    site.click('#exOpenBtn')
    p.locator('[data-find-report]').fill('чеКАМ ОБЕД')
    p.locator('[data-open]:visible').first.wait_for()
    assert p.locator('[data-open]:visible').count() == 1
    site.click('.ex-saved-row:visible .ex-star')
    p.locator('[data-find-report]').clear()
    site.click('[data-list-mode=pinned]')
    assert p.locator('[data-open]:visible').count() == 1
    site.click('[data-open]:visible')
    p.wait_for_function('id => __explorer.state.saved.id === id', arg=second['id'])
    site.ready()
    assert p.locator('#exUndo').is_disabled()
    site.click('#exOpenBtn')
    site.click('[data-list-mode=recent]')
    p.locator('[data-open]:visible').first.wait_for()
    assert p.locator('[data-open]:visible').get_attribute('data-open') == second['id']
    data = p.evaluate("localStorage.getItem('explorer.library.v1.524')")
    assert second['id'] in data and second['name'] not in data and MONEY not in data


def test_wide_cube_visible_headers_values_and_search_across_both_windows(site):
    from olap_fake_iiko import FACTS, FakeSession

    from core import olap_client
    # 300 позиций × 7 дней × (5 баров + итог) × 4 показателя, с пропусками.
    facts = []
    for i in range(300):
        for day in range(7):
            facts.append(dict(FACTS[0], **{
                DAY: f'2026-09-{21 + day}', DISH: f'Позиция {i:03d}', GROUP: 'ЕДА' if i < 150 else 'Напитки',
                STORE: f'Бар {i % 5}', MONEY: i * 10 + day + 1, 'UniqOrderId.Id': f'id-{i}-{day}',
                'DishAmountInt': i + 1, 'DishSumInt': i * 10 + day + 2,
            }))
    olap_client.set_session_factory(lambda: FakeSession(facts))
    p = site.page
    p.set_viewport_size({'width': 1366, 'height': 768})
    p = site.visit(site.saved(dict(FOOD, columns=[DAY, STORE],
                                   period=dict(PERIOD, to='2026-09-27'),
                                   measures=[MONEY, CHECKS, 'DishAmountInt', 'DishSumInt'])))
    calls = len(site.reports)
    assert '8 из 172' in p.locator('#exResultT').inner_text()
    assert p.locator('#exEditor').is_visible()
    assert p.locator('tbody tr[data-keys]').first.bounding_box()['y'] < 310
    assert p.locator('#exGridWrap').evaluate('e => e.scrollWidth <= e.clientWidth+1')
    p.locator('#exColsLevel').select_option('2')
    site.click('[data-metric="all"]')
    assert p.locator('table.is-windowed').is_visible() and p.locator('td.ex-num').count() < 5000
    assert '172 столбца' in p.locator('#exResultT').inner_text()
    last = p.evaluate("__explorer.state.result.columns.findIndex(k=>k[0]==='2026-09-27' && k[1]==='Бар 4')")
    assert last > 32
    p.locator('#exJump').select_option(str(last))
    p.locator('#exFind').fill('Позиция 299')
    row = p.locator('tr.is-found')
    cell = row.locator(f'td[data-col="{last}"][data-m="0"]')
    cell.wait_for()
    assert ''.join(cell.inner_text().split()) == '2997,00'
    cell.hover()
    assert 'Позиция 299' in p.locator('#exCellPath').inner_text()
    assert '27.09.2026 › Бар 4' in p.locator('#exCellPath').inner_text()
    head = p.locator(f'th[data-col="{last}"][data-m="0"]')
    assert abs(head.bounding_box()['x'] - cell.bounding_box()['x']) < 1
    assert p.locator('tfoot td.ex-num').last.inner_text().strip() != '—'
    site.click('#exDensity')
    assert p.locator('#exGridWrap').evaluate('e => e.scrollHeight < 8100')
    p.set_viewport_size({'width': 390, 'height': 844})
    assert p.evaluate('document.body.scrollWidth <= window.innerWidth')
    assert not p.locator('#exEditor').is_visible()
    assert len(site.reports) == calls
    assert totals(p)[1] == 2100


def test_reorder_measure_keeps_sort_by_id_and_switching_to_list_omits_view_axes(site):
    p = site.visit(site.saved(FOOD))
    site.click('th[data-m="1"]')
    site.click(f'.ex-chip[data-id="{CHECKS}"] [data-act="left"]')
    site.ready()
    assert p.evaluate('__explorer.state.sort.m') == 0
    assert p.evaluate('__explorer.currentConfig().view.sort.measure') == CHECKS
    site.click('.ex-chip[data-zone=measures] [data-act=remove]')
    site.click('.ex-chip[data-zone=measures] [data-act=remove]')
    site.click('#exListOnly')
    site.ready()
    view = p.evaluate('__explorer.currentConfig().view')
    assert view['shares'] == 'none' and view['sort'] is None
    assert not {'row_depth', 'column_depth', 'column_expanded', 'visible_measures'}.intersection(view)
    assert p.locator('.ex-list-grid').is_visible() and not p.locator('#exMetricBar').is_visible()


def test_presets_find_by_name_preserves_original_indices_and_flags(site):
    items = [
        {'id': 'test-1', 'name': 'Продажи по барам', 'supported': True,
         'status': 'full', 'report_type': 'SALES', 'config': FOOD},
        {'id': 'test-2', 'name': 'Продажи по чекам', 'supported': True,
         'status': 'full', 'report_type': 'SALES', 'config': CUBE},
        {'id': 'test-3', 'name': 'Тест недоступного', 'supported': False, 'status': 'unavailable',
         'report_type': 'SALES', 'notes': ['Проверьте поля'], 'config': FOOD}
    ]
    site.overrides['/api/explorer/presets'] = lambda route: route.fulfill(json={'presets': items})
    p = site.visit(site.saved(CONFIG))
    site.click('#exOpenBtn')
    site.click('[data-tab=iiko]')
    p.locator('[data-find-report]').fill('недоступного')
    p.locator('[data-preset]:visible').first.wait_for()
    assert p.locator('[data-preset]:visible').is_disabled()
    p.locator('[data-find-report]').fill('чекам')
    assert p.locator('[data-preset]:visible').get_attribute('data-preset') == '1'
    site.click('[data-preset]:visible')
    site.ready()
    assert site.reports[-1]['columns'] == CUBE['columns']


def test_quick_release_and_shortcuts_never_undo_typing(site):
    p = site.visit(site.saved(FOOD))
    p.locator('tbody tr[data-level="1"]').filter(has_text='ЕДА').locator('[data-only]').click()
    site.ready()
    assert totals(p) == [600, 2]
    p.locator('#exFieldSearch').focus()
    p.keyboard.type('keyword')
    p.keyboard.press('Control+z')
    site.ready()
    assert totals(p) == [600, 2] and p.locator('#exUndo').is_enabled()
    site.click('[data-release]')
    site.ready()
    assert totals(p) == [2150, 5] and GROUP not in filters(site)
    p.keyboard.press('Control+z')
    site.ready()
    assert totals(p) == [600, 2] and filters(site)[GROUP] == ['ЕДА']


def test_title_for_hidden_sort_and_axis_move_preserves_other_filters(site):
    p = site.visit(site.saved(CUBE))
    site.click('th[data-col="-1"][data-m="1"]')
    site.click('[data-metric="0"]')
    assert CHECKS == p.evaluate('__explorer.currentConfig().view.sort.measure')
    assert p.locator('#exHiddenSort').is_visible()
    site.click('#exHiddenSort')
    assert p.evaluate('__explorer.state.sort') is None
    before = filters(site)
    site.click('[data-add=rows]')
    p.locator('#exFieldSearch').fill(MONEY)
    assert not p.locator(f'#exFieldList [data-id="{MONEY}"]').count()
    p.locator('#exFieldSearch').fill(DISH)
    site.click(f'#exFieldList [data-id="{DISH}"]')
    site.ready()
    assert filters(site) == before
    assert site.reports[-1]['columns'] == [GROUP] and site.reports[-1]['rows'] == [STORE, DAY, DISH]
    assert p.locator('#exEditor').is_visible()
    assert not p.locator('#exColsLevel').is_visible()


def test_mobile_keeps_explicitly_open_editor_and_uses_group_menu(site):
    p = site.page
    p.set_viewport_size({'width': 390, 'height': 844})
    p = site.visit(site.saved(FOOD))
    assert not p.locator('#exEditor').is_visible()
    site.click('#exEditorToggle')
    site.click(f'.ex-chip[data-id="{GROUP}"] [data-act="filter"]')
    site.click('[data-pick-only][aria-label="Только ЕДА"]')
    site.ready()
    assert p.locator('#exEditor').is_visible() and totals(p) == [600, 2]
    site.click('#exEditorToggle')
    site.click('[data-member]')
    site.click('[data-member-action=clear]')
    site.ready()
    assert totals(p) == [2150, 5] and p.evaluate('document.body.scrollWidth <= window.innerWidth')
