"""Сохранённые отчёты конструктора (/explorer): кнопки «Сохранить» и «Открыть».

Что это
    Конфигурации отчётов, которые сохранили пользователи сервиса (и агенты по прямой
    просьбе владельца): тип отчёта, поля строк, столбцов и показателей, фильтры, период.
    Данных отчёта здесь нет — при открытии он строится заново из iiko. Период хранится
    либо пресетом («прошлый месяц» — каждый раз свой), либо явными датами.

Где лежит
    explorer_reports.json на постоянном диске (core/storage_paths.get_data_path;
    локально — data/explorer_reports.json). Запись — атомарная (core/json_store) под
    межпроцессным замком: в проде два воркера gunicorn.

Формат файла
    {"version": 1, "reports": [{"id", "name", "config", "created_at", "created_by",
    "updated_at", "updated_by", "owner_id", "visibility"}, ...]}

    Личные отчёты доступны только владельцу. Общие отчёты видят все, изменяет их
    автор. Старые записи без owner_id остаются общими с прежними правами.

Проверка при сохранении — структурная (типы, списки, пресет периода, операции
фильтров), без обращения к iiko: сохранение не должно зависеть от доступности сервера.
Поля против каталога проверяются при построении отчёта.
"""
from __future__ import annotations

import json
import os
import threading
import uuid
from contextlib import ExitStack, contextmanager
from datetime import datetime
from typing import Any, Dict, Iterator, List, Optional

import portalocker

from core import msk_time
from core.json_store import atomic_write_json, file_lock
from core.olap_catalog import REPORT_TYPES
from core.olap_constructor import PERIOD_PRESETS, ConstructorError, parse_filters, parse_layout
from core.olap_view import validate_view

FILE_NAME = 'explorer_reports.json'
MAX_REPORTS = 300
NAME_MAX = 120

_path_override: Optional[str] = None
_lock = threading.Lock()


def set_path(path: Optional[str]) -> None:
    """Тесты: работать с временным файлом. None — вернуть боевой путь."""
    global _path_override
    _path_override = path


def _path() -> str:
    if _path_override:
        return _path_override
    from core.storage_paths import get_data_path
    return get_data_path(FILE_NAME)


def _read(path: str) -> Dict[str, Any]:
    if not os.path.exists(path):
        return {'version': 1, 'reports': []}
    try:
        with open(path, encoding='utf-8') as handle:
            data = json.load(handle)
    except (OSError, ValueError) as error:
        # Битый файл не молчит и не перетирается пустым: сохранение упадёт с ошибкой.
        raise ConstructorError('Файл сохранённых отчётов не читается: ' + str(error), status=500)
    if not isinstance(data, dict) or not isinstance(data.get('reports'), list):
        raise ConstructorError('Файл сохранённых отчётов в неверном формате.', status=500)
    return data


def _visible(record: dict, user_id) -> bool:
    return record.get('visibility', 'shared') == 'shared' or (
        user_id is not None and record.get('owner_id') == user_id)


def _editable(record: dict, user_id) -> bool:
    return record.get('owner_id') is None or record.get('owner_id') == user_id


def _public(record: dict, user_id) -> dict:
    public = dict(record, can_edit=_editable(record, user_id))
    public.setdefault('visibility', 'shared')
    public.pop('owner_id', None)
    # Старые сохранённые доставки охватывали все заказы. Для новых схем режим
    # записан явно, включая false. Чтение старого файла ничего в нём не меняет.
    config = record.get('config') or {}
    if config.get('report_type') == 'DELIVERIES' and 'include_non_delivery' not in config:
        public['config'] = dict(config, include_non_delivery=True)
    return public


def _for_write(reports, report_id, user_id):
    # Проверка внутри того же замка, что и запись. Чужой личный ID не подтверждаем.
    record = next((r for r in reports if r.get('id') == report_id and _visible(r, user_id)), None)
    if record is None:
        raise ConstructorError('Отчёт не найден.', status=404, code='not_found')
    if not _editable(record, user_id):
        raise ConstructorError('Этот общий отчёт изменяет автор. Можно сохранить собственную копию.',
                               status=403, code='read_only')
    return record


def list_reports(*, user_id=None) -> List[dict]:
    """Доступные сохранённые отчёты, свежие первыми."""
    with _lock:
        data = _read(_path())
    reports = [_public(r, user_id) for r in data['reports'] if isinstance(r, dict) and _visible(r, user_id)]
    reports.sort(key=lambda r: r.get('updated_at') or '', reverse=True)
    return reports


def get_report(report_id: str, *, user_id=None) -> Optional[dict]:
    for report in list_reports(user_id=user_id):
        if report.get('id') == report_id:
            return report
    return None


def _day(raw: Any) -> Optional[str]:
    """Настоящая дата YYYY-MM-DD или None («2026-13-45» — не дата)."""
    if not isinstance(raw, str) or len(raw) != 10:
        return None
    try:
        return datetime.strptime(raw, '%Y-%m-%d').date().isoformat()
    except ValueError:
        return None


