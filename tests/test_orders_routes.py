"""
Тесты API заказов поставщикам /api/orders/* (routes/orders.py) — этап 1
редизайна «Заказы и остатки» (2026-09-10).

Self-runnable: `py -3 tests/test_orders_routes.py` (совместимо с pytest).

Хранилище подменяется временным OrderStore (routes.orders.get_order_store),
пользователь — атрибутом routes.orders.current_user; iiko не нужен.

Что проверяется:
- валидация позиции черновика: поставщик, конкретный бар из сети (не «Общая»),
  qty >= 0, kind из допустимых; ошибки батча указывают номер позиции;
- черновик: добавление/удаление, ответ с текстом для чата и total_qty, очистка
  по поставщику и целиком (removed);
- отправка: ожидаемая дата по календарю поставок и lead_time поставщика,
  переопределение датой, мусорная дата → 400, пустой черновик → 409;
- список: окно дней (клампится) и его даты (history_from / history_to), фильтр статусов, overdue_grace_days,
  overdue_days / unmatched_days у каждого заказа;
- один заказ (404), «приехало» с фактом (неизвестная позиция → 400), отмена,
  «закрыть без сверки», запреты по статусам (409);
- поставщик черновика приводится к имени справочника; qty без бесконечности;
- сумма черновика и заказа по ценам позиций, статус минимального заказа поставщика
  (на бар и на весь заказ), позиция без цены в сумму не входит;
- нечитаемый файл заказов → 503 orders_unavailable, файл не перезаписан.
"""

import atexit
import os
import shutil
import sys
import tempfile
from contextlib import contextmanager
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ['SESSION_COOKIE_SECURE'] = '0'

from flask import Flask  # noqa: E402
import routes.orders as ro  # noqa: E402
from routes.orders import orders_bp  # noqa: E402
from routes.stocks import _supplier_params  # noqa: E402
import routes.stocks as rs  # noqa: E402
from core.order_store import OrderStore  # noqa: E402
from core.supplier_directory import SupplierDirectory  # noqa: E402
from core.supplier_calendar import next_delivery_date, ORDER_OVERDUE_GRACE_DAYS  # noqa: E402
from extensions import BARS  # noqa: E402

USER = {'login': 'anna', 'display_name': 'Анна'}
BAR_LIG = 'Лиговский'
BAR_BOL = 'Большой пр. В.О'
TODAY = date(2025, 11, 5)    # среда: Метро (пн–пт, срок 1) → чт 06.11; «понедельничный» поставщик → пн 10.11


@contextmanager
def _client():
    tmp = tempfile.mkdtemp(prefix='orders_api_')
    atexit.register(shutil.rmtree, tmp, ignore_errors=True)
    store = OrderStore(os.path.join(tmp, 'orders.json'))
    directory = SupplierDirectory(os.path.join(tmp, 'suppliers.json'))   # стартовый набор
    saved = (ro.get_order_store, ro.current_user, rs.get_supplier_directory, ro.get_supplier_directory, ro._today)
    ro.get_order_store = lambda: store
    ro.current_user = lambda: USER
    rs.get_supplier_directory = lambda: directory
    ro.get_supplier_directory = lambda: directory
    ro._today = lambda: TODAY
    app = Flask('test_orders')
    app.register_blueprint(orders_bp)
    try:
        yield app.test_client(), store
    finally:
        (ro.get_order_store, ro.current_user, rs.get_supplier_directory,
         ro.get_supplier_directory, ro._today) = saved


def _post(c, url, body=None):
    r = c.post(url, json=body if body is not None else {})
    return r.status_code, r.get_json()


def _item(pid='p1', bar=BAR_LIG, qty=3, supplier='Метро', **extra):
    d = {'supplier': supplier, 'product_id': pid, 'bar': bar, 'qty': qty,
         'name': 'Кола 0.5', 'unit': 'шт', 'kind': 'bottle', 'recommended': 4}
    d.update(extra)
    return d


