"""
Тесты эндпоинтов остатков /api/stocks/* (routes/stocks.py) после этапа 0
редизайна страницы «Заказы и остатки» (2026-09-10).

Self-runnable: `py -3 tests/test_stocks_routes.py` (совместимо с pytest).

Моков iiko нет: снимок сети и номенклатура подменяются атрибутами модуля
routes.stocks (get_stock_snapshot / get_stocks_nomenclature) на маленькие
синтетические данные — тот же приём, что в tests/test_me_routes.py. Краны
(taps_manager.get_bar_taps), карта штрихкодов и путь к кэшу ЧЗ тоже
подменяются, чтобы ответ не зависел от файлов на диске.

Что проверяется (нумерация — docs/technical/audits/STOCKS_AUDIT_2026-09-10.md):
- валидация ?bar=: нет параметра / неизвестный бар → 400 с known_bars;
- сбой iiko → явный 503 с кодом, а не пустой список (S-08);
- расход считается по складу выбранного бара через primaryStore записи
  (S-01), для «Общая» — по всей сети; перемещения из бара входят в расход;
- кухня = верхняя группа «ЕДА», а не белый список поставщиков и не единица
  измерения (S-18, S-28); единица — из mainUnit;
- позиция с остатком без операций в окне остаётся в списке (avg 0, «Высокий»);
- новинка: знаменатель периода = дни с первого прихода;
- фасовка по имени верхней группы (стиль XML) и по GUID группы;
- форма ответа order-board (прежние ключи + days_in_period/is_new/
  consumption_by_type) и таплиста.

Этапы 1–3 редизайна (раздел «этап 1» в конце файла):
- «в пути» по открытым заказам вычитается из рекомендации, черновик — нет;
  отрицательный физический остаток остаётся critical и не рекомендуется;
- сверка открытых заказов с приходными накладными по складу бара и дате;
- сбой файла заказов: доска отвечает 200 с orders_available = false;
- справочник поставщиков: написания склеивают группы, срок и дни доставки
  дают даты поставок и горизонт формулы, кратность не трогает кеги;
- фразы-причины согласованы с рекомендацией и секцией; кг и л не бывают slow;
  near_expiry с критичной срочностью попадает в decide; новинка без расхода.
"""

import atexit
import os
import shutil
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ['SESSION_COOKIE_SECURE'] = '0'

from flask import Flask  # noqa: E402
import routes.stocks as rs  # noqa: E402
from core.order_store import OrderStore, OrderStoreUnavailable  # noqa: E402
from core.supplier_directory import SupplierDirectory, DEFAULT_LEAD_TIME_DAYS  # noqa: E402
from extensions import BARS  # noqa: E402
from routes.stocks import stocks_bp  # noqa: E402

ENDPOINTS = ('order-board', 'kitchen', 'bottles', 'expiry', 'taplist')

# Склады — из карты модуля, чтобы тест не расходился с реализацией.
STORE_BOL = rs._STORE_ID_MAP['bar1']   # Большой пр. В.О
STORE_LIG = rs._STORE_ID_MAP['bar2']   # Лиговский
STORE_KRE = rs._STORE_ID_MAP['bar3']   # Кременчугская

BAR_BOL = 'Большой пр. В.О'
BAR_LIG = 'Лиговский'
BAR_KRE = 'Кременчугская'
BAR_ALL = 'Общая'

# Окно снимка: 06.10.2025 .. 05.11.2025, делитель 30 дней.
TODAY = '2025-11-05'
FETCHED_AT = '2025-11-05T10:00:00'
WINDOW = 30

# Заведомо несуществующий путь: кэша ЧЗ нет — сроки годности пустые, без ошибки.
NO_CHZ_FILE = Path(os.path.dirname(os.path.abspath(__file__))) / 'no_such_dir' / 'chz_stock.json'

P_BOTTLE = 'p-bottle'          # фасовка на двух складах, расход на обоих (S-01)
P_METRO = 'p-metro-bottle'     # поставщик «Метро», группа «Напитки Фасовка» — НЕ кухня
P_SAUCE = 'p-sauce'            # группа «ЕДА», поставщик не из старого белого списка, кг
P_OIL = 'p-oil'                # масло в литрах, группа «ЕДА» — кухня, не кега
P_KEG_LAGER = 'p-keg-lager'    # кега на кране Лиговского
P_KEG_STOUT = 'p-keg-stout'    # кега на Кременчугской, кранов у бара нет
P_IDLE = 'p-idle-bottle'       # остаток есть, операций в окне нет
P_NEW = 'p-new-bottle'         # новинка: первый приход 26.10, расход после
P_GUID = 'p-guid-bottle'       # фасовка с parentId = GUID группы (старая номенклатура)
P_DISH = 'p-dish'              # блюдо — остатков не имеет, пропускается
P_UNKNOWN = 'p-unknown'        # остаток есть, товара нет в номенклатуре — пропускается
P_NEG = 'p-neg-bottle'         # отрицательный остаток фасовки на Лиговском — critical
P_KEG_NEG = 'p-keg-neg'        # кега с отрицательным остатком на Кременчугской, не на кране
P_MOD = 'p-modifier'           # модификатор «порц» под «ЕДА» — остатков не имеет, пропускается
P_CAN = 'p-can-draft'          # банка в штуках под «Напитки Розлив» — не кега, пропускается

_DEFAULT = object()


def _nomenclature():
    return {
        P_BOTTLE: {'name': 'Пиво Светлое 0.5', 'category': 'ООО "Май"',
                   'parentId': 'Напитки Фасовка', 'type': 'GOODS', 'mainUnit': 'шт'},
        P_METRO: {'name': 'Кола 0.5', 'category': 'Метро',
                  'parentId': 'Напитки Фасовка', 'type': 'GOODS', 'mainUnit': 'шт'},
        P_SAUCE: {'name': 'Соус Барбекю', 'category': 'ИП Ромашка',
                  'parentId': 'ЕДА', 'type': 'GOODS', 'mainUnit': 'кг'},
        P_OIL: {'name': 'Масло подсолнечное', 'category': 'Метро',
                'parentId': 'ЕДА', 'type': 'GOODS', 'mainUnit': 'л'},
        P_KEG_LAGER: {'name': 'Кег Лагер Домашний, 30 л', 'category': 'ООО "Арбореал"',
                      'parentId': 'Напитки Розлив', 'type': 'GOODS', 'mainUnit': 'л'},
        P_KEG_STOUT: {'name': 'Кег Стаут Тёмный, 30 л', 'category': 'ООО "Арбореал"',
                      'parentId': 'Напитки Розлив', 'type': 'GOODS', 'mainUnit': 'л'},
        P_IDLE: {'name': 'Сидр Яблочный 0.33', 'category': 'Лента',
                 'parentId': 'Напитки Фасовка', 'type': 'GOODS', 'mainUnit': 'шт'},
        P_NEW: {'name': 'Лимонад Новый 0.5', 'category': 'Лента',
                'parentId': 'Напитки Фасовка', 'type': 'GOODS', 'mainUnit': 'шт'},
        P_GUID: {'name': 'Квас 1.0', 'category': 'Лента',
                 'parentId': rs.FASOVKA_GROUP_ID, 'type': 'GOODS', 'mainUnit': 'шт'},
        P_DISH: {'name': 'Бургер', 'category': 'Кухня',
                 'parentId': 'ЕДА', 'type': 'DISH', 'mainUnit': 'порц'},
        P_NEG: {'name': 'Тоник 0.2', 'category': 'Лента',
                'parentId': 'Напитки Фасовка', 'type': 'GOODS', 'mainUnit': 'шт'},
        P_KEG_NEG: {'name': 'Кег Портер Ночной, 30 л', 'category': 'ООО "Арбореал"',
                    'parentId': 'Напитки Розлив', 'type': 'GOODS', 'mainUnit': 'л'},
        P_MOD: {'name': 'Соус чесночный', 'category': None,
                'parentId': 'ЕДА', 'type': 'MODIFIER', 'mainUnit': 'порц'},
        P_CAN: {'name': 'Радлер б/а 0.45 ж/б', 'category': 'ООО "Арбореал"',
                'parentId': 'Напитки Розлив', 'type': 'GOODS', 'mainUnit': 'шт'},
    }


def _bal(store, product, amount, cost=0.0):
    """Запись balance/stores: остаток и его стоимость по складу."""
    return {'store': store, 'product': product, 'amount': amount, 'sum': cost}


def _balances():
    return [
        _bal(STORE_LIG, P_BOTTLE, 4.0, 400.0),
        _bal(STORE_BOL, P_BOTTLE, 9.0, 900.0),
        _bal(STORE_LIG, P_METRO, 30.0, 1500.0),
        _bal(STORE_LIG, P_SAUCE, 2.5, 250.0),
        _bal(STORE_LIG, P_OIL, 3.0, 300.0),
        _bal(STORE_KRE, P_OIL, 5.0, 500.0),
        _bal(STORE_LIG, P_KEG_LAGER, 18.0, 3600.0),
        _bal(STORE_KRE, P_KEG_STOUT, 30.0, 6000.0),
        _bal(STORE_LIG, P_IDLE, 6.0, 300.0),
        _bal(STORE_LIG, P_NEW, 13.0, 650.0),
        _bal(STORE_LIG, P_GUID, 7.0, 350.0),
        _bal(STORE_LIG, P_DISH, 1.0, 0.0),
        _bal(STORE_LIG, P_UNKNOWN, 5.0, 0.0),
        _bal(STORE_LIG, P_NEG, -1.0, 0.0),
        _bal(STORE_KRE, P_KEG_NEG, -3.0, 0.0),
        _bal(STORE_LIG, P_MOD, 2.0, 0.0),
        _bal(STORE_LIG, P_CAN, 12.0, 0.0),
    ]


