"""Сортировка таблиц «Маркетинга» (static/js/guests/sort.js) — в настоящем браузере.

Self-runnable: `py -3 tests/test_guests_sort_browser.py` (совместимо с pytest).

2026-12-23, владелец: «на странице маркетинг везде нужно добавить возможность сортировки, на
любой вкладке». Правила (docs/guests.md, «Сортировка таблиц») проверяет и Node-тест
tests/test_marketing_runtime.mjs, но без DOM: здесь — то, что видно только в браузере.
- таблица, вставленная в пейн строкой (innerHTML, как рисуют виды), подключается сама
  (MutationObserver), стрелка колонки исходного порядка стоит сразу;
- клик: первый — по типу колонки, второй — обратно, третий — исходный порядок; строки
  переставляются целиком, «Итого» и закреплённая строка — внизу, пустое значение — внизу;
- кнопка заголовка работает с клавиатуры (Enter и пробел), aria-sort и подсказка — по выбору;
- перерисовка вида (новая таблица с тем же data-sort-id) сохраняет выбор;
- режим data: модуль строки не трогает, а сообщает о клике виду.
Пропускается, если нет Playwright или Chromium.
"""

import importlib.util
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CHROMIUM = os.environ.get('STOCKS_TEST_CHROMIUM') or '/opt/pw-browsers/chromium'


def _browser_available():
    return importlib.util.find_spec('playwright') is not None and os.path.exists(CHROMIUM)


def _read(rel):
    with open(os.path.join(REPO, rel), encoding='utf-8') as fh:
        return fh.read()


# Таблица — как её пишут виды: заголовки GSort.th, значения GSort.v, особая строка и «Итого».
# Бары: «Лиговский» без ответа (прочерк), исходный порядок — по регистрациям (сервер).
# Аргумент evaluate — один: [id, mode].
TABLE_JS = """([id, mode]) => {
    const S = window.GSort;
    const rows = [['Большой', 12, 4.5], ['Варшавская', 30, 2.0], ['Лиговский', null, null],
                  ['Кременчугская', 12, 7.25], ['Марата', 3, 1.0]];
    let html = '<div class="gtable-wrap"><table class="gtable" data-sort-id="' + id + '"' +
        (mode ? ' data-sort-mode="' + mode + '"' : '') + ' data-sort-default="regs:desc"><thead><tr>' +
        S.th('Бар', 'text', { col: 'bar' }) + S.th('Регистраций', 'num', { col: 'regs' }) +
        S.th('Доля', 'num', { col: 'share' }) + '<th>Телефон</th></tr></thead><tbody>';
    rows.sort((a, b) => (b[1] || 0) - (a[1] || 0));
    for (const r of rows) {
        html += '<tr><td>' + r[0] + '</td><td class="num"' + S.v(r[1]) + '>' + (r[1] === null ? '—' : r[1]) +
            '</td><td class="num"' + S.v(r[2]) + '>' + (r[2] === null ? '—' : r[2]) + '</td><td>-</td></tr>';
    }
    html += '<tr data-sort-pin><td>Не купили — бар неизвестен</td><td class="num">9</td><td></td><td></td></tr>' +
        '<tr class="row-total"><td>Итого</td><td class="num">66</td><td></td><td></td></tr>' +
        '</tbody></table></div>';
    document.getElementById('pane').innerHTML = html;
}"""

STATE_JS = """() => {
    const t = document.querySelector('#pane table');
    const names = [...t.tBodies[0].rows].map((tr) => tr.cells[0].textContent);
    const heads = [...t.tHead.rows[0].cells].map((th) => [
        th.getAttribute('aria-sort'),
        th.querySelector('.gsort-ico') ? th.querySelector('.gsort-ico').textContent : null]);
    return { names, heads, ready: t.getAttribute('data-sort-ready') };
}"""

PAGE = ('<!doctype html><html><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<style>%s</style><script>%s</script></head>'
        '<body><div class="tab-panes"><div class="tab-pane" id="pane"></div></div></body></html>')

PIN = ['Не купили — бар неизвестен', 'Итого']


def _click(page, col):
    page.click('#pane th[data-sort-col="%s"] button.gsort' % col)


