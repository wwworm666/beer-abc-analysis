"""Повторное открытие заказов и совместная работа с поставщиками в Chromium."""
import json
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from flask import Flask, render_template

from core import scope, stock_snapshot
from core.order_store import OrderStore
from core.supplier_directory import SupplierDirectory
from extensions import BARS
from routes import orders, stocks, suppliers
from tests import test_stocks_routes as fx
from tests.first_cycle_browser import activate, browser_context, check_notice


ROOT = Path(__file__).resolve().parents[1]
BASE = 'http://orders.test'
BOARD = BASE + '/stocks?bar=ligovskiy'


@pytest.fixture(params=[390, 1280])
def screen(request, monkeypatch, tmp_path):
    store = OrderStore(str(tmp_path / 'orders.json'))
    directory = SupplierDirectory(str(tmp_path / 'suppliers.json'))
    snap, nom = fx._snapshot(), fx._nomenclature()
    monkeypatch.setattr(stocks, 'get_stock_snapshot', lambda *a, **kw: snap)
    for mod in stocks, stock_snapshot:
        monkeypatch.setattr(mod, 'get_stocks_nomenclature', lambda *a, **kw: nom)
    monkeypatch.setattr(stocks, 'get_barcode_map', lambda: {})
    monkeypatch.setattr(stocks, '_CHZ_CACHE_FILE', fx.NO_CHZ_FILE)
    monkeypatch.setattr(stocks.taps_manager, 'get_bar_taps', fx._fake_bar_taps)
    for mod in stocks, orders, suppliers:
        monkeypatch.setattr(mod, 'get_order_store', lambda: store)
    for mod in stocks, orders, suppliers:
        monkeypatch.setattr(mod, 'get_supplier_directory', lambda: directory)
    for mod in orders, suppliers:
        monkeypatch.setattr(mod, 'current_user', lambda: fx.USER)
    monkeypatch.setattr(scope, '_current_user_id', lambda: 7)
    app = Flask('order_integrity', template_folder=str(ROOT / 'templates'), static_folder=str(ROOT / 'static'))
    scope.init_scope(app)
    for bp in stocks.stocks_bp, orders.orders_bp, suppliers.suppliers_bp:
        app.register_blueprint(bp)
    app.context_processor(lambda: {'current_user': dict(fx.USER, is_admin=True)})
    app.add_url_rule('/stocks', 'stocks', lambda: render_template('stocks.html', bars=BARS))
    app.add_url_rule('/suppliers', 'suppliers', lambda: render_template('suppliers.html'))
    app.add_url_rule('/api/connection-status', 'conn', lambda: {'status': 'connected'})
    client = app.test_client()
    errors, writes, messages = [], [], []

    def confirm(dialog):
        messages.append(dialog.message)
        dialog.accept()

    def serve(route):
        req = route.request
        url = urlsplit(req.url)
        if url.netloc != 'orders.test':
            return route.abort()
        with client.open(url.path + '?' + url.query, method=req.method, data=req.post_data_buffer,
                         content_type=req.headers.get('content-type')) as response:
            if req.method != 'GET':
                writes.append((req.method, url.path, req.post_data, response.status_code))
            route.fulfill(status=response.status_code, body=response.data, content_type=response.content_type)

    with browser_context(request.param) as context:
        context.route('**/*', serve)

        def open_page(url):
            page = context.new_page()
            page.on('pageerror', lambda exc: errors.append(str(exc)))
            page.on('dialog', confirm)
            page.goto(url)
            return page

        yield SimpleNamespace(store=store, directory=directory, open=open_page,
                              writes=writes, snapshot=snap, dialogs=messages)
        assert not errors