def _op(product, store, amount, op_date, doc_type='SALES_DOCUMENT', incoming='false', total=None):
    """Запись storeOperations в виде iiko: amount строкой со знаком, incoming строкой.

    total — сумма строки накладной (поле sum): из неё считается цена единицы
    (core/purchase_price), по которой доска проверяет минимальный заказ поставщика.
    """
    record = {'product': product, 'primaryStore': store, 'amount': amount,
              'incoming': incoming, 'documentType': doc_type, 'date': op_date}
    if total is not None:
        record['sum'] = total
    return record


def _operations():
    return [
        # P_BOTTLE: приход в первый день окна (не новинка), продажи на Лиговском 45,
        # на Большом 60 + перемещение с Большого 30 (входит в расход Большого),
        # приход перемещения на Кременчугскую — не расход.
        # 20 шт за 2400 руб. → цена по накладной 120 руб. (себестоимость остатка дала бы 100)
        _op(P_BOTTLE, STORE_LIG, '20.000000000', '06.10.2025', 'INCOMING_INVOICE', 'true', total='2400.000000000'),
        _op(P_BOTTLE, STORE_LIG, '-30.000000000', '10.10.2025'),
        _op(P_BOTTLE, STORE_LIG, '-15.000000000', '20.10.2025'),
        _op(P_BOTTLE, STORE_BOL, '-60.000000000', '15.10.2025'),
        _op(P_BOTTLE, STORE_BOL, '-30.000000000', '18.10.2025', 'INTERNAL_TRANSFER'),
        _op(P_BOTTLE, STORE_KRE, '30.000000000', '18.10.2025', 'INTERNAL_TRANSFER', 'true'),
        _op(P_METRO, STORE_LIG, '-10.000000000', '12.10.2025'),
        _op(P_SAUCE, STORE_LIG, '-1.500000000', '15.10.2025', 'WRITEOFF_DOCUMENT'),
        _op(P_OIL, STORE_LIG, '-1.000000000', '15.10.2025', 'WRITEOFF_DOCUMENT'),
        _op(P_KEG_LAGER, STORE_LIG, '-12.000000000', '20.10.2025'),
        # P_NEW: первый приход 26.10 внутри окна, расход только после него →
        # новинка, делитель = (05.11 − 26.10) + 1 = 11 дней.
        _op(P_NEW, STORE_LIG, '24.000000000', '26.10.2025', 'INCOMING_INVOICE', 'true'),
        _op(P_NEW, STORE_LIG, '-5.000000000', '28.10.2025'),
        _op(P_NEW, STORE_LIG, '-6.000000000', '02.11.2025'),
        _op(P_GUID, STORE_LIG, '-3.000000000', '01.11.2025'),
    ]


def _snapshot(balances=None, operations=None):
    return {
        'balances': _balances() if balances is None else balances,
        'operations': _operations() if operations is None else operations,
        'today': TODAY,
        'date_from': '06.10.2025',
        'date_to': '05.11.2025',
        'window_days': WINDOW,
        'fetched_at': FETCHED_AT,
    }


# Краны: только у Лиговского (bar2). Кран 2 активен, но остатка по кеге нет.
_TAPS = {
    'bar2': [
        {'tap_number': 1, 'status': 'active', 'current_beer': 'Лагер Домашний'},
        {'tap_number': 2, 'status': 'active', 'current_beer': 'ИПА Хмельной'},
        {'tap_number': 3, 'status': 'empty', 'current_beer': None},
    ],
}


def _fake_bar_taps(bar_id):
    return {'bar_id': bar_id, 'taps': [dict(t) for t in _TAPS.get(bar_id, [])]}


def _make_app():
    app = Flask('test_stocks')
    app.register_blueprint(stocks_bp)
    return app


def _tmpdir(prefix):
    path = tempfile.mkdtemp(prefix=prefix)
    atexit.register(shutil.rmtree, path, ignore_errors=True)   # не оставлять мусор в temp
    return path


def _temp_order_store():
    return OrderStore(os.path.join(_tmpdir('stocks_orders_'), 'orders.json'))


def _temp_directory():
    """Справочник поставщиков без файла: действует стартовый набор (SEED_SUPPLIERS)."""
    return SupplierDirectory(os.path.join(_tmpdir('stocks_suppliers_'), 'suppliers.json'))


@contextmanager
def _patched(snapshot=_DEFAULT, nomenclature=_DEFAULT, order_store=_DEFAULT, directory=_DEFAULT):
    """Подменить источники данных routes.stocks; отдаёт тестовый клиент.

    Хранилище заказов — временное (пустое), чтобы доска не зависела от
    data/orders.json; order_store=callable подменяет фабрику целиком.
    Справочник поставщиков — временный (стартовый набор), directory=SupplierDirectory.
    """
    saved = {name: getattr(rs, name) for name in
             ('get_stock_snapshot', 'get_stocks_nomenclature', 'get_barcode_map', '_CHZ_CACHE_FILE',
              'get_order_store', 'get_supplier_directory')}
    snap = _snapshot() if snapshot is _DEFAULT else snapshot
    nom = _nomenclature() if nomenclature is _DEFAULT else nomenclature
    store = _temp_order_store() if order_store is _DEFAULT else order_store
    rs.get_stock_snapshot = lambda *a, **k: snap
    rs.get_stocks_nomenclature = lambda *a, **k: nom
    rs.get_barcode_map = lambda *a, **k: {}
    rs._CHZ_CACHE_FILE = NO_CHZ_FILE
    rs.get_order_store = store if callable(store) else (lambda: store)
    directory_obj = _temp_directory() if directory is _DEFAULT else directory
    rs.get_supplier_directory = lambda: directory_obj
    # Атрибут экземпляра перекрывает метод класса; снимается в finally.
    rs.taps_manager.get_bar_taps = _fake_bar_taps
    try:
        yield _make_app().test_client()
    finally:
        for name, value in saved.items():
            setattr(rs, name, value)
        rs.taps_manager.__dict__.pop('get_bar_taps', None)


def _get(client, endpoint, bar=None):
    url = f'/api/stocks/{endpoint}'
    if bar is not None:
        url += f'?bar={bar}'
    r = client.get(url)
    return r.status_code, r.get_json()


def _by_id(payload):
    return {it['product_id']: it for it in payload['items']}


# --- валидация ?bar= -----------------------------------------------------------

def test_bar_required_400():
    with _patched() as c:
        for ep in ENDPOINTS:
            code, d = _get(c, ep)
            assert code == 400, (ep, code, d)
            assert d and 'error' in d, (ep, d)


def test_unknown_bar_400_with_known_bars():
    with _patched() as c:
        for ep in ENDPOINTS:
            code, d = _get(c, ep, 'Ливонский')
            assert code == 400, (ep, code, d)
            assert d['known_bars'] == list(BARS) + [BAR_ALL], (ep, d)
            assert 'Ливонский' in d['error']


# --- сбой iiko: явный 503, а не пустой список (S-08) ---------------------------

def test_snapshot_none_503():
    with _patched(snapshot=None) as c:
        for ep in ENDPOINTS:
            for bar in (BAR_LIG, BAR_ALL):
                code, d = _get(c, ep, bar)
                assert code == 503, (ep, bar, code, d)
                assert d['code'] == 'iiko_unavailable', (ep, bar, d)
                assert d['error']


def test_empty_balances_503():
    with _patched(snapshot=_snapshot(balances=[])) as c:
        for ep in ENDPOINTS:
            code, d = _get(c, ep, BAR_LIG)
            assert code == 503, (ep, code, d)
            assert d['code'] == 'empty_balances', (ep, d)


def test_nomenclature_none_503():
    with _patched(nomenclature=None) as c:
        for ep in ENDPOINTS:
            code, d = _get(c, ep, BAR_LIG)
            assert code == 503, (ep, code, d)
            assert d['code'] == 'nomenclature_unavailable', (ep, d)


# --- S-01: расход по складу выбранного бара, «Общая» — сеть -------------------

