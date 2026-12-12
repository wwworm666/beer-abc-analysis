"""Shelf-Life Cockpit — отдельная страница для управления сроками годности.

Расширяет данные `/api/stocks/expiry` полями для action layer:
- price (₽ за шт. из iiko nomenclature),
- risk_rub (stock × price),
- tier (expired/critical/urgent/watch/fresh/unknown),
- recommendations (уценка / перевод).

См. docs/expiration.md для формул.
"""

from flask import Blueprint, request, jsonify, render_template
import json
import time
import threading
from pathlib import Path
from datetime import date, datetime

from core.iiko_barcodes import get_barcode_map, invert_to_product_gtins
from core.expiry_recommend import recommend
from core.stock_consumption import WINDOW_DAYS, aggregate_consumption, window_meta
from core.stock_snapshot import get_stock_snapshot, get_stocks_nomenclature
from extensions import BARS
from core.venues_config import SITE_BARS

expiration_bp = Blueprint('expiration', __name__)

# In-memory TTL-кеш ответа /api/expiration/board.
# Ключ — нормализованная строка bars-параметра (например, "bar1,bar2" или "all").
# TTL=120 сек: балансы и обороты меняются медленно, риск списания — ещё медленнее.
# Force-refresh через ?force=1.
_BOARD_CACHE: dict[str, tuple[float, dict]] = {}
_BOARD_CACHE_TTL = 120  # секунды
_BOARD_CACHE_LOCK = threading.Lock()

_BASE_DIR = Path(__file__).resolve().parent.parent
_CHZ_CACHE_FILE = _BASE_DIR / 'chz_test' / 'debug' / 'chz_stock.json'

# Бар -> склад -> КПП — из таблицы баров core/venues_config.SITE_BARS (как в routes/stocks.py).
# КПП '' — у бара он не задан: своих партий ЧЗ нет, доска берёт партии юрлица («по юрлицу»).
_BAR_ID_MAP = {b['iiko_name']: b['bar_id'] for b in SITE_BARS}
_STORE_ID_MAP = {b['bar_id']: b['store_id'] for b in SITE_BARS}
_BAR_KPP_MAP = {b['bar_id']: b['kpp'] or '' for b in SITE_BARS}
_ID_TO_BAR = {v: k for k, v in _BAR_ID_MAP.items()}

DAYS_IN_PERIOD = WINDOW_DAYS  # окно расхода задаёт снимок сети; здесь — только значение по умолчанию


@expiration_bp.route('/expiration')
def expiration_page():
    """Страница Shelf-Life Cockpit."""
    return render_template('expiration.html', bars=BARS)


def _stock_level(stock: float, velocity: float) -> str:
    """Уровень запаса по дням хватания (дублирует логику routes/stocks.py)."""
    if velocity <= 0:
        return 'high'
    days_left = stock / velocity
    if days_left < 3:
        return 'low'
    if days_left < 7:
        return 'medium'
    return 'high'


def _build_bar_data(nomenclature, bar_id: str, fasovka_ids: set,
                    balances: list, ops: list, today: date,
                    window_days: int = DAYS_IN_PERIOD) -> dict:
    """Собрать data {product_id: {stock, outgoing, days_in_period, price}} по бару.

    `balances` и `ops` — общие списки по всей сети из снимка (core/stock_snapshot);
    остатки фильтруются по складу бара здесь, расход — по `primaryStore` записи в
    core/stock_consumption.aggregate_consumption (до 2026-09-10 расход считался по
    всей сети — S-01 в docs/technical/audits/STOCKS_AUDIT_2026-09-10.md). С 2026-09-20
    расход — продажи и списания бара: перемещение в другой бар не спрос (решение
    владельца, см. docs/stocks.md).

    price — себестоимость единицы (cost basis), считается как cost_sum / stock,
    где cost_sum — сумма из balances (поле `sum`), а stock — суммарный остаток.
    Это честная база для оценки риска списания: сколько денег уйдёт «в минус»
    при списании партии. Не цена продажи (sale price отсутствует в nomenclature).
    """
    target_store = _STORE_ID_MAP.get(bar_id)

    products = {}
    for b in balances:
        pid = b.get('product')
        if pid not in fasovka_ids:
            continue
        if b.get('store') != target_store:
            continue
        info = nomenclature.get(pid) or {}
        if pid not in products:
            products[pid] = {
                'name': info.get('name', pid),
                'category': info.get('category', 'Без поставщика'),
                'price': 0.0,
                'stock': 0.0,
                'cost_sum': 0.0,
                'outgoing': 0.0,
                'days_in_period': DAYS_IN_PERIOD,
            }
        products[pid]['stock'] += float(b.get('amount', 0) or 0)
        products[pid]['cost_sum'] += float(b.get('sum', 0) or 0)

    # Себестоимость за единицу = cost_sum / stock (если stock > 0).
    for pid, p in products.items():
        if p['stock'] > 0:
            p['price'] = round(p['cost_sum'] / p['stock'], 2)

    stats = aggregate_consumption(ops, products.keys(), target_store, today, window_days,
                                  stock_now={pid: p['stock'] for pid, p in products.items()})
    for pid, p in products.items():
        p['outgoing'] = stats[pid]['outgoing']
        p['days_in_period'] = stats[pid]['days_in_period']

    return products


