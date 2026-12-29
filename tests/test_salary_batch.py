"""F03. Минимальный приёмник Sheets API с атомарным пакетом и потерей ответа."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from threading import Barrier
from types import SimpleNamespace

import pytest

from core import salary_gsheet as gs, storage_paths
from core.salary_layout import auto_sheet_title, build_sheet
from tests.test_salary_export import _payload


TITLE = auto_sheet_title('2026-07')


def _tab(sid, title, rows):
    width = max(len(r['values']) for r in rows)
    return {'properties': {'title': title, 'sheetId': sid, 'sheetType': 'GRID',
                           'gridProperties': {'rowCount': len(rows), 'columnCount': width}},
            'developerMetadata': [], 'data': [{'rowData': deepcopy(rows)}]}


def _short():
    payload = _payload()
    payload['employees'].pop()
    payload['kpi_names'].pop()
    payload['employees'][0]['kpi_premiums'].pop()
    return payload


def _request(fn):
    return SimpleNamespace(execute=fn)


class Sheets:
    def __init__(self):
        self.manual = _tab(1, 'июль2026', [{'values': [{'userEnteredValue': {'formulaValue': '=7+9'}}]}])
        self.old = _tab(0, TITLE, gs.build_grid(build_sheet(_payload())))
        self.tabs = deepcopy([self.manual, self.old])
        self.calls = []
        self.clears = self.reads = 0
        self.reject = self.lose_reply = self.unreadable = False

    def spreadsheets(self):
        return self

    def get(self, *, spreadsheetId, fields, ranges=None, **kwargs):
        def read():
            self.reads += 1
            if self.unreadable and self.calls:
                raise TimeoutError()
            results = deepcopy(self.tabs)
            if ranges:
                assert len(ranges) == 1 and TITLE in ranges[0]
                results = [tab for tab in results if tab['properties']['title'] == TITLE]
            if 'rowData' not in fields:
                for tab in results:
                    tab.pop('data')
            return {'sheets': results}
        return _request(read)

    def values(self):
        return self

    def clear(self, **kwargs):
        # Старый код здесь успевал уничтожить предыдущую версию до отказа.
        def clear_values():
            self.clears += 1
            self.tabs[1]['data'][0]['rowData'] = []
        return _request(clear_values)

    def batchUpdate(self, *, spreadsheetId, body):
        def execute():
            ops = body['requests']
            self.calls.append(deepcopy(ops))
            draft = deepcopy(self.tabs)
            for op in ops:
                self._apply(draft, op)
            if self.reject:
                raise ValueError('Запрос отклонён целиком')
            self.tabs = draft
            if self.lose_reply:
                raise TimeoutError('Потерян ответ после применения')
            return {'replies': [{} for _ in ops]}
        return _request(execute)

    def _apply(self, tabs, op):
        by_id = {t['properties']['sheetId']: t for t in tabs}
        kind, item = next(iter(op.items()))
        if kind == 'addSheet':
            props = item['properties']
            assert props['sheetId'] not in by_id and props['title'] == TITLE
            assert not any(t['properties']['title'] == TITLE for t in tabs)
            tabs.append({'properties': props, 'data': [{'rowData': []}], 'developerMetadata': []})
        elif kind == 'updateSheetProperties':
            props = item['properties']
            current = by_id[props['sheetId']]['properties']['gridProperties']
            current.update(props['gridProperties'])
        elif kind == 'updateCells':
            rng = item['range']
            tab = by_id[rng['sheetId']]
            size = tab['properties']['gridProperties']
            assert rng['endColumnIndex'] <= size['columnCount']
            assert rng['endRowIndex'] <= size['rowCount']
            assert item['fields'] == 'userEnteredValue,userEnteredFormat'
            rows = tab['data'][0]['rowData']
            incoming = item.get('rows', [])
            for i in range(rng['startRowIndex'], rng['endRowIndex']):
                while i >= len(rows):
                    rows.append({'values': []})
                cells = rows[i].setdefault('values', [])
                src = incoming[i]['values'] if i < len(incoming) else []
                for j in range(rng['startColumnIndex'], rng['endColumnIndex']):
                    while j >= len(cells):
                        cells.append({})
                    cells[j] = deepcopy(src[j]) if j < len(src) else {}
        elif kind == 'createDeveloperMetadata':
            metadata = deepcopy(item['developerMetadata'])
            assert metadata['visibility'] == 'DOCUMENT'
            metadata['metadataId'] = 34
            by_id[metadata['location']['sheetId']]['developerMetadata'].append(metadata)
        elif kind == 'updateDeveloperMetadata':
            mid = item['dataFilters'][0]['developerMetadataLookup']['metadataId']
            entry, = [v for t in tabs for v in t['developerMetadata'] if v['metadataId'] == mid]
            assert item['fields'] == 'metadataValue'
            entry.update(item['developerMetadata'])
        else:
            assert kind == 'updateDimensionProperties'
            assert item['range']['sheetId'] != 1


@pytest.fixture
def receiver(monkeypatch, tmp_path):
    api = Sheets()
    monkeypatch.setattr(gs, '_service', lambda: api)
    monkeypatch.setattr(storage_paths, 'get_data_path', lambda name: str(tmp_path / name))
    monkeypatch.setenv('SALARY_SHEET_ID', 'demo')
    monkeypatch.delenv('SALARY_GSHEET_WRITES_ENABLED', raising=False)
    return api


def test_failed_batch_preserves_old_sheet_and_tail(receiver):
    api = receiver
    api.reject = True
    with pytest.raises(gs.GSheetError):
        gs.sync_to_master(_short())
    assert api.clears == 0 and len(api.calls) == 1
    assert api.tabs == [api.manual, api.old]


@pytest.mark.parametrize('marker', [
    'v1:12:6:bad', 'v1:999:5:' + 'a' * 64 + ':' + 'b' * 64, None,
])
def test_invalid_marker_does_not_authorize_clearing_a_range(receiver, marker):
    receiver.tabs[1]['developerMetadata'] = [
        {'metadataId': 34, 'metadataKey': gs.VERSION_KEY, 'metadataValue': marker}]
    before = deepcopy(receiver.tabs)
    with pytest.raises(gs.GSheetError):
        gs.sync_to_master(_short())
    assert not receiver.calls and receiver.clears == 0 and receiver.tabs == before


def test_smaller_then_larger_keeps_id_formulas_and_manual_cells(receiver):
    api = receiver
    # Ячейка вне прежней ведомости не принадлежит выгрузке.
    note = {'userEnteredValue': {'stringValue': 'заметка справа'}}
    api.tabs[1]['data'][0]['rowData'][2]['values'].append(note)
    api.tabs[1]['properties']['gridProperties']['columnCount'] += 1
    result = gs.sync_to_master(_short())
    assert '#gid=0' in result['url']
    assert api.clears == 0 and len(api.calls) == 1
    small = gs.build_grid(build_sheet(_short()))
    rows = api.tabs[1]['data'][0]['rowData']
    assert rows[2]['values'][-1] == note
    assert not rows[-1]['values'][0].get('userEnteredValue')
    assert not rows[1]['values'][7].get('userEnteredValue')
    assert rows[1]['values'][6]['userEnteredValue'] == {'stringValue': 'ИТОГО'}
    assert rows[len(small) - 1]['values'][5] == small[-1]['values'][5]
    assert api.tabs[0] == api.manual
    assert len(api.tabs[1]['developerMetadata']) == 1
    gs.export_to_gsheet(_payload())
    assert len(api.calls) == 2 and len(api.tabs[1]['developerMetadata']) == 1
    assert api.tabs[1]['data'][0]['rowData'][-1] == api.old['data'][0]['rowData'][-1]
    assert api.tabs[0] == api.manual


def test_growth_resizes_grid_in_the_same_batch(receiver):
    api = receiver
    api.tabs[1] = _tab(0, TITLE, gs.build_grid(build_sheet(_short())))
    gs.sync_to_master(_payload())
    assert len(api.calls) == 1 and api.clears == 0
    assert api.tabs[1]['data'][0]['rowData'][-1] == api.old['data'][0]['rowData'][-1]


@pytest.mark.parametrize('existing', [True, False])
def test_lost_reply_reconciles_cells_and_version_before_repeat(receiver, existing):
    api = receiver
    if not existing:
        api.tabs.pop()
    api.lose_reply = True
    result = gs.sync_to_master(_short())
    assert result['tab'] == TITLE
    assert len(api.calls) == 1 and len(api.tabs) == 2 and api.reads >= 2
    assert any('createDeveloperMetadata' in op for op in api.calls[0])
    if not existing:
        assert api.calls[0][0]['addSheet']['properties']['title'] == TITLE
    api.lose_reply = False
    assert gs.export_to_gsheet(_short())['url'] == result['url']
    assert len(api.calls) == 1 and len(api.tabs) == 2 and api.tabs[0] == api.manual


@pytest.mark.parametrize('existing', [True, False])
def test_button_and_night_share_one_write_after_lost_reply(receiver, monkeypatch, existing):
    """Два клиента одновременно подготовили один месяц. Ответ первой записи потерялся."""
    if not existing:
        receiver.tabs.pop()
    receiver.lose_reply = True
    ready = Barrier(2, timeout=10)

    def service():
        ready.wait()
        return receiver

    monkeypatch.setattr(gs, '_service', service)
    with ThreadPoolExecutor(max_workers=2) as pool:
        button = pool.submit(gs.export_to_gsheet, _short())
        night = pool.submit(gs.sync_to_master, _short())
        assert button.result(timeout=20) == night.result(timeout=20)
    assert receiver.clears == 0 and len(receiver.calls) == 1
    assert len(receiver.tabs) == 2 and receiver.tabs[0] == receiver.manual
    assert len(receiver.tabs[1]['developerMetadata']) == 1


def test_lost_reply_and_failed_read_back_require_verification(receiver):
    api = receiver
    api.lose_reply = api.unreadable = True
    with pytest.raises(gs.GSheetError, match='подтвердить'):
        gs.sync_to_master(_short())
    assert len(api.calls) == 1
    api.lose_reply = api.unreadable = False
    gs.sync_to_master(_short())
    assert len(api.calls) == 1


def test_identical_marker_does_not_mask_different_formula(receiver):
    api = receiver
    gs.sync_to_master(_short())
    rows = api.tabs[1]['data'][0]['rowData']
    rows[1]['values'][5]['userEnteredValue'] = {'formulaValue': '=1'}
    with pytest.raises(gs.GSheetError):
        gs.sync_to_master(_short())
    assert len(api.calls) == 1


@pytest.mark.parametrize('manual', [{'formulaValue': '=2+5'}, {'numberValue': 777}, {}])
def test_new_calculation_keeps_manual_change_in_previous_tail(receiver, manual):
    """Прежняя итоговая ячейка исчезла бы при уменьшении диапазона."""
    gs.sync_to_master(_payload())
    rows = receiver.tabs[1]['data'][0]['rowData']
    assert rows[-1]['values'][-1].get('userEnteredValue')
    rows[-1]['values'][-1]['userEnteredValue'] = manual
    before = deepcopy(receiver.tabs)
    with pytest.raises(gs.GSheetError, match='изменены'):
        gs.export_to_gsheet(_short())
    assert len(receiver.calls) == 1 and receiver.clears == 0 and receiver.tabs == before


@pytest.mark.parametrize('marked', [False, True])
@pytest.mark.parametrize('side', ['right', 'below'])
def test_growing_sheet_does_not_overwrite_occupied_cells(receiver, marked, side):
    """Занятая клетка входит только в будущий диапазон выгрузки."""
    tab = _tab(0, TITLE, gs.build_grid(build_sheet(_short())))
    receiver.tabs[1] = tab
    if marked:
        gs.sync_to_master(_short())
        tab = receiver.tabs[1]
    rows = tab['data'][0]['rowData']
    size = tab['properties']['gridProperties']
    note = {'userEnteredValue': {'stringValue': 'сверить вручную'}}
    if side == 'right':
        rows[2]['values'].append(note)
        size['columnCount'] += 1
    else:
        rows.append({'values': [note]})
        size['rowCount'] += 1
    before = deepcopy(receiver.tabs)
    with pytest.raises(gs.GSheetError, match='заняты'):
        gs.sync_to_master(_payload())
    assert len(receiver.calls) == int(marked) and receiver.clears == 0 and receiver.tabs == before


def test_changed_marker_bounds_inside_grid_cannot_authorize_clearing(receiver):
    gs.sync_to_master(_payload())
    tab = receiver.tabs[1]
    marker, = tab['developerMetadata']
    parts = marker['metadataValue'].split(':')
    parts[2] = str(int(parts[2]) + 1)
    tab['properties']['gridProperties']['columnCount'] += 1
    marker['metadataValue'] = ':'.join(parts)
    before = deepcopy(receiver.tabs)
    with pytest.raises(gs.GSheetError):
        gs.sync_to_master(_short())
    assert len(receiver.calls) == 1 and receiver.tabs == before


def test_read_back_without_formats_and_trailing_empty_cells(receiver):
    gs.sync_to_master(_short())
    for row in receiver.tabs[1]['data'][0]['rowData']:
        cells = row['values']
        for cell in cells:
            cell.pop('userEnteredFormat', None)
        while cells and not cells[-1].get('userEnteredValue'):
            cells.pop()
        if not cells:
            row.clear()
    gs.sync_to_master(_short())
    assert len(receiver.calls) == 1
    gs.sync_to_master(_payload())
    assert len(receiver.calls) == 2 and receiver.tabs[0] == receiver.manual


def test_batch_rejected_before_mutation_if_oversize_or_disabled(receiver, monkeypatch):
    api = receiver
    monkeypatch.setenv('SALARY_GSHEET_WRITES_ENABLED', '0')
    for publish in (gs.sync_to_master, gs.export_to_gsheet):
        with pytest.raises(gs.GSheetNotConfigured):
            publish(_payload())
    monkeypatch.delenv('SALARY_GSHEET_WRITES_ENABLED')
    monkeypatch.setattr(gs, 'MAX_BATCH_BYTES', 1)
    with pytest.raises(gs.GSheetError):
        gs.sync_to_master(_payload())
    assert api.clears == 0 and not api.calls and api.tabs == [api.manual, api.old]


def test_new_tab_rejected_atomically_and_legacy_notes_stop_an_unknown_layout(receiver):
    api = receiver
    api.tabs.pop()
    api.reject = True
    with pytest.raises(gs.GSheetError):
        gs.sync_to_master(_payload())
    assert api.tabs == [api.manual] and len(api.calls) == 1
    api.reject = False
    api.tabs.append(_tab(0, TITLE, [{'values': [{'userEnteredValue': {'stringValue': 'неизвестный формат'}}]}]))
    with pytest.raises(gs.GSheetError):
        gs.sync_to_master(_payload())
    assert len(api.calls) == 1


def test_wide_new_month_and_existing_manual_id(receiver):
    api = receiver
    api.tabs.pop()
    payload = _payload()
    payload['employees'] = [dict(payload['employees'][0], name=f'Тест {i:02d}') for i in range(35)]
    gs.sync_to_master(payload)
    assert len(api.calls) == 1 and api.tabs[0] == api.manual
    new = api.tabs[1]
    assert new['properties']['gridProperties']['columnCount'] >= 41
    assert new['data'][0]['rowData'][-1]['values'][40]['userEnteredValue']['formulaValue'].startswith('=')


def test_legacy_standalone_file_is_created_with_contents(receiver, monkeypatch):
    # Установка без общей таблицы. Не отдаём пустой файл первым вызовом.
    api = receiver
    monkeypatch.delenv('SALARY_SHEET_ID')
    created = []
    monkeypatch.setattr(gs, '_grant_access', lambda *a: None)
    monkeypatch.setattr(gs, '_move_to_folder', lambda *a: None)

    def create(*, body, fields):
        created.append(body)
        return _request(lambda: {'spreadsheetId': 'demo', 'sheets': [{'properties': {'sheetId': 15}}]})

    api.create = create
    result = gs.export_to_gsheet(_payload())
    assert result['url'].endswith('#gid=15')
    assert len(created) == 1 and not api.calls
    sheet, = created[0]['sheets']
    assert sheet['data'][0]['rowData'] == api.old['data'][0]['rowData']
    assert sheet['data'][0]['columnMetadata'][0]['pixelSize'] == 190


def test_google_client_serializes_one_batch_without_network(receiver, monkeypatch):
    import json
    from urllib.parse import unquote, urlsplit
    import httplib2
    from googleapiclient.discovery import build

    calls = []

    class Offline:
        def request(self, uri, method, body=None, **kw):
            calls.append((method, urlsplit(uri).path))
            if method == 'GET':
                assert 'properties' in unquote(uri)
                reply = {'sheets': receiver.tabs}
            else:
                assert method == 'POST' and urlsplit(uri).path.endswith(':batchUpdate')
                ops = json.loads(body)['requests']
                assert ops[-1]['createDeveloperMetadata']['developerMetadata']['location'] == {'sheetId': 0}
                assert any(op.get('updateCells', {}).get('rows') for op in ops)
                reply = {'replies': [{} for _ in ops]}
            return httplib2.Response({'status': '200'}), json.dumps(reply).encode()

    service = build('sheets', 'v4', http=Offline(), cache_discovery=False, static_discovery=True)
    monkeypatch.setattr(gs, '_service', lambda: service)
    gs.sync_to_master(_short())
    assert [m for m, path in calls] == ['GET', 'GET', 'POST']


def test_previous_clear_kept_only_formatting(receiver):
    api = receiver
    api.tabs[1]['data'][0]['rowData'] = [{}, {'values': [{}, {'userEnteredFormat': {'textFormat': {'bold': True}}}]}]
    assert gs.sync_to_master(_short())['tab'] == TITLE
    assert len(api.calls) == 1 and api.clears == 0 and api.tabs[0] == api.manual


def test_lost_reply_numeric_round_trip_and_real_change(receiver, monkeypatch):
    api = receiver
    payload = _short()
    amount = 5000 * .07
    payload['employees'][0]['kpi_premiums'][0] = amount
    original = api.get

    def read_back(**kwargs):
        def execute():
            response = original(**kwargs).execute()
            if kwargs.get('ranges') and api.calls:
                rows = response['sheets'][0]['data'][0]['rowData']
                for row in rows:
                    for cell in row.get('values', []):
                        value = cell.get('userEnteredValue', {})
                        if value.get('numberValue') == amount:
                            value['numberValue'] = 350
            return response
        return _request(execute)

    monkeypatch.setattr(api, 'get', read_back)
    api.lose_reply = True
    assert gs.sync_to_master(payload)['tab'] == TITLE
    api.lose_reply = False
    assert gs.sync_to_master(payload)['tab'] == TITLE
    payload['employees'][0]['kpi_premiums'][0] = 350
    assert gs.sync_to_master(payload)['tab'] == TITLE
    assert len(api.calls) == 1
    rows = api.tabs[1]['data'][0]['rowData']
    target = next(cell['userEnteredValue'] for row in rows for cell in row.get('values', [])
                  if cell.get('userEnteredValue', {}).get('numberValue') == amount)
    target['numberValue'] = 350.01
    with pytest.raises(gs.GSheetError, match='изменены'):
        gs.sync_to_master(payload)
    assert len(api.calls) == 1


@pytest.mark.parametrize('existing', [True, False])
def test_google_shortens_one_cell_total_after_write(receiver, monkeypatch, existing):
    """Google возвращает =SUM(F3) вместо отправленного =SUM(F3:F3)."""
    api = receiver
    if not existing:
        api.tabs.pop()
    original = api.get

    def read_back(**kwargs):
        def execute():
            response = original(**kwargs).execute()
            if kwargs.get('ranges') and api.calls:
                rows = response['sheets'][0]['data'][0]['rowData']
                for i, row in enumerate(rows, start=1):
                    for cell in row.get('values', []):
                        value = cell.get('userEnteredValue', {})
                        if value.get('formulaValue') == f'=SUM(F{i}:F{i})':
                            value['formulaValue'] = f'=SUM(F{i})'
            return response
        return _request(execute)

    monkeypatch.setattr(api, 'get', read_back)
    api.lose_reply = True
    assert gs.sync_to_master(_short())['tab'] == TITLE
    api.lose_reply = False
    assert gs.export_to_gsheet(_short())['tab'] == TITLE
    assert len(api.calls) == 1
    assert len(api.tabs[1]['developerMetadata']) == 1
    assert gs.sync_to_master(_payload())['tab'] == TITLE
    assert len(api.calls) == 2 and api.tabs[0] == api.manual


@pytest.mark.parametrize('changed', ['=SUM(F4)', '=SUM(G3)', '=SUM(F3:F4)', '=SUM(F3)+0', '=F3'])
def test_one_cell_total_still_protects_manual_formulas(receiver, changed):
    gs.sync_to_master(_short())
    rows = receiver.tabs[1]['data'][0]['rowData']
    cell = rows[2]['values'][6]
    assert cell['userEnteredValue'] == {'formulaValue': '=SUM(F3:F3)'}
    cell['userEnteredValue'] = {'formulaValue': changed}
    with pytest.raises(gs.GSheetError, match='формулы изменены'):
        gs.sync_to_master(_payload())
    assert len(receiver.calls) == 1 and receiver.tabs[0] == receiver.manual