def test_consumption_scope_store_vs_network():
    """Один товар на двух складах: Лиговский видит только свой primaryStore.

    Лиговский: 30 + 15 = 45 / 30 дн = 1.5; Большой: продажи 60 / 30 = 2.0, а уехавшие
    перемещением 30 в расход не входят (решение владельца 2026-09-20) и показаны
    отдельно; Общая: 105 / 30 = 3.5. Приход перемещения на Кременчугскую расходом
    не считается.
    """
    with _patched() as c:
        code, lig = _get(c, 'order-board', BAR_LIG)
        assert code == 200, lig
        assert lig['consumption_scope'] == 'store'
        it = _by_id(lig)[P_BOTTLE]
        assert it['stock'] == 4.0
        assert it['avg_sales'] == 1.5
        assert it['consumption_by_type'] == {'SALES_DOCUMENT': 45.0}
        assert it['transferred_out'] == 0.0

        code, bol = _get(c, 'order-board', BAR_BOL)
        assert code == 200, bol
        it = _by_id(bol)[P_BOTTLE]
        assert it['stock'] == 9.0
        assert it['avg_sales'] == 2.0                      # 60 продаж / 30 дн., без перемещения
        assert it['consumption_by_type'] == {'SALES_DOCUMENT': 60.0}
        assert it['transferred_out'] == 30.0               # уехало соседям, видно отдельно

        code, net = _get(c, 'order-board', BAR_ALL)
        assert code == 200, net
        assert net['consumption_scope'] == 'network'
        it = _by_id(net)[P_BOTTLE]
        assert it['stock'] == 13.0
        assert it['avg_sales'] == 3.5
        assert it['consumption_by_type'] == {'SALES_DOCUMENT': 105.0}

        # Тот же скоуп во вкладках: бутылки и сроки годности.
        for ep in ('bottles', 'expiry'):
            _, d_lig = _get(c, ep, BAR_LIG)
            _, d_net = _get(c, ep, BAR_ALL)
            assert d_lig['consumption_scope'] == 'store'
            assert d_net['consumption_scope'] == 'network'
            assert _by_id(d_lig)[P_BOTTLE]['avg_sales'] == 1.5, ep
            assert _by_id(d_net)[P_BOTTLE]['avg_sales'] == 3.5, ep

        # На Кременчугской остатка нет — позиции нет, хотя операция по складу была.
        _, kre = _get(c, 'bottles', BAR_KRE)
        assert P_BOTTLE not in _by_id(kre)


# --- кухня = верхняя группа «ЕДА» (S-18, S-28) ----------------------------------

def test_kitchen_by_top_group_not_supplier():
    with _patched() as c:
        code, kitchen = _get(c, 'kitchen', BAR_LIG)
        assert code == 200, kitchen
        by = _by_id(kitchen)
        assert set(by) == {P_SAUCE, P_OIL}, sorted(by)
        assert by[P_SAUCE]['unit'] == 'кг'          # из mainUnit
        assert by[P_SAUCE]['category'] == 'ИП Ромашка'
        assert by[P_SAUCE]['avg_sales'] == 0.05      # 1.5 / 30
        assert by[P_OIL]['unit'] == 'л'
        assert P_METRO not in by                     # «Метро» + «Напитки Фасовка» — не кухня

        _, board = _get(c, 'order-board', BAR_LIG)
        types = {pid: it['type'] for pid, it in _by_id(board).items()}
        assert types[P_SAUCE] == 'kitchen'
        assert types[P_OIL] == 'kitchen'             # литры не делают масло кегой
        assert types[P_METRO] == 'bottle'
        assert types[P_KEG_LAGER] == 'draft'
        assert P_DISH not in types
        assert P_UNKNOWN not in types
        assert P_MOD not in types                    # модификатор под «ЕДА» — не кухня
        assert P_CAN not in types                    # банка в штуках под «Розлив» — не кега
        assert P_MOD not in by
        assert _by_id(board)[P_SAUCE]['unit'] == 'кг'


# --- позиция без операций в окне не исчезает ----------------------------------

def test_idle_item_stays_with_zero_consumption():
    with _patched() as c:
        for ep in ('bottles', 'expiry', 'order-board'):
            _, d = _get(c, ep, BAR_LIG)
            it = _by_id(d).get(P_IDLE)
            assert it is not None, (ep, sorted(_by_id(d)))
            assert it['stock'] == 6.0
            assert it['avg_sales'] == 0
            assert it['days_in_period'] == WINDOW
            assert it['is_new'] is False
            if ep == 'order-board':
                assert it['velocity'] == 'dead'
                assert it['urgency'] == 'low'
                assert it['recommended'] == 0
                assert it['days_left'] is None
            else:
                assert it['stock_level'] == 'high'


# --- новинка: делитель — дни с первого прихода -------------------------------

def test_new_item_days_in_period():
    with _patched() as c:
        for ep in ('bottles', 'expiry', 'order-board'):
            _, d = _get(c, ep, BAR_LIG)
            by = _by_id(d)
            new = by[P_NEW]
            assert new['is_new'] is True, ep
            assert new['days_in_period'] == 11, ep
            assert new['days_in_period'] < WINDOW
            assert new['avg_sales'] == 1.0, ep       # (5 + 6) / 11
            old = by[P_BOTTLE]                       # приход в первый день окна — не новинка
            assert old['is_new'] is False
            assert old['days_in_period'] == WINDOW


# --- фасовка по имени группы (XML) и по GUID -----------------------------------

def test_fasovka_by_parent_name_and_guid():
    with _patched() as c:
        for ep in ('bottles', 'expiry'):
            code, d = _get(c, ep, BAR_LIG)
            assert code == 200, d
            by = _by_id(d)
            assert set(by) == {P_BOTTLE, P_METRO, P_IDLE, P_NEW, P_GUID, P_NEG}, (ep, sorted(by))
            assert by[P_METRO]['category'] == 'Метро'
        _, kitchen = _get(c, 'kitchen', BAR_LIG)
        assert not ({P_METRO, P_GUID} & set(_by_id(kitchen)))

        _, expiry = _get(c, 'expiry', BAR_LIG)
        it = _by_id(expiry)[P_METRO]
        assert it['has_chz_data'] is False
        assert it['gtins'] == [] and it['expiration_dates'] == []
        assert it['nearest_expiry'] is None and it['days_to_expiry'] is None
        assert expiry['chz_updated_at'] is None
        assert expiry['matched_items'] == 0
        assert expiry['near_expiry_count'] == 0


# --- форма ответов ---------------------------------------------------------------

ORDER_BOARD_KEYS = {
    'bar', 'updated_at', 'chz_updated_at', 'consumption_scope', 'window_days',
    'window_from', 'window_to',                                  # окно расхода датами для подписи
    'safety_days', 'near_expiry_block_days', 'slow_mover_weekly_sales',
    'fast_mover_weekly_sales', 'total_items', 'critical_count', 'high_count',
    'medium_count', 'active_count', 'slow_count', 'dead_count',
    'recommended_total', 'on_order_count', 'draft_count', 'decide_count', 'idle_count', 'today',
    'orders_available', 'orders_error', 'items',
    'suppliers', 'min_order_max_extra_days',                      # минимальный заказ поставщика
}
ORDER_ITEM_KEYS = {
    'product_id', 'type', 'name', 'supplier', 'unit', 'stock', 'avg_sales',
    'weekly_sales', 'days_in_period', 'is_new', 'consumption_by_type', 'velocity',
    'days_left', 'lead_time_days', 'pack_size', 'recommended', 'urgency',
    'nearest_expiry', 'days_to_expiry',
    'on_order', 'effective_stock', 'open_orders', 'draft_qty',   # этап 1: заказы поставщикам
    'supplier_raw', 'supplier_is_default', 'self_pickup', 'days_to_delivery', 'horizon_days',
    'expected_delivery', 'next_delivery', 'target_stock', 'last_incoming',
    'reason', 'reason_code', 'section',                          # этапы 2-3: экран «К заказу»
    'transferred_out',                                           # уехало в другие бары, не расход
    'price', 'price_source', 'price_date', 'line_sum',           # минимальный заказ: цена и сумма
    'recommended_base', 'min_order_extra_days',
}