def test_board_reconciliation_visible_and_manual_close_preserved(screen):
    store = screen.store
    store.set_draft_item('Лента', fx._order_item(fx.P_NEW, fx.BAR_LIG, 4), fx.USER)
    order = store.send('Лента', fx.USER)
    data = store._load()
    data['orders'][0]['sent_at'] = '2025-10-25T10:00:00'
    store._save(data)
    before = Path(store.data_file).read_bytes()
    page = screen.open(BOARD)
    for _ in range(2):
        row = page.locator(f'#ob-groups tr.ob-row:has(input[data-product-id="{fx.P_NEW}"])')
        row.wait_for()
        assert 'свер' in row.inner_text().lower() and not row.locator('.ob-take').count()
        assert row.locator('input').is_enabled()
        row.locator('.ob-name').click()
        detail = page.locator(f'tr[data-detail-for="{fx.P_NEW}"]')
        assert '26.10' in detail.inner_text() and 'заказывать не нужно' not in detail.inner_text()
        assert Path(store.data_file).read_bytes() == before
        page.reload()
    check_notice(page, page.locator('#ob-orders-warning .ob-banner'))
    activate(page, page.locator('#ob-orders-warning button'))
    page.wait_for_selector('#order-open .order-card')
    assert 'свер' in page.inner_text('#order-open').lower()
    page.click('#order-open [data-action="close"]')
    page.wait_for_selector('#order-open .order-card', state='detached')
    assert store.get_order(order['id'])['closed_manually']


def _supplier_page(screen):
    page = screen.open(BASE + '/suppliers')
    card = page.locator('.supplier[data-name="Север"]')
    card.wait_for()
    return page, card


def _save(page, card, expected_status=200):
    with page.expect_response(lambda res: res.request.method == 'PUT') as exchange:
        card.locator('[data-action="save"]').click()
    assert exchange.value.status == expected_status, exchange.value.text()
    if expected_status == 200:
        page.wait_for_selector('#banner .info')
    return json.loads(exchange.value.request.post_data)


def _row(page):
    row = page.locator(f'#ob-groups tr.ob-row:has(input[data-product-id="{fx.P_BOTTLE}"])')
    row.wait_for()
    return row


def test_minimum_edit_preserves_aliases_and_single_draft(screen):
    aliases = ['ООО "Май"', 'Май розница']
    screen.directory.delete('ООО "Май"')
    screen.directory.upsert('Север', {'aliases': aliases, 'min_order_sum': 1000, 'lead_time_days': 2}, fx.USER)
    screen.store.set_draft_items('Север', [fx._order_item(fx.P_BOTTLE, fx.BAR_LIG, 4),
                                            fx._order_item(fx.P_BOTTLE, fx.BAR_BOL, 2)], fx.USER)
    p1, first = _supplier_page(screen)
    p2, second = _supplier_page(screen)
    first.locator('[data-field="min_order_sum"]').fill('2000')
    second.locator('[data-field="lead_time_days"]').fill('5')
    payload = _save(p2, second)
    assert set(payload) == {'lead_time_days', 'expected'}
    p1.bring_to_front()
    payload = _save(p1, first)
    assert set(payload) == {'min_order_sum', 'expected'}
    assert payload['expected'] == {'min_order_sum': 1000}
    stored = screen.directory.get('Север')
    assert stored['aliases'] == aliases and stored['lead_time_days'] == 5 and stored['min_order_sum'] == 2000
    page = screen.open(BOARD)
    row = _row(page)
    page.wait_for_function('(id) => document.querySelector("#ob-groups input[data-product-id=\\"" + id + "\\"]")?.value === "4"',
                           arg=fx.P_BOTTLE)
    field = row.locator('input')
    field.fill('5')
    with page.expect_response(lambda r: r.request.method == 'POST' and r.url.endswith('/api/orders/draft')) as reply:
        field.press('Tab')
    assert reply.value.status == 200
    page.reload()
    page.wait_for_function('(id) => document.querySelector("#ob-groups input[data-product-id=\\"" + id + "\\"]")?.value === "5"',
                           arg=fx.P_BOTTLE)
    assert list(screen.store.get_drafts()) == ['Север']
    assert screen.store.draft_quantities(fx.BAR_LIG) == {fx.P_BOTTLE: 5}
    assert screen.store.draft_quantities(fx.BAR_BOL) == {fx.P_BOTTLE: 2}
    p1.bring_to_front()
    first.locator('[data-field="aliases"]').fill('')
    payload = _save(p1, first)
    assert payload['expected']['aliases'] == aliases and payload['aliases'] == []
    assert screen.directory.get('Север')['aliases'] == []
    first.locator('[data-field="aliases"]').fill('Север 1; Север 2\nСевер 3, Север 4')
    payload = _save(p1, first)
    assert payload['expected']['aliases'] == []
    assert payload['aliases'] == ['Север 1', 'Север 2', 'Север 3', 'Север 4']
    assert screen.directory.get('Север')['aliases'] == payload['aliases']


