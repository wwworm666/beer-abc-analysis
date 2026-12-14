"""Карточки дашборда на любом десктопе — одинаковое число в строке и один порядок (2026-12-13).

Self-runnable: `py -3 tests/test_dashboard_grid_browser.py` (совместимо с pytest).

Решение владельца 2026-12-13: на любом экране десктопа карточки стоят одинаковым числом в строке
и в одном порядке, чтобы категории читались явно.
- «Аналитика»: группа = категория = один ряд из 4 колонок на любой ширине шире 768px
  (static/dashboard/styles/cards.css, .metrics-grid-row). Раньше ряд переносился: 2 колонки при
  1025–1100px и 769–821px, 3 колонки при 822–1024px (auto-fill по 250px из mobile.css перебивал
  cards.css: файл подключён позже), и группа из 4 карточек ложилась 2 + 2 или 3 + 1.
- Бар с крепким алкоголем (Лиговский, «Все бары»): 5 колонок, крепкий — пятая карточка рядов
  «Выручка», «Структура», «Наценка» (тоже 2026-12-13; до того — отдельный ряд из трёх внизу).
- Карточка «KPI» (2026-12-14) — вторая в последнем ряду «Лояльность и KPI», рядом с «Долей чеков
  с картой» (сначала была своей группой из одной карточки; решение владельца в тот же день:
  «в строчку лояльности»). Её тело приходит своим запросом и лежит в обёртке .mc-kpi-body
  (display: contents), но значение, шкала и подвал стоят на линиях соседней карточки. Проверяется
  в двух видах: посчитанный процент и самая длинная подпись состояния.
- «Выручка»: ряд бара — ровно 5 карточек под общей шапкой «Выручка · План · Ожидаемая · Средняя ·
  Выполнение». У карточек нет своих подписей, а раньше при 769–1400px ряд ложился 3 + 2 и
  2 + 2 + 1 — числа вставали под чужие заголовки.

Статическая часть (всегда, и в CI): колонки сетки аналитики заданы двумя правилами без
медиазапросов (4 колонки и 5 для data-cols="5"); ряд и шапка «Выручки» на десктопе — одни и те же
5 колонок, остальное — только для телефона (768px и уже).

Браузерная часть (пропускается без Playwright или Chromium): стили страницы в порядке
подключения templates/dashboard.html и настоящие модули analytics.js и revenue_metrics.js с
числами месяца и года всей сети (самые длинные числа на экране), с крепким алкоголем и без. На
ширинах 769–1920px меряются ряды, ширины карточек, выравнивание частей карточки, место карточек
крепкого, совпадение карточек с шапкой и то, что ничего не вылезает в поля карточки, не обрезается,
а числа не переносятся.
"""

import importlib.util
import mimetypes
import os
import re
import sys
from urllib.parse import urlparse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CHROMIUM = os.environ.get('STOCKS_TEST_CHROMIUM') or '/opt/pw-browsers/chromium'
ORIGIN = 'http://dashboard.test'

# Самый узкий десктоп (на 768px и уже — мобильная раскладка), границы прежних переносов
# (821/822, 1024/1025, 1100/1101), узкие поля при 5 колонках (уже ~840px), подвал в строку при
# 5 колонках (с ~1370px), ноутбук и широкий монитор.
WIDTHS = (769, 821, 822, 850, 900, 1024, 1025, 1100, 1101, 1280, 1370, 1920)
# Карточек в группах «Аналитики» в порядке METRIC_GROUPS (config.js) и колонок сетки:
# бар без крепкого алкоголя — четыре группы по 4 и «Лояльность и KPI» из двух; с крепким (план
# или продажи есть) — он пятый в рядах «Выручка», «Структура», «Наценка», колонок 5.
SCENARIOS = {
    'nostrong': ([4, 4, 4, 4, 2], 4),
    'strong': ([5, 4, 5, 5, 2], 5),
}
# Что показывает карточка «KPI» в сценарии: без крепкого — самая длинная подпись состояния
# (период длиннее трёх месяцев, процента нет), с крепким — процент и «12 показателей».
KPI_VALUE = {'nostrong': '—', 'strong': '187.4%'}
STRONG_IDS = ('revenueStrong', 'strongShare', 'markupStrong')


