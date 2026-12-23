"""Раздел «Аналитика гостей (CRM)» — HTTP-слой.

Все отчёты считаются по локальной витрине guests.db (core/guest_store.py),
наполняемой фоновым синком из iiko OLAP (core/guest_sync.py) — при просмотре
обращений к iiko нет. Формулы метрик: core/guest_analytics.py (докстринги),
пользователю — тултипы и блок «Как считается» (static/js/guests/formulas.js).

Параметры периода (одинаково у всех отчётных эндпоинтов):
    ?date_from=YYYY-MM-DD&date_to=YYYY-MM-DD — любой отрезок, обе даты включительно (общая
    полоса сайта «Бар и период», core/periods.parse_period; перевёрнутые даты — 400);
    или по-старому ?period_type=week|month|year&anchor=YYYY-MM-DD (anchor — любая дата внутри
    периода; квартал из старых ссылок — те же даты своим периодом); без них — текущий месяц.
Бар (с 2026-09-29, у всех отчётов витрины, кроме «Не купивших» и карточки
гостя): ?store=<ключ бара из PHYSICAL_VENUES> — отчёт считается только по чекам
этого бара (правила — докстринг core/guest_analytics.py); без него или с
неизвестным ключом — вся сеть.
Каждый ответ несёт meta: границы срезов (P/YTD/asof), бар (venue, venue_name),
покрытие витрины, доля fallback-регистраций.

Авторизация: глобальный гейт _auth_gate закрывает всё для неавторизованных;
ручной запуск синка — только админ. Кэш тяжёлых отчётов — cached_olap
(extensions.py) с ключом от версии данных витрины: после ночного синка
ключ меняется и кэш инвалидируется сам.

Документация: docs/guests.md
"""

import csv
import io
import threading

from flask import Blueprint, Response, jsonify, render_template, request

from core import guest_analytics as ga
from core import guest_sync, periods
from core.auth_guard import admin_required
from core.guest_store import get_store
from core.venues_config import PHYSICAL_VENUES, VENUES
from extensions import APP_VERSION, BARS, cached_olap

guests_bp = Blueprint('guests', __name__)

# Тяжёлые расчёты «Оттока» (churn_all, churn_guests) — по одному на процесс. Вкладка при «Все
# бары» шлёт запросы разом (сеть, список и по одному на бар), а потоки gthread делят один
# GIL: построчное чтение SQLite отдаёт GIL на каждой строке и ждёт его за чужим циклом. Замер
# на искусственной витрине размера прода, ряд «всё время» месяцев, шесть запросов разом: без
# очереди — 8,8 с, в очереди — 1,4 с. В очереди поток ждёт на замке и GIL не делит.
_CHURN_CALC_LOCK = threading.Lock()


def _churn_calc(fn, *args):
    with _CHURN_CALC_LOCK:
        return fn(*args)


def _error(e):
    """Ответ на исключение отчёта: неверный параметр (даты, шаг ряда) — 400, иначе 500."""
    if isinstance(e, (periods.PeriodError, ga.ParamError)):
        return jsonify({'error': str(e)}), 400
    return jsonify({'error': f'{type(e).__name__}: {e}'}), 500


def _ctx(by_venue=True):
    """Общий разбор параметров: (store, period, meta, venue).

    Период — ?date_from=&date_to= (общая полоса сайта; любой отрезок, шаг по границам,
    ga.period_from_range) или ?period_type=&anchor= (старые ссылки и агенты). store — витрина;
    venue — ключ бара из ?store= или None (вся сеть). by_venue=False — отчёт на бары не делится
    (Orderia, карточка гостя): ?store= не читается, и meta.venue = None честно говорит, что ответ
    по всей сети.
    """
    store = get_store()
    # Свой отрезок полосы: обе даты включительно; одна из двух или перевёрнутые — PeriodError (400).
    chosen = periods.parse_period({'date_from': request.args.get('date_from'),
                                   'date_to': request.args.get('date_to')})
    if chosen is not None:
        period = ga.period_from_range(chosen.start, chosen.end)
    else:
        period = ga.resolve_period(request.args.get('period_type', 'month'), request.args.get('anchor'))
    venue = ga.resolve_venue(request.args.get('store')) if by_venue else None
    meta = ga.build_meta(store, period, venue)
    return store, period, meta, venue


