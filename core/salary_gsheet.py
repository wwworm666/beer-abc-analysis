"""
Экспорт расчёта ЗП (/salary) в Google Таблицу — рендерер раскладки в Sheets API.

## Что это

Вторая кнопка экспорта на `/salary`: те же строки и формулы, что в .xlsx, но
записанные прямо в Google Таблицу — бухгалтерия работает в Таблицах (эталон
«Новая таблица (3).xlsx» сам выгружен оттуда). Плюс к .xlsx: Таблицы считают
формулы на сервере, поэтому «пустых формульных ячеек в предпросмотре» здесь
нет в принципе.

Раскладка — общая с .xlsx (`core/salary_layout.py`), так что форматы не
разъезжаются: строка/формула/цвет правится в одном месте.

## Файлы

- `core/salary_layout.py` — что писать (строки, формулы, цвета).
- `core/salary_gsheet.py`  — этот модуль: превращает раскладку в запросы
  Sheets API и выполняет их.
- `routes/salary.py`       — эндпоинт `POST /api/salary/export-gsheet`.

## Один адрес записи, два триггера (правка 2026-08-06)

И кнопка, и ночная задача пишут ОДНУ вкладку «Июль_2026_Автоматическая» в
таблице бухгалтерии `SALARY_SHEET_ID` и обновляют автоматический диапазон.

- **Ночная выгрузка в 04:00** — `sync_to_master()` через
  `core/salary_scheduler.py`, payload собирается на сервере, месяц — текущий
  (+ предыдущий до 7 числа).
- **Кнопка «Обновить Google»** — `export_to_gsheet()`: то же самое, но сейчас,
  за месяц, открытый на странице, и по данным этого расчёта.

Ручная вкладка месяца («июль2026») не трогается — в ней бухгалтер ведёт
«мосты», отпуск, доп доход и вычеты, которых приложение не знает. Разделение
вкладок и снимает конфликт.

**Почему кнопка больше не создаёт свой файл.** Создание таблицы
(`POST /v4/spreadsheets`) сервис-аккаунту недоступно — в проде это `403 The
caller does not have permission` (у него нет своего Диска). Владелец нажал
кнопку 2026-08-05 сразу после простановки штрафов и вместо результата получил
500. Запись в расшаренную таблицу работает, ею всё время ходила ночная
выгрузка. `create_new_spreadsheet()` остался фоллбэком для установки без
`SALARY_SHEET_ID` (там же шаринг новых файлов через `SALARY_SHARE_WITH`).

## Как работает

1. Авторизация — сервис-аккаунт Google Cloud (JSON-ключ). API-ключа
   недостаточно: запись в Таблицы требует OAuth-учётки, а сервис-аккаунт —
   единственный вариант без интерактивного входа пользователя.
2. Перед заменой сверяем значения и формулы с меткой прежней версии и
   проверяем, свободны ли новые ячейки. Очистка старого диапазона, запись
   и метка версии применяются в одном batchUpdate. После потери ответа
   повторно читаем результат.
3. Скоуп Drive — `drive.file`: сервис-аккаунт видит только то, что создал
   сам. Поэтому таблицу бухгалтерии он читает через Sheets API (она ему
   расшарена), а правами управляет только у собственных новых файлов.

## Переменные окружения

    GOOGLE_SA_JSON   путь к JSON-ключу сервис-аккаунта
                     (по умолчанию /app/secrets/google-sa.json)
    SALARY_SHEET_ID  id таблицы бухгалтерии — цель НОЧНОЙ выгрузки
    SALARY_GSHEET_WRITES_ENABLED  0 — запрет публикации для всех способов запуска
    SALARY_SHARE_WITH  (опц.) email через запятую: кому шарить новые таблицы
                     кнопки. Задан — доступ по ссылке не включается
    SALARY_SHEET_FOLDER_ID  (опц.) папка Drive для новых таблиц

## Changelog

- 2026-12-27 — один пакет на автоматическую вкладку, контроль версии и повтора.
- 2026-08-06 — кнопка пишет ту же вкладку «..._Автоматическая», что ночная
  выгрузка: создание отдельного файла отвечало 403 (нет прав у сервис-аккаунта).
- 2026-08-01 (2) — кнопка создаёт новую таблицу; ночная выгрузка пишет в
  отдельную вкладку «..._Автоматическая» таблицы бухгалтерии.
- 2026-08-01 — модуль создан (вторая кнопка экспорта, запрос владельца).
"""