def _browser_available():
    return importlib.util.find_spec('playwright') is not None and os.path.exists(CHROMIUM)


def _read(rel):
    with open(os.path.join(REPO, rel), encoding='utf-8') as fh:
        return fh.read()


def _dashboard_css():
    """Стили страницы дашборда в порядке подключения: [(путь от static/, текст)]."""
    hrefs = re.findall(r'href="/static/(dashboard/styles/[^"?]+\.css)', _read('templates/dashboard.html'))
    return [(href, _read(os.path.join('static', href))) for href in hrefs]


def _rules(css):
    """Правила CSS: (медиазапросы над правилом, селектор, тело). Комментарии выброшены."""
    css = re.sub(r'/\*.*?\*/', '', css, flags=re.S)
    out, stack, buf = [], [], ''
    for ch in css:
        if ch == '{':
            stack.append(buf.split(';')[-1].strip())
            buf = ''
        elif ch == '}':
            prelude = stack.pop() if stack else ''
            if prelude and not prelude.startswith('@'):
                out.append((tuple(p for p in stack if p.startswith('@media')), prelude, buf.strip()))
            buf = ''
        else:
            buf += ch
    return out


def _columns(selector):
    """Все правила стилей дашборда, задающие колонки селектору: [(файл, медиазапросы, значение)]."""
    found = []
    for name, css in _dashboard_css():
        for media, sel, body in _rules(css):
            if selector in [s.strip() for s in sel.split(',')]:
                m = re.search(r'grid-template-columns:\s*([^;]+)', body)
                if m:
                    found.append((name, media, m.group(1).strip()))
    return found


def _grid_row_column_rules():
    """Все правила стилей дашборда, задающие колонки самой сетке группы (селектор кончается на
    .metrics-grid-row): [(файл, медиазапросы, селектор, значение)]. Колонки внутри карточки
    (.metrics-grid-row > .metric-card) — не сетка группы."""
    found = []
    for name, css in _dashboard_css():
        for media, sel, body in _rules(css):
            for one in (s.strip() for s in sel.split(',')):
                m = re.search(r'grid-template-columns:\s*([^;]+)', body)
                if m and one.endswith('.metrics-grid-row'):
                    found.append((name, media, one, m.group(1).strip()))
    return found


def test_analytics_grid_has_column_rules_without_breakpoints():
    """Колонки задают два правила — 4 и 5 (бар с крепким алкоголем, data-cols="5"), и ни один
    медиазапрос (ни в одном файле) их не меняет.

    Ровно так сломалось раньше: «2 колонки до 1100px» в cards.css перебивал auto-fill из
    mobile.css, подключённого позже, — и в окне 822–1024px группы ложились 3 + 1.
    """
    assert _grid_row_column_rules() == [
        ('dashboard/styles/cards.css', (), '.metrics-grid-row', 'repeat(4, minmax(0, 1fr))'),
        ('dashboard/styles/cards.css', (), '.mv-desktop[data-cols="5"] .metrics-grid-row', 'repeat(5, minmax(0, 1fr))'),
    ], _grid_row_column_rules()


def test_revenue_row_and_header_share_five_columns_on_desktop():
    """Шапка «Выручки» и ряд бара: на десктопе — одни и те же 5 колонок, иначе — только на телефоне."""
    for selector in ('.revenue-metrics-row', '.revenue-metrics-header'):
        found = _columns(selector)
        assert [value for _, media, value in found if not media] == ['repeat(5, minmax(0, 1fr))'], (selector, found)
        for name, media, value in found:
            if media:
                widths = [int(w) for m in media for w in re.findall(r'max-width:\s*(\d+)px', m)]
                assert widths and max(widths) <= 768, (selector, name, media, value)


def test_rules_parser_sees_media_queries():
    """Самопроверка разбора: правило внутри @media получает свой медиазапрос."""
    rules = _rules('.a { color: red; } @media (max-width: 500px) { .a, .b { grid-template-columns: 1fr; } }')
    assert rules == [((), '.a', 'color: red;'),
                     (('@media (max-width: 500px)',), '.a, .b', 'grid-template-columns: 1fr;')]