def _cache_key(name, meta, *extra):
    """Ключ кэша отчёта: имя + период + бар + версия данных витрины.

    Бар берётся из meta, а не из параметров маршрута: так ни один отчёт не
    может забыть его и отдать срез одного бара вместо другого.
    """
    version = meta['last_synced_at'] or ''
    parts = [name, meta['p_start'], meta['p_end'], meta['venue'] or 'all',
             version] + [str(e) for e in extra]
    return 'guests_' + '_'.join(parts)


# ------------------------------------------------------------------ страница

@guests_bp.route('/guests')
def guests_page():
    """Страница «Маркетинг»: витринные отчёты о гостях + живой анализ акций.

    В контекст уходит только `bars` — названия точек из iiko (Store.Name), ими
    фильтруется живой OLAP на вкладке «Акции». Историческая ловушка «Большой пр
    В.О.» против «Большой пр. В.О» — поэтому имена берутся из единственного
    источника extensions.BARS, а не собираются вручную.

    Ключи витрины (bolshoy/ligovskiy/...) в контекст НЕ передаются: витринные
    отчёты получают их вместе с данными (например `venues` в ответе
    /api/guests/rfm), и второй список в шаблоне разъезжался бы с первым.

    Бар и период — общая полоса сайта (templates/guests.html объявляет её через kultura_strip):
    `last_full_day` — последний полный день данных (витрина с ночной загрузкой: «текущий»
    месяц — по нему, 1-го числа — ещё прошлый, а не пустой), `coverage_from` — первый день
    данных («Всё время» в быстром выборе и нижняя граница своего периода).
    """
    coverage_from = None
    try:
        coverage_from = get_store().coverage().get('date_from')
    except Exception:
        coverage_from = None
    last_full = _page_last_full_day()
    # Подпись в панели периода: откуда данные и по какой день (дата — ДД.ММ.ГГГГ).
    freshness = None
    if coverage_from and last_full:
        def ru(iso):
            return iso[8:10] + '.' + iso[5:7] + '.' + iso[:4]
        freshness = ('Витрина гостей с картой: чеки с ' + ru(coverage_from) + ' по ' + ru(last_full)
                     + ', загрузка ночью')
    return render_template('guests.html', app_version=APP_VERSION, bars=BARS,
                           last_full_day=last_full, coverage_from=coverage_from,
                           freshness=freshness)


def _page_last_full_day():
    """Последний полный день данных для периода по умолчанию; витрина недоступна — None
    (страница откроется на сегодняшнем периоде, как раньше)."""
    try:
        return ga.last_full_day(get_store())
    except Exception:
        return None


# ------------------------------------------------------------------ отчёты

@guests_bp.route('/api/guests/summary')
def api_summary():
    """Сводка (ТЗ §14)."""
    try:
        store, period, meta, venue = _ctx()
        # В ключ входит метка среза Orderia: сводка теперь берёт из §15
        # регистрации и конверсию, и должна пересчитаться после его обновления.
        never_version = store.never_sync_state()['fetched_at'] or ''
        data = cached_olap(_cache_key('summary', meta, never_version),
                           lambda: ga.summary(store, period, meta, venue))
        return jsonify({'meta': meta, 'data': data})
    except Exception as e:
        return _error(e)