import hashlib
import json
import os
import re

from core import storage_paths
from core.json_store import file_lock
from core.salary_layout import (FILL_HEADER, FILL_RED_LABEL, FILL_TOTAL,
                                FIRST_DATA_ROW, FMT_HOURS, FMT_MONEY,
                                FONT_NAME, FONT_SIZE, HEADER_ROW, HEADERS,
                                WIDTH_EMP, WIDTH_LABEL, WIDTH_META, WIDTH_TOTAL,
                                Formula, auto_sheet_title, build_sheet)

SCOPES = ['https://www.googleapis.com/auth/spreadsheets',
          'https://www.googleapis.com/auth/drive.file']

DEFAULT_KEY_PATH = '/app/secrets/google-sa.json'
# Локальная граница одного пакета по рекомендации Sheets API, не квота сервера.
MAX_BATCH_BYTES = 2_000_000
VERSION_KEY = 'kultura.salary.version'

# Ширины в Таблицах задаются в ПИКСЕЛЯХ, в Excel — в «символах» шрифта по
# умолчанию. Перевод по формуле Excel: px = width * 7 + 5 (округляем).
_PX_PER_CHAR = 7
_PX_PADDING = 5


class GSheetError(Exception):
    """Ошибка экспорта в Google Таблицу с человекочитаемым текстом."""


class GSheetNotConfigured(GSheetError):
    """Нет ключа сервис-аккаунта или библиотек — интеграция не настроена."""


class MasterSheetNotSet(GSheetError):
    """Не задан SALARY_SHEET_ID — ночной выгрузке некуда писать."""


def _px(width):
    return int(round(width * _PX_PER_CHAR + _PX_PADDING))


def _color(hex_color):
    """'FFF2CC' -> {'red': .., 'green': .., 'blue': ..} (Sheets — доли 0..1)."""
    if not hex_color:
        return None
    h = hex_color.lstrip('#')
    return {'red': int(h[0:2], 16) / 255.0,
            'green': int(h[2:4], 16) / 255.0,
            'blue': int(h[4:6], 16) / 255.0}


def _value(v):
    """Ячейка раскладки -> userEnteredValue Sheets API.

    Формулой становится ТОЛЬКО Formula. Обычная строка уходит в stringValue,
    и Таблицы хранят её текстом даже с ведущим «=» — formula injection через
    имя сотрудника невозможен by design (в отличие от openpyxl, где тип ячейки
    приходится вычислять из содержимого).
    """
    if v is None or v == '':
        return {}
    if isinstance(v, Formula):
        return {'formulaValue': str(v)}
    if isinstance(v, bool):
        return {'stringValue': str(v)}
    if isinstance(v, (int, float)):
        return {'numberValue': v}
    return {'stringValue': str(v)}


def _fmt(pattern):
    """Формат числа -> numberFormat Sheets API (General не задаётся)."""
    if not pattern or pattern == FMT_HOURS:
        return None
    return {'type': 'NUMBER', 'pattern': pattern}


def _cell(value, *, fill=None, bold=False, italic=False, color=None,
          fmt=None, center=False, wrap=False):
    """Одна ячейка: значение + оформление (шрифт эталона везде)."""
    text_format = {'fontFamily': FONT_NAME, 'fontSize': FONT_SIZE,
                   'bold': bold, 'italic': italic}
    if color:
        text_format['foregroundColor'] = _color(color)
    cell_format = {'textFormat': text_format}
    if fill:
        cell_format['backgroundColor'] = _color(fill)
    number_format = _fmt(fmt)
    if number_format:
        cell_format['numberFormat'] = number_format
    if center:
        cell_format['horizontalAlignment'] = 'CENTER'
        cell_format['verticalAlignment'] = 'MIDDLE'
    if wrap:
        cell_format['wrapStrategy'] = 'WRAP'
    return {'userEnteredValue': _value(value), 'userEnteredFormat': cell_format}