def test_supplier_two_windows_show_both_values_before_retry(screen):
    screen.directory.upsert('Север', {'min_order_sum': 1000}, fx.USER)
    p1, a = _supplier_page(screen)
    p2, b = _supplier_page(screen)
    a.locator('[data-field="min_order_sum"]').fill('2000')
    a.locator('[data-field="note"]').fill('не терять')
    b.locator('[data-field="min_order_sum"]').fill('3000')
    _save(p2, b)
    # Перерисовка после сохранения другой карточки не меняет исходные
    # значения несохранённой формы в первом окне.
    p1.bring_to_front()
    other = p1.locator('.supplier[data-name="Метро"]')
    note = other.locator('[data-field="note"]')
    assert note.is_visible() and note.is_editable()
    note.fill('проверить')
    _save(p1, other)
    _save(p1, a, 409)
    conflict = a.locator('[data-role="conflict"]')
    conflict.wait_for()
    check_notice(p1, conflict)
    text = conflict.inner_text()
    assert '2000' in text and '3000' in text
    assert screen.directory.get('Север')['min_order_sum'] == 3000
    assert a.locator('[data-field="note"]').input_value() == 'не терять'
    with p1.expect_response(lambda r: r.request.method == 'PUT') as reply:
        activate(p1, conflict.locator('[data-action="keep-mine"]'))
    assert reply.value.status == 200
    assert screen.directory.get('Север')['min_order_sum'] == 2000
    assert screen.directory.get('Север')['note'] == 'не терять'
    p2.bring_to_front()
    b.locator('[data-field="min_order_sum"]').fill('4000')
    b.locator('[data-field="lead_time_days"]').fill('8')
    _save(p2, b, 409)
    b.locator('[data-action="keep-current"]').click()
    assert b.locator('[data-field="min_order_sum"]').input_value() == '2000'
    assert b.locator('[data-field="lead_time_days"]').input_value() == '8'
    assert set(_save(p2, b)) == {'lead_time_days', 'expected'}
    assert screen.directory.get('Север')['lead_time_days'] == 8
    assert screen.directory.get('Север')['min_order_sum'] == 2000


def test_draft_sources_visible_and_removable_without_combining(screen):
    screen.store.set_draft_items('ООО "Май"', [fx._order_item(fx.P_BOTTLE, fx.BAR_LIG, 4),
                                                fx._order_item(fx.P_BOTTLE, fx.BAR_BOL, 2)], fx.USER)
    screen.store.set_draft_item('Север', fx._order_item(fx.P_BOTTLE, fx.BAR_LIG, 5), fx.USER)
    page = screen.open(BOARD)
    for _ in range(2):
        row = _row(page)
        warning = row.locator('.draft-conflict')
        warning.wait_for()
        text = warning.inner_text()
        assert 'Север' in text and '5' in text and 'Май' in text and '4' in text
        assert row.locator('input').is_disabled() and not row.locator('input').input_value()
        assert not row.locator('.ob-take:visible').count()
        assert not [req for req in screen.writes if req[1].startswith('/api/orders')]
        page.reload()
    check_notice(page, _row(page).locator('.draft-conflict'))
    activate(page, _row(page).locator('.draft-conflict button'))
    card = page.locator('#order-drafts .order-card').filter(has=page.locator('h4', has_text='Север'))
    card.wait_for()
    assert 'свер' in card.inner_text().lower()
    with page.expect_response(lambda r: r.request.method == 'POST' and r.url.endswith('/api/orders/draft')) as reply:
        card.locator('[data-remove-product]').click()
    assert reply.value.status == 200
    assert json.loads(reply.value.request.post_data)['source_qty'] == 5
    page.wait_for_selector('#order-drafts .draft-conflict', state='detached')
    assert list(screen.store.get_drafts()) == ['ООО "Май"']
    assert screen.store.draft_quantities(fx.BAR_LIG) == {fx.P_BOTTLE: 4}
    assert screen.store.draft_quantities(fx.BAR_BOL) == {fx.P_BOTTLE: 2}
    page.click('.tab[data-tab="order-board"]')
    row = _row(page)
    assert row.locator('input').is_enabled() and row.locator('input').input_value() == '4'