# --- браузер ---------------------------------------------------------------------------------

PAGE = """<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
%(links)s
</head><body>
<div class="container"><div class="tabs-container">
  <div id="tab-analytics" class="tab-content">
    <div id="loading-state" class="loading-container hidden"></div>
    <div id="no-plan-state" class="no-plan-state hidden"></div>
    <div id="metrics-grid" class="metrics-grid hidden"></div>
  </div>
  <div id="tab-revenue" class="tab-content">%(revenue_tab)s</div>
</div></div>
<script src="/static/js/shared/period/period_core.js"></script>
<script>
  window.KStrip = {get: () => ({period: {start: '2026-11-01', end: '2026-11-30', granularity: 'month'}, bar: 'all'}),
                   setBar() {}};
  document.getElementById('tab-' + new URLSearchParams(location.search).get('tab')).classList.add('active');
</script>
<script type="module">
  import { METRICS } from '/static/js/dashboard/core/config.js';
  import { analytics } from '/static/js/dashboard/modules/analytics.js';
  import { revenueMetricsModule } from '/static/js/dashboard/modules/revenue_metrics.js';
  // Месяц всей сети, «year» — в 12 раз больше: «233 475 600 ₽» — 13 знаков, самое длинное число.
  const q = new URLSearchParams(location.search);
  const k = q.get('money') === 'year' ? 12 : 1;
  const MONEY = {revenue: 19456300, revenueDraft: 9876500, revenuePackaged: 6543200, revenueKitchen: 3036600,
                 averageCheck: 1874, profit: 11234500, loyaltyWriteoffs: 412300, revenueStrong: 1234500};
  const plan = {}, actual = {};
  METRICS.forEach((m, i) => {
    const v = m.format === 'money' ? (MONEY[m.id] || 1000000) * k : (m.format === 'percent' ? 38.5 + i : 10382 * k + i);
    plan[m.planKey] = Math.round(v * 1.04);
    actual[m.actualKey] = m.format === 'percent' ? v : Math.round(v * 0.86);
  });
  // Бар без крепкого алкоголя: у трёх его карточек нет ни плана, ни продаж — их нет на экране.
  if (q.get('data') === 'nostrong') {
    METRICS.filter((m) => m.optional === 'strong').forEach((m) => { plan[m.planKey] = 0; actual[m.actualKey] = 0; });
  }
  // Карточка «KPI»: ответ /api/dashboard-kpi подставлен до отрисовки (KPI_VALUE в тесте).
  analytics.kpiData = q.get('data') === 'nostrong'
    ? {status: 'too_long', percent: null, kpi_count: 0,
       message: 'KPI считается помесячно: период из 4 месяцев не считаем, выберите не длиннее 3'}
    : {status: 'ok', percent: 187.4, kpi_count: 12};
  analytics.displayComparison(plan, actual);
  revenueMetricsModule.init();
  const results = {'': {current: 19456300 * k, plan: 20100000 * k, expected: 20345600 * k, average: 648543 * k,
                        completion_percent: 96.8}};
  ['bolshoy', 'ligovskiy', 'kremenchugskaya', 'varshavskaya', 'marata'].forEach((key, i) => {
    results[key] = {current: (4123400 - i * 312000) * k, plan: (4300000 - i * 300000) * k,
                    expected: (4410000 - i * 290000) * k, average: (137446 - i * 9000) * k,
                    completion_percent: 95.9 - i * 3.1};
  });
  revenueMetricsModule.renderAllRows(results);
  revenueMetricsModule.showContent();
  window.__ready = true;
</script></body></html>"""