def build_grid(sheet):
    """Раскладка -> строки ячеек Sheets API (строка 1 пустая, шапка во 2-й)."""
    n_cols = sheet.total_col
    grid = [{'values': []}]                       # строка 1 — пустая

    header = [_cell(HEADERS[0], italic=True, center=True, wrap=True)]
    header += [_cell(h, bold=True, italic=True, center=True, wrap=True)
               for h in HEADERS[1:]]
    header += [_cell(name, fill=FILL_HEADER, bold=True, center=True, wrap=True)
               for name in sheet.employees]
    header.append(_cell('ИТОГО', fill=FILL_HEADER, bold=True, center=True, wrap=True))
    grid.append({'values': header})

    for r in sheet.rows:
        owner, deadline, checker = r.meta
        # тёмно-красная плашка вычетов — подпись белым
        label_color = 'FFFFFF' if r.label_fill == FILL_RED_LABEL else None
        values = [
            _cell(r.label, fill=r.label_fill, bold=r.label_bold,
                  italic=r.label_italic, color=label_color),
            _cell(owner or None, fill=r.owner_fill or r.meta_fill, center=True),
            _cell(deadline or None, fill=r.meta_fill, italic=True, center=True),
            _cell(checker or None, fill=r.meta_fill, center=True),
            _cell(r.tariff, fill=r.meta_fill, italic=True, fmt=FMT_MONEY, center=True),
        ]
        values += [_cell(r.cells[i] if i < len(r.cells) else None,
                         fill=r.data_fill, fmt=r.fmt)
                   for i in range(sheet.n_emp)]
        values.append(_cell(r.total, fill=FILL_TOTAL, bold=True, fmt=r.fmt))
        grid.append({'values': values[:n_cols]})

    return grid


def build_requests(sheet, sheet_id):
    """Раскладка -> запросы batchUpdate для листа `sheet_id`.

    Чистая функция без сети — на ней держатся тесты (реальный API в CI не
    дёргается).
    """
    grid = build_grid(sheet)
    n_rows = len(grid)
    n_cols = sheet.total_col

    requests = [
        # Полная перезапись значений и оформления диапазона листа
        {'updateCells': {
            'range': {'sheetId': sheet_id, 'startRowIndex': 0, 'endRowIndex': n_rows,
                      'startColumnIndex': 0, 'endColumnIndex': n_cols},
            'rows': grid,
            'fields': 'userEnteredValue,userEnteredFormat'}},
        # Шапка и метаданные закреплены — как в .xlsx
        {'updateSheetProperties': {
            'properties': {'sheetId': sheet_id,
                           'gridProperties': {'frozenRowCount': FIRST_DATA_ROW - 1,
                                              'frozenColumnCount': sheet.first_emp_col - 1}},
            'fields': 'gridProperties.frozenRowCount,gridProperties.frozenColumnCount'}},
    ]

    # Ширины колонок: A, метаданные B..E, сотрудники, ИТОГО
    widths = [(0, 1, WIDTH_LABEL)]
    for i, w in enumerate(WIDTH_META):
        widths.append((1 + i, 2 + i, w))
    widths.append((sheet.first_emp_col - 1, sheet.total_col - 1, WIDTH_EMP))
    widths.append((sheet.total_col - 1, sheet.total_col, WIDTH_TOTAL))
    for start, end, width in widths:
        if end <= start:
            continue                              # нет сотрудников — нечего задавать
        requests.append({'updateDimensionProperties': {
            'range': {'sheetId': sheet_id, 'dimension': 'COLUMNS',
                      'startIndex': start, 'endIndex': end},
            'properties': {'pixelSize': _px(width)},
            'fields': 'pixelSize'}})

    return requests


def _load_credentials():
    """Учётка сервис-аккаунта из JSON-ключа (путь — GOOGLE_SA_JSON)."""
    try:
        from google.oauth2 import service_account
    except ImportError as e:
        raise GSheetNotConfigured(
            'Не установлены библиотеки Google API (google-auth, '
            'google-api-python-client) — пересоберите образ приложения') from e

    path = os.environ.get('GOOGLE_SA_JSON') or DEFAULT_KEY_PATH
    raw = os.environ.get('GOOGLE_SA_JSON_CONTENT')
    if raw:
        try:
            info = json.loads(raw)
        except ValueError as e:
            raise GSheetNotConfigured('GOOGLE_SA_JSON_CONTENT — не валидный JSON') from e
        return service_account.Credentials.from_service_account_info(info, scopes=SCOPES)
    if not os.path.exists(path):
        raise GSheetNotConfigured(
            f"Нет ключа сервис-аккаунта ({path}). Экспорт в Google Таблицу не "
            f"настроен — см. docs/guides/google-sheets-export.md")
    return service_account.Credentials.from_service_account_file(path, scopes=SCOPES)


