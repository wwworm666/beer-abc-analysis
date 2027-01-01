/* Управление готовой сводной. Для правок схемы используем тот же путь, что
   и у каталога полей. Для смены вида достаточно текущего ответа сервера. */
(function () {
    'use strict';
    var Grid = window.ExplorerGrid;
    var View = window.ExplorerView;
    function $(id) { return document.getElementById('ex' + id); }
    function on(id, name, fn) { $(id).addEventListener(name, fn); }
    function create(api) {
        var state = api.state, el = api.el, esc = api.esc, wrap = el.gridWrap;
        var narrow = window.matchMedia('(max-width: 900px)');
        var member = null, activeCell = null, activeHead = null, hovered = null;
        var searchTimer, matches = [], matchIndex = -1, previousResult, previousSort;
        var compact = false, editor = true, pinnedEditor = false, projection;
        function current() {
            return state.result && !state.frozen && state.resultKey === api.configKey();
        }

        function showEditor(on) {
            editor = on;
            $('EditorToggle').setAttribute('aria-expanded', String(on));
            $('Editor').hidden = !on;
            if (!on && state.pendingZone) el.fieldsClose.click();
        }
        on('EditorToggle', 'click', function () {
            showEditor(!editor);
            pinnedEditor = narrow.matches && editor;
        });
        on('Undo', 'click', function () { api.step(false); });
        on('Redo', 'click', function () { api.step(true); });
        on('Apply', 'click', api.apply);
        on('Density', 'click', function () {
            compact = !compact;
            wrap.classList.toggle('is-compact', compact);
            var panel = window.ExplorerViewport.get(wrap);
            if (panel) panel.resize();
            $('Density').setAttribute('aria-pressed', String(compact));
            $('Density').textContent = compact ? 'Обычные строки' : 'Плотнее';
        });
        narrow.addEventListener('change', function () {
            pinnedEditor = false;
            showEditor(!narrow.matches || (!state.result && !state.frozen));
            if (current() && projection && !state.result.list_only) levels(state.result.fields);
        });
        function open() {
            api.closePop();
            member = null;
            clearSearch();
            wrap.scrollTop = wrap.scrollLeft = 0;
            pinnedEditor = false;
            showEditor(!narrow.matches || !state.measures.length || !!state.reviewing);
        }

        function status(stale) {
            var locked = stale || state.building;
            var old = stale && (state.frozen ? state.frozen.data : state.result);
            var meta = old && old.meta;
            $('Stale').hidden = !stale;
            $('Apply').hidden = !state.paused || state.building;
            $('StaleText').textContent = !stale ? '' :
                (state.paused && !state.building ? 'Настройки изменились.' : 'Обновляю отчёт…') +
                ' Пока видны прежние данные' + (meta && meta.fetched_at ? ' на ' + meta.fetched_at : '') + '.';
            el.result.setAttribute('aria-busy', String(state.building));
            el.result.querySelectorAll('.ex-tools,.ex-result-bar,.ex-more,.ex-notes').forEach(function (bar) {
                bar.inert = locked;
            });
            var table = wrap.querySelector('table');
            if (table) table.inert = locked;
            if (locked) { api.closePop(); clearTimeout(searchTimer); }
            if (!state.result && !state.frozen && !state.building && (!state.measures.length || state.reviewing)) {
                showEditor(true);
            }
        }

        // Для поля, отобранного общей полосой, не подменяем область отчёта.
        function filterable(field, value) {
            if (!field || state.nativeId || state.reviewing ||
                    !(value === null || typeof value === 'string' || Number.isFinite(value))) return false;
            var f = api.fieldOf(field.id);
            if (!f || f.blocked || f.filter_op !== 'values') return false;
            var bar = api.barScope();
            return bar.state !== 'applied' || field.id !== bar.field;
        }
        function getMember(button) {
            var col = button.hasAttribute('data-column-member');
            var path = JSON.parse(col ? button.dataset.columnMember : button.closest('tr').dataset.keys);
            var field = state.result.fields[col ? 'columns' : 'rows'][path.length - 1];
            var value = path[path.length - 1];
            if (!filterable(field, value)) return null;
            return { id: field.id, value: value, label: Grid.fmtDimText(value, field), anchor: button, key: state.resultKey };
        }
        function filterIndex(id) {
            return state.filters.findIndex(function (f) { return f.field === id; });
        }
        function selectedOnly(id, value) {
            var f = state.filters[filterIndex(id)];
            return f && f.op === 'in' && f.values.length === 1 && (f.values[0] === value ||
                (f.values[0] !== null && value !== null && String(f.values[0]) === String(value)));
        }
        function changeMember(item, action) {
            api.closePop();
            if (!item || !current() || item.key !== state.resultKey ||
                    !filterable(api.fieldOf(item.id), item.value)) return;
            var index = filterIndex(item.id);
            if (action === 'edit') { api.addField('filters', item.id); return; }
            if (action === 'clear') {
                if (index >= 0) { state.filters.splice(index, 1); api.changed(); }
                return;
            }
            var filter = View.quickFilter(item.id, item.value, state.filters[index], action, api.boot.limits.values || 500);
            if (filter.error) { api.toast(filter.error); return; }
            api.saveFilter(filter, index < 0 ? null : index);
        }
        function command(action, label) {
            return '<button type="button" class="ex-mi" role="menuitem" data-member-action="' + action +
                '"><span class="ex-mi-t">' + esc(label) + '</span></button>';
        }
        function memberMenu(item) {
            if (!item) return;
            member = item;
            el.pop.innerHTML = '<div class="ex-pop-h"><div class="ex-pop-n">' + esc(api.fieldName(item.id)) +
                '</div></div>' + command('only', 'Только «' + item.label + '»') +
                command('exclude', 'Исключить «' + item.label + '»') + command('edit', 'Выбрать несколько…') +
                (filterIndex(item.id) >= 0 ? command('clear', 'Снять фильтр по этому полю') : '');
            api.placePop(item.anchor);
            el.pop.querySelector('button').focus({ preventScroll: true });
        }
        function filterMenu() {
            el.pop.innerHTML = '<div class="ex-pop-h"><div class="ex-pop-n">Фильтры отчёта</div></div>' +
                state.filters.map(function (f, i) {
                    return '<div class="ex-filter-line"><button type="button" role="menuitem" class="ex-mi" data-edit-filter="' + i +
                        '">' + esc(api.fieldName(f.field)) + ' · ' + esc(api.filterSummary(f)) +
                        '</button><button type="button" class="ex-x" data-clear-filter="' + i +
                        '" aria-label="Снять фильтр по полю ' + esc(api.fieldName(f.field)) + '">×</button></div>';
                }).join('');
            api.placePop($('Filters'));
            el.pop.querySelector('button').focus({ preventScroll: true });
        }
        on('Filters', 'click', filterMenu);
        on('ActiveFilter', 'click', function () {
            if (state.nativeId || !current()) return;
            var index = filterIndex($('ActiveFilter').dataset.field);
            if (index >= 0) { state.filters.splice(index, 1); api.changed(); }
        });
        el.pop.addEventListener('click', function (e) {
            if (!current()) return;
            var action = e.target.closest('[data-member-action]');
            if (action) changeMember(member, action.dataset.memberAction);
            var clear = e.target.closest('[data-clear-filter]');
            var edit = e.target.closest('[data-edit-filter]');
            if (!state.nativeId && (edit || clear)) {
                var i = Number(edit ? edit.dataset.editFilter : clear.dataset.clearFilter);
                api.closePop();
                if (edit) api.addField('filters', state.filters[i].field);
                else { state.filters.splice(i, 1); api.changed(); }
            }
        });

        function handleGridClick(event) {
            var t = event.target;
            if (!current() || state.building || t.closest('.ex-resize')) return true;
            var release = t.closest('[data-release]');
            if (release) { changeMember(getMember(release), 'clear'); return true; }
            var only = t.closest('[data-only]');
            if (only) { changeMember(getMember(only), 'only'); return true; }
            var button = t.closest('[data-member],[data-column-member]');
            if (button) { memberMenu(getMember(button)); return true; }
            var col = t.closest('[data-col-toggle]');
            if (col) {
                var id = col.dataset.colToggle;
                state.columnExpanded[id] = col.getAttribute('aria-expanded') !== 'true';
                redrawAt(col, '[data-col-toggle]', 'colToggle', id, true);
                return true;
            }
            var row = t.closest('.ex-tog');
            if (row) {
                var path = row.dataset.path;
                state.expanded[path] = row.getAttribute('aria-expanded') !== 'true';
                redrawAt(row, '.ex-tog', 'path', path, false);
                return true;
            }
            return false;
        }
        function redrawAt(button, selector, attr, value, horizontal) {
            var before = button.getBoundingClientRect();
            var focus = document.activeElement === button;
            api.redraw();
            var next = Array.from(wrap.querySelectorAll(selector)).find(function (node) { return node.dataset[attr] === value; });
            if (!next) return;
            var rect = next.getBoundingClientRect();
            if (horizontal) wrap.scrollLeft += rect.left - before.left;
            else wrap.scrollTop += rect.top - before.top;
            if (focus) next.focus({ preventScroll: true });
        }
        wrap.addEventListener('contextmenu', function (event) {
            if (!current() || state.building) return;
            var button = event.target.closest('[data-column-member]') ||
                (event.target.closest('tbody tr') && event.target.closest('tbody tr').querySelector('[data-member]'));
            if (button) { event.preventDefault(); memberMenu(getMember(button)); }
        });

        function metrics(fields) {
            var bar = $('MetricBar'), tabs = $('MetricTabs');
            bar.hidden = fields.length < 2;
            if (bar.hidden) return;
            var all = fields.length === projection.measures.length;
            tabs.innerHTML = fields.map(function (f, i) {
                var on = !all && projection.measures.indexOf(i) >= 0;
                return '<button type="button" data-metric="' + i + '" aria-pressed="' + on +
                    '" title="Показать только «' + esc(f.name) + '»">' + esc(f.name) + '</button>';
            }).join('') + '<button type="button" data-metric="all" aria-pressed="' + all + '">Все ' + fields.length + '</button>';
            var active = tabs.querySelector('[aria-pressed=true]');
            if (active) tabs.scrollLeft = active.offsetLeft - tabs.offsetLeft - 8;
        }
        function selectMetrics(ids) {
            if (!ids.length || !current()) return;
            var axis = wrap.querySelector('th.ex-rh');
            var edge = axis && axis.getBoundingClientRect().right;
            var anchor = wrap.scrollLeft > 0 && Array.from(wrap.querySelectorAll('thead th[data-col]')).find(function (node) {
                return node.dataset.col !== '-1' && node.getBoundingClientRect().right > edge + 1;
            });
            state.visibleMeasures = ids;
            api.closePop();
            api.redraw();
            if (anchor) jump(Number(anchor.dataset.col));
        }
        on('MetricTabs', 'click', function (e) {
            var button = e.target.closest('[data-metric]');
            if (!button) return;
            var value = button.dataset.metric;
            selectMetrics(value === 'all' ? state.measures.slice() : [state.measures[Number(value)]]);
            var replacement = $('MetricTabs').querySelector('[data-metric="' + value + '"]');
            if (replacement) replacement.focus({ preventScroll: true });
        });
        on('MetricEdit', 'click', function () {
            el.pop.innerHTML = '<div class="ex-pop-h"><div class="ex-pop-n">Видимые показатели</div></div>' +
                state.result.fields.measures.map(function (field, i) {
                    return '<label class="ex-mi"><input type="checkbox" data-show="' + i +
                        '"' + (projection.measures.indexOf(i) >= 0 ? ' checked' : '') + '> ' + esc(field.name) + '</label>';
                }).join('') + '<button class="ex-btn ex-accept" type="button" data-choose>Показать выбранные</button>';
            var apply = el.pop.querySelector('[data-choose]');
            function selected() {
                return Array.from(el.pop.querySelectorAll('[data-show]:checked')).map(function (input) {
                    return state.measures[Number(input.dataset.show)];
                });
            }
            el.pop.querySelectorAll('input').forEach(function (input) {
                input.addEventListener('change', function () { apply.disabled = !selected().length; });
            });
            apply.addEventListener('click', function () { selectMetrics(selected()); $('MetricEdit').focus(); });
            api.placePop($('MetricEdit'));
            el.pop.querySelector('input').focus({ preventScroll: true });
        });

        function depth(name, fields, value, overrides) {
            $(name + 'Box').hidden = fields.length < 2;
            if (fields.length < 2) return;
            var select = $(name + 'Level');
            var custom = Object.keys(overrides).some(function (key) {
                return overrides[key] !== (JSON.parse(key).length < value);
            });
            select.innerHTML = (custom ? '<option value="" disabled>Вручную</option>' : '') +
                fields.map(function (f, i) {
                    var label = f.name.replace(/^Группа блюда (\d+)-го уровня$/i, 'Группа $1');
                    if (narrow.matches && f.id === 'OpenDate.Typed') label = 'День';
                    return '<option value="' + (i + 1) + '">' + (i + 1) + ' · ' + esc(label) + '</option>';
                }).join('');
            select.value = custom ? '' : String(value);
            select.title = custom ? 'Часть групп раскрыта вручную' : 'До уровня «' + fields[value - 1].name + '»';
        }
        on('RowsLevel', 'change', function () {
            state.expanded = {};
            state.rowDepth = Number($('RowsLevel').value);
            wrap.scrollTop = 0;
            api.redraw();
        });
        on('ColsLevel', 'change', function () {
            state.columnExpanded = {};
            state.columnDepth = Number($('ColsLevel').value);
            wrap.scrollLeft = 0;
            api.redraw();
        });
        function formatPath(path, fields) {
            return path.map(function (part, i) { return Grid.fmtDimText(part, fields[i]); }).join(' › ');
        }
        function jumpList(result) {
            var select = $('Jump');
            $('JumpBox').hidden = !projection || projection.columns.length < 2;
            if ($('JumpBox').hidden) return;
            select.innerHTML = '<option value="">К столбцу…</option>' + projection.columns.map(function (col) {
                var path = result.columns[col];
                var total = projection.groups.get(JSON.stringify(path)) ? ' · итог' : '';
                return '<option value="' + col + '">' + esc(formatPath(path, result.fields.columns)) + total + '</option>';
            }).join('') + '<option value="-1">Общий итог</option>';
        }
        function jump(col) {
            var panel = window.ExplorerViewport.get(wrap);
            if (panel) { panel.column(col); return; }
            var th = wrap.querySelector('thead [data-col="' + col + '"]');
            var row = wrap.querySelector('th.ex-rh');
            if (th && row) wrap.scrollLeft += th.getBoundingClientRect().left - row.getBoundingClientRect().right;
        }
        on('Jump', 'change', function () {
            var select = $('Jump');
            if (!select.value) return;
            jump(Number(select.value));
            select.value = '';
        });
        on('HiddenSort', 'click', function () { state.sort = null; api.redraw(); });
        function sortStatus(view, result) {
            var sort = state.sort, button = $('HiddenSort');
            button.hidden = !view || !sort || sort.type !== 'measure' ||
                (view.measures.indexOf(sort.m) >= 0 && (sort.col === -1 || view.columns.indexOf(sort.col) >= 0));
            if (button.hidden) return;
            var col = sort.col === -1 ? 'Итого' : formatPath(result.columns[sort.col], result.fields.columns);
            var what = result.fields.measures[sort.m].name + ' · ' + col;
            button.textContent = (sort.dir === 1 ? '↑ ' : '↓ ') + what + ' ×';
            button.title = 'Снять сортировку по скрытому столбцу «' + what + '»';
            button.setAttribute('aria-label', button.title);
        }
        // Поиск — переход к строке, в том числе внутри свёрнутой группы.
        // Остальные строки и итоги не меняются.
        function clearSearch() {
            clearTimeout(searchTimer);
            $('Find').value = '';
            matches = [];
            matchIndex = -1;
            showMatch();
        }
        function showMatch() {
            var old = wrap.querySelector('tr.is-found');
            if (old) old.classList.remove('is-found');
            $('FindPrev').hidden = $('FindNext').hidden = matches.length < 2;
            $('FindCount').textContent = !$('Find').value.trim() ? '' :
                matches.length ? (matchIndex + 1) + '/' + matches.length : 'Нет';
            if (matchIndex < 0) return;
            var row = Array.from(wrap.querySelectorAll('tr[data-keys]')).find(function (r) {
                return r.dataset.keys === matches[matchIndex];
            });
            if (row) row.classList.add('is-found');
            return row;
        }
        function goTo(delta) {
            if (!matches.length || !current()) return;
            matchIndex = (matchIndex + delta + matches.length) % matches.length;
            var path = JSON.parse(matches[matchIndex]);
            for (var n = 1; n < path.length; n++) state.expanded[JSON.stringify(path.slice(0, n))] = true;
            var row = showMatch();
            if (!row) {
                var position = Grid.position(state.result, state, matches[matchIndex]);
                state.maxRows = Math.max(state.maxRows, position);
                api.redraw();
                var panel = window.ExplorerViewport.get(wrap);
                if (panel) panel.row(position);
                row = showMatch();
            }
            if (row) {
                var header = wrap.querySelector('thead').offsetHeight;
                var top = row.getBoundingClientRect().top - wrap.getBoundingClientRect().top;
                wrap.scrollTop += top - Math.max(header + 4, (wrap.clientHeight + header - 45) / 2);
            }
        }
        function search() {
            clearTimeout(searchTimer);
            searchTimer = null;
            matches = [];
            matchIndex = -1;
            var q = $('Find').value.trim().toLowerCase();
            if (!q || !current() || state.result.list_only) { showMatch(); return; }
            function visit(node) {
                (node.ch || []).forEach(function (child) {
                    var name = Grid.fmtDimText(child.k, state.result.fields.rows[child._d - 1]);
                    if (name.toLowerCase().indexOf(q) >= 0) matches.push(child._p);
                    visit(child);
                });
            }
            visit(state.result.tree);
            if (matches.length) goTo(1);
            else showMatch();
        }
        on('Find', 'input', function () { clearTimeout(searchTimer); searchTimer = setTimeout(search, 160); });
        on('Find', 'keydown', function (e) {
            if (e.key === 'Enter') {
                e.preventDefault();
                if (searchTimer) search();
                else goTo(e.shiftKey ? -1 : 1);
            }
            if (e.key === 'Escape') clearSearch();
        });
        on('FindNext', 'click', function () { goTo(1); });
        on('FindPrev', 'click', function () { goTo(-1); });

        var highlight = document.createElement('style');
        document.head.appendChild(highlight);
        function clearHighlight() {
            if (activeCell) activeCell.classList.remove('is-point');
            if (hovered) hovered.classList.remove('is-cross');
            highlight.textContent = '';
            activeCell = activeHead = hovered = null;
            $('CellPath').hidden = true;
        }
        function point(event) {
            var cell = event.target.closest('td.ex-num');
            if (cell === activeCell) return;
            if (!cell || !state.result || state.frozen || el.result.classList.contains('is-stale')) {
                clearHighlight(); return;
            }
            var row = cell.closest('tr');
            if (activeCell) activeCell.classList.remove('is-point');
            if (hovered && hovered !== row) hovered.classList.remove('is-cross');
            activeCell = cell;
            hovered = row;
            cell.classList.add('is-point');
            row.classList.add('is-cross');
            var col = Number(cell.dataset.col), m = Number(cell.dataset.m);
            var selector = '[data-col="' + col + '"][data-m="' + m + '"]';
            if (selector !== activeHead) {
                activeHead = selector;
                highlight.textContent = '#exGridWrap .ex-grid tr > ' + selector + ' { background:var(--ex-cross); }';
            }
            var f = state.result.fields;
            var parts = [row.dataset.keys ? formatPath(JSON.parse(row.dataset.keys), f.rows) : 'Итого'];
            if (f.columns.length) parts.push(col < 0 ? 'Общий итог' : formatPath(state.result.columns[col], f.columns));
            parts.push(f.measures[m].name);
            var text = parts.join('   ·   ') + '   ' + cell.textContent;
            $('CellPath').textContent = text;
            $('CellPath').title = text;
            $('CellPath').hidden = false;
        }
        wrap.addEventListener('pointerover', point);
        wrap.addEventListener('focusin', point);
        wrap.addEventListener('pointerleave', clearHighlight);
        wrap.addEventListener('focusout', clearHighlight);

        // Перетаскивание и стрелки изменяют только ширину подписи в текущем окне.
        function setWidth(handle, width) {
            var next = Math.round(Math.max(110, Math.min(wrap.clientWidth * 0.6, 560, width)));
            wrap.style.setProperty('--ex-label-width', next + 'px');
            handle.setAttribute('aria-valuenow', next);
        }
        wrap.addEventListener('pointerdown', function (e) {
            var handle = e.target.closest('.ex-resize');
            if (!handle || e.button !== 0) return;
            e.preventDefault();
            var width = handle.parentElement.offsetWidth, start = e.clientX;
            handle.setPointerCapture(e.pointerId);
            handle.onpointermove = function (move) { setWidth(handle, width + move.clientX - start); };
            handle.onlostpointercapture = function () { handle.onpointermove = null; };
        });
        wrap.addEventListener('dblclick', function (e) {
            if (e.target.closest('.ex-resize')) wrap.style.removeProperty('--ex-label-width');
        });
        wrap.addEventListener('keydown', function (e) {
            if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
            // Пока фокус в таблице, стрелки прокручивают её или двигают разделитель.
            // Иначе их заберёт общая полоса и сменит период отчёта.
            e.stopPropagation();
            if (!e.target.closest('.ex-resize')) return;
            e.preventDefault();
            setWidth(e.target, e.target.parentElement.offsetWidth + (e.key === 'ArrowLeft' ? -16 : 16));
        });
        document.addEventListener('keydown', function (e) {
            if (e.defaultPrevented || !el.modal.hidden || e.altKey || e.target.closest('input,textarea,select,[contenteditable=true]')) return;
            if ((e.ctrlKey || e.metaKey) && (e.code === 'KeyZ' || e.code === 'KeyY')) {
                e.preventDefault();
                api.step(e.shiftKey || e.code === 'KeyY');
            } else if (e.key === '/' && current() && !$('FindBox').hidden) {
                e.preventDefault();
                $('Find').focus();
                $('Find').select();
            } else if (e.key === 'Escape' && member && el.pop.contains(e.target) && member.anchor.isConnected) {
                member.anchor.focus({ preventScroll: true });
            }
        });

        function levels(fields) {
            depth('Rows', fields.rows, state.rowDepth || (state.defaultOpen ? fields.rows.length : 1), state.expanded);
            depth('Cols', fields.columns, state.columnDepth || fields.columns.length, state.columnExpanded);
        }
        function draw(view, empty) {
            projection = view;
            var result = state.result, fields = result.fields;
            var fresh = previousResult !== result;
            clearHighlight();
            if (fresh) {
                clearSearch();
                previousResult = result;
                if (narrow.matches && !pinnedEditor && !state.pendingZone) showEditor(false);
            } else if (previousSort !== state.sort && $('Find').value) {
                clearTimeout(searchTimer);
                searchTimer = setTimeout(search);
            } else showMatch();
            previousSort = state.sort;
            $('FindBox').hidden = !view || !fields.rows.length;
            $('Filters').hidden = !state.filters.length || !!state.nativeId;
            $('Filters').textContent = 'Фильтры ' + state.filters.length;
            var last = state.filters.slice().reverse().find(function (f) {
                return ['DeletedWithWriteoff', 'OrderDeleted', 'Delivery.IsDelivery'].indexOf(f.field) < 0;
            });
            var clear = $('ActiveFilter');
            clear.hidden = !last || !!state.nativeId;
            if (!clear.hidden) {
                var label = (last.op === 'in' ? 'Только ' : '') + api.filterSummary(last);
                clear.dataset.field = last.field;
                clear.textContent = label + '  ×';
                clear.title = 'Снять фильтр «' + api.fieldName(last.field) + '» · ' + label;
                clear.setAttribute('aria-label', clear.title);
            }
            $('Filters').title = state.filters.map(function (f) { return api.fieldName(f.field) + ' · ' + api.filterSummary(f); }).join('\n');
            $('MetricBar').hidden = $('RowsBox').hidden = $('ColsBox').hidden = true;
            $('Density').hidden = empty;
            wrap.classList.toggle('is-single', !!view && view.measures.length === 1 && !!view.columns.length);
            jumpList(result);
            sortStatus(view, result);
            if (!view) return;
            metrics(fields.measures);
            levels(fields);
        }
        function onWindow() {
            var table = wrap.querySelector('table');
            if (table) table.inert = !!state.frozen || el.result.classList.contains('is-stale') || state.building;
            clearHighlight();
            if (matches.length && previousResult === state.result) showMatch();
        }
        return { open: open, draw: draw, status: status, filterable: filterable,
            selectedOnly: selectedOnly, handleGridClick: handleGridClick, onWindow: onWindow };
    }
    window.ExplorerWorkspace = { create: create };
})();