# --- черновик: валидация --------------------------------------------------------

def test_draft_validation():
    with _client() as (c, _):
        cases = [
            ({'product_id': 'p1', 'bar': BAR_LIG, 'qty': 1}, 'supplier'),
            (_item(pid=''), 'product_id'),
            (_item(bar='Общая'), 'бар'),
            (_item(bar='Ливонский'), 'бар'),
            (_item(qty=-1), 'qty'),
            (_item(qty='много'), 'qty'),
            (_item(qty=1e400), 'qty'),
            (_item(qty=10 ** 9), 'qty'),
            (_item(kind='snack'), 'kind'),
        ]
        for body, word in cases:
            code, d = _post(c, '/api/orders/draft', body)
            assert code == 400, (body, code, d)
            assert word in d['error'], (body, d['error'])
        # не JSON-объект → 400, а не 500
        r = c.post('/api/orders/draft', data='[]', content_type='application/json')
        assert r.status_code == 400
        code, d = _post(c, '/api/orders/draft/batch', {'items': []})
        assert code == 400
        code, d = _post(c, '/api/orders/draft/batch', {'items': [_item(), _item(bar='Общая')]})
        assert code == 400 and d['error'].startswith('позиция 1')


# --- черновик: жизненный цикл ---------------------------------------------------

def test_draft_lifecycle_and_text():
    with _client() as (c, store):
        code, d = c.get('/api/orders/draft').status_code, c.get('/api/orders/draft').get_json()
        assert code == 200 and d == {'drafts': [], 'bars': list(BARS)}

        code, d = _post(c, '/api/orders/draft', _item())
        assert code == 200, d
        assert [x['supplier'] for x in d['drafts']] == ['Метро']
        draft = d['drafts'][0]
        assert draft['total_qty'] == 3.0 and draft['updated_by'] == 'anna' and draft['updated_by_name'] == 'Анна'
        assert draft['items'][0]['product_id'] == 'p1' and draft['items'][0]['qty'] == 3.0
        assert 'Поставщик: Метро' in draft['text'] and '- Кола 0.5 — 3 шт' in draft['text']
        assert f'{BAR_LIG}:' in draft['text']
        # желаемая дата поставки уже в тексте черновика (его копируют в чат до «Отправлено»)
        assert draft['expected_at'] == '2025-11-06'
        assert draft['text'].endswith('Желаемая поставка: чт 06.11 (ориентировочно)')

        # написание категории iiko приводится к имени справочника: один черновик, не два
        code, d = _post(c, '/api/orders/draft', _item(pid='p7', supplier='ООО "МП-Арсенал АО"'))
        assert code == 200 and [x['supplier'] for x in d['drafts']] == ['Метро', 'ООО МП Арсенал']
        code, d = _post(c, '/api/orders/draft/batch', {'items': [_item(pid='p8', supplier='ооо мп арсенал')]})
        assert [x['supplier'] for x in d['drafts']] == ['Метро', 'ООО МП Арсенал']
        assert len([x for x in d['drafts'] if x['supplier'] == 'ООО МП Арсенал'][0]['items']) == 2
        _post(c, '/api/orders/draft/clear', {'supplier': 'ООО МП Арсенал'})

        # батч: два поставщика, тот же товар в другой бар
        code, d = _post(c, '/api/orders/draft/batch', {'items': [
            _item(bar=BAR_BOL, qty=2), _item(pid='p2', supplier='Лента', qty=1.5, name='Сидр', unit='шт')]})
        assert code == 200, d
        assert [x['supplier'] for x in d['drafts']] == ['Лента', 'Метро']
        metro = [x for x in d['drafts'] if x['supplier'] == 'Метро'][0]
        assert [(i['bar'], i['qty']) for i in metro['items']] == [(BAR_BOL, 2.0), (BAR_LIG, 3.0)]
        assert store.draft_quantities(BAR_LIG) == {'p1': 3.0, 'p2': 1.5}

        # qty 0 удаляет позицию
        code, d = _post(c, '/api/orders/draft', _item(qty=0))
        assert code == 200
        metro = [x for x in d['drafts'] if x['supplier'] == 'Метро'][0]
        assert [i['bar'] for i in metro['items']] == [BAR_BOL]

        # очистка по поставщику и целиком
        code, d = _post(c, '/api/orders/draft/clear', {'supplier': 'Лента'})
        assert code == 200 and d['removed'] == 1 and [x['supplier'] for x in d['drafts']] == ['Метро']
        code, d = _post(c, '/api/orders/draft/clear', {})
        assert code == 200 and d['removed'] == 1 and d['drafts'] == []