def _service():
    try:
        from googleapiclient.discovery import build as build_service
    except ImportError as e:
        raise GSheetNotConfigured(
            'Не установлена библиотека google-api-python-client — '
            'пересоберите образ приложения') from e
    return build_service('sheets', 'v4', credentials=_load_credentials(),
                         cache_discovery=False)


def spreadsheet_url(spreadsheet_id, sheet_id=None):
    url = f"https://docs.google.com/spreadsheets/d/{spreadsheet_id}/edit"
    return f"{url}#gid={sheet_id}" if sheet_id is not None else url


def export_to_gsheet(payload: dict) -> dict:
    """Кнопка «Обновить Google»: обновить таблицу бухгалтерии ПРЯМО СЕЙЧАС.

    Пишет то же, что ночная выгрузка в 04:00, и в ТУ ЖЕ вкладку
    «Июль_2026_Автоматическая» таблицы `SALARY_SHEET_ID` — но за месяц,
    открытый на странице, и по данным этого расчёта. Одна Google-страница,
    которая обновляется сама ночью и по кнопке при необходимости.

    Раньше кнопка СОЗДАВАЛА новую таблицу и падала с 403 «The caller does not
    have permission»: у сервис-аккаунта нет своего Диска, и создание файла ему
    недоступно (лог прода 2026-08-05). Запись в расшаренную таблицу работает —
    ночная выгрузка ходила этим путём всё время. Создание нового файла осталось
    фоллбэком для установки, где таблица ещё не настроена.

    Возвращает {url, tab, spreadsheet_id}.
    """
    _check_publication()
    if (os.environ.get('SALARY_SHEET_ID') or '').strip():
        return sync_to_master(payload)
    return create_new_spreadsheet(payload)


def create_new_spreadsheet(payload: dict) -> dict:
    """Создать ОТДЕЛЬНУЮ новую таблицу с расчётом (фоллбэк без SALARY_SHEET_ID).

    Требует, чтобы сервис-аккаунту было куда писать файл: включённый Drive API
    и доступное хранилище. В проде этот путь отвечает 403 — там задан
    SALARY_SHEET_ID и используется запись в таблицу бухгалтерии.
    """
    _check_publication()
    sheet = build_sheet(payload)
    requests = build_requests(sheet, 0)
    rows = requests[0]['updateCells']['rows']
    frozen = requests[1]['updateSheetProperties']['properties']['gridProperties']
    columns = [{} for _ in range(sheet.total_col)]
    for op in requests[2:]:
        dim = op['updateDimensionProperties']
        for i in range(dim['range']['startIndex'], dim['range']['endIndex']):
            columns[i] = dim['properties']
    # Даже без общей таблицы создаём сразу заполненный файл, без второго
    # запроса, при отказе которого в Drive оставалась пустая ведомость.
    body = _checked_body({
        'properties': {'title': f"Расчёт ЗП — {sheet.title}"},
        'sheets': [{'properties': {
            'title': sheet.title, 'gridProperties': dict(frozen, rowCount=len(rows), columnCount=sheet.total_col)},
            'data': [{'rowData': rows, 'columnMetadata': columns}]}],
    })
    spreadsheets = _service().spreadsheets()
    try:
        created = spreadsheets.create(body=body, fields='spreadsheetId,sheets.properties').execute()
    except Exception as exc:
        raise GSheetError('Не удалось подтвердить создание файла. Проверьте Google Диск перед повтором. '
                          'Для общей таблицы настройте SALARY_SHEET_ID.') from exc
    spreadsheet_id = created['spreadsheetId']
    sheet_id = created['sheets'][0]['properties']['sheetId']

    # Файл принадлежит сервис-аккаунту: без выдачи прав владелец его не
    # откроет. Best-effort — таблица уже создана и ссылка валидна.
    _grant_access(spreadsheet_id)
    _move_to_folder(spreadsheet_id)

    return {'url': spreadsheet_url(spreadsheet_id, sheet_id),
            'tab': sheet.title,
            'spreadsheet_id': spreadsheet_id}


def writes_enabled():
    return os.environ.get('SALARY_GSHEET_WRITES_ENABLED', '1').strip().lower() not in ('0', 'false', 'no', 'off')


def _check_publication():
    if not writes_enabled():
        raise GSheetNotConfigured('Запись ведомостей в Google временно отключена. Доступен Excel.')


