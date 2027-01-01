"""Вид сводной на странице, в сохранённой схеме и на листе «Отчёт».

Пути групп и столбцов состоят из исходных значений iiko. Индекс столбца
при другом периоде может относиться к другому бару, поэтому его не сохраняем.
"""
from __future__ import annotations

import math

from core.olap_catalog import SHAREABLE_MEASURES
from core.olap_constructor import ConstructorError, PIVOT_MAX_LEAVES, is_empty, sort_key


def _path(value, max_length):
    if not isinstance(value, list) or not 1 <= len(value) <= max_length:
        raise ConstructorError('Неверная вложенность группы в виде отчёта.')
    for part in value:
        if part is not None and not isinstance(part, (int, float, str, bool)):
            raise ConstructorError('Путь группы должен состоять из значений полей.')
        if isinstance(part, float) and not math.isfinite(part):
            raise ConstructorError('Недопустимое число в пути группы.')
    return value


def validate_view(view, rows, columns, measures):
    """Проверка без iiko. Пустой view оставляет исторический вид выгрузки."""
    if view is None:
        return {}
    if not isinstance(view, dict) or set(view) - {'shares', 'sort', 'default_open', 'expanded', 'bar_field'}:
        raise ConstructorError('Неверный формат view.')
    shares = view.get('shares', 'none')
    if shares not in ('none', 'row', 'col') or (not measures and shares != 'none'):
        raise ConstructorError('Недоступный режим долей.')
    if not isinstance(view.get('default_open', True), bool):
        raise ConstructorError('view.default_open должен быть логическим значением.')
    if view.get('bar_field', 'auto') not in ('auto', 'network', 'Store', 'Account.Name', 'StoreFrom'):
        raise ConstructorError('Неизвестный способ отбора по бару.')
    expanded = view.get('expanded', [])
    if not isinstance(expanded, list) or len(expanded) > PIVOT_MAX_LEAVES:
        raise ConstructorError('Неверный список раскрытых групп.')
    for entry in expanded:
        if not isinstance(entry, dict) or set(entry) != {'path', 'open'} or not isinstance(entry['open'], bool):
            raise ConstructorError('Неверная настройка раскрытия группы.')
        _path(entry['path'], len(rows) - 1 if measures else 0)
    sort = view.get('sort')
    if sort is not None:
        if not isinstance(sort, dict) or type(sort.get('dir')) is not int or sort['dir'] not in (-1, 1):
            raise ConstructorError('Неверное направление сортировки.')
        kind = sort.get('type')
        if kind == 'measure' and measures:
            if sort.get('measure') not in measures or set(sort) - {'type', 'dir', 'measure', 'column'}:
                raise ConstructorError('Выберите показатель сортировки из отчёта.')
            if sort.get('column') is not None:
                _path(sort['column'], len(columns))
        elif kind == 'list' and not measures:
            if sort.get('field') not in rows + columns or set(sort) - {'type', 'dir', 'field'}:
                raise ConstructorError('Выберите поле сортировки из списка.')
        elif kind != 'label' or not measures or set(sort) - {'type', 'dir'}:
            raise ConstructorError('Неверный вид сортировки.')
    return view


def displayed(node, parent, pivot, col, measure, shares):
    """Как ExplorerGrid. Доля берётся от ближайшего подытога, нулевой делитель даёт прочерк."""
    def value_at(row, index):
        values = row['t'] if index == -1 else row['c'][index]
        return values[measure] if values else None

    value = value_at(node, col)
    if shares == 'none' or pivot['fields']['measures'][measure]['id'] not in SHAREABLE_MEASURES:
        return value
    if shares == 'col':
        base = value_at(parent or node, col)
    else:
        ancestor = pivot['column_parents'][col] if col != -1 else -1
        base = value_at(node, ancestor)
    if not isinstance(base, (int, float)) or not base or not isinstance(value, (int, float)):
        return None
    return value / base


def apply_view(pivot, view, catalog):
    """Применить порядок и сворачивание только к сводной. Исходные данные не изменять."""
    sort = view.get('sort')
    if pivot.get('list_only'):
        if sort:
            fields = pivot['fields']['rows'] + pivot['fields']['columns']
            pos = [field['id'] for field in fields].index(sort['field'])
            field = catalog.get(sort['field'])
            pivot['list_rows'] = _ordered(pivot['list_rows'], lambda row: row[pos], sort, field)
        return
    default = view.get('default_open', True)
    expanded = {tuple(entry['path']): entry['open'] for entry in view.get('expanded', [])}
    if sort and sort['type'] == 'measure':
        m = [f['id'] for f in pivot['fields']['measures']].index(sort['measure'])
        col = -1
        if sort.get('column') is not None:
            try:
                col = pivot['columns'].index(sort['column'])
            except ValueError:
                pivot['warnings'].append('Столбец сортировки отсутствует в выбранном периоде.')
                sort = None

    def walk(node, path):
        if not node.get('ch'):
            return
        if path and not expanded.get(path, default):
            node['ch'] = []
            return
        if sort:
            if sort['type'] == 'label':
                # Исходный порядок сервера уже естественный. В том числе при
                # равном sort_key разворачиваем подписи так же, как ExplorerGrid.
                present = [child for child in node['ch'] if not is_empty(child['k'])]
                empty = [child for child in node['ch'] if is_empty(child['k'])]
                node['ch'] = present[::sort['dir']] + empty
            else:
                def number(child):
                    value = displayed(child, node, pivot, col, m, view.get('shares', 'none'))
                    return value if isinstance(value, (float, int)) else None
                node['ch'] = _ordered(node['ch'], number, sort)
        for child in node['ch']:
            walk(child, path + (child['k'],))
    walk(pivot['tree'], ())


def _ordered(items, key, sort, field=None):
    pairs = [(key(item), item) for item in items]
    present = [pair for pair in pairs if not is_empty(pair[0])]
    absent = [pair for pair in pairs if is_empty(pair[0])]
    present.sort(key=lambda pair: sort_key(pair[0], field), reverse=sort['dir'] == -1)
    absent.sort(key=lambda pair: sort_key(pair[0], field))
    return [item for _, item in present + absent]