# --- отправка ---------------------------------------------------------------------

def test_send_expected_date_and_errors():
    with _client() as (c, store):
        code, d = _post(c, '/api/orders/send', {})
        assert code == 400
        code, d = _post(c, '/api/orders/send', {'supplier': 'Метро'})
        assert code == 409, d                                         # черновик пуст

        _post(c, '/api/orders/draft', _item())
        code, d = _post(c, '/api/orders/send', {'supplier': 'Метро', 'expected_at': 'скоро'})
        assert code == 400 and 'expected_at' in d['error']

        code, d = _post(c, '/api/orders/send', {'supplier': 'Метро', 'note': 'к открытию'})
        assert code == 200, d
        o = d['order']
        assert o['expected_at'] == '2025-11-06'                     # среда + 1 день доставки
        params = _supplier_params('Метро')
        assert o['expected_at'] == next_delivery_date(TODAY, params['lead_time_days'],
                                                      params['delivery_weekdays']).isoformat()
        assert o['status'] == 'sent' and o['sent_by'] == 'anna' and o['note'] == 'к открытию'
        assert 'Ожидаемая поставка' in o['text'] and 'Поставщик: Метро' in o['text']
        assert c.get('/api/orders/draft').get_json()['drafts'] == []

        # поставщик с доставкой только по понедельникам: дата по его дням, а не пн–пт
        rs.get_supplier_directory().upsert('Понедельник', {'lead_time_days': 1, 'delivery_weekdays': [0]}, USER)
        _post(c, '/api/orders/draft', _item(supplier='Понедельник'))
        code, d = _post(c, '/api/orders/send', {'supplier': 'Понедельник'})
        assert code == 200 and d['order']['expected_at'] == '2025-11-10', d

        # явная дата
        _post(c, '/api/orders/draft', _item(supplier='Лента'))
        code, d = _post(c, '/api/orders/send', {'supplier': 'Лента', 'expected_at': '2026-09-21'})
        assert code == 200 and d['order']['expected_at'] == '2026-09-21'


# --- список и один заказ ----------------------------------------------------------

def test_list_and_get():
    with _client() as (c, store):
        _post(c, '/api/orders/draft', _item())
        _, sent = _post(c, '/api/orders/send', {'supplier': 'Метро'})
        oid = sent['order']['id']

        r = c.get('/api/orders')
        d = r.get_json()
        assert r.status_code == 200
        assert d['days'] == 30 and d['overdue_grace_days'] == ORDER_OVERDUE_GRACE_DAYS
        # окно истории датами — для подписи «История за 30 дней: 6 окт – 5 ноя 2025»
        assert (d['history_from'], d['history_to']) == ('2025-10-06', '2025-11-05')
        assert [o['id'] for o in d['orders']] == [oid] and d['orders'][0]['text']
        assert d['orders'][0]['overdue_days'] == 0 and d['orders'][0]['unmatched_days'] == 0
        ro._today = lambda: date(2025, 11, 20)                     # ожидалась 06.11: опоздание 14 дн.
        d = c.get('/api/orders').get_json()
        assert d['orders'][0]['overdue_days'] == 14 and d['orders'][0]['unmatched_days'] == 14
        ro._today = lambda: TODAY

        assert c.get('/api/orders?days=9999').get_json()['days'] == ro.MAX_HISTORY_DAYS
        assert c.get('/api/orders?days=0').get_json()['days'] == 1
        assert c.get('/api/orders?days=abc').status_code == 400
        r = c.get('/api/orders?status=cancelled')
        assert r.status_code == 200 and r.get_json()['orders'] == []
        r = c.get('/api/orders?status=lost')
        assert r.status_code == 400 and 'known_statuses' in r.get_json()

        assert c.get('/api/orders/nope').status_code == 404
        r = c.get(f'/api/orders/{oid}')
        assert r.status_code == 200 and r.get_json()['order']['id'] == oid