@pytest.mark.skipif(not _browser_available(), reason='Playwright или Chromium не установлены')
def test_sorting_in_browser():
    from playwright.sync_api import sync_playwright

    html = PAGE % (_read('static/guests/guests.css'), _read('static/js/guests/sort.js'))
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM, headless=True)
        try:
            page = browser.new_page(viewport={'width': 1280, 'height': 900})
            errors = []
            page.on('pageerror', lambda e: errors.append(str(e)))
            page.set_content(html)
            page.evaluate(TABLE_JS, ['t1', None])
            st = page.evaluate(STATE_JS)
            # Подключилась сама; исходный порядок — по регистрациям, стрелка у этой колонки.
            assert st['ready'] == '1'
            assert st['names'] == ['Варшавская', 'Большой', 'Кременчугская', 'Марата', 'Лиговский'] + PIN
            assert st['heads'][:3] == [['none', '↕'], ['descending', '↓'], ['none', '↕']]
            assert st['heads'][3] == [None, None], 'телефон сортируется'

            # Текст: от А до Я, потом от Я до А, потом исходный порядок. Особые строки — внизу.
            _click(page, 'bar')
            st = page.evaluate(STATE_JS)
            assert st['names'] == ['Большой', 'Варшавская', 'Кременчугская', 'Лиговский', 'Марата'] + PIN
            assert st['heads'][0] == ['ascending', '↑'] and st['heads'][1] == ['none', '↕']
            _click(page, 'bar')
            assert page.evaluate(STATE_JS)['names'][:5] == ['Марата', 'Лиговский', 'Кременчугская',
                                                           'Варшавская', 'Большой']
            _click(page, 'bar')
            st = page.evaluate(STATE_JS)
            assert st['names'][:5] == ['Варшавская', 'Большой', 'Кременчугская', 'Марата', 'Лиговский']
            assert st['heads'][1] == ['descending', '↓'], 'исходный порядок без стрелки'

            # Числа: сначала большие; прочерк — внизу в обе стороны; равные (12 и 12) — как были.
            _click(page, 'share')
            assert page.evaluate(STATE_JS)['names'][:5] == ['Кременчугская', 'Большой', 'Варшавская',
                                                           'Марата', 'Лиговский']
            _click(page, 'share')
            assert page.evaluate(STATE_JS)['names'][:5] == ['Марата', 'Варшавская', 'Большой',
                                                           'Кременчугская', 'Лиговский']
            # Колонка исходного порядка: первый клик — обратно, второй — исходный порядок.
            _click(page, 'regs')
            assert page.evaluate(STATE_JS)['names'][:5] == ['Варшавская', 'Большой', 'Кременчугская',
                                                           'Марата', 'Лиговский'], 'клик по колонке ' \
                'исходного порядка после другой колонки — сам исходный порядок'
            _click(page, 'regs')
            st = page.evaluate(STATE_JS)
            assert st['names'][:5] == ['Марата', 'Большой', 'Кременчугская', 'Варшавская', 'Лиговский']
            assert st['heads'][1] == ['ascending', '↑']
            title = page.get_attribute('#pane th[data-sort-col="regs"] button.gsort', 'title')
            assert title == 'Сейчас: сначала меньшие. Нажмите: исходный порядок', title

            # Клавиатура: Enter и пробел на кнопке заголовка.
            page.focus('#pane th[data-sort-col="bar"] button.gsort')
            page.keyboard.press('Enter')
            assert page.evaluate(STATE_JS)['names'][0] == 'Большой'
            page.keyboard.press(' ')
            assert page.evaluate(STATE_JS)['names'][0] == 'Марата'

            # Вид перерисовался (новая таблица с тем же id) — выбор держится.
            page.evaluate(TABLE_JS, ['t1', None])
            st = page.evaluate(STATE_JS)
            assert st['names'][0] == 'Марата' and st['heads'][0] == ['descending', '↓']
            # Другая таблица — свой выбор: исходный порядок.
            page.evaluate(TABLE_JS, ['t2', None])
            assert page.evaluate(STATE_JS)['names'][0] == 'Варшавская'

            # Режим data: строки не переставляются, вид получает выбор.
            page.evaluate(TABLE_JS, ['t3', 'data'])
            page.evaluate("""() => {
                window.got = [];
                GSort.bind(document.querySelector('#pane table'), (st) => window.got.push(st));
            }""")
            _click(page, 'bar')
            _click(page, 'bar')
            _click(page, 'bar')
            assert page.evaluate('window.got') == [{'col': 'bar', 'dir': 'asc'},
                                                  {'col': 'bar', 'dir': 'desc'}, None]
            assert page.evaluate(STATE_JS)['names'][0] == 'Варшавская', 'режим data — модуль переставил строки'
            assert not errors, errors
        finally:
            browser.close()


if __name__ == '__main__':
    sys.exit(pytest.main([__file__, '-q']))
