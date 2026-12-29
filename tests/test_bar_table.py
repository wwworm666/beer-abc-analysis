"""Таблица баров core/venues_config.SITE_BARS — одна на весь сайт.

Решение 2026-12-12 (открытие бара «Марата»): новый бар — одна строка таблицы, а не правка
двадцати модулей. Этот тест следит, чтобы так и оставалось:

1. Строки таблицы полные и непротиворечивые: все поля, уникальные ключи и имена, bar_id
   подряд bar1..barN, даты и UUID в своём формате.
2. Словари модулей, построенные из таблицы, с ней совпадают (новый бар не потеряется ни в
   одном модуле: краны, таплист, касса, планы, бот открытия, MCP, ЧЗ).
3. Каждая палитра цветов баров знает каждый бар таблицы (иначе новый бар рисуется серым
   или чужим цветом).
4. Запасные списки баров в JS (страница без shared/nav.html) совпадают с таблицей.
5. В коде сайта нет новых перечислений баров мимо таблицы: два и больше ключей баров в
   одном выражении — только в файлах из ALLOWED (палитры и запасные списки) с причиной.

Как добавить бар — docs/venues-plans.md, раздел «Как добавить бар».
"""
import io
import os
import re
import tokenize
from datetime import date

import pytest

from core import venues_config as vc

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KEYS = list(vc.PHYSICAL_VENUES)
UUID_RE = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')


def _read(rel):
    with open(os.path.join(ROOT, rel), encoding='utf-8') as fh:
        return fh.read()


def _block(text, start, end):
    """Кусок текста от маркера start до первого end после него."""
    i = text.index(start)
    return text[i:text.index(end, i + len(start))]


# ---------------------------------------------------------------- 1. сама таблица

FIELDS = {
    'key': str, 'bar_id': str, 'name': str, 'short': str, 'short_staff': str,
    'iiko_name': str, 'cash_name': str, 'kpi_name': str, 'aliases': list, 'cash_aliases': list,
    'full_name': str, 'address': str, 'where': str, 'post_name': str, 'taps': int,
    'store_id': (str, type(None)), 'kpp': (str, type(None)), 'pos_ids': list,
    'yandex_org_id': (int, type(None)), 'tuya_devices': list, 'opened': (str, type(None)),
}


def test_rows_have_all_fields_of_right_type():
    for bar in vc.SITE_BARS:
        assert set(bar) == set(FIELDS), bar.get('key')
        for field, kind in FIELDS.items():
            assert isinstance(bar[field], kind), (bar['key'], field, bar[field])
        assert re.match(r'^[a-z]+$', bar['key']), bar['key']
        assert bar['taps'] > 0, bar['key']
        for text_field in ('name', 'short', 'short_staff', 'iiko_name', 'cash_name', 'kpi_name',
                           'full_name', 'address', 'where', 'post_name'):
            assert bar[text_field].strip() == bar[text_field] and bar[text_field], (bar['key'], text_field)


def test_identifiers_unique_and_in_order():
    assert [b['bar_id'] for b in vc.SITE_BARS] == ['bar%d' % i for i in range(1, len(vc.SITE_BARS) + 1)]
    for field in ('key', 'name', 'short', 'iiko_name', 'cash_name', 'kpi_name'):
        values = [b[field] for b in vc.SITE_BARS]
        assert len(set(values)) == len(values), field
    assert 'all' not in KEYS


def test_external_ids_in_format():
    for bar in vc.SITE_BARS:
        if bar['store_id'] is not None:
            assert UUID_RE.match(bar['store_id']), bar['key']
        if bar['kpp'] is not None:
            assert re.match(r'^\d{9}$', bar['kpp']), bar['key']
        for pos_id in bar['pos_ids']:
            assert UUID_RE.match(pos_id), bar['key']
        if bar['opened'] is not None:
            assert date.fromisoformat(bar['opened']).isoformat() == bar['opened'], bar['key']
    store_ids = [b['store_id'] for b in vc.SITE_BARS if b['store_id']]
    assert len(set(store_ids)) == len(store_ids)
    org_ids = [b['yandex_org_id'] for b in vc.SITE_BARS if b['yandex_org_id'] is not None]
    assert all(type(org_id) is int and org_id > 0 for org_id in org_ids)
    assert len(set(org_ids)) == len(org_ids), 'Одна карточка Карт привязана к нескольким барам'