def test_order_board_shape_and_totals():
    with _patched() as c:
        code, d = _get(c, 'order-board', BAR_LIG)
        assert code == 200, d
        assert ORDER_BOARD_KEYS <= set(d), ORDER_BOARD_KEYS - set(d)
        assert d['bar'] == BAR_LIG
        assert d['updated_at'] == FETCHED_AT
        assert d['chz_updated_at'] is None
        assert d['window_days'] == WINDOW
        # окно расхода датами (сегодня − 30 … сегодня) — подпись «за 30 дней: 6 окт – 5 ноя 2025»
        assert (d['window_from'], d['window_to']) == ('2025-10-06', TODAY)
        assert d['safety_days'] == rs.SAFETY_DAYS
        assert d['near_expiry_block_days'] == rs.NEAR_EXPIRY_BLOCK_DAYS
        assert d['slow_mover_weekly_sales'] == rs.SLOW_MOVER_WEEKLY_SALES
        assert d['fast_mover_weekly_sales'] == rs.FAST_MOVER_WEEKLY_SALES

        items = d['items']
        assert d['total_items'] == len(items) == 9
        for it in items:
            assert ORDER_ITEM_KEYS <= set(it), ORDER_ITEM_KEYS - set(it)
            assert isinstance(it['consumption_by_type'], dict)
        assert d['recommended_total'] == sum(it['recommended'] for it in items)
        assert d['critical_count'] == sum(1 for it in items if it['urgency'] == 'critical') == 1
        assert d['high_count'] == 0
        assert d['medium_count'] == 1
        assert d['active_count'] == 6     # fast: P_BOTTLE, P_NEW; regular: P_METRO, P_KEG_LAGER, P_SAUCE (кг), P_OIL (л)
        assert d['slow_count'] == 1       # P_GUID: 0.7 шт в неделю; кг и л slow не бывают
        assert d['dead_count'] == 2       # P_IDLE, P_NEG
        assert d['orders_available'] is True and d['orders_error'] is None

        # Отрицательный остаток — critical раньше любой скорости, рекомендация 0, первая строка.
        neg = _by_id(d)[P_NEG]
        assert neg['stock'] == -1.0 and neg['urgency'] == 'critical'
        assert neg['velocity'] == 'dead' and neg['recommended'] == 0
        assert items[0]['product_id'] == P_NEG

        # Расчёт для P_BOTTLE (ООО "Май": срок 2 дня доставки, пн–пт, кратность 1).
        # Сегодня ср 05.11.2025: ближайшая поставка пт 07.11 (2 дня), следующая пн 10.11
        # (горизонт 5 дней); target = 1.5 × (5 + 3) = 12; deficit = 12 − 4 = 8 → 8;
        # days_left = 4 / 1.5 = 2.67 — меньше 2 + 3 → medium.
        it = _by_id(d)[P_BOTTLE]
        assert it['velocity'] == 'fast'
        assert it['weekly_sales'] == 10.5
        assert it['lead_time_days'] == 2 and it['pack_size'] == 1
        assert it['days_to_delivery'] == 2 and it['horizon_days'] == 5
        assert it['expected_delivery'] == '2025-11-07' and it['next_delivery'] == '2025-11-10'
        assert it['target_stock'] == 12.0
        assert it['recommended'] == 8
        assert it['urgency'] == 'medium'
        assert it['days_left'] == 2.7
        assert it['supplier'] == 'ООО "Май"' and it['supplier_is_default'] is False
        assert it['section'] == 'decide' and it['reason_code'] == 'order'
        assert it['reason'] == 'до поставки пн 10.11 нужно 12 шт (1.5 в день × 8 дн. с запасом), есть 4: заказать 8 к пт 07.11'
        assert it['last_incoming'] == {'date': '2025-10-06', 'amount': 20.0}
        assert items[1]['product_id'] == P_BOTTLE     # сортировка: срочность, потом days_left
        assert d['recommended_total'] == 8
        assert d['decide_count'] == 2                 # P_NEG (остаток < 0) и P_BOTTLE
        assert d['idle_count'] == 2                   # slow: P_GUID; dead: P_IDLE (P_NEG — в decide)


def test_negative_stock_in_tabs():
    """Отрицательный остаток без расхода: уровень 'high' — известный пробел S-19."""
    with _patched() as c:
        _, d = _get(c, 'bottles', BAR_LIG)
        it = _by_id(d)[P_NEG]
        assert it['stock'] == -1.0 and it['avg_sales'] == 0
        assert it['stock_level'] == 'high'


def test_stock_tabs_shape():
    with _patched() as c:
        for ep in ('kitchen', 'bottles', 'expiry'):
            code, d = _get(c, ep, BAR_LIG)
            assert code == 200, (ep, d)
            assert d['bar'] == BAR_LIG
            assert d['updated_at'] == FETCHED_AT, ep
            assert d['consumption_scope'] == 'store'
            assert d['window_days'] == WINDOW
            assert (d['window_from'], d['window_to']) == ('2025-10-06', TODAY), ep
            assert d['total_items'] == len(d['items'])
            assert d['low_stock_count'] == sum(1 for it in d['items'] if it['stock_level'] == 'low')
            for it in d['items']:
                for key in ('product_id', 'name', 'category', 'unit', 'stock',
                            'avg_sales', 'days_in_period', 'is_new', 'stock_level'):
                    assert key in it, (ep, key)


# --- таплист ---------------------------------------------------------------------

def test_taplist_bar_with_active_taps():
    with _patched() as c:
        code, d = _get(c, 'taplist', BAR_LIG)
        assert code == 200, d
        assert d['updated_at'] == FETCHED_AT
        assert d['active_taps_count'] == 2
        by = {t['beer_name']: t for t in d['taps']}
        assert set(by) == {'Лагер Домашний', 'ИПА Хмельной'}, sorted(by)

        lager = by['Лагер Домашний']
        assert lager['remaining_liters'] == 18.0
        assert lager['on_tap'] is True
        assert lager['stock_level'] == 'medium'      # 10 <= 18 < 25
        assert lager['tap_numbers'] == '1' and lager['taps_count'] == 1

        # Активный кран без остатка в iiko: ноль литров, но на кране.
        ipa = by['ИПА Хмельной']
        assert ipa['remaining_liters'] == 0
        assert ipa['on_tap'] is True
        assert ipa['stock_level'] == 'low'
        assert ipa['tap_numbers'] == '2'

        assert d['taps'][0]['beer_name'] == 'ИПА Хмельной'   # сортировка по остатку
        assert d['total_items'] == 2
        assert d['total_liters'] == 18.0
        assert d['low_stock_count'] == 1
        assert d['negative_stock_count'] == 0


def test_taplist_without_taps_only_goods_liters_excluding_kitchen():
    """Кранов нет — показываем все кеги склада, но не кухонное масло в литрах."""
    with _patched() as c:
        code, d = _get(c, 'taplist', BAR_KRE)
        assert code == 200, d
        assert d['active_taps_count'] == 0
        by = {t['beer_name']: t for t in d['taps']}
        assert set(by) == {'Стаут Тёмный', 'Портер Ночной'}, sorted(by)
        assert 'Масло подсолнечное' not in by
        assert 'Радлер б/а 0.45 ж/б' not in by         # штуки под «Розлив» — не кега
        stout = by['Стаут Тёмный']
        assert stout['remaining_liters'] == 30.0
        assert stout['on_tap'] is False
        assert stout['stock_level'] == 'high'
        assert stout['tap_numbers'] == '—' and stout['taps_count'] == 0
        porter = by['Портер Ночной']
        assert porter['remaining_liters'] == -3.0
        assert porter['stock_level'] == 'negative'
        assert d['taps'][0]['beer_name'] == 'Портер Ночной'   # отрицательный — первым
        assert d['negative_stock_count'] == 1
        assert d['low_stock_count'] == 1                       # negative входит в low
        assert d['total_liters'] == 30.0                       # минус не вычитается


def test_taplist_network():
    with _patched() as c:
        code, d = _get(c, 'taplist', BAR_ALL)
        assert code == 200, d
        assert d['bar'] == BAR_ALL
        assert d['updated_at'] == FETCHED_AT
        names = {t['beer_name'] for t in d['taps']}
        # Фильтр по кранам действует посклада: кеги бара без кранов видны и в сети.
        assert names == {'Лагер Домашний', 'ИПА Хмельной', 'Стаут Тёмный', 'Портер Ночной'}, sorted(names)
        assert 'Масло подсолнечное' not in names
        by = {t['beer_name']: t for t in d['taps']}
        assert by['Стаут Тёмный']['on_tap'] is False
        assert by['Лагер Домашний']['on_tap'] is True
        assert d['active_taps_count'] == 2
        assert d['total_items'] == 4
        assert d['total_liters'] == 48.0                       # 18 + 30, минус не вычитается
        assert d['negative_stock_count'] == 1


# --- этап 1: заказы поставщикам на доске (S-10..S-13) ---------------------------

USER = {'login': 'anna', 'display_name': 'Анна'}


def _order_item(pid, bar, qty, name='x', unit='шт', kind='bottle'):
    return {'product_id': pid, 'bar': bar, 'qty': qty, 'name': name, 'unit': unit, 'kind': kind}


def test_order_board_on_order_reduces_recommendation():
    """Открытый заказ вычитается из рекомендации, но не из «хватит дн.».

    P_BOTTLE на Лиговском: остаток 4, расход 1.5/день, ООО "Май" (горизонт 5 дн.):
    без заказа → рекомендация 8, срочность medium (см. test_order_board_shape_and_totals);
    с заказом 10 в пути → effective 14 ≥ target 12 → рекомендация 0, срочность low,
    days_left по-прежнему 4 / 1.5 = 2.7. Заказ на Большой — только в «Общая» (сумма).
    """
    store = _temp_order_store()
    store.set_draft_items('ООО "Май"', [_order_item(P_BOTTLE, BAR_LIG, 10), _order_item(P_BOTTLE, BAR_BOL, 6)], USER)
    order = store.send('ООО "Май"', USER, expected_at='2025-11-07')
    with _patched(order_store=store) as c:
        code, d = _get(c, 'order-board', BAR_LIG)
        assert code == 200, d
        it = _by_id(d)[P_BOTTLE]
        assert it['stock'] == 4.0 and it['on_order'] == 10.0 and it['effective_stock'] == 14.0
        assert it['recommended'] == 0 and it['urgency'] == 'low'
        assert it['days_left'] == 2.7
        assert it['reason_code'] == 'in_transit' and it['section'] == 'ok'
        assert it['reason'] == 'в пути 10 шт: с ним хватит до поставки пн 10.11'
        assert it['open_orders'] == [{'order_id': order['id'], 'supplier': 'ООО "Май"', 'qty': 10.0,
                                      'expected_at': '2025-11-07', 'status': 'sent'}]
        assert d['on_order_count'] == 1 and d['recommended_total'] == 0
        # у остальных позиций «в пути» нет
        assert all(x['on_order'] == 0 for x in d['items'] if x['product_id'] != P_BOTTLE)

        code, d = _get(c, 'order-board', BAR_BOL)
        assert _by_id(d)[P_BOTTLE]['on_order'] == 6.0
        code, d = _get(c, 'order-board', BAR_ALL)
        it = _by_id(d)[P_BOTTLE]
        assert it['on_order'] == 16.0 and it['effective_stock'] == 29.0
        assert len(it['open_orders']) == 2

        # «приехало» не закрывает «в пути»; отмена — закрывает
        store.mark_received(order['id'], USER)
        code, d = _get(c, 'order-board', BAR_LIG)
        assert _by_id(d)[P_BOTTLE]['on_order'] == 10.0
        assert _by_id(d)[P_BOTTLE]['open_orders'][0]['status'] == 'received'
        store.cancel(order['id'], USER)
        code, d = _get(c, 'order-board', BAR_LIG)
        it = _by_id(d)[P_BOTTLE]
        assert it['on_order'] == 0 and it['recommended'] == 8 and it['urgency'] == 'medium'
        assert d['on_order_count'] == 0