def _checked_body(body):
    # Считаем также оформление, размеры и метку. Не делим на два коммита:
    # иначе при отказе второй части останется незавершённый месяц.
    try:
        size = len(json.dumps(body, allow_nan=False).encode('utf-8'))
    except (TypeError, ValueError) as exc:
        raise GSheetError('Проверьте числа и формулы ведомости.') from exc
    if size > MAX_BATCH_BYTES:
        raise GSheetError('Ведомость слишком велика для одной записи. Таблица не изменена.')
    return body


def _sheet_meta(api, spreadsheet_id, title):
    meta = api.get(spreadsheetId=spreadsheet_id,
                   fields='sheets(properties(sheetId,title,sheetType,gridProperties(rowCount,columnCount)),'
                          'developerMetadata(metadataId,metadataKey,metadataValue))').execute()
    tabs = meta['sheets']
    for tab in tabs:
        props = tab['properties']
        if props['title'] != title:
            continue
        if props.get('sheetType', 'GRID') != 'GRID':
            raise GSheetError('Автоматическая вкладка не является обычной таблицей.')
        markers = [m for m in tab.get('developerMetadata', []) if m.get('metadataKey') == VERSION_KEY]
        if len(markers) > 1:
            raise GSheetError('На вкладке несколько меток ведомости. Проверьте её перед повтором.')
        return props['sheetId'], props['gridProperties'], markers[0] if markers else None
    # Явный свободный ID позволяет сослаться на вкладку в том же batchUpdate.
    used = {tab['properties']['sheetId'] for tab in tabs}
    return next(i for i in range(1, len(used) + 2) if i not in used), None, None


def _read_cells(api, spreadsheet_id, title, sheet_id):
    """Читаем только автоматическую вкладку и только исходные значения, включая формулы."""
    response = api.get(spreadsheetId=spreadsheet_id, ranges=[f"'{title}'"],
                       fields='sheets(properties(sheetId),data(rowData(values(userEnteredValue))))').execute()
    tab = next((s for s in response['sheets'] if s['properties']['sheetId'] == sheet_id), None)
    if tab is None:
        raise GSheetError('Вкладка сменилась во время чтения. Проверьте таблицу.')
    data = tab.get('data') or [{}]
    return data[0].get('rowData', [])


def _comparable(value):
    """Приводим к виду из метки v1 только при сверке. Сам пакет не меняем."""
    if set(value) == {'formulaValue'} and isinstance(value['formulaValue'], str):
        # Для одного сотрудника Sheets возвращает =SUM(F3) вместо =SUM(F3:F3).
        # Сохраняем исходную запись диапазона, чтобы прежние метки оставались верны.
        single = re.fullmatch(r'=SUM\(([A-Z]+[1-9][0-9]*)\)', value['formulaValue'])
        if single:
            ref = single.group(1)
            return {'formulaValue': f'=SUM({ref}:{ref})'}
    if set(value) == {'numberValue'} and type(value['numberValue']) in (int, float):
        # 5000 * .07 может вернуться как 350. Допуск намного меньше копейки.
        n = round(value['numberValue'], 9)
        return {'numberValue': int(n) if n == int(n) else n}
    return value


def _entered(rows, height, width):
    # В ответе Google пустые ячейки и пустой конец строк могут отсутствовать.
    return {(r, c): _comparable(cell['userEnteredValue'])
            for r, row in enumerate(rows[:height])
            for c, cell in enumerate(row.get('values', [])[:width])
            if cell.get('userEnteredValue')}


def _legacy_bounds(rows):
    """До меток размер задавали шапка и итог. Пустой лист тоже допустим."""
    def strings(row):
        return [(cell.get('userEnteredValue') or {}).get('stringValue')
                for cell in row.get('values', [])]

    if not any(cell.get('userEnteredValue') for row in rows for cell in row.get('values', [])):
        # Прежний values.clear оставлял форматирование и пустые RowData.
        return 0, 0
    header = strings(rows[1]) if len(rows) > 1 else []
    if header[:len(HEADERS)] == HEADERS and 'ИТОГО' in header:
        for r, row in enumerate(rows[2:], start=3):
            if strings(row)[:1] == ['ИТОГО БАРМЕН']:
                return r, header.index('ИТОГО') + 1
    raise GSheetError('Не найден прежний диапазон ведомости. Проверьте автоматическую вкладку.')


