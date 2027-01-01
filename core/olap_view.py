"""Вид сводной на странице, в сохранённой схеме и на листе «Отчёт».

Пути групп и столбцов состоят из исходных значений iiko. Индекс столбца
при другом периоде может относиться к другому бару, поэтому его не сохраняем.
"""
from __future__ import annotations

import math

from core.olap_catalog import SHAREABLE_MEASURES
from core.olap_constructor import PIVOT_MAX_LEAVES, ConstructorError, is_empty, sort_key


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
    allowed = {'shares', 'sort', 'default_open', 'expanded', 'bar_field', 'row_depth',
               'column_depth', 'column_expanded', 'visible_measures'}
    if not isinstance(view, dict) or set(view) - allowed:
        raise ConstructorError('Неверный формат view.')
    shares = view.get('shares', 'none')
    if shares not in ('none', 'row', 'col') or (not measures and shares != 'none'):
        raise ConstructorError('Недоступный режим долей.')
    if not isinstance(view.get('default_open', True), bool):
        raise ConstructorError('view.default_open должен быть логическим значением.')
    if view.get('bar_field', 'auto') not in ('auto', 'network', 'Store', 'Account.Name', 'StoreFrom'):
        raise ConstructorError('Неизвестный способ отбора по бару.')
    # Настройки видимости не меняют запрос в iiko или источник итогов.
    if 'visible_measures' in view:
        visible = view['visible_measures']
        if (not isinstance(visible, list) or not 1 <= len(visible) <= len(measures)
                or any(not isinstance(fid, str) or fid not in measures for fid in visible)
                or len(set(visible)) != len(visible)):
            raise ConstructorError('Выберите один или несколько разных показателей отчёта.')
    for key, fields in (('row_depth', rows), ('column_depth', columns)):
        if key in view and (not measures or type(view[key]) is not int or not 1 <= view[key] <= len(fields)):
            raise ConstructorError('Уровень раскрытия должен соответствовать полям сводной.')
    for key, fields in (('expanded', rows), ('column_expanded', columns)):
        opened = view.get(key, [])
        if not isinstance(opened, list) or len(opened) > PIVOT_MAX_LEAVES:
            raise ConstructorError('Неверный список раскрытых групп.')
        for entry in opened:
            if not isinstance(entry, dict) or set(entry) != {'path', 'open'} or not isinstance(entry['open'], bool):
                raise ConstructorError('Неверная настройка раскрытия группы.')
            _path(entry['path'], len(fields) - 1 if measures else 0)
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


def visible_indices(pivot, view):
    """Индексы в исходном кубе. Свёрнутая ветка представлена своим подытогом iiko."""
    selected = view.get('visible_measures')
    measures = [i for i, field in enumerate(pivot['fields']['measures'])
                if selected is None or field['id'] in selected]
    depth = view.get('column_depth', len(pivot['fields']['columns']))
    opened = {tuple(entry['path']): entry['open'] for entry in view.get('column_expanded', [])}
    # Нельзя спрятать ветку, если в ответе нет её промежуточного столбца.
    paths = {tuple(ck) for ck in pivot['columns']}

    def shown(ck):
        for size in range(1, len(ck)):
            prefix = tuple(ck[:size])
            if prefix in paths and not opened.get(prefix, size < depth):
                return False
        return True

    return [i for i, ck in enumerate(pivot['columns']) if shown(ck)], measures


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
        open_level = len(path) < view['row_depth'] if 'row_depth' in view else default
        if path and not expanded.get(path, open_level):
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