def test_order_board_negative_stock_orders_from_empty_shelf():
    """Минус в остатке = товара на полке нет: заказываем полную цель, полка — ноль."""
    store = _temp_order_store()
    store.set_draft_items('Лента', [_order_item(P_NEG, BAR_LIG, 5)], USER)
    store.send('Лента', USER)
    with _patched(order_store=store) as c:
        code, d = _get(c, 'order-board', BAR_LIG)
        it = _by_id(d)[P_NEG]
        # полка считается пустой: −1 не вычитается ещё раз, в пути 5 → 0 + 5
        assert it['stock'] == -1.0 and it['shelf_stock'] == 0.0
        assert it['on_order'] == 5.0 and it['effective_stock'] == 5.0
        assert it['days_left'] is None                     # расхода нет — считать не из чего
        assert it['urgency'] == 'critical'                 # учётная ошибка всё равно наверху
        assert it['section'] == 'decide'
        assert d['items'][0]['product_id'] == P_NEG
        # у P_NEG расхода в окне нет (velocity dead) — заказывать нечего, но минус назван
        assert it['recommended'] == 0 and it['reason_code'] == 'negative_stock'
        assert 'проверьте учёт' in it['reason']


def test_order_board_negative_stock_with_consumption_is_ordered():
    """Минус у расходуемого товара: рекомендация считается от нуля, а не от минуса."""
    balances = [b for b in _balances() if b['product'] != P_BOTTLE]
    balances.append(_bal(STORE_LIG, P_BOTTLE, -2.0, 0.0))
    with _patched(snapshot=_snapshot(balances=balances)) as c:
        code, d = _get(c, 'order-board', BAR_LIG)
        it = _by_id(d)[P_BOTTLE]
        assert it['stock'] == -2.0 and it['shelf_stock'] == 0.0
        # нужно 12 шт (1.5 в день × 8 дн.), на полке ноль → заказать 12, а не 14
        assert it['target_stock'] == 12.0 and it['recommended'] == 12
        assert it['urgency'] == 'critical' and it['section'] == 'decide'
        assert it['reason_code'] == 'order' and 'остаток -2 шт' in it['reason']
        assert 'проверьте учёт' in it['reason'] and 'полка пустая' in it['reason']
        assert 'есть 0: заказать 12' in it['reason']


def test_order_board_draft_qty_per_bar():
    store = _temp_order_store()
    store.set_draft_items('ООО "Май"', [_order_item(P_BOTTLE, BAR_LIG, 3), _order_item(P_BOTTLE, BAR_BOL, 2)], USER)
    store.set_draft_items('Лента', [_order_item(P_IDLE, BAR_LIG, 1)], USER)
    with _patched(order_store=store) as c:
        _, lig = _get(c, 'order-board', BAR_LIG)
        assert _by_id(lig)[P_BOTTLE]['draft_qty'] == 3.0
        assert _by_id(lig)[P_IDLE]['draft_qty'] == 1.0
        assert lig['draft_count'] == 2
        _, bol = _get(c, 'order-board', BAR_BOL)
        assert _by_id(bol)[P_BOTTLE]['draft_qty'] == 2.0 and bol['draft_count'] == 1
        _, net = _get(c, 'order-board', BAR_ALL)
        assert _by_id(net)[P_BOTTLE]['draft_qty'] == 5.0      # для «Общая» — сумма, только показ
        # черновик не влияет на рекомендацию (в пути — только отправленное)
        assert _by_id(lig)[P_BOTTLE]['recommended'] == 8 and _by_id(lig)[P_BOTTLE]['on_order'] == 0


def test_reading_board_twice_does_not_consume_invoice():
    """E03. Одна накладная на 4 шт. после двух заказов 4 и 8 в одном баре."""
    invoice = _op(P_BOTTLE, STORE_LIG, '4.0', '10.12.2026', doc_type='INCOMING_INVOICE', incoming='true')
    snap = _snapshot(operations=[invoice])
    snap.update(today='2026-12-11', date_from='11.11.2026', date_to='11.12.2026')
    for already_posted in (False, True):
        store = _temp_order_store()
        data = store._load()
        data['orders'] = [
            {'id': f'ord-{day}', 'supplier': 'Тест', 'status': 'sent',
             'sent_at': f'2026-12-{day:02d}T10:00:00', 'items': [_order_item(P_BOTTLE, BAR_LIG, qty)]}
            for day, qty in ((8, 4), (9, 8))]
        if already_posted:
            data['orders'][0].update(status='posted', posted_at='2026-12-10T10:00:00')
            data['orders'][0]['items'][0]['posted_at'] = '2026-12-10'
        store._save(data)
        path = Path(store.data_file)
        before, mtime = path.read_bytes(), path.stat().st_mtime_ns
        for bar in [BAR_LIG, BAR_ALL, BAR_LIG, BAR_BOL, BAR_LIG]:
            with _patched(order_store=OrderStore(store.data_file), snapshot=snap) as client:
                code, board = _get(client, 'order-board', bar)
            assert code == 200, board
            row = _by_id(board)[P_BOTTLE]
            assert row['on_order'] == (0 if bar == BAR_BOL else 8 if already_posted else 12)
            assert path.read_bytes() == before and path.stat().st_mtime_ns == mtime
            if bar == BAR_BOL:
                assert not row['needs_reconciliation'] and board['reconciliation_count'] == 0
                continue
            assert row['needs_reconciliation'] and row['section'] == 'decide'
            assert row['effective_stock'] is None and row['recommended'] is None
            assert row['reason_code'] == 'reconcile' and 'свер' in row['reason'].lower()
            assert board['reconciliation_count'] == 1
            assert board['ambiguous_reconciliation_count'] == int(not already_posted)
            assert row['ambiguous_reconciliation'] == (not already_posted)
            for order in row['open_orders']:
                assert order['invoice_candidates'] == [{'bar': BAR_LIG, 'date': '2026-12-10', 'amount': 4.0}]
        assert store.get_order('ord-9')['status'] == 'sent'
        store.mark_received('ord-9', USER)
        store.close('ord-9', USER)
        assert store.open_quantities(BAR_LIG).get(P_BOTTLE, 0) == (0 if already_posted else 4)


def test_order_board_reports_incoming_invoice_without_posting():
    """Приход после отправки даёт подсказку только по нужному складу."""
    store = _temp_order_store()
    data = store._load()
    data['orders'] = [
        {'id': 'before', 'supplier': 'Лента', 'status': 'sent', 'sent_at': '2025-10-25T10:00:00',
         'expected_at': '2025-10-27',
         'items': [{'product_id': P_NEW, 'bar': BAR_LIG, 'name': 'Лимонад', 'unit': 'шт', 'qty': 24}]},
        {'id': 'after', 'supplier': 'Лента', 'status': 'sent', 'sent_at': '2025-10-27T10:00:00',
         'expected_at': '2025-10-29',
         'items': [{'product_id': P_NEW, 'bar': BAR_LIG, 'name': 'Лимонад', 'unit': 'шт', 'qty': 12}]},
        {'id': 'other-bar', 'supplier': 'Лента', 'status': 'sent', 'sent_at': '2025-10-25T10:00:00',
         'items': [{'product_id': P_NEW, 'bar': BAR_KRE, 'name': 'Лимонад', 'unit': 'шт', 'qty': 6}]},
    ]
    store._save(data)
    with _patched(order_store=store) as c:
        code, d = _get(c, 'order-board', BAR_LIG)
        assert code == 200, d
        it = _by_id(d)[P_NEW]
        assert it['on_order'] == 36.0 and it['needs_reconciliation']
        before, after = it['open_orders']
        assert before['order_id'] == 'before' and before['invoice_candidates'][0]['date'] == '2025-10-26'
        assert after['order_id'] == 'after' and 'invoice_candidates' not in after
    assert store.get_order('before')['status'] == 'sent'
    assert store.get_order('after')['status'] == 'sent'
    assert store.get_order('other-bar')['status'] == 'sent'   # склад Кременчугской: прихода не было