def test_spellings_lead_to_their_bar():
    for bar in vc.SITE_BARS:
        for spelling in [bar['key'], bar['name'], bar['iiko_name'], bar['bar_id']] + bar['aliases']:
            assert vc.bar_key(spelling) == bar['key'], (bar['key'], spelling)
    assert vc.bar_key('Все бары') == '' and vc.bar_key('нет такого') is None


# ---------------------------------------------------------------- 2. модули из таблицы

def test_module_dicts_follow_table():
    import extensions
    from core import (content_plan, employee_plans, guest_reviews, guest_subscribers, kpi_calculator,
                      open_check_bot, scope, shifts_manager, taplist, taplist_polling, taplist_yml,
                      yml_feeds)
    from core.taps_manager import TapsManager

    by_id = {b['bar_id']: b for b in vc.SITE_BARS}
    assert extensions.BARS == [b['iiko_name'] for b in vc.SITE_BARS]
    assert taplist.BAR_NAMES == {i: b['name'] for i, b in by_id.items()}
    assert {i: c['taps'] for i, c in TapsManager.BARS_CONFIG.items()} == {i: b['taps'] for i, b in by_id.items()}
    assert tuple(yml_feeds.FEED_ORDER) == vc.BAR_IDS and tuple(taplist_yml.CATEGORY_IDS) == vc.BAR_IDS
    assert set(taplist_polling.TAPLIST_COMMANDS.values()) == set(vc.BAR_IDS)
    for bar in vc.SITE_BARS:
        for name in [bar['cash_name'], bar['iiko_name'], bar['name']] + bar['cash_aliases']:
            assert employee_plans.BAR_NAME_MAPPING[name.lower()] == bar['key'], (bar['key'], name)
        assert kpi_calculator.RUSSIAN_BAR_NAMES[bar['key']] == bar['kpi_name']
        assert open_check_bot.BAR_SHORT_NAMES[bar['key']] == bar['short_staff']
        assert shifts_manager.LOCATION_VENUE_KEYS[bar['name']] == bar['key']
        for pos_id in bar['pos_ids']:
            assert open_check_bot._SEED_POS_MAP[pos_id] == bar['key']
    for keys in (guest_subscribers.BAR_KEYS, guest_reviews.BAR_KEYS, content_plan.BAR_KEYS):
        assert list(keys) == KEYS
    assert [b['key'] for b in scope.bars_client()] == KEYS


def test_stocks_routes_follow_table():
    from routes import expiration, stocks
    assert {n: i for n, i in stocks._BAR_ID_MAP.items() if i} == {b['iiko_name']: b['bar_id'] for b in vc.SITE_BARS}
    assert stocks._STORE_ID_MAP == expiration._STORE_ID_MAP == {b['bar_id']: b['store_id'] for b in vc.SITE_BARS}
    # КПП не задан -> '' (у бара нет партий ЧЗ), а не None (None = вся сеть).
    assert stocks._BAR_KPP_MAP == {b['bar_id']: b['kpp'] or '' for b in vc.SITE_BARS}


def test_mcp_and_charts_follow_table():
    from core.mcp.tools import analytics, common, content, staff, stocks
    from kultura_bot.charts import spec

    assert stocks.BAR_IDS == vc.BAR_IDS
    assert stocks.TAP_COUNTS == {b['bar_id']: b['taps'] for b in vc.SITE_BARS}
    assert list(analytics.VENUE_KEYS) == KEYS and list(content.BAR_KEYS) == KEYS
    assert staff.VENUE_KEYS == vc.VENUE_KEYS_ORDERED
    assert set(KEYS) <= set(spec.COLORS)
    assert common._CHART_COLORS == list(spec.COLORS)
    for bar in vc.SITE_BARS:
        assert bar['key'] in common.INSTRUCTIONS and bar['bar_id'] in stocks.INSTRUCTIONS
        assert bar['iiko_name'] in analytics.INSTRUCTIONS and bar['kpi_name'] in staff.INSTRUCTIONS