def validate_config(config: Any) -> dict:
    """Проверить и нормализовать конфигурацию отчёта (без iiko)."""
    if not isinstance(config, dict):
        raise ConstructorError('config: нужен объект конфигурации отчёта.')
    report_type = str(config.get('report_type') or '').upper()
    if report_type not in REPORT_TYPES:
        raise ConstructorError('config.report_type: один из ' + ', '.join(REPORT_TYPES) + '.')
    if 'source_preset' in config:
        raise ConstructorError('Для сохранения настройте редактируемую копию отчёта.')
    rows, columns, measures = parse_layout(config)
    filters = [item.to_json() for item in parse_filters(config, report_type)]
    include_deleted = config.get('include_deleted', False)
    period = config.get('period')
    if period is not None:
        if not isinstance(period, dict):
            raise ConstructorError('config.period: {"preset": …} или {"from": …, "to": …}.')
        if 'preset' in period:
            if period['preset'] not in PERIOD_PRESETS:
                raise ConstructorError('config.period.preset: один из ' +
                                       ', '.join(PERIOD_PRESETS) + '.')
            period = {'preset': period['preset']}
        else:
            start, end = _day(period.get('from')), _day(period.get('to'))
            if start is None or end is None or end < start or end == '9999-12-31':
                raise ConstructorError('config.period: from и to — даты YYYY-MM-DD, to не раньше from.')
            period = {'from': start, 'to': end}
    view = validate_view(config.get('view'), rows, columns, measures)
    return {'report_type': report_type, 'rows': rows, 'columns': columns, 'measures': measures,
            **({'view': view} if view else {}),
            'filters': filters, 'include_deleted': include_deleted, 'period': period,
            **({'list_only': True} if config.get('list_only') else {}),
            **({'include_non_delivery': config.get('include_non_delivery', False)}
               if report_type == 'DELIVERIES' else {})}


@contextmanager
def _locked(path: str) -> Iterator[None]:
    """Замок записи: потоки процесса и воркеры gunicorn (межпроцессный замок-файл)."""
    with _lock, ExitStack() as stack:
        try:
            stack.enter_context(file_lock(path + '.lock'))
        except portalocker.exceptions.LockException:
            raise ConstructorError('Файл сохранённых отчётов занят другим сохранением — '
                                   'повторите через несколько секунд.', status=503, code='busy')
        yield


def _check_id(report_id: Any) -> str:
    if not isinstance(report_id, str) or not report_id:
        raise ConstructorError('id: строка — id сохранённого отчёта.')
    return report_id


def save_report(name: Any, config: Any, author: str, report_id: Optional[str] = None, *,
                user_id=None, visibility: Optional[str] = None) -> dict:
    """Создать отчёт (report_id не задан) или заменить существующий. Возвращает запись."""
    name = ' '.join(str(name or '').split())
    if not name:
        raise ConstructorError('name: название отчёта не может быть пустым.')
    if len(name) > NAME_MAX:
        raise ConstructorError('name: не длиннее ' + str(NAME_MAX) + ' символов.')
    if report_id is not None:
        _check_id(report_id)
    if visibility not in (None, 'private', 'shared'):
        raise ConstructorError('visibility — private или shared.')
    if visibility == 'private' and user_id is None:
        raise ConstructorError('Для личного отчёта нужен вход в сервис.', status=401)
    clean = validate_config(config)
    now = msk_time.now().strftime('%Y-%m-%d %H:%M')
    path = _path()
    with _locked(path):
        data = _read(path)
        reports = [r for r in data['reports'] if isinstance(r, dict)]
        if report_id:
            record = _for_write(reports, report_id, user_id)
            record.update(name=name, config=clean, updated_at=now, updated_by=author)
        else:
            if len(reports) >= MAX_REPORTS:
                raise ConstructorError('Сохранено уже ' + str(MAX_REPORTS) + ' отчётов — '
                                       'удалите ненужные.', status=409, code='too_many_reports')
            record = {'id': uuid.uuid4().hex[:12], 'name': name, 'config': clean,
                      'created_at': now, 'created_by': author, 'updated_at': now,
                      'updated_by': author}
            reports.append(record)
        if not report_id or visibility == 'private':
            record['owner_id'] = user_id
        if visibility is not None:
            record['visibility'] = visibility
        record.setdefault('visibility', 'shared')
        data['reports'] = reports
        data['version'] = 1
        atomic_write_json(path, data)
    return _public(record, user_id)


def delete_report(report_id: str, *, user_id=None) -> dict:
    """Удалить отчёт; нет такого — ConstructorError 404."""
    _check_id(report_id)
    path = _path()
    with _locked(path):
        data = _read(path)
        reports = [r for r in data['reports'] if isinstance(r, dict)]
        record = _for_write(reports, report_id, user_id)
        data['reports'] = [r for r in reports if r.get('id') != report_id]
        atomic_write_json(path, data)
    return _public(record, user_id)