def _digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _contents_digest(rows, height, width):
    # Тот же порядок строк и колонок при чтении Sheets с пропущенными пустыми
    # ячейками. Размер входит в сумму, чтобы сдвиг границы не разрешил очистку.
    cells = [(r, c, v) for (r, c), v in _entered(rows, height, width).items()]
    return _digest([height, width, cells])


def _version(rows):
    height, width = len(rows), len(rows[1]['values'])
    content = _contents_digest(rows, height, width)
    # Формат Sheets может вернуть в другой форме. Отдельная сумма позволяет
    # сверять только введённые значения и при этом обновлять новую раскладку.
    style = _digest([[cell['userEnteredFormat'] for cell in row['values']] for row in rows])
    return f'v1:{height}:{width}:{content}:{style}'


def _marker_request(sheet_id, marker, version):
    if marker:
        return {'updateDeveloperMetadata': {
            'dataFilters': [{'developerMetadataLookup': {'metadataId': marker['metadataId']}}],
            'developerMetadata': {'metadataValue': version}, 'fields': 'metadataValue'}}
    return {'createDeveloperMetadata': {'developerMetadata': {
        'metadataKey': VERSION_KEY, 'metadataValue': version,
        'location': {'sheetId': sheet_id}, 'visibility': 'DOCUMENT'}}}


def _prepare_batch(api, spreadsheet_id, sheet, sheet_id, size, marker):
    requests = build_requests(sheet, sheet_id)
    update = requests[0]['updateCells']
    rows = update['rows']
    height, width = len(rows), sheet.total_col
    if not sheet.n_emp or any(len(row['values']) != width for row in rows[1:]):
        raise GSheetError('Проверьте состав и ширину ведомости.')
    _checked_body(update)
    version = _version(rows)
    prefix = []
    old_height, old_width = 0, 0
    if size is None:
        prefix.append({'addSheet': {'properties': {
            'sheetId': sheet_id, 'title': sheet.title,
            'gridProperties': {'rowCount': height, 'columnCount': width}}}})
    else:
        if marker:
            bounds = re.fullmatch(r'v1:([1-9][0-9]*):([1-9][0-9]*):([0-9a-f]{64}):[0-9a-f]{64}',
                                  marker.get('metadataValue') or '')
            if not bounds:
                raise GSheetError('Метка версии ведомости повреждена. Проверьте таблицу.')
            old_height, old_width = int(bounds[1]), int(bounds[2])
            if old_height > size['rowCount'] or old_width > size['columnCount']:
                raise GSheetError('Размер листа не совпадает с меткой версии. Проверьте таблицу.')
            actual = _read_cells(api, spreadsheet_id, sheet.title, sheet_id)
            if _contents_digest(actual, old_height, old_width) != bounds[3]:
                raise GSheetError('Значения или формулы изменены после записи. Проверьте вкладку.')
            if marker['metadataValue'] == version:
                return None, version, rows, (height, width)
        else:
            actual = _read_cells(api, spreadsheet_id, sheet.title, sheet_id)
            old_height, old_width = _legacy_bounds(actual)
        if height > old_height or width > old_width:
            if any(r >= old_height or c >= old_width for r, c in _entered(actual, height, width)):
                raise GSheetError('Ячейки для расширения ведомости заняты. Проверьте вкладку.')
        # Растим сетку до записи. Сжатие сетки удалило бы посторонние ячейки.
        grow = {key: count for key, count in [('rowCount', height), ('columnCount', width)]
                if count > size[key]}
        if grow:
            prefix.append({'updateSheetProperties': {
                'properties': {'sheetId': sheet_id, 'gridProperties': grow},
                'fields': ','.join('gridProperties.' + key for key in grow)}})
        if old_height > height or old_width > width:
            # Только старый прямоугольник. У updateCells с range поля без
            # соответствующих строк очищаются в той же транзакции.
            prefix.append({'updateCells': {
                'range': dict(update['range'], endRowIndex=old_height, endColumnIndex=old_width),
                'rows': [], 'fields': update['fields']}})

    requests.append(_marker_request(sheet_id, marker, version))
    body = _checked_body({'requests': prefix + requests})
    return body, version, rows, (old_height, old_width)