# ---------------------------------------------------------------- 3. палитры

def _js_object_keys(text):
    return set(re.findall(r'([a-z_]+)\s*:', text))


PALETTES = {
    # файл: (начало объекта, конец объекта)
    'static/tg_chart/charts.js': ('const COLOR_TOKEN = {', '};'),
    'static/js/schedule/screens.js': ('var BAR_COLORS = {', '};'),
    'static/js/dashboard/modules/monthly_report.js': ('const BAR_COLORS = {', '};'),
    # «Маркетинг» → «Рост базы»: столбики «Регистрации по шагам» по барам (2026-12-15).
    'static/js/guests/charts.js': ('var BAR_COLORS = {', '};'),
    'templates/temperature.html': ('const HIST_COLORS = {', '};'),
}


@pytest.mark.parametrize('path', sorted(PALETTES))
def test_palette_knows_every_bar(path):
    start, end = PALETTES[path]
    keys = _js_object_keys(_block(_read(path), start, end))
    assert set(KEYS) <= keys, path + ': нет цвета у ' + ', '.join(sorted(set(KEYS) - keys))


def test_chart_css_has_tokens_of_every_bar():
    """Токен бара (charts.js COLOR_TOKEN) есть в каждой теме tg_chart.css, как у акцента."""
    token_block = _block(_read('static/tg_chart/charts.js'), 'const COLOR_TOKEN = {', '};')
    tokens = dict(re.findall(r"([a-z_]+)\s*:\s*'([a-z-]+)'", token_block))
    css = _read('static/tg_chart/tg_chart.css')
    themes = len(re.findall(r'--ev:\s*#', css))
    assert themes >= 2
    for key in KEYS:
        for name in (tokens[key], tokens[key] + '-ink'):
            assert len(re.findall(r'--' + re.escape(name) + r':\s*#', css)) == themes, (key, name)


def test_calendar_colors_know_every_bar():
    from core import calendar_ics
    assert set(KEYS) <= set(calendar_ics.VENUE_COLOR)


# ---------------------------------------------------------------- 4. запасные списки JS

def _quoted_keys(text):
    return [k for k in re.findall(r"'([a-z]+)'", text) if k in KEYS or re.match(r'^[a-z]+$', k)]


def _rows(text):
    """[{поле: значение}] из строк вида { key: 'bolshoy', name: '...', short: 'ВО' }."""
    return [dict(re.findall(r"([a-z_]+):\s*'([^']*)'", row)) for row in re.findall(r'\{[^{}]*\}', text)]


def test_fallback_lists_match_table():
    scope_js = _block(_read('static/js/shared/period/scope.js'), 'var BARS = [', '];')
    assert re.findall(r"'([a-z]+)'", scope_js) == KEYS, 'scope.js BARS'

    temp = _block(_read('templates/temperature.html'), "HIST_ORDER.push(", ');')
    assert re.findall(r"'([a-z]+)'", temp) == KEYS, 'temperature.html HIST_ORDER'

    by_key = {b['key']: b for b in vc.SITE_BARS}
    lists = {
        # файл: (начало, конец, поле JS -> поле таблицы)
        'static/js/guest_hub/common.js': ('var BARS = [', '];', {'name': 'name', 'short': 'short'}),
        'static/js/dashboard/core/bars.js': ('const FALLBACK_BARS = [', '];', {'name': 'name', 'short': 'short'}),
        'templates/goals.html': ('const FALLBACK_BARS = [', '];',
                                 {'name': 'name', 'short_staff': 'short_staff', 'kpi_name': 'kpi_name'}),
        'templates/bonus.html': ('const KPI_BARS =', '];', {'kpi_name': 'kpi_name', 'short_staff': 'short_staff'}),
    }
    for path, (start, end, fields) in lists.items():
        rows = _rows(_block(_read(path), start, end))
        assert [r.get('key') for r in rows] == KEYS, path
        for row in rows:
            for js_field, table_field in fields.items():
                assert row[js_field] == by_key[row['key']][table_field], (path, row['key'], js_field)