# Замер «Аналитики»: по группе — колонки сетки, число рядов, верх значений, шкал и подвалов;
# по карточке — ширина, колонка и всё, что не влезло (вылезает в поля карточки, обрезано или
# перенесено). Поля — padding: содержимое, раздвинувшее карточку изнутри, сначала заезжает в них,
# поэтому граница — край поля содержимого, а не рамка.
ANALYTICS_JS = """() => {
    const desk = document.querySelector('.mv-desktop');
    const mob = document.querySelector('.mv-mobile');
    const shown = (el) => getComputedStyle(el).display !== 'none';
    const kpi = desk.querySelector('[data-metric-id="kpi"] .metric-value');
    const out = {desktop: shown(desk), mobile: shown(mob), cols: Number(desk.dataset.cols), groups: [], widths: [],
                 column: {}, bad: [], kpi: kpi ? kpi.textContent.trim() : null};
    for (const g of desk.querySelectorAll('.metric-group')) {
        const grid = g.querySelector('.metrics-grid-row');
        const cards = [...grid.querySelectorAll(':scope > .metric-card')];
        const tops = (sel) => [...new Set(cards.map((c) => c.querySelector(sel)).filter(Boolean)
            .map((e) => Math.round(e.getBoundingClientRect().top)))];
        out.groups.push({
            name: g.querySelector('.mg-title').textContent,
            cards: cards.length,
            tracks: getComputedStyle(grid).gridTemplateColumns.split(' ').length,
            rows: new Set(cards.map((c) => Math.round(c.getBoundingClientRect().top))).size,
            values: tops('.metric-value').length,
            bars: tops('.mc-bars').length,
            footers: tops('.mc-footer').length,
        });
        cards.forEach((c, i) => { out.column[c.dataset.metricId] = i + 1; });
        for (const c of cards) {
            const box = c.getBoundingClientRect();
            out.widths.push(box.width);
            const id = c.dataset.metricId;
            const st = getComputedStyle(c);
            const left = box.left + parseFloat(st.borderLeftWidth) + parseFloat(st.paddingLeft);
            const right = box.right - parseFloat(st.borderRightWidth) - parseFloat(st.paddingRight);
            for (const e of c.querySelectorAll('*')) {
                const r = e.getBoundingClientRect();
                const cls = typeof e.className === 'string' ? e.className : e.tagName;
                if (r.width && (r.left < left - 0.5 || r.right > right + 0.5)) out.bad.push(id + ': вылезает в поля ' + cls);
            }
            const planValue = c.querySelector('.mc-plan-value');
            if (planValue && planValue.getClientRects().length > 1) out.bad.push(id + ': число плана разорвано');
            for (const sel of ['.mc-plan', '.mc-delta', '.metric-name', '.mc-noplan', '.mc-kpi-count']) {
                const e = c.querySelector(sel);
                if (e && e.scrollWidth > e.clientWidth + 1) out.bad.push(id + ': обрезано ' + sel);
            }
            const v = c.querySelector('.metric-value');
            const line = parseFloat(getComputedStyle(v).lineHeight);
            if (v.getBoundingClientRect().height > line * 1.5) out.bad.push(id + ': число в две строки');
        }
    }
    return out;
}"""

# Замер «Выручки»: центры заголовков шапки и карточек каждого ряда, переносы рядов и чисел.
REVENUE_JS = """() => {
    const mid = (el) => { const r = el.getBoundingClientRect(); return (r.left + r.right) / 2; };
    const heads = [...document.querySelectorAll('.revenue-metrics-header > *')].map(mid);
    const out = {heads: heads.length, rows: [], bad: []};
    document.querySelectorAll('.revenue-metrics-row').forEach((row, i) => {
        const cards = [...row.children];
        out.rows.push({cards: cards.length,
                       lines: new Set(cards.map((c) => Math.round(c.getBoundingClientRect().top))).size});
        cards.forEach((c, j) => {
            if (Math.abs(mid(c) - heads[j]) > 1) out.bad.push(`ряд ${i}, карточка ${j + 1}: не под своим заголовком`);
            const v = c.querySelector('.rmc-value');
            const box = c.getBoundingClientRect(), r = v.getBoundingClientRect();
            if (r.left < box.left || r.right > box.right) out.bad.push(`ряд ${i}, карточка ${j + 1}: число вылезает`);
            if (r.height > parseFloat(getComputedStyle(v).lineHeight) * 1.5) out.bad.push(`ряд ${i}, карточка ${j + 1}: число в две строки`);
        });
    });
    return out;
}"""


def _page_html():
    links = '\n'.join('<link rel="stylesheet" href="/static/%s">' % href for href, _ in _dashboard_css())
    revenue_tab = _read('templates/dashboard/revenue_tab.html')
    return PAGE % {'links': links, 'revenue_tab': revenue_tab}


