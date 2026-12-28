"""Репетиция восстановления на учебных данных. Не читает рабочий каталог data."""
import hashlib
import shutil
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from time import perf_counter

import pytest
from openpyxl import load_workbook

from core import receiving_photo_store as photos, receiving_store as receipts
from core.order_store import OrderStore
from core.salary_export import build_salary_workbook
from core.shifts_manager import ShiftsManager
from core.supplier_directory import SupplierDirectory


USER = {'login': 'demo', 'display_name': 'Тест'}
ATTACHMENT = b'\xff\xd8\xffdemo\xff\xd9'
DBS = ('shifts.db', 'receiving.db')


@contextmanager
def _receiving(root):
    old_db, old_dir = receipts._path_override, photos._dir_override
    receipts.set_db_path(str(root / 'receiving.db'))
    photos.set_dir(str(root / photos.PHOTO_DIR_NAME))
    try:
        yield
    finally:
        receipts.set_db_path(old_db)
        photos.set_dir(old_dir)


def _seed(root):
    root.mkdir()
    shifts = ShiftsManager(db_path=str(root / 'shifts.db'))
    location, role = shifts.get_locations()[0]['id'], shifts.get_roles()[0]['id']
    for day, minutes in [('2026-12-08', 300), ('2026-12-09', 360)]:
        sid = shifts.create_shift(day, 'Тест', location, role, start_time='14:00')
        assert shifts.set_shift_fact(sid, minutes)
    directory = SupplierDirectory(str(root / 'suppliers.json'))
    directory.upsert('Учебный', {'aliases': ['Первый', 'Второй'], 'min_order_sum': 1000}, USER)
    orders = OrderStore(str(root / 'orders.json'))
    orders.set_draft_item('Учебный', {'product_id': 'sku', 'name': 'Товар', 'bar': 'Бар',
                                        'qty': 4, 'unit': 'шт', 'kind': 'bottle'}, USER)
    order = orders.send('Учебный', USER)
    with _receiving(root):
        rid = receipts.create_receipt(USER, note=order['id'])['id']
        gtin = '04600000000015'
        scan = dict(ok=True, kind='ean', gtin=gtin, serial=None, key=gtin, code=gtin,
                    reason='', message='Принято')
        receipts.add_scan(rid, scan, gtin, 'scan-1', 'scanner', '', USER)
        ok, name = photos.save(ATTACHMENT, rid)
        assert ok
        receipts.add_invoice(rid, name, len(ATTACHMENT), USER)
        receipts.close_receipt(rid, USER)
    book = build_salary_workbook({
        'month': '2026-12', 'roles': [{'name': 'бармен', 'rate': 300}],
        'kpi_names': [], 'base_per_kpi': 0,
        'employees': [{'name': 'Тест', 'hours_by_role': {'бармен': 11},
                       'pay_by_role': {'бармен': 3300}, 'shifts_count': 2,
                       'kpi_premiums': [], 'adjustments': {}}],
    })
    book.save(root / 'salary.xlsx')
    book.close()


def _manifest(root):
    return {p.relative_to(root): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob('*') if p.is_file()}


def _formulas(root):
    with closing(load_workbook(root / 'salary.xlsx', data_only=False)) as book:
        return {cell.coordinate: cell.value for row in book.active for cell in row
                if cell.data_type == 'f'}


def _db_rows(db):
    with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True)) as con:
        assert con.execute('PRAGMA integrity_check').fetchall() == [('ok',)]
        assert not con.execute('PRAGMA foreign_key_check').fetchall()
        return list(con.iterdump())


def _backup(root, archive):
    # Все писатели остановлены. Для SQLite берём согласованный снимок вместе с WAL.
    archive.mkdir()
    for filename in DBS:
        with closing(sqlite3.connect((root / filename).as_uri() + '?mode=ro', uri=True)) as src:
            with closing(sqlite3.connect(archive / filename)) as dest:
                src.backup(dest)
    for filename in ('suppliers.json', 'orders.json', 'salary.xlsx'):
        shutil.copy2(root / filename, archive)
    shutil.copytree(root / photos.PHOTO_DIR_NAME, archive / photos.PHOTO_DIR_NAME)


def _verify(root):
    shifts = ShiftsManager(db_path=str(root / 'shifts.db'))
    assert sorted((s['date'], s['fact_minutes']) for s in shifts.get_shifts_for_month(2026, 12)) == [
        ('2026-12-08', 300), ('2026-12-09', 360)]
    orders = OrderStore(str(root / 'orders.json'))
    suppliers = SupplierDirectory(str(root / 'suppliers.json')).view()
    with _receiving(root):
        receipt, = receipts.list_receipts()
        assert receipt['counts']['units'] == receipt['counts']['invoices'] == 1
        order = orders.get_order(receipt['note'])
        assert order['status'] == 'sent' and orders.open_quantities('Бар') == {'sku': 4}
        assert suppliers.resolve('Первый') == suppliers.resolve('Второй') == order['supplier']
        invoice, = receipts.list_invoices(receipt['id'])
        photo = Path(photos.photo_path(invoice['name']))
        assert list(photo.parent.glob('*.jpg')) == [photo]
        assert photo.read_bytes() == ATTACHMENT and invoice['size'] == len(ATTACHMENT)
    assert _formulas(root)


def test_restore_fixtures_and_open_with_previous_build(tmp_path, monkeypatch):
    calls = []

    def offline(*args, **kwargs):
        calls.append(1)
        pytest.fail('Восстановлению не нужна сеть')

    monkeypatch.setattr('socket.socket.connect', offline)
    original, archive, restored = (tmp_path / name for name in ('original', 'archive', 'restored'))
    _seed(original)
    rows = {name: _db_rows(original / name) for name in DBS}
    formulas = _formulas(original)
    before = _manifest(original)
    _backup(original, archive)
    hashes = _manifest(archive)
    started = perf_counter()
    shutil.copytree(archive, restored)
    assert _manifest(restored) == hashes
    for _ in range(2):
        _verify(restored)
        assert _formulas(restored) == formulas
        assert {name: _db_rows(restored / name) for name in DBS} == rows
    print(f'Restore and two reads: {perf_counter() - started:.3f}s, '
          f'{len(hashes)} files, {len(formulas)} formulas')
    assert _manifest(original) == before
    assert _manifest(archive) == hashes
    assert calls == []