@guests_bp.route('/api/guests/base-growth')
def api_base_growth():
    """Рост клиентской базы (ТЗ §1)."""
    try:
        store, period, meta, venue = _ctx()
        # По сети отчёт сверяет срез Orderia с витриной (блок orderia — честные регистрации и
        # конверсия, те же, что в сводке): кэш, как у сводки, с меткой среза в ключе.
        never_version = store.never_sync_state()['fetched_at'] or ''
        data = cached_olap(_cache_key('growth', meta, never_version),
                           lambda: ga.base_growth(store, period, meta, venue))
        return jsonify({'meta': meta, 'data': data})
    except Exception as e:
        return _error(e)


@guests_bp.route('/api/guests/registrations')
def api_registrations():
    """Динамика регистраций (§1, «Рост базы»): выбранный период по шагам, по бару первой покупки.

    ?step=day|week|month|year — шаг ряда, как у оттока (без него — по длине периода,
    ga.series_step); больше 120 точек — 400. С ?store= — только этот бар и без некупивших из
    Orderia (у них бара нет). Кэш, как у «Роста базы»: в ключе шаг, последний полный день
    данных (сдвигается в 06:00 МСК и без нового синка) и метка среза Orderia.
    """
    try:
        store, period, meta, venue = _ctx()
        step = ga.series_step(period, request.args.get('step'))
        never_version = store.never_sync_state()['fetched_at'] or ''
        data = cached_olap(_cache_key('regs', meta, step, ga.data_to(meta), never_version),
                           lambda: ga.registrations_series(store, period, meta, venue, step))
        return jsonify({'meta': meta, 'data': data})
    except Exception as e:
        return _error(e)


@guests_bp.route('/api/guests/churn')
def api_churn():
    """Отток (§17, заменил §13 «Динамику базы»). ?dead_days=30|60|90|180&step=day|week|month|year

    Плитки — весь выбранный период, график — он же по шагам (без step — по длине периода,
    ga.series_step). Расчёт идёт сразу для всех четырёх порогов и кэшируется одной записью (кэш
    общий с дорогими ответами дашборда — 64 ключа), а отдаётся только запрошенный порог: все
    четыре не поместились бы в предел моста MCP. В ключе — последний полный день данных: он
    сдвигается в 06:00 МСК и без нового синка.
    """
    try:
        store, period, meta, venue = _ctx()
        dead_days = ga.parse_dead_days(request.args.get('dead_days'))
        step = ga.series_step(period, request.args.get('step'))
        full = cached_olap(_cache_key('churn', meta, step, ga.data_to(meta)),
                           lambda: _churn_calc(ga.churn_all, store, period, meta, step, venue))
        return jsonify({'meta': meta, 'data': ga.churn_view(full, dead_days)})
    except Exception as e:
        return _error(e)


