/* Вид и журнал раскладки. Никаких сумм и запросов. Индексы столбцов действуют
   только до смены ответа, поэтому в истории и в файле — пути и коды iiko. */
(function () {
    'use strict';

    function copy(value) { return JSON.parse(JSON.stringify(value)); }
    function unpack(items) {
        var map = Object.create(null);
        (items || []).forEach(function (item) { map[JSON.stringify(item.path)] = item.open; });
        return map;
    }

    function pack(map) {
        return Object.keys(map).map(function (path) { return { path: JSON.parse(path), open: map[path] }; });
    }

    function config(state) {
        if (state.loadedView) return state.loadedView;
        var sort = state.sort;
        if (sort && sort.type === 'measure') {
            sort = { type: 'measure', dir: sort.dir, measure: state.measures[sort.m],
                column: sort.col < 0 || !state.result ? null : state.result.columns[sort.col] };
        }
        var view = { shares: state.listOnly ? 'none' : state.shares, sort: sort,
            bar_field: state.barField, default_open: state.defaultOpen, expanded: pack(state.expanded) };
        if (state.listOnly || !state.measures.length) return view;
        if (state.rowDepth) view.row_depth = state.rowDepth;
        if (state.columnDepth) view.column_depth = state.columnDepth;
        if (Object.keys(state.columnExpanded).length) view.column_expanded = pack(state.columnExpanded);
        if (state.visibleMeasures) view.visible_measures = state.visibleMeasures.slice();
        return view;
    }

    function reset(state, view) {
        state.loadedView = view || null;
        state.barField = (view && view.bar_field) || 'auto';
        state.shares = (view && view.shares) || 'none';
        state.sort = null;
        state.defaultOpen = true;
        state.expanded = {};
        state.columnExpanded = {};
        state.rowDepth = state.columnDepth = state.visibleMeasures = null;
    }

    function restore(state, data, view) {
        view = view || {};
        var wide = !data.list_only && (data.columns.length + 1) * state.measures.length > 32;
        var selected = Array.isArray(view.visible_measures) && state.measures.filter(function (id) {
            return view.visible_measures.indexOf(id) !== -1;
        });
        var primary = view.sort && view.sort.type === 'measure' && state.measures.indexOf(view.sort.measure) >= 0
            ? view.sort.measure : state.measures[0];
        var deep = state.rows.length >= 4 && data.leaf_count > 150;
        state.defaultOpen = typeof view.default_open === 'boolean' ? view.default_open :
            (data.leaf_count || 0) <= 1500 && !deep;
        state.expanded = unpack(view.expanded);
        state.columnExpanded = unpack(view.column_expanded);
        state.rowDepth = view.row_depth > 0 && view.row_depth <= state.rows.length ? view.row_depth : null;
        state.columnDepth = view.column_depth > 0 && view.column_depth <= state.columns.length
            ? view.column_depth : (wide && state.columns.length > 1 ? 1 : null);
        state.visibleMeasures = selected && selected.length ? selected : (wide && state.measures.length > 1 ? [primary] : null);
        state.sort = view.sort || null;
        if (state.sort && state.sort.type === 'measure') {
            var sort = state.sort;
            var col = sort.column ? data.columns.findIndex(function (key) {
                return JSON.stringify(key) === JSON.stringify(sort.column);
            }) : -1;
            var m = state.measures.indexOf(sort.measure);
            if (m < 0 || (sort.column && col < 0)) {
                state.sort = null;
                data.warnings.push('Поле сортировки отсутствует в выбранном периоде.');
            } else {
                state.sort = { type: 'measure', dir: sort.dir, m: m, col: col };
            }
        }
        state.loadedView = null;
    }

    // Сохраняем раскрытие только для совпадающих уровней, а сортировку —
    // по коду показателя, даже если его сдвинули или изменили фильтр.
    function adapt(before, state) {
        var view = copy(before.view);
        view.bar_field = state.barField;
        if (state.listOnly || !state.measures.length) {
            var sort = view.sort;
            var list = state.listOnly && sort && sort.type === 'list' &&
                state.rows.concat(state.columns).indexOf(sort.field) >= 0;
            return { bar_field: state.barField, shares: 'none', sort: list ? sort : null };
        }
        if (view.sort && (view.sort.type === 'list' ||
                (view.sort.type === 'measure' && state.measures.indexOf(view.sort.measure) < 0))) view.sort = null;
        if (view.visible_measures) {
            var visible = state.measures.filter(function (id) {
                return view.visible_measures.indexOf(id) >= 0 || before.measures.indexOf(id) < 0;
            });
            if (visible.length) view.visible_measures = visible;
            else delete view.visible_measures;
        }
        ['rows', 'columns'].forEach(function (axis) {
            var fields = state[axis], old = before[axis], common = 0;
            while (common < fields.length && fields[common] === old[common]) common++;
            if (common === old.length && fields.length === old.length) return;
            var opened = axis === 'rows' ? 'expanded' : 'column_expanded';
            var depth = axis === 'rows' ? 'row_depth' : 'column_depth';
            if (view[opened]) view[opened] = view[opened].filter(function (item) {
                return item.path.length <= common && item.path.length < fields.length;
            });
            if (view[depth] && common) view[depth] = Math.min(view[depth], fields.length);
            else delete view[depth];
            if (axis === 'rows' && !view.row_depth) delete view.default_open;
            if (axis === 'columns' && view.sort && view.sort.column && view.sort.column.length > common) view.sort = null;
        });
        return view;
    }

    // Undo меняет только схему текущего отчёта. Период, бар в полосе,
    // права на оригинал и принадлежность сохранённой схемы живут отдельно.
    function history(state, layout, onChange) {
        var undo = [], redo = [], current;
        function notify() { onChange(!!undo.length, !!redo.length); }
        function sync() {
            current = copy(layout());
            notify();
        }
        function clear() { undo = []; redo = []; sync(); }
        function edit() {
            if (current) {
                undo.push(current);
                if (undo.length > 30) undo.shift();
                redo = [];
                reset(state, adapt(current, state));
            }
            sync();
        }
        function step(forward) {
            var from = forward ? redo : undo;
            if (!from.length || state.nativeId) return false;
            (forward ? undo : redo).push(current);
            var prior = copy(from.pop());
            ['rows', 'columns', 'measures', 'filters'].forEach(function (key) { state[key] = prior[key]; });
            state.listOnly = prior.list_only;
            reset(state, prior.view);
            sync();
            return true;
        }
        return { clear: clear, sync: sync, edit: edit, step: step };
    }

    // В API iiko числовые коды становятся строками, null остаётся отдельным значением.
    function quickFilter(field, value, existing, action, limit) {
        function same(v) { return v === value || (v !== null && value !== null && String(v) === String(value)); }
        if (action === 'only') return { field: field, op: 'in', values: [value] };
        var values = existing ? existing.values.slice() : [];
        if (existing && existing.op === 'in') {
            values = values.filter(function (v) { return !same(v); });
            if (!values.length) return { error: 'Это последнее выбранное значение. Измените фильтр или снимите его.' };
            return { field: field, op: 'in', values: values };
        }
        if (!values.some(same)) values.push(value);
        if (values.length > limit) return { error: 'В одном фильтре можно выбрать до ' + limit + ' значений.' };
        return { field: field, op: 'not_in', values: values };
    }

    window.ExplorerView = { config: config, restore: restore, reset: reset,
        history: history, adapt: adapt, quickFilter: quickFilter };
})();