def _confirmed(api, spreadsheet_id, title, sheet_id, version, rows, old_size):
    actual_id, _, marker = _sheet_meta(api, spreadsheet_id, title)
    if actual_id != sheet_id or not marker or marker.get('metadataValue') != version:
        return False
    actual = _read_cells(api, spreadsheet_id, title, sheet_id)
    # При смене числа колонок и строк сверяем и прежний хвост, без соседних клеток.
    for height, width in (old_size, (len(rows), len(rows[1]['values']))):
        if _entered(actual, height, width) != _entered(rows, height, width):
            return False
    return True


def sync_to_master(payload: dict) -> dict:
    """Один атомарный пакет на месяц для кнопки и планировщика."""
    _check_publication()
    spreadsheet_id = (os.environ.get('SALARY_SHEET_ID') or '').strip()
    if not spreadsheet_id:
        raise MasterSheetNotSet('Не задан SALARY_SHEET_ID. См. docs/guides/google-sheets-export.md')
    sheet = build_sheet(payload)
    sheet.title = auto_sheet_title(sheet.month)
    api = _service().spreadsheets()
    # Два воркера не должны одновременно решать, что нужна новая вкладка/метка.
    try:
        with file_lock(storage_paths.get_data_path('salary_gsheet.lock')):
            sheet_id, size, marker = _sheet_meta(api, spreadsheet_id, sheet.title)
            body, version, rows, old_size = _prepare_batch(api, spreadsheet_id, sheet, sheet_id, size, marker)
            if body is not None:
                try:
                    api.batchUpdate(spreadsheetId=spreadsheet_id, body=body).execute()
                except Exception as exc:
                    # После тайм-аута сервер мог успеть применить весь пакет.
                    # Ни создания второй вкладки, ни повторного batchUpdate.
                    try:
                        confirmed = _confirmed(api, spreadsheet_id, sheet.title, sheet_id,
                                               version, rows, old_size)
                    except Exception:
                        confirmed = False
                    if not confirmed:
                        raise GSheetError(f'Не удалось подтвердить запись «{sheet.title}». '
                                          'Проверьте вкладку перед повтором.') from exc
    except GSheetError:
        raise
    except Exception as exc:
        raise GSheetError(f'Не удалось проверить вкладку «{sheet.title}». '
                          'Проверьте доступ и формат ведомости.') from exc
    return {'url': spreadsheet_url(spreadsheet_id, sheet_id), 'tab': sheet.title,
            'spreadsheet_id': spreadsheet_id}


def _drive():
    from googleapiclient.discovery import build as build_service
    return build_service('drive', 'v3', credentials=_load_credentials(),
                         cache_discovery=False)


def _grant_access(spreadsheet_id):
    """Выдать права на новую таблицу.

    `SALARY_SHARE_WITH` задан — шарим на эти адреса (Редактор), иначе доступ
    «всем, у кого есть ссылка» (выбор владельца 2026-08-01: файл создаёт
    сервис-аккаунт, и без прав ссылка открывается только ему).

    Best-effort: таблица уже создана, и неудачная выдача прав не повод валить
    экспорт — ссылку всегда можно расшарить руками.
    """
    emails = [e.strip() for e in (os.environ.get('SALARY_SHARE_WITH') or '').split(',')
              if e.strip()]
    try:
        drive = _drive()
        if emails:
            for email in emails:
                drive.permissions().create(
                    fileId=spreadsheet_id, sendNotificationEmail=False,
                    body={'type': 'user', 'role': 'writer', 'emailAddress': email}
                ).execute()
        else:
            drive.permissions().create(
                fileId=spreadsheet_id,
                body={'type': 'anyone', 'role': 'writer'}).execute()
    except Exception as e:
        print(f"[GSHEET WARNING] права на таблицу {spreadsheet_id} не выданы: {e}")


def _move_to_folder(spreadsheet_id):
    """Перенести новую таблицу в папку SALARY_SHEET_FOLDER_ID (если задана).

    Best-effort: с скоупом drive.file папка видна, только если её создал сам
    сервис-аккаунт, поэтому перенос может не пройти — файл просто останется
    на Диске сервис-аккаунта, ссылка при этом рабочая.
    """
    folder = (os.environ.get('SALARY_SHEET_FOLDER_ID') or '').strip()
    if not folder:
        return
    try:
        _drive().files().update(fileId=spreadsheet_id, addParents=folder,
                                fields='id').execute()
    except Exception as e:
        print(f"[GSHEET WARNING] таблица не перенесена в папку {folder}: {e}")