# --- приёмка и отмена ---------------------------------------------------------------

def test_received_and_cancel():
    with _client() as (c, store):
        _post(c, '/api/orders/draft/batch', {'items': [_item(), _item(pid='p2', name='Сидр')]})
        _, sent = _post(c, '/api/orders/send', {'supplier': 'Метро'})
        oid = sent['order']['id']

        assert _post(c, '/api/orders/nope/received')[0] == 404
        assert _post(c, '/api/orders/nope/cancel')[0] == 404
        code, d = _post(c, f'/api/orders/{oid}/received', {'items': 'p1'})
        assert code == 400
        code, d = _post(c, f'/api/orders/{oid}/received', {'items': [{'product_id': 'p1', 'bar': BAR_LIG, 'qty': 'x'}]})
        assert code == 400
        code, d = _post(c, f'/api/orders/{oid}/received', {'items': [{'product_id': 'p9', 'bar': BAR_LIG, 'qty': 1}]})
        assert code == 400 and 'нет позиций' in d['error']

        code, d = _post(c, f'/api/orders/{oid}/received',
                        {'items': [{'product_id': 'p1', 'bar': BAR_LIG, 'qty': 2}], 'note': 'одной нет'})
        assert code == 200, d
        o = d['order']
        assert o['status'] == 'received' and o['received_by'] == 'anna' and o['note'] == 'одной нет'
        by_pid = {i['product_id']: i for i in o['items']}
        assert by_pid['p1']['received_qty'] == 2.0 and 'received_qty' not in by_pid['p2']
        assert store.open_quantities(BAR_LIG) == {'p1': 2.0, 'p2': 3.0}

        code, d = _post(c, f'/api/orders/{oid}/cancel', {'note': 'отменили'})
        assert code == 200 and d['order']['status'] == 'cancelled'
        assert store.open_quantities(BAR_LIG) == {}
        code, d = _post(c, f'/api/orders/{oid}/received')
        assert code == 409, d
        code, d = _post(c, f'/api/orders/{oid}/cancel')
        assert code == 409, d

        # закрыть без сверки: открытый заказ → posted вручную
        _post(c, '/api/orders/draft', _item())
        _, sent = _post(c, '/api/orders/send', {'supplier': 'Метро'})
        oid2 = sent['order']['id']
        assert _post(c, '/api/orders/nope/close')[0] == 404
        code, d = _post(c, f'/api/orders/{oid2}/close', {'note': 'товар заменили'})
        assert code == 200 and d['order']['status'] == 'posted' and d['order']['closed_manually'] is True
        assert store.open_quantities(BAR_LIG) == {}
        assert _post(c, f'/api/orders/{oid2}/close')[0] == 409


def test_unreadable_store_gives_503_and_keeps_file():
    with _client() as (c, store):
        _post(c, '/api/orders/draft', _item())
        with open(store.data_file, 'w', encoding='utf-8') as f:
            f.write('{broken')
        for method, url, body in (('GET', '/api/orders/draft', None), ('POST', '/api/orders/draft', _item()),
                                  ('GET', '/api/orders', None), ('POST', '/api/orders/send', {'supplier': 'Метро'}),
                                  ('POST', '/api/orders/x/cancel', {})):
            r = c.get(url) if method == 'GET' else c.post(url, json=body)
            assert r.status_code == 503 and r.get_json()['code'] == 'orders_unavailable', (url, r.status_code)
        assert open(store.data_file, encoding='utf-8').read() == '{broken'


