"""Один исходный куб для страницы и Excel. Никаких внешних запросов."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import test_olap_parity as parity

from core import olap_constructor as olap
from core import olap_saved_reports as saved
from core import olap_view

BASE, fake, workbook = parity.BASE, parity.fake, parity.workbook

MONEY, CHECKS = 'DishDiscountSumInt', 'UniqOrderId'
ROWS = ['Store.Name', 'OpenDate.Typed']
COLS = ['DishGroup.TopParent', 'DishName']
CONFIG = dict(BASE, rows=ROWS, columns=COLS, measures=[CHECKS, MONEY])
VIEW = {'row_depth': 1, 'column_depth': 1, 'visible_measures': [MONEY],
        'expanded': [{'path': ['Лиговский'], 'open': True}],
        'column_expanded': [{'path': ['Напитки Розлив'], 'open': True}],
        'sort': {'type': 'measure', 'measure': MONEY, 'column': ['ЕДА'], 'dir': -1}}


def test_projected_xlsx_shares_keep_original_parents_and_source():
    view = dict(VIEW, shares='row')
    assert saved.validate_config(dict(CONFIG, view=view))['view'] == view
    cube = olap.run_report(dict(CONFIG, format='pivot'))
    visible, measures = olap_view.visible_indices(cube, view)
    assert measures == [1]
    shown = [cube['columns'][i] for i in visible]
    assert ['ЕДА'] in shown and ['ЕДА', 'Гренки'] not in shown
    assert ['Напитки Розлив', 'IPA 0,5'] in shown and ['Напитки Розлив'] in shown
    assert [None] in shown and [None, 'Сбор'] not in shown
    book = workbook(**CONFIG, view=view, snapshot_id=cube['meta']['snapshot_id'])
    try:
        table = list(book['Отчёт'].values)
        headers = table[0]
        assert len(headers) == len(ROWS) + len(visible) + 1
        assert 'ЕДА · Гренки' not in headers and 'ЕДА · Итого' in headers
        assert len(table) == 7  # две шапки, два бара, два дня одного бара, общий итог
        lig = next(row for row in table if row[0] == 'Лиговский' and not row[1])
        assert lig[headers.index('Напитки Розлив · IPA 0,5')] == pytest.approx(800 / 1250)
        assert lig[headers.index('ЕДА · Итого')] == pytest.approx(300 / 1600)
        data = list(book['Данные'].values)
        assert sum(row[-1] for row in data[1:]) == 2150
        assert len(data[0]) == len(ROWS + COLS) + 2
    finally:
        book.close()


def test_never_sum_child_checks_and_do_not_hide_missing_subtotals():
    book = workbook(**CONFIG, view={'column_depth': 1, 'row_depth': 1, 'visible_measures': [CHECKS]})
    try:
        table = list(book['Отчёт'].values)
        assert len(table) == 5
        assert table[-1][-1] == 5 and table[-1][table[0].index('ЕДА · Итого')] == 2
        assert sum(table[-1][2:-1]) > table[-1][-1]
    finally:
        book.close()
    cube = olap.run_report(dict(CONFIG, format='pivot'))
    cube['columns'] = [['a', 1], ['a', 2], ['b', 1], ['b']]
    assert olap_view.visible_indices(cube, {'column_depth': 1}) == ([0, 1, 3], [0, 1])
    assert olap_view.visible_indices(cube, {}) == ([0, 1, 2, 3], [0, 1])


@pytest.mark.parametrize('bad', [
    {'row_depth': True}, {'column_depth': 0}, {'row_depth': '2'}, {'column_depth': 3},
    {'visible_measures': []}, {'visible_measures': MONEY}, {'visible_measures': [CHECKS, CHECKS]},
    {'visible_measures': ['DishName']}, {'visible_measures': [[MONEY]]},
    {'column_expanded': [{'path': ['a', 'b'], 'open': False}]},
    {'column_expanded': [{'path': [], 'open': False}]},
    {'column_expanded': [{'path': ['a'], 'open': 1}]},
    {'column_expanded': [{'path': [{}], 'open': True}]},
    {'expanded': [{'path': [float('nan')], 'open': False}]},
])
def test_bad_view_rejected_before_save_or_export(bad):
    with pytest.raises(olap.ConstructorError):
        saved.validate_config(dict(CONFIG, view=bad))
    with pytest.raises(olap.ConstructorError):
        workbook(**CONFIG, view=bad)


def test_list_cannot_hide_metrics_or_fold_groups():
    for view in ({'row_depth': 1}, {'column_depth': 1}, {'visible_measures': [MONEY]},
                 {'column_expanded': [{'path': ['ЕДА'], 'open': False}]}):
        with pytest.raises(olap.ConstructorError):
            olap_view.validate_view(view, ROWS, COLS, [])


def test_schema_keeps_view_away_from_report_request():
    from core.mcp import schema_check
    from core.mcp.tools import analytics
    tools = {t.name: t.input_schema for t in analytics.TOOLS}
    request = dict(CONFIG, view=VIEW)
    save = {'name': 'Сводная', 'visibility': 'private', 'config': saved.validate_config(request)}
    assert not schema_check.check(tools['analytics_explorer_saved_save'], save)
    assert not schema_check.check(tools['analytics_explorer_export'], request)
    assert schema_check.check(tools['analytics_explorer_report'], request)