def test_order_board_uses_supplier_directory():
    """Алиас склеивает написания, срок и дни доставки меняют горизонт и дату поставки.

    «ИП Ромашка» (P_SAUCE, кухня) заведён как алиас «Ромашка» с доставкой только по
    понедельникам и сроком 1: сегодня ср 05.11 → ближайшая пн 10.11 (5 дн.),
    следующая пн 17.11 (12 дн.). Незаведённый «Лента» помечен как по умолчанию
    после удаления из справочника.
    """
    directory = _temp_directory()
    directory.upsert('Ромашка', {'aliases': ['ИП Ромашка'], 'lead_time_days': 1, 'delivery_weekdays': [0],
                                 'pack_size': 6}, USER)
    directory.delete('Лента')
    with _patched(directory=directory) as c:
        code, d = _get(c, 'order-board', BAR_LIG)
        assert code == 200, d
        sauce = _by_id(d)[P_SAUCE]
        assert sauce['supplier'] == 'Ромашка' and sauce['supplier_raw'] == 'ИП Ромашка'
        assert sauce['supplier_is_default'] is False and sauce['pack_size'] == 6
        assert sauce['days_to_delivery'] == 5 and sauce['horizon_days'] == 12
        assert sauce['expected_delivery'] == '2025-11-10' and sauce['next_delivery'] == '2025-11-17'
        idle = _by_id(d)[P_IDLE]
        assert idle['supplier'] == 'Лента' and idle['supplier_is_default'] is True
        assert idle['lead_time_days'] == DEFAULT_LEAD_TIME_DAYS
        # кеги: кратность — объём бочки из названия, а не упаковка поставщика
        directory.upsert('ООО "Арбореал"', {'pack_size': 6}, USER)
        code, d = _get(c, 'order-board', BAR_LIG)
        keg = _by_id(d)[P_KEG_LAGER]
        assert keg['pack_size'] == 30.0 and keg['keg_liters'] == 30.0
        assert keg['keg_source'] == 'name'                  # «Кег Лагер Домашний, 30 л»


def test_order_board_reason_phrases():
    """Фраза-причина согласована с рекомендацией и секцией (S-14, S-15)."""
    with _patched() as c:
        _, d = _get(c, 'order-board', BAR_LIG)
        by = _by_id(d)
        assert by[P_IDLE]['reason_code'] == 'no_movement' and by[P_IDLE]['section'] == 'idle'
        assert by[P_IDLE]['reason'] == f'без движения {WINDOW} дн.'
        # штучный товар реже раза в неделю — slow; кг (P_SAUCE) с тем же темпом — нет
        assert by[P_GUID]['reason_code'] == 'slow' and by[P_GUID]['section'] == 'idle'
        assert by[P_GUID]['reason'] == 'редко расходится (0.7 в нед.): не пополняем автоматически'
        sauce = by[P_SAUCE]
        assert sauce['velocity'] == 'regular' and sauce['reason_code'] == 'enough' and sauce['section'] == 'ok'
        assert sauce['reason'] == 'хватит на 50 дн., следующая поставка вт 11.11 через 6 дн.'
        # P_NEW: 13 шт, расход 1/день, Лента срок 1: ближайшая чт 06.11 (1 дн.), следующая пт 07.11 (2 дн.);
        # target = 1 × (2 + 3) = 5 < 13 → хватает
        new = by[P_NEW]
        assert new['recommended'] == 0 and new['reason_code'] == 'enough' and new['section'] == 'ok'
        assert new['reason'] == 'хватит на 13 дн., следующая поставка пт 07.11 через 2 дн.'
        for it in d['items']:
            assert (it['recommended'] > 0) == (it['reason_code'] == 'order'), it
            negative = it['stock'] < -rs.STOCK_ZERO_EPS
            assert (it['section'] == 'decide') == (it['recommended'] > 0 or negative
                                                   or it['urgency'] in ('critical', 'high')), it
            if negative:
                assert it['recommended'] == 0 and it['urgency'] == 'critical'


def test_order_board_near_expiry_and_new_without_consumption():
    """Партия истекает < 14 дней: рекомендация 0 и фраза; при критичной срочности — в decide.

    Новинка с приходом, но без расхода — «нет расхода с прихода (N дн.)».
    """
    saved = rs._nearest_expiry
    rs._nearest_expiry = lambda dates, today: ('2025-11-10', 5)
    try:
        with _patched() as c:
            _, d = _get(c, 'order-board', BAR_LIG)
            it = _by_id(d)[P_BOTTLE]                 # 4 шт, 1.5/день: хватит до пт, срочность medium → ok
            assert it['recommended'] == 0 and it['reason_code'] == 'near_expiry'
            assert it['reason'] == 'партия истекает пн 10.11 (5 дн.): не заказываем, продаём что есть'
            assert it['urgency'] == 'medium' and it['section'] == 'ok'
        balances = [b for b in _balances() if not (b['product'] == P_BOTTLE and b['store'] == STORE_LIG)]
        balances.append(_bal(STORE_LIG, P_BOTTLE, 1.0, 100.0))       # хватит на 0.67 дня → critical
        with _patched(snapshot=_snapshot(balances=balances)) as c:
            _, d = _get(c, 'order-board', BAR_LIG)
            it = _by_id(d)[P_BOTTLE]
            assert it['recommended'] == 0 and it['reason_code'] == 'near_expiry'
            assert it['urgency'] == 'critical' and it['section'] == 'decide'
    finally:
        rs._nearest_expiry = saved
    ops = _operations() + [_op(P_IDLE, STORE_LIG, '6.000000000', '30.10.2025', 'INCOMING_INVOICE', 'true')]
    with _patched(snapshot=_snapshot(operations=ops)) as c:
        _, d = _get(c, 'order-board', BAR_LIG)
        it = _by_id(d)[P_IDLE]
        assert it['is_new'] is True and it['days_in_period'] == 7
        assert it['reason_code'] == 'no_movement' and it['reason'] == 'нет расхода с прихода (7 дн.)'


def test_order_board_tiny_negative_stock_is_zero():
    """−0.04 — учётный ноль, а не «отрицательный остаток».

    Без движения (P_IDLE): low / idle / «без движения», не critical. С расходом
    (P_SAUCE): полка пуста — critical и «заказать», а не «проверить учёт».
    """
    balances = [b for b in _balances() if b['product'] not in (P_SAUCE, P_IDLE)]
    balances += [_bal(STORE_LIG, P_SAUCE, -0.04, 0.0), _bal(STORE_LIG, P_IDLE, -0.04, 0.0)]
    with _patched(snapshot=_snapshot(balances=balances)) as c:
        _, d = _get(c, 'order-board', BAR_LIG)
        idle = _by_id(d)[P_IDLE]
        assert idle['stock'] == -0.04 and idle['urgency'] == 'low' and idle['section'] == 'idle'
        assert idle['reason_code'] == 'no_movement'
        sauce = _by_id(d)[P_SAUCE]
        assert sauce['urgency'] == 'critical' and sauce['section'] == 'decide'
        assert sauce['reason_code'] == 'order' and sauce['recommended'] == 1
        assert d['critical_count'] == 2                                # P_NEG и пустой соус


def test_order_board_survives_order_store_failure():
    """Файл заказов недоступен: доска отвечает, но с флагом orders_available = false."""
    def broken():
        raise OSError('disk gone')
    with _patched(order_store=broken) as c:
        code, d = _get(c, 'order-board', BAR_LIG)
        assert code == 200, d
        it = _by_id(d)[P_BOTTLE]
        assert it['on_order'] == 0 and it['draft_qty'] == 0 and it['open_orders'] == []
        assert it['recommended'] == 8
        assert d['orders_available'] is False and 'disk gone' in d['orders_error']

    # нечитаемый orders.json: то же самое, файл не тронут
    store = _temp_order_store()
    with open(store.data_file, 'w', encoding='utf-8') as f:
        f.write('{broken')
    with _patched(order_store=store) as c:
        code, d = _get(c, 'order-board', BAR_LIG)
        assert code == 200 and d['orders_available'] is False
        assert 'не читается' in d['orders_error']
    assert open(store.data_file, encoding='utf-8').read() == '{broken'
    try:
        store.get_drafts()
        assert False
    except OrderStoreUnavailable:
        pass


def test_stock_tabs_carry_canonical_supplier():
    """Фасовка и Кухня отдают и сырую категорию, и имя из справочника."""
    directory = _temp_directory()
    directory.upsert('Ромашка', {'aliases': ['ИП Ромашка']}, USER)
    with _patched(directory=directory) as c:
        _, d = _get(c, 'kitchen', BAR_LIG)
        it = _by_id(d)[P_SAUCE]
        assert it['category'] == 'ИП Ромашка' and it['supplier'] == 'Ромашка'
        _, d = _get(c, 'bottles', BAR_LIG)
        assert _by_id(d)[P_BOTTLE]['supplier'] == 'ООО "Май"'