@guests_bp.route('/api/guests/churn-guests')
def api_churn_guests():
    """Гости плитки «Оттока» поимённо (§17). ?group=&dead_days=&bucket=&sort=&dir=&limit=&export=csv

    group — left («Ушли»), reactivated, new, newbie_no_return, slowing (ga.CHURN_GUEST_GROUPS);
    обязателен. bucket — одна группа «Кто уходит» (1, 2-3, 4-8, 9+), только для left. Правило —
    ga.churn_guests: те же гости, что в счётчике плитки с тем же порогом. Неверные group,
    bucket или limit — 400. ?limit=N — первые N (самые ценные), без него — все; total —
    сколько всего до обрезки. ?export=csv — весь список файлом, limit не действует: выгрузка
    нужна для обзвона целиком. Не кэшируется: в ответе телефоны, а общий кэш на 64 ключа
    нужен дорогим отчётам дашборда. ?sort=<колонка>&dir=asc|desc — порядок всей группы до
    обрезки (ga.parse_churn_sort, ga.sort_churn_guests): страница сортирует список по клику на
    заголовок; CSV — в том же порядке. Без sort — «самые ценные» сверху.
    """
    try:
        try:
            limit = _list_limit()
            group = ga.parse_churn_group(request.args.get('group'))
            bucket = ga.parse_leaver_bucket(request.args.get('bucket'))
            if bucket is not None and group != 'left':
                raise ValueError('bucket — только для group=left («Кто уходит»)')
            sort_key, sort_dir = ga.parse_churn_sort(request.args.get('sort'),
                                                     request.args.get('dir'))
        except ValueError as e:
            return jsonify({'error': str(e)}), 400
        store, period, meta, venue = _ctx()
        dead_days = ga.parse_dead_days(request.args.get('dead_days'))
        data = _churn_calc(ga.churn_guests, store, period, meta, group, dead_days, venue, bucket)
        data['guests'] = ga.sort_churn_guests(data['guests'], sort_key, sort_dir)
        data['sort'] = sort_key
        data['dir'] = sort_dir
        if request.args.get('export') == 'csv':
            buf = io.StringIO()
            w = csv.writer(buf, delimiter=';')
            w.writerow(['Телефон', 'Карта', 'Имя', 'Любимая точка', 'Первый визит',
                        'Последний визит', 'Дней с визита', 'Визитов за всё время', 'Визитов в периоде',
                        'Выручка в периоде', 'Выручка за 12 мес', 'LTV',
                        'Пауза перед визитом в периоде, дней', 'Визитов за прошлые 90 дней',
                        'Визитов за последние 90 дней', 'Ущерб в месяц (у ушедших)'])
            for g in data['guests']:
                w.writerow([g['phone'], g['card_number'], g['name'], g['favorite_store_name'],
                            g['first_visit'], g['last_visit'], g['recency_days'], g['visits_total'],
                            g['visits_period'], g['revenue_period'], g['revenue_12m'], g['ltv'],
                            g['pause_days'], g['visits_prev'], g['visits_recent'],
                            g['damage_month']])
            out = buf.getvalue().encode('utf-8-sig')  # BOM для Excel
            parts = [group, data['asof'] or meta['asof'], f'{dead_days}d']
            if bucket:
                parts.append(bucket.replace('+', 'plus'))
            if meta.get('venue'):
                parts.append(meta['venue'])
            return Response(out, mimetype='text/csv; charset=utf-8', headers={
                'Content-Disposition': 'attachment; filename=churn_' + '_'.join(parts) + '.csv'})
        if limit is not None:
            data['guests'] = data['guests'][:limit]
        data['returned'] = len(data['guests'])
        data['limit'] = limit
        return jsonify({'meta': meta, 'data': data})
    except Exception as e:
        return _error(e)


@guests_bp.route('/api/guests/activity')
def api_activity():
    """Активность базы на дату среза (ТЗ §3)."""
    try:
        store, period, meta, venue = _ctx()
        return jsonify({'meta': meta, 'data': ga.activity(store, period, meta, venue)})
    except Exception as e:
        return _error(e)


@guests_bp.route('/api/guests/frequency')
def api_frequency():
    """Частота посещений за период (ТЗ §4)."""
    try:
        store, period, meta, venue = _ctx()
        return jsonify({'meta': meta, 'data': ga.frequency(store, period, meta, venue)})
    except Exception as e:
        return _error(e)


@guests_bp.route('/api/guests/cohorts/lifecycle')
def api_cohorts_lifecycle():
    """Когорты жизненного цикла от регистрации (ТЗ §2)."""
    try:
        store, period, meta, venue = _ctx()
        months = ga.cohort_months(period, meta)
        data = cached_olap(_cache_key('lifecycle', meta, months[0], len(months)),
                           lambda: ga.lifecycle_cohorts(store, period, meta, venue=venue, months=months))
        return jsonify({'meta': meta, 'data': data})
    except Exception as e:
        return _error(e)