def _serve(html):
    """Отдаёт страницу и файлы static/ репозитория: ES-модули не грузятся с file://."""
    static_root = os.path.join(REPO, 'static')

    def handler(route):
        path = urlparse(route.request.url).path
        if path == '/index.html':
            return route.fulfill(status=200, content_type='text/html; charset=utf-8', body=html)
        file = os.path.normpath(os.path.join(REPO, path.lstrip('/')))
        if path.startswith('/static/') and file.startswith(static_root + os.sep) and os.path.isfile(file):
            kind = 'text/javascript' if file.endswith('.js') else (mimetypes.guess_type(file)[0] or 'application/octet-stream')
            with open(file, 'rb') as fh:
                return route.fulfill(status=200, content_type=kind, body=fh.read())
        return route.fulfill(status=404, body='')
    return handler


@pytest.mark.skipif(not _browser_available(), reason='Playwright или Chromium не установлены')
def test_cards_keep_count_and_order_on_any_desktop_width():
    from playwright.sync_api import sync_playwright

    html = _page_html()
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM, headless=True)
        try:
            def measure(width, tab, money, script):
                page = browser.new_page(viewport={'width': width, 'height': 900})
                errors = []
                page.on('pageerror', lambda e: errors.append(str(e)))
                page.route(ORIGIN + '/**', _serve(html))
                page.goto('%s/index.html?tab=%s&money=%s' % (ORIGIN, tab, money))
                page.wait_for_function('window.__ready === true')
                page.evaluate('document.fonts.ready')
                out = page.evaluate(script)
                page.close()
                assert not errors, errors
                return out

            for money in ('month', 'year'):
                for width in WIDTHS:
                    for data, (sizes, cols) in SCENARIOS.items():
                        where = (money, width, data)
                        a = measure(width, 'analytics', '%s&data=%s' % (money, data), ANALYTICS_JS)
                        assert a['desktop'] and not a['mobile'], where
                        assert [g['cards'] for g in a['groups']] == sizes, (where, a['groups'])
                        assert a['cols'] == cols, (where, a['cols'])
                        for g in a['groups']:
                            # Ряд = категория: колонок одно число на страницу, все карточки группы
                            # в одной строке, а части карточек (значение, шкалы, подвал) — на одной
                            # линии, даже если название одной из них перенеслось.
                            assert (g['tracks'], g['rows'], g['values'], g['footers']) == (cols, 1, 1, 1), (where, g)
                            assert g['bars'] <= 1, (where, g)
                        # Крепкий алкоголь — пятая колонка своих рядов, а без него его карточек нет.
                        assert {i: a['column'].get(i) for i in STRONG_IDS} == (
                            {i: 5 for i in STRONG_IDS} if data == 'strong' else {i: None for i in STRONG_IDS}), (where, a['column'])
                        # «KPI» — вторая карточка последнего ряда, за «Долей чеков с картой»; тело
                        # дорисовано, части на линиях соседки (rows/values/footers выше).
                        assert (a['column'].get('cardChecksShare'), a['column'].get('kpi'), a['kpi']) == (
                            1, 2, KPI_VALUE[data]), (where, a['column'], a['kpi'])
                        assert a['groups'][-1]['name'] == 'ЛОЯЛЬНОСТЬ И KPI', (where, a['groups'][-1])
                        assert max(a['widths']) - min(a['widths']) <= 0.5, (where, 'карточки разной ширины')
                        assert not a['bad'], (where, a['bad'])

                    r = measure(width, 'revenue', money, REVENUE_JS)
                    where = (money, width)
                    assert r['heads'] == 5, (where, r)
                    assert r['rows'] and all(row == {'cards': 5, 'lines': 1} for row in r['rows']), (where, r['rows'])
                    assert not r['bad'], (where, r['bad'])

            # 768px и уже — своя мобильная раскладка, десктопная сетка скрыта.
            a = measure(768, 'analytics', 'month&data=strong', ANALYTICS_JS)
            assert a['mobile'] and not a['desktop'], a
        finally:
            browser.close()


if __name__ == '__main__':
    sys.exit(pytest.main([__file__, '-q']))