def _shelf_batches(bar_batches: list[dict], stock: float) -> list[dict]:
    """Партии, которые физически могут лежать на полке (FIFO-покрытие остатка).

    Проблема: ЧЗ-кэш хранит ВСЕ приёмки GTIN (коды выводятся из оборота при
    приёмке и в ЧЗ никогда не «расходуются»), поэтому давно проданные партии
    остаются в данных и давали ложный «ближайший срок» (см. docs/expiration.md,
    changelog 2026-07-11).

    Модель: бар продаёт старые партии раньше (FEFO), значит текущий остаток iiko
    состоит из ПОСЛЕДНИХ приёмок. Формула: партии в порядке production_date
    от новых к старым (bar_batches уже так отсортирован), набираем их count,
    пока сумма не покроет stock; сроки считаем только по покрывающим партиям.

    Пример: партии (новые→старые) 30шт до 2027-04-15, 12шт до 2026-07-15;
    остаток 4 → покрывает первая партия → срок полки 2027-04-15, а не 2026-07-15.

    Если stock <= 0 или партий нет — возвращаем все партии (поведение как раньше).
    """
    if stock <= 0 or not bar_batches:
        return bar_batches
    need = stock
    covered = []
    for b in bar_batches:
        if need <= 0:
            break
        covered.append(b)
        need -= float(b.get('count', 0) or 0)
    return covered


def _bar_batches_for(chz_item: dict, target_kpp: str | None):
    """Партии этого GTIN для конкретного КПП (бара) или для всего юрлица (None).

    '' — у бара не задан КПП: своих партий нет (дальше сработает запасной вариант
    «по юрлицу» с пометкой в интерфейсе)."""
    bar_count = 0
    bar_batches = []
    if target_kpp == '':
        return bar_count, bar_batches
    if target_kpp:
        for slot in chz_item.get('by_kpp', []):
            if slot.get('kpp') == target_kpp:
                bar_count += slot.get('count', 0)
                for b in slot.get('batches', []):
                    bar_batches.append(b)
    else:
        bar_count = chz_item.get('count', 0)
        for b in chz_item.get('batches', []):
            bar_batches.append(b)
    return bar_count, bar_batches


