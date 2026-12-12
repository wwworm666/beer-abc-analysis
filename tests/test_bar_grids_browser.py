"""Сетки «по бару» строятся по числу баров таблицы, а не под четыре бара — в настоящем браузере.

Self-runnable: `py -3 tests/test_bar_grids_browser.py` (совместимо с pytest).

2026-12-12, пятый бар «Марата»: три сетки были зашиты под четыре бара и с пятым ломались:
- цели KPI на /bonus (templates/bonus.html): `140px repeat(4, 1fr)` при колонке на бар — ячейки
  пятого бара уезжали в следующую строку и сдвигали всю таблицу целей;
- плитки отзывов (static/guest_hub/reviews.css): пять в ряд — «Все бары» и четыре бара;
- карточки PWA-виджета выручки (static/dashboard/styles/widget.css): пять в ряд.

Тест собирает разметку так же, как её собирают страницы, на столько баров, сколько в таблице
баров, и на один бар больше (следующий бар тоже ничего не должен ломать), подключает настоящие
стили и меряет ряды в Chromium. Пропускается, если нет Playwright или Chromium.
"""

import importlib.util
import math
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

from core import venues_config as vc  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CHROMIUM = os.environ.get('STOCKS_TEST_CHROMIUM') or '/opt/pw-browsers/chromium'
NOW = len(vc.SITE_BARS)


def _browser_available():
    return importlib.util.find_spec('playwright') is not None and os.path.exists(CHROMIUM)


def _read(rel):
    with open(os.path.join(REPO, rel), encoding='utf-8') as fh:
        return fh.read()


def _linked_css(template_rel):
    """Свои стили шаблона (ссылки /static/...css) — одним текстом, в порядке подключения."""
    seen, parts = set(), []
    for href in re.findall(r'href="/static/([^"?]+\.css)', _read(template_rel)):
        if href not in seen and os.path.exists(os.path.join(REPO, 'static', href)):
            seen.add(href)
            parts.append(_read(os.path.join('static', href)))
    return '\n'.join(parts)