# --- сумма заказа и минимум поставщика --------------------------------------------

def test_draft_sums_and_supplier_minimum_per_bar():
    """Сумма считается по цене позиции; минимум «на бар» проверяется по каждому бару."""
    with _client() as (c, _):
        directory = ro.get_supplier_directory()
        directory.upsert('Метро', {'min_order_sum': 1000, 'min_order_scope': 'bar'}, USER)
        _post(c, '/api/orders/draft', _item(pid='p1', qty=4, price=150))          # Лиговский: 600
        _post(c, '/api/orders/draft', _item(pid='p2', qty=2, price=200, bar=BAR_BOL))   # Большой: 400
        st, d = _post(c, '/api/orders/draft', _item(pid='p3', qty=1, price=None))       # без цены
        assert st == 200, d
        draft = d['drafts'][0]
        assert draft['total_sum'] == 1000.0
        assert draft['sum_by_bar'] == {BAR_LIG: 600.0, BAR_BOL: 400.0}
        assert draft['no_price_count'] == 1
        assert [i['line_sum'] for i in draft['items'] if i['product_id'] == 'p1'] == [600.0]
        # Минимум на бар: 1 000 руб. нужны каждому бару отдельно, общая сумма не спасает
        assert draft['min_order'] == {'sum': 1000, 'scope': 'bar', 'ok': False, 'missing': 1000.0,
                                      'bars': [{'bar': BAR_BOL, 'sum': 400.0, 'missing': 600.0},
                                               {'bar': BAR_LIG, 'sum': 600.0, 'missing': 400.0}]}

        # Тот же черновик с минимумом на весь заказ — набран
        directory.upsert('Метро', {'min_order_scope': 'order'}, USER)
        st, d = c.get('/api/orders/draft').status_code, c.get('/api/orders/draft').get_json()
        assert st == 200
        assert d['drafts'][0]['min_order'] == {'sum': 1000, 'scope': 'order', 'ok': True,
                                               'missing': 0.0, 'bars': []}


def test_order_keeps_prices_and_sum_after_send():
    """Цена уезжает в заказ: сумма отправленного заказа не зависит от iiko и справочника."""
    with _client() as (c, store):
        _post(c, '/api/orders/draft', _item(pid='p1', qty=4, price=150))
        _post(c, '/api/orders/draft', _item(pid='p2', qty=2, price='мусор'))     # не число → без цены
        st, d = _post(c, '/api/orders/send', {'supplier': 'Метро'})
        assert st == 200, d
        assert d['order']['total_sum'] == 600.0
        assert d['order']['no_price_count'] == 1
        assert d['order']['sum_by_bar'] == {BAR_LIG: 600.0}
        assert 'руб' not in d['order']['text']            # поставщику уходит количество, не наша цена
        stored = store.list_orders(days=30)[0]
        assert [it.get('price') for it in stored['items']] == [150.0, None]


def test_minimum_edit_preserves_aliases_and_single_draft():
    with _client() as (c, store):
        directory = ro.get_supplier_directory()
        aliases = ['ООО "Май"', 'Май розница']
        directory.delete('ООО "Май"')
        directory.upsert('Север', {'aliases': aliases, 'min_order_sum': 1000}, USER)
        url = '/api/orders/draft'
        assert _post(c, url, _item(qty=4, supplier=aliases[0]))[0] == 200
        assert _post(c, url, _item(qty=2, bar=BAR_BOL, supplier=aliases[1]))[0] == 200
        directory.upsert('Север', {'aliases': ', '.join(aliases), 'min_order_sum': '2000'}, USER)
        assert _post(c, url, _item(qty=5, supplier=aliases[1]))[0] == 200
        assert directory.get('Север')['aliases'] == aliases
        drafts = c.get(url).get_json()['drafts']
        assert [d['supplier'] for d in drafts] == ['Север']
        assert {i['bar']: i['qty'] for i in drafts[0]['items']} == {BAR_LIG: 5, BAR_BOL: 2}
        assert drafts[0]['min_order']['sum'] == 2000