@guests_bp.route('/api/guests/retention')
def api_retention():
    """Retention-когорты (ТЗ §5; ?basis=registration — retention-слой §2)."""
    try:
        basis = request.args.get('basis', 'first_order')
        if basis not in ('first_order', 'registration'):
            basis = 'first_order'
        store, period, meta, venue = _ctx()
        months = ga.cohort_months(period, meta)
        data = cached_olap(_cache_key('retention', meta, basis, months[0], len(months)),
                           lambda: ga.cohort_retention(store, period, meta, basis,
                                                       venue=venue, months=months))
        return jsonify({'meta': meta, 'data': data})
    except Exception as e:
        return _error(e)


@guests_bp.route('/api/guests/cohorts/revenue')
def api_cohorts_revenue():
    """Когортные доходы (ТЗ §6). ?basis=registration|first_order"""
    try:
        basis = request.args.get('basis', 'registration')
        if basis not in ('registration', 'first_order'):
            basis = 'registration'
        store, period, meta, venue = _ctx()
        months = ga.cohort_months(period, meta)
        data = cached_olap(_cache_key('cohort_rev', meta, basis, months[0], len(months)),
                           lambda: ga.cohort_revenue(store, period, meta, basis,
                                                     venue=venue, months=months))
        return jsonify({'meta': meta, 'data': data})
    except Exception as e:
        return _error(e)


def _rfm_list_filter():
    """Фильтр списка гостей RFM из строки запроса: (segments, q, limit) или ValueError.

    ?segment=AT_RISK[,CHURNED] — сегменты (core.guest_analytics.RFM_SEGMENTS);
    ?q=<подстрока> — имя, телефон (по цифрам), карта или guest_id, от 2 символов;
    ?limit=N — первые N гостей после фильтра (список отсортирован по выручке окна),
    целое ≥ 1. Без параметров список полный, как раньше (страница строит по нему
    графики).
    """
    segments = ga.parse_rfm_segments(request.args.get('segment'))
    q = (request.args.get('q') or '').strip()
    if q and len(q) < ga.RFM_QUERY_MIN_LEN:
        raise ValueError('q — минимум ' + str(ga.RFM_QUERY_MIN_LEN) + ' символа')
    return segments, q or None, _list_limit()


def _list_limit():
    """?limit=N для списков гостей (RFM, гости плиток «Оттока»): целое ≥ 1, None — без обрезки.

    Raises:
        ValueError: не целое или меньше 1 — текст для ответа 400.
    """
    raw_limit = (request.args.get('limit') or '').strip()
    if not raw_limit:
        return None
    try:
        limit = int(raw_limit)
    except ValueError:
        limit = 0            # '²', '1.5', 'abc' — то же, что ноль: 400 ниже
    if limit < 1:
        raise ValueError('limit — целое число от 1')
    return limit


@guests_bp.route('/api/guests/rfm')
def api_rfm():
    """RFM-сегментация на дату среза, окно 12 мес (ТЗ §7).

    ?store=<ключ точки> — считать только по чекам этой точки (вся сеть по умолчанию);
    ?segment=, ?q=, ?limit= — фильтр СПИСКА гостей (_rfm_list_filter): segments и
    total_guests считаются по всем гостям окна; в ответе guests_filter —
    {segment, q, limit, matched, returned}. Неверный фильтр — 400;
    ?export=csv — выгрузка (учитывает тот же фильтр точки и фильтр списка).
    """
    try:
        try:
            segments, q, limit = _rfm_list_filter()
        except ValueError as e:
            return jsonify({'error': str(e)}), 400
        store, period, meta, venue = _ctx()
        data = ga.rfm(store, period, meta, include_guests=True, venue=venue)
        rows, matched = ga.rfm_filter_guests(data['guests'], segments, q, limit)
        data['guests'] = rows
        data['guests_filter'] = {
            'segment': sorted(segments) if segments else None,
            'q': q, 'limit': limit, 'matched': matched, 'returned': len(rows),
        }
        if request.args.get('export') == 'csv':
            buf = io.StringIO()
            w = csv.writer(buf, delimiter=';')
            w.writerow(['Телефон', 'Карта', 'Имя', 'Последний визит',
                        'Дней с визита', 'Визитов за 12 мес', 'Чеков за 12 мес',
                        'Средний чек', 'Выручка за 12 мес', 'Сегмент'])
            for g in data['guests']:
                w.writerow([g['phone'], g['card_number'], g['name'],
                            g['last_visit'], g['recency_days'], g['frequency'],
                            g['orders'], g['avg_check'], g['monetary'],
                            g['segment']])
            out = buf.getvalue().encode('utf-8-sig')  # BOM для Excel
            # Точка в имени файла: иначе две выгрузки по разным барам не отличить.
            suffix = f"_{data['venue']}" if data.get('venue') else ''
            return Response(out, mimetype='text/csv; charset=utf-8', headers={
                'Content-Disposition':
                    f"attachment; filename=rfm_{meta['asof']}{suffix}.csv"})
        return jsonify({'meta': meta, 'data': data})
    except Exception as e:
        return _error(e)