def _page(css, body, body_attrs=''):
    return ('<!doctype html><html><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            '<style>%s</style></head><body %s>%s</body></html>' % (css, body_attrs, body))


def _names(n):
    names = [b['name'] for b in vc.SITE_BARS]
    return (names + ['Бар %d' % i for i in range(len(names) + 1, n + 1)])[:n]


def _reviews_html(n):
    """Плитки как у renderTiles (static/js/guest_hub/reviews.js): «Все бары» и по плитке на бар."""
    def tile(name):
        return ('<button type="button" class="gh-tile gh-rv-tile"><span class="gh-tile-cap">%s</span>'
                '<span class="gh-tile-v">4,8<u> из 5</u></span><span class="gh-rv-tl"><b>128</b> отзывов</span>'
                '<span class="gh-rv-tl">без ответа <b>12%%</b></span>'
                '<span class="gh-rv-tl">медиана ответа <b>3 ч</b></span></button>' % name)
    body = ('<div class="gh-wrap"><div class="gh-tiles gh-rv-tiles" id="grid">' + tile('Все бары') +
            ''.join(tile(name) for name in _names(n)) + '</div></div>')
    return _page(_linked_css('templates/reviews.html'), body, 'class="gh-page gh-scope"')


def _widget_html(n):
    """Карточки как у renderMainView (static/js/widget/revenue_widget.js): «Общая» и бары."""
    def card(name):
        return ('<div class="widget-card"><div class="widget-card-header"><span class="widget-card-name">%s'
                '</span></div><div class="widget-card-value"><span class="widget-card-percent">61.2%%</span>'
                '</div></div>' % name)
    body = ('<main class="widget-cards-container"><div class="widget-cards-grid" id="grid">' + card('Общая') +
            ''.join(card(name) for name in _names(n)) + '</div></main>')
    return _page(_linked_css('templates/widget/revenue_widget.html'), body)


def _bonus_html(n, rows=('Доля розлива', 'Средний чек')):
    """Сетка целей как у renderTargetsGrid (templates/bonus.html): подписи и по колонке на бар."""
    text = _read('templates/bonus.html')
    style = next(s for s in re.findall(r'<style>(.*?)</style>', text, re.S) if '.targets-grid' in s)
    cells = '<div class="tg-cell tg-header"></div>' + ''.join(
        '<div class="tg-cell tg-header">%s</div>' % name for name in _names(n))
    for label in rows:
        cells += '<div class="tg-cell tg-label">%s</div>' % label
        cells += ''.join('<div class="tg-cell"><div class="tg-input-group">'
                         '<input type="number" class="tg-input" value="1450"><span class="tg-sep">/</span>'
                         '<input type="number" class="tg-input" value="1200"></div></div>' for _ in range(n))
    body = ('<div class="container"><div class="card"><div id="targets-grid-container">'
            '<div class="targets-grid" id="grid" style="--tg-bars:%d">%s</div></div></div></div>' % (n, cells))
    return _page(_linked_css('templates/bonus.html') + style, body)


# Ряды сетки по положению ячеек: ячейка в том же ряду, если начинается выше низа ряда. Верх у
# ячеек одного ряда бывает разный (в целях KPI ячейки выровнены по центру строки, пустая ячейка
# над подписями — нулевой высоты), а ряды сетки друг на друга не заходят.
ROWS_JS = """() => {
    const g = document.getElementById('grid');
    const boxes = [...g.children].map((c) => c.getBoundingClientRect()).sort((a, b) => a.top - b.top);
    const rows = [];
    let bottom = -Infinity;
    for (const r of boxes) {
        if (!rows.length || r.top >= bottom - 0.5) { rows.push([]); bottom = r.bottom; }
        rows[rows.length - 1].push(Math.round(r.width));
        bottom = Math.max(bottom, r.bottom);
    }
    const box = document.getElementById('targets-grid-container');
    return {rows, scrolls: box ? box.scrollWidth > box.clientWidth + 1 : false};
}"""


def test_bonus_grid_takes_bar_count_from_page():
    """Число колонок целей — из списка баров страницы, а не числом в CSS."""
    text = _read('templates/bonus.html')
    assert 'style="--tg-bars:${LOCATIONS.length}"' in text
    assert re.search(r'\.targets-grid\s*\{[^}]*repeat\(var\(--tg-bars', text)
    assert not re.search(r'\.targets-grid\s*\{[^}]*repeat\(\d', text)


@pytest.mark.skipif(not _browser_available(), reason='Playwright или Chromium не установлены')
@pytest.mark.parametrize('n', [NOW, NOW + 1])
def test_grids_follow_bar_count(n):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM, headless=True)
        try:
            def measure(html, width):
                page = browser.new_page(viewport={'width': width, 'height': 900})
                page.set_content(html)
                out = page.evaluate(ROWS_JS)
                page.close()
                return out

            tiles = n + 1
            # Отзывы: на компьютере все плитки в один ряд и равной ширины; на средней ширине — по
            # три в ряд; на телефоне — по две.
            wide = measure(_reviews_html(n), 1440)['rows']
            assert len(wide) == 1 and len(wide[0]) == tiles, wide
            assert max(wide[0]) - min(wide[0]) <= 1, wide
            mid = measure(_reviews_html(n), 1000)['rows']
            assert [len(r) for r in mid] == [min(3, tiles - 3 * i) for i in range(math.ceil(tiles / 3))], mid
            phone = measure(_reviews_html(n), 390)['rows']
            assert all(len(r) <= 2 for r in phone) and sum(len(r) for r in phone) == tiles, phone

            # Виджет выручки: в один ряд, на телефоне — по две.
            wide = measure(_widget_html(n), 900)['rows']
            assert len(wide) == 1 and len(wide[0]) == tiles, wide
            phone = measure(_widget_html(n), 390)['rows']
            assert all(len(r) <= 2 for r in phone) and sum(len(r) for r in phone) == tiles, phone

            # Цели KPI: строка заголовков и каждая строка целей — ровно подпись и n баров в одном
            # ряду; на телефоне сетка не сжимается, а прокручивается вбок.
            for width, scrolls in ((1280, False), (390, True)):
                got = measure(_bonus_html(n), width)
                assert [len(r) for r in got['rows']] == [n + 1] * 3, (width, got)
                assert got['scrolls'] == scrolls, (width, got)
        finally:
            browser.close()


if __name__ == '__main__':
    sys.exit(pytest.main([__file__, '-q']))