@expiration_bp.route('/api/expiration/board', methods=['GET'])
def expiration_board():
    """Сводный board по 1..N барам.

    Параметры:
        bars=bar1,bar2 — список ID, либо bars=all → все бары сети.

    Ответ:
        {
            updated_at, chz_updated_at,
            window_days, window_from, window_to — окно расхода снимка (ISO, включительно),
            kpi: {risk_rub, critical_count, surplus_units},
            tier_counts: {expired, critical, urgent, watch, fresh, unknown},
            calendar: [{date, risk_rub}, ...30],
            items: [{...}, ...]
        }

    Каждый item: name, category, bar, gtin, stock, avg_sales, price,
    days_to_expiry, nearest_expiry, surplus, risk_rub, tier, recommendations,
    inferred_batches, has_chz_data.
    """
    bars_param = request.args.get('bars', 'all')
    force = request.args.get('force', '0') == '1'
    if bars_param == 'all':
        target_bar_ids = list(_STORE_ID_MAP.keys())
    else:
        target_bar_ids = [b.strip() for b in bars_param.split(',') if b.strip() in _STORE_ID_MAP]
    if not target_bar_ids:
        return jsonify({'error': 'Нет валидных bar_id в параметре bars'}), 400

    cache_key = ','.join(sorted(target_bar_ids))
    if not force:
        with _BOARD_CACHE_LOCK:
            entry = _BOARD_CACHE.get(cache_key)
        if entry and (time.time() - entry[0]) < _BOARD_CACHE_TTL:
            cached = dict(entry[1])
            cached['cache'] = {'hit': True, 'age_sec': int(time.time() - entry[0])}
            return jsonify(cached)

    # force=1 сбрасывает и кэш борда, и кэш снимка сети (кнопка «Обновить»).
    snapshot = get_stock_snapshot(force=force)
    if not snapshot:
        return jsonify({'error': 'iiko не отдал остатки или операции по складам. '
                                 'Данные не показаны, чтобы не выдать нули за факт.',
                        'code': 'iiko_unavailable'}), 503
    nomenclature = get_stocks_nomenclature()
    if not nomenclature:
        return jsonify({'error': 'Не удалось получить номенклатуру', 'code': 'nomenclature_unavailable'}), 503

    FASOVKA_GROUP_ID = '6103ecbf-e6f8-49fe-8cd2-6102d49e14a6'
    FASOVKA_GROUP_NAME = 'Напитки Фасовка'
    fasovka_ids = {
        pid for pid, info in nomenclature.items()
        if info.get('parentId') in (FASOVKA_GROUP_ID, FASOVKA_GROUP_NAME)
    }

    # Один снимок на всю сеть: остатки и операции по всем складам (кэш 120 с,
    # single-flight). Раньше операции качались отдельно на каждый бар, хотя
    # фильтр склада в get_store_operations_report не передаётся и приходила одна
    # и та же сетевая выгрузка четыре раза; скоуп делается по primaryStore.
    balances = snapshot['balances']
    ops = snapshot['operations']
    today = date.fromisoformat(snapshot['today'])   # одна дата и для расхода, и для сроков
    window_days = snapshot.get('window_days') or DAYS_IN_PERIOD
    bar_data = {
        bid: _build_bar_data(nomenclature, bid, fasovka_ids, balances, ops, today, window_days)
        for bid in target_bar_ids
    }

    # ЧЗ-кэш
    chz_by_gtin = {}
    chz_updated_at = None
    try:
        chz_updated_at = datetime.fromtimestamp(_CHZ_CACHE_FILE.stat().st_mtime).isoformat()
        with open(_CHZ_CACHE_FILE, encoding='utf-8') as f:
            for it in json.load(f):
                gtin = str(it.get('gtin', '')).zfill(14)
                chz_by_gtin[gtin] = it
    except (FileNotFoundError, json.JSONDecodeError, OSError) as e:
        print(f"[EXPIRATION] CHZ cache unavailable: {e}")

    barcode_map = get_barcode_map()
    product_to_gtins = invert_to_product_gtins(barcode_map)

    items = []

    # Сначала собираем «сырые» позиции по всем барам, потом считаем
    # transfer_candidates (нужны cross-bar данные).
    raw = []  # [(bar_id, product_id, item_dict)]
    for bar_id in target_bar_ids:
        target_kpp = _BAR_KPP_MAP.get(bar_id)
        for pid, data in bar_data[bar_id].items():
            stock = data['stock']
            days_in_period = data.get('days_in_period') or window_days
            velocity = data['outgoing'] / days_in_period if days_in_period > 0 else 0

            gtins = product_to_gtins.get(pid, [])
            matched_gtins = []
            bar_batches = []
            org_batches = []
            bar_chz_count = 0
            chz_total_count = 0
            for g in gtins:
                ci = chz_by_gtin.get(g)
                if not ci:
                    continue
                matched_gtins.append(g)
                chz_total_count += ci.get('count', 0)
                cnt, batches = _bar_batches_for(ci, target_kpp)
                bar_chz_count += cnt
                bar_batches.extend(batches)
                org_batches.extend(ci.get('batches', []))

            # Fallback «по юрлицу»: у части позиций в ЧЗ нет привязки приёмки
            # к бару (старые ОСУ-поставки без поштучных кодов, импорт без
            # ЭДО-УПД — см. docs/chz-stock-integration.md). Партии юрлица дают
            # те же сроки; в UI такая позиция помечается «по юрлицу».
            chz_scope = 'bar'
            if not bar_batches and org_batches:
                bar_batches = list(org_batches)
                chz_scope = 'org'

            bar_batches.sort(key=lambda b: b.get('production_date', ''), reverse=True)

            # Сроки считаем не по всем приёмкам, а по партиям, покрывающим
            # текущий остаток (FIFO) — иначе проданные партии дают ложный срок.
            shelf = _shelf_batches(bar_batches, stock)

            expirations = sorted({b['expiration_date'] for b in shelf if b.get('expiration_date')})
            productions = sorted({b['production_date'] for b in shelf if b.get('production_date')})

            has_chz = bool(matched_gtins) and bool(bar_batches)
            nearest_expiry = None
            days_to_expiry = None
            if expirations:
                future = [d for d in expirations if d >= today.isoformat()]
                nearest_expiry = future[0] if future else expirations[-1]
                try:
                    exp_date = datetime.strptime(nearest_expiry, "%Y-%m-%d").date()
                    days_to_expiry = (exp_date - today).days
                except ValueError:
                    pass

            raw.append((bar_id, pid, {
                'bar_id': bar_id,
                'bar': _ID_TO_BAR.get(bar_id, bar_id),
                'product_id': pid,
                'name': data['name'],
                'category': data['category'],
                'price': data['price'],
                'stock': round(stock, 1),
                'avg_sales': round(velocity, 2),
                'gtins': matched_gtins,
                'has_chz_data': has_chz,
                'chz_scope': chz_scope,
                'bar_chz_count': bar_chz_count,
                'chz_total_count': chz_total_count,
                'expiration_dates': expirations,
                'production_dates': productions,
                'inferred_batches': shelf,
                'nearest_expiry': nearest_expiry,
                'days_to_expiry': days_to_expiry,
            }))

    # Индекс кандидатов на перевод по product_id (другие бары с тем же товаром).
    candidates_by_pid: dict[str, list[dict]] = {}
    for bar_id, pid, it in raw:
        candidates_by_pid.setdefault(pid, []).append({
            'bar': it['bar'],
            'bar_id': bar_id,
            'velocity': it['avg_sales'],
            'stock': it['stock'],
            'stock_level': _stock_level(it['stock'], it['avg_sales']),
        })

    # Финальная сборка с tier/recommendations/risk_rub.
    tier_counts = {'expired': 0, 'critical': 0, 'urgent': 0, 'watch': 0, 'fresh': 0, 'unknown': 0}
    risk_rub_total = 0.0
    surplus_units_total = 0.0
    critical_count = 0

    for bar_id, pid, it in raw:
        # Кандидаты — другие бары с этим же товаром.
        cands = [c for c in candidates_by_pid.get(pid, []) if c['bar_id'] != bar_id]
        rec = recommend(it, cands)

        tier = rec['tier']
        surplus = rec['surplus']
        price = it['price']
        risk = round(surplus * price, 0) if surplus > 0 and price > 0 else 0

        tier_counts[tier] = tier_counts.get(tier, 0) + 1
        if tier in ('critical', 'expired'):
            critical_count += 1
        if tier != 'unknown' and tier != 'fresh':
            risk_rub_total += risk
            surplus_units_total += surplus

        it['tier'] = tier
        it['surplus'] = surplus
        it['risk_rub'] = int(risk)
        it['recommendation'] = rec
        items.append(it)

    # Сортировка: tier severity → days → risk
    tier_order = {'expired': 0, 'critical': 1, 'urgent': 2, 'watch': 3, 'fresh': 4, 'unknown': 5}

    def sort_key(it):
        return (
            tier_order.get(it['tier'], 99),
            it['days_to_expiry'] if it['days_to_expiry'] is not None else 9999,
            -it['risk_rub'],
        )

    items.sort(key=sort_key)

    response = {
        'updated_at': snapshot['fetched_at'],
        'chz_updated_at': chz_updated_at,
        'bars': [_ID_TO_BAR.get(b, b) for b in target_bar_ids],
        # Окно расхода снимка датами — подпись на странице «расход за 30 дней: 2 окт – 1 ноя 2026».
        **window_meta(snapshot),
        'kpi': {
            'risk_rub': int(round(risk_rub_total)),
            'critical_count': critical_count,
            'surplus_units': round(surplus_units_total, 1),
        },
        'tier_counts': tier_counts,
        'items': items,
        'cache': {'hit': False, 'age_sec': 0},
    }

    with _BOARD_CACHE_LOCK:
        _BOARD_CACHE[cache_key] = (time.time(), response)

    return jsonify(response)
