/* Сводная таблица конструктора отчётов (/explorer).

   Рисует ответ POST /api/explorer/report с format=pivot (core/olap_constructor.py,
   build_pivot): дерево строк (группы по полям строк, листья), у каждого узла — значения
   по столбцам (c) и «Итого» по строке (t), у корня — итоги столбцов и общий итог.
   Числа здесь НЕ пересчитываются: итоги групп, столбцов и общий итог приходят с
   сервера (суммы — сложением строк, уникальные чеки и средние — итогами iiko).
   На клиенте только формат, сортировка готовых значений и доли.

   Быстрые доли используют ближайшую родительскую группу нужной оси. Показатели
   «% по столбцу» и «% по строке» приходят вместе с исходным значением из iiko.

   Экспорт: window.ExplorerGrid = { prepare, project, render, fmtDimText }.
*/
(function () {
    'use strict';

    var CHEVRON = '<svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true">' +
        '<path d="M3.5 2 6.5 5 3.5 8" stroke="currentColor" stroke-width="1.6" fill="none" ' +
        'stroke-linecap="round" stroke-linejoin="round"/></svg>';

    function esc(text) {
        return String(text === null || text === undefined ? '' : text)
            .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
    }

    // ==================== формат ====================

    var formats = {};
    function numberFormat(min, max) {
        var key = min + ':' + max;
        if (!formats[key]) {
            formats[key] = new Intl.NumberFormat('ru-RU', {
                minimumFractionDigits: min, maximumFractionDigits: max
            });
        }
        return formats[key];
    }
    // Типографский минус, а не дефис: в одной колонке стоят и доходы, и расходы.
    function num(value, min, max) {
        return numberFormat(min, max).format(value).replace(/^-/, '−');
    }
    function pad2(n) { return (n < 10 ? '0' : '') + n; }
    function duration(seconds) {
        var sign = seconds < 0 ? '−' : '';
        var s = Math.round(Math.abs(seconds));
        var h = Math.floor(s / 3600);
        var m = Math.floor((s % 3600) / 60);
        return sign + h + ':' + pad2(m) + ':' + pad2(s % 60);
    }
    function isoDate(text) {
        var m = /^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2})(\.\d+)?)?)?/.exec(String(text));
        if (!m) return null;
        var d = m[3] + '.' + m[2] + '.' + m[1];
        return m[4] ? d + ' ' + m[4] + ':' + m[5] + (m[6] ? ':' + m[6] + (m[7] || '') : '') : d;
    }

    // Значение показателя: деньги — 2 знака, количество — до 3, проценты iiko (доля 0..1)
    // — умножаются на 100, длительности — ч:мм:сс.
    function fmtMeasure(value, type) {
        if (value === null || value === undefined) return '—';
        if (typeof value === 'string') return esc(isoDate(value) || value);
        if (isNaN(value)) return '—';
        switch (type) {
            case 'MONEY': return num(value, 2, 2);
            case 'AMOUNT': return num(value, 0, 3);
            case 'INTEGER': return num(value, 0, 0);
            case 'PERCENT': return num(value * 100, 2, 2) + '%';
            case 'DURATION_IN_SECONDS': return duration(value);
            default: return num(value, 0, 2);
        }
    }

    function enumLabel(field, value) {
        if (!field || !field.enum) return null;
        for (var i = 0; i < field.enum.length; i++) {
            if (field.enum[i][0] === value) return field.enum[i][1];
        }
        return null;
    }

    // Подпись значения разреза текстом (для title, сортировки, заголовков).
    // iiko отдаёт два вида пустого: null — «(пусто)», "" — «(пустая строка)»; это разные
    // значения (фильтр по одному не ловит другое), поэтому и подписи разные.
    function fmtDimText(value, field) {
        if (value === null || value === undefined) return '(пусто)';
        if (value === '') return '(пустая строка)';
        var label = enumLabel(field, value);
        if (label) return label;
        if (field && (field.type === 'DATE' || field.type === 'DATETIME')) {
            return isoDate(value) || String(value);
        }
        return String(value);
    }
    function isEmptyDim(value) { return value === null || value === undefined || value === ''; }
    function fmtDimHtml(value, field) {
        if (isEmptyDim(value)) return '<span class="ex-empty-val">' + fmtDimText(value, field) + '</span>';
        return esc(fmtDimText(value, field));
    }

    // ==================== подготовка дерева ====================

    // Путь узла (ключ раскрытия), исходный порядок, глубина, число листьев.
    function prepare(result) {
        if (result.list_only) return result;
        var tree = result.tree;
        if (!result.column_parents) {
            var indices = new Map(result.columns.map(function (key, i) { return [JSON.stringify(key), i]; }));
            result.column_parents = result.columns.map(function (key) {
                var parent = indices.get(JSON.stringify(key.slice(0, -1)));
                return parent === undefined ? -1 : parent;
            });
        }
        function walk(node, path, depth) {
            node._p = JSON.stringify(path);
            node._d = depth;
            if (!node.ch) {
                node._n = 1;
                return 1;
            }
            var total = 0;
            for (var i = 0; i < node.ch.length; i++) {
                var child = node.ch[i];
                child._i = i;
                total += walk(child, path.concat([child.k]), depth + 1);
            }
            node._n = total;
            return total;
        }
        walk(tree, [], 0);
        return result;
    }

    // ==================== сортировка ====================

    function cellValue(node, col, m) {
        if (col < 0) return node.t ? node.t[m] : null;
        if (!node.c || !node.c[col]) return null;
        return node.c[col][m];
    }

    // Пустые значения — в конце (пустая строка перед null, как на сервере), в любом
    // направлении сортировки: направление применяется только к непустым.
    function emptyRank(v) { return v === '' ? 1 : (v === null || v === undefined) ? 2 : 0; }

    function compareDims(a, b, field) {
        var ra = emptyRank(a), rb = emptyRank(b);
        if (ra || rb) return ra - rb;
        if (typeof a === 'number' && typeof b === 'number') return a - b;
        if (field && (field.type === 'DATE' || field.type === 'DATETIME')) {
            return String(a) < String(b) ? -1 : String(a) > String(b) ? 1 : 0;
        }
        return fmtDimText(a, field).localeCompare(fmtDimText(b, field), 'ru', { numeric: true });
    }

    function shareable(field) { return field.shareable || field.kind === 'sum'; }

    function displayed(node, parent, result, col, m, shares) {
        var value = cellValue(node, col, m);
        if (shares === 'none' || !shareable(result.fields.measures[m])) return value;
        var base = shares === 'col' ? cellValue(parent || node, col, m)
            : cellValue(node, col < 0 ? -1 : result.column_parents[col], m);
        return typeof value === 'number' && typeof base === 'number' && base ? value / base : null;
    }

    function sortTree(node, sort, result, shares) {
        var fields = result.fields;
        if (!node.ch) return;
        var rowField = fields.rows[node._d];
        node.ch.sort(function (x, y) {
            if (!sort) return x._i - y._i;
            if (sort.type === 'label') {
                if (emptyRank(x.k) || emptyRank(y.k)) return compareDims(x.k, y.k, rowField);
                return sort.dir * (x._i - y._i); // исходный порядок сервера уже естественный
            }
            var a = displayed(x, node, result, sort.col, sort.m, shares);
            var b = displayed(y, node, result, sort.col, sort.m, shares);
            var an = typeof a === 'number', bn = typeof b === 'number';
            if (!an && !bn) return x._i - y._i;
            if (!an) return 1;          // пустые — всегда в конце, в любом направлении
            if (!bn) return -1;
            return sort.dir * (a - b) || x._i - y._i;
        });
        for (var i = 0; i < node.ch.length; i++) sortTree(node.ch[i], sort, result, shares);
    }

    // ==================== отрисовка ====================

    function colLabel(key, fields) {
        var parts = [];
        for (var i = 0; i < key.length; i++) parts.push(fmtDimText(key[i], fields.columns[i]));
        return parts.join(' · ');
    }

    function sortMark(sort, col, m) {
        if (!sort || sort.type !== 'measure' || sort.col !== col || sort.m !== m) return '';
        return '<span class="ex-sort">' + (sort.dir < 0 ? '↓' : '↑') + '</span>';
    }

    // Аналог core.olap_view.visible_indices. Работать всегда с исходными индексами:
    // знаменатели долей, сортировка и запрос чеков ссылаются на исходный куб.
    function project(result, opts) {
        var depth = opts.columnDepth || result.fields.columns.length;
        var overrides = opts.columnExpanded || {};
        var keys = new Set(result.columns.map(function (key) { return JSON.stringify(key); }));
        var cols = [], measures = [], groups = new Map(), levels = 0;
        result.fields.measures.forEach(function (field, i) {
            if (!opts.visibleMeasures || opts.visibleMeasures.indexOf(field.id) !== -1) measures.push(i);
        });
        result.columns.forEach(function (key, col) {
            for (var n = 1; n < key.length; n++) {
                var prefix = JSON.stringify(key.slice(0, n));
                if (!keys.has(prefix)) continue; // без готового итога нельзя спрятать ветку
                var open = Object.prototype.hasOwnProperty.call(overrides, prefix) ? overrides[prefix] : n < depth;
                groups.set(prefix, open);
                if (!open) return;
            }
            cols.push(col);
            levels = Math.max(levels, key.length);
        });
        return { columns: cols, measures: measures, groups: groups, levels: levels };
    }

    function sortAttrs(sorted, sort) {
        return ' tabindex="0"' + (sorted ? ' aria-sort="' + (sort.dir < 0 ? 'descending' : 'ascending') + '"' : '');
    }

    function measureHeaders(fields, col, sort, shares, grouped, view) {
        return view.measures.map(function (m, i) {
            var f = fields.measures[m];
            var sorted = sort && sort.type === 'measure' && sort.col === col && sort.m === m;
            var shareNote = shares !== 'none' && shareable(f) ? ', %' : '';
            var title = f.name + (f.kind === 'sum' ? ' — итоги сложением строк'
                : ' — итоги из iiko (не складываются)');
            return '<th class="' + (!i && grouped ? 'is-first ' : '') +
                (sorted ? 'is-sorted' : '') + '" data-col="' + col + '" data-m="' + m +
                '"' + sortAttrs(sorted, sort) + ' title="' + esc(title + '. Нажмите, чтобы отсортировать') + '">' +
                '<span class="ex-m-name">' + esc(f.name) + esc(shareNote) + '</span>' + sortMark(sort, col, m) + '</th>';
        }).join('');
    }

    function valueCell(node, parent, result, col, m, shares, extra) {
        var field = result.fields.measures[m];
        var value = displayed(node, parent, result, col, m, shares);
        var cls = 'ex-num' + (extra || '');
        var attrs = ' data-col="' + col + '" data-m="' + m + '"';
        if (value === null || value === undefined) return '<td class="' + cls + ' is-empty"' + attrs + '>—</td>';
        if (result._drill) attrs += ' data-drill="' + col + '" role="button" tabindex="0"';
        if (shares !== 'none' && shareable(field)) {
            return '<td class="' + cls + '"' + attrs + ' title="' + esc(fmtMeasure(cellValue(node, col, m), field.type)) +
                '">' + fmtMeasure(value, 'PERCENT') + '</td>';
        }
        return '<td class="' + cls + '"' + attrs + '>' + fmtMeasure(value, field.type) + '</td>';
    }

    function spacer(width, rows) {
        if (!width) return '';
        if (rows) return '<th class="ex-spacer" aria-hidden="true" rowspan="' + rows + '"></th>';
        return '<td class="ex-spacer" aria-hidden="true"></td>';
    }

    function rowCells(node, parent, result, shares, view) {
        var html = spacer(view.before);
        view.columns.forEach(function (col) {
            var key = result.columns[col];
            var subtotal = key.length < result.fields.columns.length && view.groups.get(JSON.stringify(key)) !== false;
            view.measures.forEach(function (m, i) {
                html += valueCell(node, parent, result, col, m, shares,
                                  (!i ? ' is-first' : '') + (subtotal ? ' ex-subtotal' : ''));
            });
        });
        html += spacer(view.after);
        view.measures.forEach(function (m, i) {
            html += valueCell(node, parent, result, -1, m, shares,
                              view.columns.length ? ' ex-total' + (!i ? ' is-first' : '') : '');
        });
        return html;
    }

    function columnHeaders(result, rh, view, opts) {
        var levels = view.levels, count = view.measures.length, html = '';
        var metric = view.measures[0], sort = opts.sort;
        function metricAttrs(col) {
            var sorted = sort && sort.type === 'measure' && sort.col === col && sort.m === metric;
            return sortAttrs(sorted, sort) + ' data-col="' + col + '" data-m="' + metric + '"';
        }
        var dates = result.meta && result.meta.date_from && result.meta.date_to &&
            result.meta.date_from.slice(0, 4) === result.meta.date_to.slice(0, 4);
        var months = 'янв фев мар апр май июн июл авг сен окт ноя дек'.split(' ');
        var keys = view.columns.map(function (c) { return result.columns[c]; });
        for (var depth = 0; depth < levels; depth++) {
            html += '<tr>' + (depth ? '' : rh + spacer(view.before, levels + (view.inline ? 0 : 1)));
            for (var i = 0; i < keys.length;) {
                var key = keys[i];
                var subtotal = key.length === depth;
                if (key.length < depth || (subtotal && view.groups.get(JSON.stringify(key)) === false)) {
                    i++;
                    continue;
                }
                var prefix = key.slice(0, depth + 1);
                var id = JSON.stringify(prefix);
                var end = i + 1;
                if (!subtotal) {
                    while (end < keys.length && JSON.stringify(keys[end].slice(0, depth + 1)) === id) end++;
                }
                var group = !subtotal && view.groups.has(id), opened = group && view.groups.get(id);
                var collapse = group && !opened;
                var field = result.fields.columns[depth];
                var name = colLabel(prefix, result.fields);
                var toggle = group ? '<button type="button" class="ex-col-toggle' + (opened ? ' is-open' : '') +
                    '" data-col-toggle="' + esc(id) + '" aria-expanded="' + opened + '" aria-label="' +
                    (opened ? 'Свернуть ' : 'Развернуть ') + esc(name) + '">' + CHEVRON + '</button>' : '';
                var label = subtotal ? 'Итого' : fmtDimHtml(key[depth], field);
                if (!subtotal && dates && field.type === 'DATE' && /^\d{4}-\d\d-\d\d$/.test(key[depth])) {
                    label = Number(key[depth].slice(-2)) + ' ' + months[Number(key[depth].slice(5, 7)) - 1];
                }
                if (!subtotal && opts.filterable && opts.filterable(field, key[depth])) {
                    label = '<button type="button" class="ex-member" data-column-member="' + esc(id) +
                        '" aria-haspopup="menu" aria-label="Фильтр по значению ' + esc(name) + '">' + label + '</button>';
                }
                var single = view.inline && end === i + 1 && !opened;
                var col = view.columns[i];
                if (single) {
                    name += ' · ' + result.fields.measures[metric].name + '. Нажмите для сортировки';
                    label += sortMark(sort, col, metric);
                }
                html += '<th class="ex-colkey' + (subtotal ? ' ex-subtotal' : '') +
                    '"' + (single ? metricAttrs(col) : '') + ' colspan="' + ((end - i) * count) + '"' +
                    (subtotal || collapse ? ' rowspan="' + (levels - depth) + '"' : '') +
                    ' title="' + esc(name) + '"><span class="ex-col-label">' + toggle + label + '</span></th>';
                i = end;
            }
            if (!depth) html += spacer(view.after, levels + (view.inline ? 0 : 1)) + '<th class="ex-colkey ex-col-total" rowspan="' + levels + '" colspan="' + count + '"' +
                (view.inline ? metricAttrs(-1) + ' title="Сортировать по итогу"' : '') + '>Итого' +
                (view.inline ? sortMark(sort, -1, metric) : '') + '</th>';
            html += '</tr>';
        }
        return html;
    }

    function renderList(target, result, opts) {
        var fields = result.fields.rows.concat(result.fields.columns);
        var rows = result.list_rows.slice(), sort = opts.sort;
        if (sort && sort.type === 'list') {
            var pos = fields.findIndex(function (field) { return field.id === sort.field; });
            if (pos >= 0) {
                // На сервере единый порядок для подписей iiko, русского и латинского текста.
                var ranks = result.list_ranks && result.list_ranks[pos];
                var order = ranks && new Map(rows.map(function (row, i) { return [row, ranks[i]]; }));
                rows.sort(function (a, b) {
                    var dir = emptyRank(a[pos]) || emptyRank(b[pos]) ? 1 : sort.dir;
                    return dir * (order ? order.get(a) - order.get(b) : compareDims(a[pos], b[pos], fields[pos]));
                });
            }
        }
        var head = fields.map(function (f) {
            var active = sort && sort.field === f.id;
            return '<th data-list-field="' + esc(f.id) + '"' + sortAttrs(active, sort) + (active ? ' class="is-sorted"' : '') + '>' +
                esc(f.name) + (active ? (sort.dir < 0 ? ' ↓' : ' ↑') : '') + '</th>';
        });
        var body = rows.slice(0, opts.maxRows || 2000).map(function (row) {
            return '<tr>' + row.map(function (v, i) { return '<td>' + fmtDimHtml(v, fields[i]) + '</td>'; }).join('') + '</tr>';
        });
        target.innerHTML = '<table class="ex-grid ex-list-grid"><thead><tr>' + head.join('') +
            '</tr></thead><tbody>' + body.join('') + '</tbody></table>';
        return { shown: body.length, visible: rows.length };
    }

    function isOpen(node, opts) {
        var expanded = opts.expanded || {};
        if (Object.prototype.hasOwnProperty.call(expanded, node._p)) return expanded[node._p];
        return opts.rowDepth ? node._d < opts.rowDepth : opts.defaultOpen !== false;
    }

    function position(result, opts, key) {
        var pos = 0;
        function visit(node) {
            return (node.ch || []).some(function (child) {
                pos++;
                return child._p === key || (child.ch && isOpen(child, opts) && visit(child));
            });
        }
        return visit(result.tree) ? pos : 0;
    }

    /*  opts: shares ('none'|'col'|'row'), sort, expanded {путь: bool}, defaultOpen,
        maxRows — сколько строк рисовать. Возвращает {shown, visible}: сколько строк
        нарисовано и сколько их видно при текущем раскрытии. */
    function render(target, result, opts) {
        var viewport = window.ExplorerViewport;
        if (viewport) viewport.dispose(target);
        if (result.list_only) return renderList(target, result, opts);
        var fields = result.fields;
        result._drill = opts.drill;
        var view = opts.projection || project(result, opts);
        var columns = view.columns;
        var root = result.tree;
        var shares = opts.shares || 'none';
        var sort = opts.sort || null;
        sortTree(root, sort, result, shares);

        var rowTitle = fields.rows.length
            ? fields.rows.map(function (f) { return f.name; }).join(' / ')
            : 'Итого';
        var shortTitle = fields.rows.map(function (f) {
            return f.name.replace(/^Группа блюда (\d+)-го уровня$/i, 'Группа $1');
        }).join(' › ') || rowTitle;
        view.inline = fields.measures.length > 1 && view.measures.length === 1;
        var labelSorted = sort && sort.type === 'label';
        var rh = '<th class="ex-rh' + (labelSorted ? ' is-sorted' : '') + '" data-sort="label"' +
            sortAttrs(labelSorted, sort) + (columns.length ? ' rowspan="' + (view.levels + (view.inline ? 0 : 1)) + '"' : '') +
            ' title="' + esc(rowTitle) + '. Нажмите, чтобы отсортировать по названию">' +
            '<span class="ex-axis-name">' + esc(shortTitle) + '</span>' +
            (labelSorted ? '<span class="ex-sort">' + (sort.dir < 0 ? '↓' : '↑') + '</span>' : '') +
            '<span class="ex-resize" role="separator" aria-orientation="vertical" aria-label="Ширина названий строк" tabindex="0"></span></th>';
        var headRows = columns.length ? view.levels + (view.inline ? 0 : 1) : 1;
        var rows = [];
        function walk(node) {
            (node.ch || []).forEach(function (child) {
                rows.push([child, node]);
                if (child.ch && isOpen(child, opts)) walk(child);
            });
        }
        walk(root);
        function rowHtml(index, slice) {
            var child = rows[index][0], node = rows[index][1];
            var field = fields.rows[child._d - 1];
            var group = !!child.ch;
            var indent = 6 + (child._d - 1) * 13;
            var open = group && isOpen(child, opts);
            var toggle = group
                ? '<button type="button" class="ex-tog' + (open ? ' is-open' : '') +
                  '" data-path="' + esc(child._p) + '" aria-expanded="' + open + '" aria-label="' +
                  (open ? 'Свернуть ' : 'Развернуть ') + esc(fmtDimText(child.k, field)) + '">' + CHEVRON + '</button>'
                : '<span class="ex-tog-pad"></span>';
            var label = fmtDimText(child.k, field);
            var count = group ? '<span class="ex-share">' + child._n + '</span>' : '';
            var member = fmtDimHtml(child.k, field);
            var only = '';
            if (opts.filterable && opts.filterable(field, child.k)) {
                member = '<button type="button" class="ex-member" data-member aria-haspopup="menu" ' +
                    'aria-label="Фильтр по значению ' + esc(label) + '">' + member + '</button>';
                only = opts.selectedOnly && opts.selectedOnly(field.id, child.k)
                    ? '<button type="button" class="ex-only" data-release title="Снять фильтр по этому полю" ' +
                      'aria-label="Снять отбор по значению ' + esc(label) + '">Все</button>'
                    : '<button type="button" class="ex-only" data-only title="Оставить только ' +
                      esc(label) + '" aria-label="Только ' + esc(label) + '">Только</button>';
            } else {
                member = '<span class="ex-member">' + member + '</span>';
            }
            return '<tr aria-rowindex="' + (index + headRows + 1) + '" data-keys="' + esc(child._p) + '" data-level="' + child._d + '"' +
                (group ? ' class="is-group"' : '') + '><td class="ex-rh" title="' + esc(label) +
                '"><div class="ex-rh-in" style="padding-left:' + indent + 'px">' + toggle + member + count + only +
                '</div></td>' + rowCells(child, node, result, shares, slice) + '</tr>';
        }
        function gap(height, span) {
            return height ? '<tr aria-hidden="true"><td class="ex-spacer" colspan="' + span +
                '" style="height:' + height + 'px"></td></tr>' : '';
        }

        function paint(slice, onlyRows) {
            var body = [gap(slice.top, slice.span)];
            for (var i = slice.first; i < slice.last; i++) body.push(rowHtml(i, slice));
            body.push(gap(slice.bottom, slice.span));
            if (onlyRows) {
                target.querySelector('tbody').innerHTML = body.join('');
            } else {
                var head = '';
                if (columns.length) {
                    head += columnHeaders(result, rh, slice, opts);
                    if (!view.inline) {
                        head += '<tr>';
                        slice.columns.forEach(function (c) { head += measureHeaders(fields, c, sort, shares, true, view); });
                        head += measureHeaders(fields, -1, sort, shares, true, view) + '</tr>';
                    }
                } else {
                    head += '<tr>' + rh + measureHeaders(fields, -1, sort, shares, false, view) + '</tr>';
                }
                var foot = '<tr><td class="ex-rh">Итого</td>' + rowCells(root, null, result, shares, slice) + '</tr>';
                var sizing = slice.width ? ' is-windowed" style="width:calc(var(--ex-rw) + ' + slice.width + 'px)' : '';
                target.innerHTML = '<table class="ex-grid' + sizing + '" aria-rowcount="' + (headRows + rows.length + 1) +
                    '" aria-colcount="' + (1 + (columns.length + 1) * view.measures.length) + '">' +
                    (slice.colgroup || '') + '<thead>' + head + '</thead><tbody>' + body.join('') +
                    '</tbody><tfoot>' + foot + '</tfoot></table>';
                if (columns.length) {
                    var top = 0;
                    target.querySelectorAll('thead tr').forEach(function (tr) {
                        tr.style.setProperty('--ex-head-top', top + 'px');
                        top += tr.offsetHeight;
                    });
                }
            }
            if (slice.width && opts.onWindow) opts.onWindow();
        }
        var shown = rows.length;
        if (!viewport || !viewport.mount(target, view, rows, result, paint)) {
            shown = Math.min(shown, opts.maxRows || 2000);
            paint(Object.assign({}, view, { first: 0, last: shown }));
        }
        return { shown: shown, visible: rows.length };
    }

    // Диаграмма по уже полученным группам. Не запрашиваем повторно отчёт и не складываем чеки.
    function chart(target, result, measure, shares) {
        var root = result.tree;
        var fields = result.fields;
        var metric = fields.measures[measure];
        var type = shares !== 'none' && shareable(metric) ? 'PERCENT' : metric.type;
        var points = [];
        if (fields.rows.length) {
            (root.ch || []).forEach(function (child) {
                var value = displayed(child, root, result, -1, measure, shares);
                if (typeof value === 'number') points.push([fmtDimText(child.k, fields.rows[0]), value]);
            });
        } else {
            result.columns.forEach(function (key, col) {
                if (key.length !== 1) return;
                var value = displayed(root, null, result, col, measure, shares);
                if (typeof value === 'number') points.push([colLabel(key, fields), value]);
            });
        }
        if (!points.length) {
            target.innerHTML = '<p class="ex-note">Нет числовых значений.</p>';
            return;
        }
        var shown = points.slice(0, 30);
        var min = 0, max = 0;
        shown.forEach(function (p) { min = Math.min(min, p[1]); max = Math.max(max, p[1]); });
        var span = max - min || 1;
        var note = (points.length > shown.length ? 'Первые 30 групп из ' + points.length : 'Группы верхнего уровня') +
            (fields.rows.length ? ' по итоговой колонке' : ' по итоговой строке');
        target.innerHTML = '<p class="ex-note">' + note + '</p>' + shown.map(function (p) {
            var start = (Math.min(0, p[1]) - min) / span * 100;
            var width = Math.abs(p[1]) / span * 100;
            return '<div class="ex-chart-row"><span title="' + esc(p[0]) + '">' + esc(p[0]) + '</span>' +
                '<div class="ex-track"><i' + (p[1] < 0 ? ' class="is-negative"' : '') +
                ' style="left:' + start + '%;width:' + width + '%"></i></div>' +
                '<b>' + fmtMeasure(p[1], type) + '</b></div>';
        }).join('');
    }

    window.ExplorerGrid = { prepare: prepare, project: project, position: position, render: render, chart: chart, fmtDimText: fmtDimText,
                            fmtMeasure: fmtMeasure, enumLabel: enumLabel, isoDate: isoDate };
})();