def test_conflicting_sources_guard_updates_batch_and_send():
    with _client() as (c, store):
        url = '/api/orders/draft'
        send = '/api/orders/send'
        store.set_draft_items('Метро', [_item(qty=4), _item(bar=BAR_BOL, qty=2)], USER)
        # Исторические записи из двух карточек. Проверяем и устаревшие клиенты.
        store.set_draft_item('Лента', _item(qty=5), USER)
        before = store.get_drafts()
        drafts = c.get(url).get_json()['drafts']
        sources = drafts[0]['conflicting_sources']
        assert [(s['supplier'], s['qty']) for s in sources] == [('Лента', 5), ('Метро', 4)]
        assert drafts[1]['conflicting_sources'] == sources
        assert all(s['product_id'] == 'p1' and s['bar'] == BAR_LIG for s in sources)
        for path, body in (
            (url, _item(qty=9)),
            (url, _item(qty=0, source_qty=7)),
            (url + '/batch', {'items': [_item(pid='p2', supplier='Третий'), _item(qty=9)]}),
            (send, {'supplier': 'Метро'}),
            (send, {'supplier': 'Метро', 'confirmed_sources': sources[:1]}),
        ):
            code, data = _post(c, path, body)
            assert code == 409 and data['code'] == 'draft_conflict', data
            assert store.get_drafts() == before and not store.list_orders()
        assert _post(c, url, _item(qty=6, source_qty=4))[0] == 200
        assert _post(c, send, {'supplier': 'Метро', 'confirmed_sources': sources})[0] == 409
        new_sources = c.get(url).get_json()['drafts'][0]['conflicting_sources']
        code, result = _post(c, send, {'supplier': 'Метро', 'confirmed_sources': new_sources})
        assert code == 200, result
        assert {it['bar']: it['qty'] for it in result['order']['items']} == {BAR_LIG: 6, BAR_BOL: 2}
        assert store.draft_quantities(BAR_LIG) == {'p1': 5}
        assert _post(c, send, {'supplier': 'Лента', 'confirmed_sources': new_sources})[0] == 409
        assert _post(c, send, {'supplier': 'Лента'})[0] == 200


def test_supplier_changed_since_board_load_keeps_old_source():
    with _client() as (c, store):
        url = '/api/orders/draft'
        store.set_draft_item('Север', _item(qty=4), USER)
        before = store.get_drafts()
        assert _post(c, url, _item(supplier='Май', qty=5))[0] == 409
        assert _post(c, url, _item(supplier='Май', qty=0))[0] == 409
        assert _post(c, url + '/batch', {'items': [_item(pid='p2'), _item(pid='p2', supplier='Май')]})[0] == 409
        assert store.get_drafts() == before
        # Старое имя после изменения справочника теперь алиас. Удалить его можно
        # только адресно из этой карточки, не меняя другую позицию в том же баре.
        store.set_draft_item('Май', _item(qty=5), USER)
        ro.get_supplier_directory().upsert('Север', {'aliases': ['Май']}, USER)
        assert _post(c, url, _item(supplier='Май', qty=0, source_qty=5))[0] == 200
        assert store.get_drafts() == before
        assert _post(c, url, _item(supplier='Май', qty=3, source_qty=5))[0] == 409
        assert store.get_drafts() == before
        assert _post(c, url, _item(supplier='Май', qty=5))[0] == 200
        assert list(store.get_drafts()) == ['Север']


if __name__ == '__main__':
    import inspect
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith('test_') and inspect.isfunction(fn):
            try:
                fn()
                print(f'ok   {name}')
            except Exception as e:  # noqa: BLE001
                failed += 1
                print(f'FAIL {name}: {e!r}')
    sys.exit(1 if failed else 0)