@guests_bp.route('/api/guests/ltv')
def api_ltv():
    """LTV на дату (ТЗ §8): средний, из чего состоит, ряд по шагам выбранного периода, YTD, по точкам.

    ?step=day|week|month|year — шаг ряда, как у оттока (без него — по длине периода). Без кэша:
    ряд — один SQL по дням и накопленные суммы.
    """
    try:
        store, period, meta, venue = _ctx()
        step = ga.series_step(period, request.args.get('step'))
        return jsonify({'meta': meta, 'data': ga.ltv(store, period, meta, venue, step)})
    except Exception as e:
        return _error(e)


def _products_limit():
    """?limit= отчёта «Товары»: нет — ga.PRODUCTS_LIMIT_DEFAULT, 'all' — None (все позиции),
    иначе целое от 1. Raises ValueError — текст для ответа 400."""
    raw = (request.args.get('limit') or '').strip()
    if not raw:
        return ga.PRODUCTS_LIMIT_DEFAULT
    if raw == 'all':
        return None
    try:
        limit = int(raw)
    except ValueError:
        limit = 0
    if limit < 1:
        raise ValueError('limit — целое число от 1 или all')
    return limit


@guests_bp.route('/api/guests/products')
def api_products():
    """Анализ покупок (ТЗ §9). ?mode=top|first|repeat|trend&limit=

    ?limit=N — первые N позиций (по умолчанию ga.PRODUCTS_LIMIT_DEFAULT = 30); limit=all — все
    позиции периода: страница сортирует их по клику на заголовок целиком, а показывает первые 30.
    Неверный limit — 400. У trend не действует.
    """
    try:
        mode = request.args.get('mode', 'top')
        if mode not in ('top', 'first', 'repeat', 'trend'):
            mode = 'top'
        try:
            limit = _products_limit()
        except ValueError as e:
            return jsonify({'error': str(e)}), 400
        store, period, meta, venue = _ctx()
        data = cached_olap(_cache_key('products', meta, mode, limit or 'all'),
                           lambda: ga.products(store, period, meta, mode, limit=limit, venue=venue))
        return jsonify({'meta': meta, 'data': data})
    except Exception as e:
        return _error(e)


@guests_bp.route('/api/guests/product-pairs')
def api_product_pairs():
    """Сочетаемость товаров (ТЗ §10). ?scope=lifetime|period"""
    try:
        scope = request.args.get('scope', 'lifetime')
        if scope not in ('lifetime', 'period'):
            scope = 'lifetime'
        store, period, meta, venue = _ctx()
        data = cached_olap(_cache_key('pairs', meta, scope),
                           lambda: ga.product_pairs(store, period, meta, scope,
                                                    venue=venue))
        return jsonify({'meta': meta, 'data': data})
    except Exception as e:
        return _error(e)


@guests_bp.route('/api/guests/venues')
def api_venues():
    """Аналитика по точкам (ТЗ §11)."""
    try:
        store, period, meta, venue = _ctx()
        data = cached_olap(_cache_key('venues', meta),
                           lambda: ga.venues_analytics(store, period, meta, venue))
        return jsonify({'meta': meta, 'data': data})
    except Exception as e:
        return _error(e)