def test_plans_tab_options_from_table():
    """Выбор бара в форме плана рисуется из таблицы (kultura_scope.bars), не списком в шаблоне."""
    html = _read('templates/dashboard/plans_tab.html')
    select = _block(html, 'id="plan-venue-select"', '</select>')
    assert "kultura_scope" in select and not any(k in select for k in KEYS)


# ---------------------------------------------------------------- 5. нет перечислений мимо таблицы

# Файлы, где перечислять бары можно, и почему. Всё остальное берёт бары из таблицы.
ALLOWED = {
    'core/venues_config.py': 'сама таблица',
    'core/calendar_ics.py': 'палитра цветов точек (имена CSS3 для календаря), проверка выше',
    'kultura_bot/charts/fixtures.py': 'примеры графиков для теста отрисовки',
    'static/tg_chart/charts.js': 'палитра графиков и порядок цветов, проверка выше',
    'static/js/schedule/screens.js': 'палитра графика смен, проверка выше',
    'static/js/dashboard/modules/monthly_report.js': 'палитра месячного отчёта, проверка выше',
    'static/js/guests/charts.js': 'палитра «Регистраций по шагам» («Маркетинг»), проверка выше',
    'static/js/shared/period/scope.js': 'запасной список, проверка выше',
    'static/js/guest_hub/common.js': 'запасной список, проверка выше',
    'static/js/dashboard/core/bars.js': 'запасной список дашборда, проверка выше',
    'templates/goals.html': 'запасной список, проверка выше',
    'templates/bonus.html': 'запасной список, проверка выше',
    'templates/temperature.html': 'палитра и запасной порядок, проверка выше',
}

SCAN_DIRS = ('core', 'routes', 'kultura_bot', 'static/js', 'static/tg_chart', 'templates')
SCAN_FILES = ('app.py', 'extensions.py', 'telegram_bot.py', 'telegram_webhook.py')
LEGACY = {'telegram_bot.py', 'telegram_webhook.py'}   # старые боты, docs/telegram-bots.md, раздел 7


def _python_statements_with_bars(text):
    """Номера строк логических выражений, где 2+ разных ключа баров стоят строками ('bolshoy')."""
    found, current, start = [], set(), None
    for tok in tokenize.generate_tokens(io.StringIO(text).readline):
        if tok.type == tokenize.STRING:
            value = tok.string.strip('\'"')
            if value in KEYS:
                current.add(value)
                start = start or tok.start[0]
        elif tok.type in (tokenize.NEWLINE, tokenize.ENDMARKER):
            if len(current) >= 2:
                found.append(start)
            current, start = set(), None
    return found


def _js_with_bars(text):
    """Строки JS/HTML, где 2+ разных ключа баров стоят в кавычках или ключами объекта."""
    pattern = re.compile(r"""['"](%s)['"]|\b(%s)\s*:""" % ('|'.join(KEYS), '|'.join(KEYS)))
    keys = {m.group(1) or m.group(2) for m in pattern.finditer(text)}
    return len(keys) >= 2


def _scan_paths():
    for rel in SCAN_FILES:
        if os.path.exists(os.path.join(ROOT, rel)):
            yield rel
    for top in SCAN_DIRS:
        for dirpath, _dirs, files in os.walk(os.path.join(ROOT, top)):
            for name in files:
                if name.endswith(('.py', '.js', '.html')):
                    yield os.path.relpath(os.path.join(dirpath, name), ROOT).replace(os.sep, '/')


def test_no_bar_lists_outside_table():
    offenders = []
    for rel in _scan_paths():
        if rel in ALLOWED or rel in LEGACY:
            continue
        text = _read(rel)
        if rel.endswith('.py'):
            lines = _python_statements_with_bars(text)
            if lines:
                offenders.append('%s:%s' % (rel, ','.join(map(str, lines))))
        elif _js_with_bars(text):
            offenders.append(rel)
    assert not offenders, ('бары перечислены мимо таблицы core/venues_config.SITE_BARS (возьмите их из '
                           'таблицы или добавьте файл в ALLOWED с причиной): ' + '; '.join(offenders))


def test_allowed_files_exist():
    for rel in ALLOWED:
        assert os.path.exists(os.path.join(ROOT, rel)), rel