def test_single_invoice_in_two_cards_warns_before_one_manual_close(screen):
    for operation in screen.snapshot['operations']:
        if operation['product'] == fx.P_NEW and operation['documentType'] == 'INCOMING_INVOICE':
            operation['amount'] = '4.0'
    store = screen.store
    for supplier, qty in (('Первый', 4), ('Второй', 8)):
        store.set_draft_item(supplier, fx._order_item(fx.P_NEW, fx.BAR_LIG, qty), fx.USER)
        store.send(supplier, fx.USER)
    data = store._load()
    for day, order in enumerate(data['orders'], start=24):
        order['sent_at'] = f'2025-10-{day}T10:00:00'
    store._save(data)
    page = screen.open(BOARD)
    page.click('#ob-orders-warning button')
    first = page.locator('#order-open .order-card').filter(has=page.locator('h4', has_text='Первый'))
    first.wait_for()
    assert 'нескольким заказам' in first.inner_text()
    assert '26.10' in first.inner_text() and '4 шт' in first.inner_text()
    first.locator('[data-action="close"]').click()
    first.wait_for(state='detached')
    assert 'нескольким заказам' in screen.dialogs[-1]
    assert store.open_quantities(fx.BAR_LIG) == {fx.P_NEW: 8}
    page.reload()
    page.click('#ob-orders-warning button')
    assert 'Второй' in page.inner_text('#order-open')
    assert store.open_quantities(fx.BAR_LIG) == {fx.P_NEW: 8}
    assert len([r for r in screen.writes if r[1].endswith('/close')]) == 1


def test_only_reviewed_sources_can_be_marked_sent(screen):
    store = screen.store
    for name, qty in (('ООО "Май"', 4), ('Север', 5)):
        store.set_draft_item(name, fx._order_item(fx.P_BOTTLE, fx.BAR_LIG, qty), fx.USER)
    page = screen.open(BOARD)
    _row(page).locator('.draft-conflict button').click()
    card = page.locator('#order-drafts .order-card').filter(has=page.locator('h4', has_text='Север'))
    card.wait_for()
    page.wait_for_load_state('networkidle')
    store.set_draft_item('Север', fx._order_item(fx.P_BOTTLE, fx.BAR_LIG, 7), fx.USER)
    for expected in (409, 200):
        with page.expect_response(lambda r: r.url.endswith('/api/orders/send')) as reply:
            card.locator('[data-action="send"]').click()
        assert reply.value.status == expected
        if expected == 409:
            card.locator('.draft-conflict', has_text='7 шт').wait_for()
            assert not store.list_orders() and 'Север' in store.get_drafts()
        else:
            card.wait_for(state='detached')
    assert 'Май' in screen.dialogs[-1] and 'Север' in screen.dialogs[-1] and '7 шт' in screen.dialogs[-1]
    assert list(store.get_drafts()) == ['ООО "Май"']
    assert store.open_quantities(fx.BAR_LIG) == {fx.P_BOTTLE: 7}
    assert store.draft_quantities(fx.BAR_LIG) == {fx.P_BOTTLE: 4}