def _run():
    tests = [v for k, v in sorted(globals().items()) if k.startswith('test_') and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print(f'PASS {t.__name__}')
        except Exception as e:
            failed += 1
            import traceback
            print(f'FAIL {t.__name__}: {e}')
            traceback.print_exc()
    print(f'\n{len(tests) - failed}/{len(tests)} passed')
    return 1 if failed else 0


# --- минимальный заказ поставщика (2026-09-14) -------------------------------------

def test_price_per_unit_from_invoice_then_stock():
    """Цена единицы: последняя приходная накладная, иначе себестоимость остатка."""
    with _patched() as c:
        _, d = _get(c, 'order-board', BAR_LIG)
        by = _by_id(d)
        assert by[P_BOTTLE]['price'] == 120.0                 # 2400 / 20 из накладной
        assert by[P_BOTTLE]['price_source'] == 'invoice' and by[P_BOTTLE]['price_date'] == '2025-10-06'
        assert by[P_SAUCE]['price'] == 100.0                  # 250 / 2.5 — себестоимость остатка
        assert by[P_SAUCE]['price_source'] == 'stock' and by[P_SAUCE]['price_date'] is None
        assert by[P_NEG]['price'] is None                     # ни прихода, ни стоимости остатка
        assert by[P_NEG]['line_sum'] is None
        assert by[P_BOTTLE]['line_sum'] == round(by[P_BOTTLE]['price'] * by[P_BOTTLE]['recommended'], 2)


def test_order_board_fills_group_up_to_supplier_minimum():
    """Рекомендаций на 960 руб. при минимуме 1200 — горизонт группы растягивается."""
    directory = _temp_directory()
    directory.upsert('ООО "Май"', {'min_order_sum': 1200}, USER)
    with _patched(directory=directory) as c:
        _, d = _get(c, 'order-board', BAR_LIG)
        bottle = _by_id(d)[P_BOTTLE]
        state = d['suppliers']['ООО "Май"']
        assert state['min_order_sum'] == 1200 and state['min_order_scope'] == 'bar'
        assert state['base_sum'] == 960.0                      # 8 шт × 120 руб. без минимума
        assert state['extra_days'] == 1 and state['reachable'] is True and state['applies'] is True
        assert state['no_price_count'] == 0
        # 1.5 в день × (5 дн. до следующей поставки + 1 день добора + 3 запаса) = 13.5,
        # есть 4 → заказать 10 на 1200 руб.: ровно минимум, больше не берём
        assert bottle['recommended_base'] == 8 and bottle['recommended'] == 10
        assert bottle['min_order_extra_days'] == 1 and bottle['target_stock'] == 13.5
        assert bottle['line_sum'] == 1200.0 and bottle['section'] == 'decide'
        assert state['sum'] == 1200.0
        assert bottle['reason_code'] == 'min_order'
        assert bottle['reason'] == ('до минимального заказа 1 200 руб. берём запас на 9 дн. вместо 8: '
                                    'нужно 13.5 шт (1.5 в день), есть 4: заказать 10 к пт 07.11')


def test_order_board_keeps_base_when_minimum_unreachable():
    """Минимум 10 000 руб. одной позицией не набрать: рекомендации остаются базовыми."""
    with _patched() as c:                                      # стартовый набор: минимум 10 000
        _, d = _get(c, 'order-board', BAR_LIG)
        bottle = _by_id(d)[P_BOTTLE]
        state = d['suppliers']['ООО "Май"']
        assert state['min_order_sum'] == 10000 and state['reachable'] is False
        assert state['extra_days'] == 0 and state['max_sum'] < 10000
        assert state['max_extra_days'] == rs.MIN_ORDER_MAX_EXTRA_DAYS
        assert bottle['recommended'] == bottle['recommended_base'] == 8
        assert bottle['min_order_extra_days'] == 0 and bottle['reason_code'] == 'order'


def test_min_order_does_not_order_what_is_blocked_or_not_needed():
    """Добор не оживляет dead/slow, истекающие партии и отрицательный остаток."""
    directory = _temp_directory()
    directory.upsert('Лента', {'min_order_sum': 500}, USER)     # у «Ленты» заказывать нечего
    with _patched(directory=directory) as c:
        _, d = _get(c, 'order-board', BAR_LIG)
        state = d['suppliers']['Лента']
        by = _by_id(d)
        assert state['min_order_sum'] == 500 and state['extra_days'] == 0
        assert state['base_sum'] == 0.0 and state['reachable'] is True
        assert by[P_IDLE]['recommended'] == 0 and by[P_IDLE]['section'] == 'idle'
        assert by[P_GUID]['recommended'] == 0                   # slow остаётся нулём
        assert by[P_NEG]['recommended'] == 0 and by[P_NEG]['reason_code'] == 'negative_stock'


def test_min_order_scope_order_counts_other_bars_from_draft():
    """Минимум «на весь заказ»: то, что коллега набрал в другой бар, уменьшает добор."""
    directory = _temp_directory()
    directory.upsert('ООО "Май"', {'min_order_sum': 1200, 'min_order_scope': 'order'}, USER)
    store = _temp_order_store()
    store.set_draft_items('ООО "Май"', [{'product_id': P_BOTTLE, 'bar': BAR_BOL, 'qty': 10,
                                         'name': 'Пиво Светлое 0.5', 'unit': 'шт', 'price': 120}], USER)
    with _patched(directory=directory, order_store=store) as c:
        _, d = _get(c, 'order-board', BAR_LIG)
        state = d['suppliers']['ООО "Май"']
        assert state['other_bars_sum'] == 1200.0 and state['draft_total_sum'] == 1200.0
        assert state['draft_bar_sum'] == 0.0
        assert state['extra_days'] == 0                         # минимум уже набран другим баром
        assert _by_id(d)[P_BOTTLE]['recommended'] == 8


def test_min_order_not_applied_for_network_view():
    """«Общая» — не доставка: там минимум только показывается, рекомендации базовые."""
    directory = _temp_directory()
    directory.upsert('ООО "Май"', {'min_order_sum': 1200}, USER)
    with _patched(directory=directory) as c:
        _, d = _get(c, 'order-board', BAR_ALL)
        state = d['suppliers']['ООО "Май"']
        assert state['applies'] is False and state['extra_days'] == 0
        assert state['min_order_sum'] == 1200
        assert _by_id(d)[P_BOTTLE]['min_order_extra_days'] == 0


def test_stock_tabs_carry_price_for_order_sum():
    """Позиция, добавленная в заказ из «Фасовки» и «Кухни», тоже попадает в сумму."""
    with _patched() as c:
        _, bottles = _get(c, 'bottles', BAR_LIG)
        _, kitchen = _get(c, 'kitchen', BAR_LIG)
        assert _by_id(bottles)[P_BOTTLE]['price'] == 120.0
        assert _by_id(bottles)[P_BOTTLE]['price_source'] == 'invoice'
        assert _by_id(kitchen)[P_SAUCE]['price'] == 100.0


# --- кеги целыми бочками и позиции без остатка (2026-09-19) ------------------------

def test_keg_recommendation_is_whole_kegs():
    """Разливное заказывается бочками: 8 л превращаются в одну кегу 30 л."""
    # расход 0.4 л/день (12 л за 30 дн.), остаток 18 л, горизонт 6 + 3 запаса = 9 дн.
    balances = [b for b in _balances() if b['product'] != P_KEG_LAGER]
    balances.append(_bal(STORE_LIG, P_KEG_LAGER, 1.0, 200.0))
    with _patched(snapshot=_snapshot(balances=balances)) as c:
        _, d = _get(c, 'order-board', BAR_LIG)
        keg = _by_id(d)[P_KEG_LAGER]
        assert keg['keg_liters'] == 30.0 and keg['keg_source'] == 'name'
        assert keg['pack_size'] == 30.0
        assert keg['recommended'] == 30 and keg['kegs'] == 1     # 2.6 л дефицита → одна кега
        assert 'заказать 30 к' in keg['reason'] and '(1 кега по 30 л)' in keg['reason']


def test_keg_without_volume_in_name_uses_default():
    """Объёма в названии нет — берём 30 л по умолчанию (решение владельца)."""
    nom = _nomenclature()
    nom[P_KEG_LAGER] = dict(nom[P_KEG_LAGER], name='Кег Лагер Домашний')
    balances = [b for b in _balances() if b['product'] != P_KEG_LAGER]
    balances.append(_bal(STORE_LIG, P_KEG_LAGER, 0.0, 0.0))
    with _patched(snapshot=_snapshot(balances=balances), nomenclature=nom) as c:
        _, d = _get(c, 'order-board', BAR_LIG)
        keg = _by_id(d)[P_KEG_LAGER]
        assert keg['keg_liters'] == float(rs.DEFAULT_KEG_LITERS) and keg['keg_source'] == 'default'
        assert keg['recommended'] == 30 and keg['kegs'] == 1
        assert d['default_keg_liters'] == rs.DEFAULT_KEG_LITERS


def test_keg_many_kegs_label():
    """Три бочки названы тремя: 20 л из названия, дефицит больше двух кег."""
    nom = _nomenclature()
    nom[P_KEG_LAGER] = dict(nom[P_KEG_LAGER], name='Кег Лагер Домашний, 20 л')
    ops = _operations() + [_op(P_KEG_LAGER, STORE_LIG, '-150.000000000', '25.10.2025')]
    balances = [b for b in _balances() if b['product'] != P_KEG_LAGER]
    balances.append(_bal(STORE_LIG, P_KEG_LAGER, 0.0, 0.0))
    with _patched(snapshot=_snapshot(balances=balances, operations=ops), nomenclature=nom) as c:
        _, d = _get(c, 'order-board', BAR_LIG)
        keg = _by_id(d)[P_KEG_LAGER]
        assert keg['keg_liters'] == 20.0 and keg['recommended'] % 20 == 0
        assert keg['kegs'] == keg['recommended'] / 20
        assert f'({keg["kegs"]} кеги по 20 л)' in keg['reason'] or f'({keg["kegs"]} кег по 20 л)' in keg['reason']


def test_product_without_stock_row_appears_when_it_moved_recently():
    """Позиция кончилась и пропала из остатков iiko — на доске она всё равно есть."""
    balances = [b for b in _balances() if b['product'] != P_BOTTLE]      # строки остатка нет вовсе
    ops = _operations() + [_op(P_BOTTLE, STORE_LIG, '-2.000000000', '03.11.2025')]
    with _patched(snapshot=_snapshot(balances=balances, operations=ops)) as c:
        _, d = _get(c, 'order-board', BAR_LIG)
        it = _by_id(d)[P_BOTTLE]
        assert it['no_stock_row'] is True and it['out_of_rotation'] is False
        assert it['stock'] == 0.0 and it['shelf_stock'] == 0.0
        assert it['last_outgoing'] == '2025-11-03'
        assert it['recommended'] > 0 and it['section'] == 'decide'
        assert d['no_stock_count'] == 1


def test_product_without_stock_row_and_old_movement_is_not_ordered():
    """Расход был давно — сорт вышел из ротации: показываем, но не заказываем."""
    balances = [b for b in _balances() if b['product'] != P_KEG_LAGER]
    with _patched(snapshot=_snapshot(balances=balances)) as c:
        _, d = _get(c, 'order-board', BAR_LIG)
        it = _by_id(d)[P_KEG_LAGER]          # последний расход 20.10, сегодня 05.11 → 16 дн.
        assert it['no_stock_row'] is True and it['out_of_rotation'] is True
        assert it['recommended'] == 0 and it['section'] == 'idle'
        assert it['reason_code'] == 'out_of_rotation'
        assert 'последний расход пн 20.10' in it['reason']
        assert d['no_stock_recent_days'] == rs.NO_STOCK_RECENT_DAYS


def test_out_of_rotation_is_not_revived_by_minimum_order():
    """Добор до минимума не поднимает сорт, ушедший из ротации."""
    directory = _temp_directory()
    directory.upsert('ООО "Арбореал"', {'min_order_sum': 5000}, USER)
    balances = [b for b in _balances() if b['product'] != P_KEG_LAGER]
    with _patched(snapshot=_snapshot(balances=balances), directory=directory) as c:
        _, d = _get(c, 'order-board', BAR_LIG)
        assert _by_id(d)[P_KEG_LAGER]['recommended'] == 0


# --- чужая поставка, проехавшая через склад бара (2026-09-20) ---------------------

def test_pass_through_transfer_does_not_reach_the_board():
    """Приход на склад бара и сразу перемещение в другой бар — это не ассортимент бара.

    Случай владельца: на Варшавской предлагалось заказать пиво, которого там никогда
    не было; поставка оформлена на её склад и уехала в другой бар.
    """
    P_PASS = 'p-pass-through'
    nom = _nomenclature()
    nom[P_PASS] = {'name': 'Килкенни Драфт 0.44 ж/б', 'category': 'ЕГАИС',
                   'parentId': 'Напитки Фасовка', 'type': 'GOODS', 'mainUnit': 'шт'}
    ops = _operations() + [
        _op(P_PASS, STORE_LIG, '7.000000000', '01.11.2025', 'INCOMING_INVOICE', 'true', total='2100.000000000'),
        _op(P_PASS, STORE_LIG, '-7.000000000', '02.11.2025', 'INTERNAL_TRANSFER'),
        _op(P_PASS, STORE_BOL, '7.000000000', '02.11.2025', 'INTERNAL_TRANSFER', 'true'),
    ]
    with _patched(snapshot=_snapshot(operations=ops)) as c:
        _, lig = _get(c, 'order-board', BAR_LIG)
        assert P_PASS not in _by_id(lig)              # проехало насквозь — на доске не нужно
        _, bol = _get(c, 'order-board', BAR_BOL)
        assert P_PASS not in _by_id(bol)              # приход перемещением — тоже не признак


def test_sold_at_the_bar_still_appears_without_stock_row():
    """Тот же товар, но бар его продавал: позиция нужна, её заказывают."""
    P_PASS = 'p-pass-through'
    nom = _nomenclature()
    nom[P_PASS] = {'name': 'Килкенни Драфт 0.44 ж/б', 'category': 'ЕГАИС',
                   'parentId': 'Напитки Фасовка', 'type': 'GOODS', 'mainUnit': 'шт'}
    ops = _operations() + [
        _op(P_PASS, STORE_LIG, '12.000000000', '20.10.2025', 'INCOMING_INVOICE', 'true', total='3600.000000000'),
        _op(P_PASS, STORE_LIG, '-4.000000000', '25.10.2025', 'INTERNAL_TRANSFER'),
        _op(P_PASS, STORE_LIG, '-8.000000000', '03.11.2025'),          # продажи бара
    ]
    with _patched(snapshot=_snapshot(operations=ops), nomenclature=nom) as c:
        _, d = _get(c, 'order-board', BAR_LIG)
        it = _by_id(d)[P_PASS]
        assert it['no_stock_row'] is True and it['out_of_rotation'] is False
        assert it['last_outgoing'] == '2025-11-03'    # дата продажи, а не перемещения
        assert it['recommended'] > 0 and it['section'] == 'decide'


def test_only_incoming_invoice_is_not_enough():
    """Приход без расхода — не ассортимент: товар мог приехать по ошибке."""
    P_ONLY_IN = 'p-only-in'
    nom = _nomenclature()
    nom[P_ONLY_IN] = {'name': 'Гиннесс Драфт 0.44 ж/б', 'category': 'ЕГАИС',
                      'parentId': 'Напитки Фасовка', 'type': 'GOODS', 'mainUnit': 'шт'}
    ops = _operations() + [
        _op(P_ONLY_IN, STORE_LIG, '10.000000000', '02.11.2025', 'INCOMING_INVOICE', 'true', total='3000.000000000'),
    ]
    with _patched(snapshot=_snapshot(operations=ops), nomenclature=nom) as c:
        _, d = _get(c, 'order-board', BAR_LIG)
        assert P_ONLY_IN not in _by_id(d)


def test_order_board_keeps_separate_draft_sources_for_same_bar():
    store = _temp_order_store()
    store.set_draft_items('ООО "Май"', [_order_item(P_BOTTLE, BAR_LIG, 4), _order_item(P_BOTTLE, BAR_BOL, 2)], USER)
    store.set_draft_item('Север', _order_item(P_BOTTLE, BAR_LIG, 5), USER)
    before = store.get_drafts()
    with _patched(order_store=store) as c:
        for bar in (BAR_LIG, BAR_ALL, BAR_LIG):
            code, board = _get(c, 'order-board', bar)
            assert code == 200, board
            row = _by_id(board)[P_BOTTLE]
            assert row['draft_qty'] is None and row['draft_conflict']
            assert board['draft_conflict_count'] == board['draft_count'] == 1
            assert [(s['supplier'], s['qty']) for s in row['draft_sources'] if s['bar'] == BAR_LIG] == [
                ('ООО "Май"', 4), ('Север', 5)]
        row = _by_id(_get(c, 'order-board', BAR_BOL)[1])[P_BOTTLE]
        assert row['draft_qty'] == 2 and not row['draft_conflict']
    assert store.get_drafts() == before


def test_aged_invoice_does_not_add_on_order_to_shelf():
    store = _temp_order_store()
    data = store._load()
    data['orders'] = [
        {'id': 'older', 'supplier': 'Тест', 'status': 'received', 'sent_at': '2025-10-01T10:00:00',
         'items': [_order_item(P_BOTTLE, BAR_LIG, 4)]}]
    store._save(data)
    before = Path(store.data_file).read_bytes()
    with _patched(order_store=store, snapshot=_snapshot(operations=[])) as c:
        for bar in (BAR_LIG, BAR_ALL, BAR_LIG):
            row = _by_id(_get(c, 'order-board', bar)[1])[P_BOTTLE]
            assert row['on_order'] == 4 and row['stock'] >= 4 and row['needs_reconciliation']
            assert row['effective_stock'] is None and row['recommended'] is None
            assert row['open_orders'][0]['history_incomplete']
            assert not row['ambiguous_reconciliation'] and 'период' in row['reason'].lower()
        other = _by_id(_get(c, 'order-board', BAR_BOL)[1])[P_BOTTLE]
        assert other['on_order'] == 0 and not other['needs_reconciliation']
    assert before == Path(store.data_file).read_bytes()


if __name__ == '__main__':
    sys.exit(_run())