@guests_bp.route('/api/guests/never')
def api_never_buyers():
    """Зарегистрировались и ни разу не купили (§15, источник — Orderia).

    ?export=csv — список для реактивации: только подтверждённые витриной, без
    мусорных записей. Ложные срабатывания Orderia в выгрузку не попадают —
    иначе рассылка «вы у нас ещё не были» уйдёт постоянным гостям.
    """
    try:
        # На бары не делится: карта без покупок к бару не привязана.
        store, period, meta, _venue = _ctx(by_venue=False)
        want_csv = request.args.get('export') == 'csv'
        if want_csv:
            data = ga.never_buyers(store, period, meta, include_list=True)
            buf = io.StringIO()
            w = csv.writer(buf, delimiter=';')
            w.writerow(['Карта', 'Имя', 'Телефон', 'Telegram ID',
                        'Дата регистрации', 'Бонусный баланс'])
            for g in data['guests']:
                w.writerow([g['card_number'], g['name'], g['phone'],
                            g['telegram'], g['registered_at'], g['balance']])
            out = buf.getvalue().encode('utf-8-sig')  # BOM для Excel
            return Response(out, mimetype='text/csv; charset=utf-8', headers={
                'Content-Disposition':
                    f"attachment; filename=never_buyers_{meta['asof']}.csv"})
        # Ключ кэша включает метку среза Orderia: после ночного обновления
        # списка карт отчёт пересчитывается сам.
        never_version = store.never_sync_state()['fetched_at'] or ''
        data = cached_olap(_cache_key('never', meta, never_version),
                           lambda: ga.never_buyers(store, period, meta))
        return jsonify({'meta': meta, 'data': data})
    except Exception as e:
        return _error(e)


@guests_bp.route('/api/guests/search')
def api_search():
    """Поиск гостя по телефону/карте/имени (ТЗ §12). ?q="""
    try:
        q = (request.args.get('q') or '').strip()
        if len(q) < 2:
            return jsonify({'guests': []})
        return jsonify({'guests': ga.search_guests(get_store(), q)})
    except Exception as e:
        return _error(e)


@guests_bp.route('/api/guests/guest/<guest_id>')
def api_guest_card(guest_id):
    """Карточка гостя (ТЗ §12)."""
    try:
        # Карточка — весь гость по всем барам (чеки в ней подписаны баром).
        store, period, meta, _venue = _ctx(by_venue=False)
        data = ga.guest_card(store, guest_id, period, meta)
        if data is None:
            return jsonify({'error': 'Гость не найден'}), 404
        return jsonify({'meta': meta, 'data': data})
    except Exception as e:
        return _error(e)


# ------------------------------------------------------------------ сервис

@guests_bp.route('/api/guests/sync', methods=['POST'])
@admin_required
def api_guests_sync():
    """Ручной запуск синхронизации витрины (админ).

    ?force=1 — пересинк и замороженных месяцев (полная перезаливка истории).
    Прогон идёт в фоне; прогресс — GET /api/guests/sync-status.
    """
    force = request.args.get('force') == '1'
    started = guest_sync.start_background_sync(force=force, tag='manual')
    if not started:
        return jsonify({'started': False, 'error': 'Синхронизация уже идёт',
                        'progress': guest_sync.get_sync_progress()}), 409
    return jsonify({'started': True, 'progress': guest_sync.get_sync_progress()})


@guests_bp.route('/api/guests/sync-status')
def api_guests_sync_status():
    """Состояние витрины: прогресс текущего прогона, покрытие, месяцы."""
    store = get_store()
    return jsonify({
        'progress': guest_sync.get_sync_progress(),
        'coverage': store.coverage(),
        'months': store.sync_state_map(),
        'never_cards': store.never_sync_state(),
    })
