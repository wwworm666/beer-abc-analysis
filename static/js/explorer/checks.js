/* Детализация ячейки отчёта. Используем тот же /report и исходные ограничения.
   Нельзя уточнить все координаты ячейки — не запрашиваем более широкую выборку. */
(function () {
    'use strict';

    function requestFor(result, rowPath, colPath, source, fieldOf, maxFilters) {
        source = Object.assign({}, source);
        delete source.period;
        var filters = source.filters.slice();
        var dates = { date_from: result.meta.date_from, date_to: result.meta.date_to };
        var labels = [];
        function restrict(id, value) {
            var field = fieldOf(id), item;
            if (id === result.meta.date_field) {
                if (!value) throw new Error('В ячейке нет учётного дня.');
                dates.date_from = dates.date_to = String(value).slice(0, 10);
                return;
            }
            if (field && field.filter_op === 'values') {
                item = { field: id, op: 'in', values: [value] };
            } else if (field && value !== null && value !== '' &&
                       (field.filter_op === 'range' || field.filter_op === 'date_range')) {
                item = { field: id, op: field.filter_op, from: value, to: value, include_low: true, include_high: true };
            } else {
                throw new Error('iiko не разрешает точный отбор по полю «' + (field ? field.name : id) + '».');
            }
            var index = filters.findIndex(function (f) { return f.field === id; });
            if (index >= 0) filters[index] = item;
            else filters.push(item);
        }

        function axis(path, ids) {
            path.forEach(function (value, i) {
                restrict(ids[i], value);
                labels.push(window.ExplorerGrid.fmtDimText(value, fieldOf(ids[i])));
            });
        }
        axis(rowPath, source.rows);
        axis(colPath, source.columns);
        if (filters.length > maxFilters) throw new Error('Не хватает места для фильтров ячейки. Уточните раскладку.');
        return { label: labels.join(' · ') || 'Итого', payload: Object.assign({}, source, dates, {
            format: 'flat', rows: [result.meta.date_field, 'Store.Name', 'OrderNum', 'UniqOrderId.Id'],
            columns: [], measures: ['DishDiscountSumInt', 'DishAmountInt'], filters: filters, limit: 5000
        }) };
    }

    function open(result, rowPath, colPath, source, ui) {
        var detail;
        try {
            detail = requestFor(result, rowPath, colPath, source, ui.fieldOf, ui.limits.filters);
        } catch (error) {
            ui.toast(error.message, 6000);
            return;
        }
        var grid = ui.grid, esc = ui.esc;
        var controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
        var modal = ui.openModal('Чеки по ячейке', detail.label,
            '<div class="ex-note" data-info></div><div class="ex-checks" data-results></div>',
            '<button type="button" class="ex-btn" data-back hidden>К чекам</button>' +
            '<span class="ex-grow"></span><button type="button" class="ex-btn" data-close>Закрыть</button>',
            function () { if (controller) controller.abort(); });
        var info = modal.querySelector('[data-info]');
        var area = modal.querySelector('[data-results]');
        var back = modal.querySelector('[data-back]');
        var checks = null, version = 0, scroll = 0;

        function rowButton(title, sum, amount, index) {
            var tag = index === undefined ? 'div' : 'button';
            return '<' + tag + ' class="ex-check-row"' + (tag === 'button' ? ' type="button" data-check="' + index + '"' : '') +
                '><span>' + esc(title) + '</span><span>' + grid.fmtMeasure(amount, 'AMOUNT') + '</span>' +
                '<b>' + grid.fmtMeasure(sum, 'MONEY') + ' ₽</b></' + tag + '>';
        }

        function draw(data, check) {
            var total = data.totals.DishDiscountSumInt;
            info.textContent = (check ? check + '. Позиции в пределах фильтров ячейки. ' :
                'Нажмите на чек, чтобы увидеть его позиции в пределах фильтров ячейки. ') +
                (data.truncated ? 'Первые ' + data.returned + ' из ' + data.row_count + '. ' : '') +
                (data.warnings || []).join(' ');
            area.innerHTML = data.rows.length ? rowButton('Всего', total, data.totals.DishAmountInt) +
                data.rows.map(function (row, index) {
                    if (check) return rowButton(grid.fmtDimText(row[0], data.columns[0]), row[1], row[2]);
                    return rowButton('№ ' + grid.fmtDimText(row[2], data.columns[2]) + ' · ' +
                        grid.fmtDimText(row[0], data.columns[0]) + ' · ' + grid.fmtDimText(row[1], data.columns[1]),
                        row[4], row[5], index);
                }).join('') : '<p class="ex-note">Совпадающих строк нет.</p>';
            area.scrollTop = check ? 0 : scroll;
        }

        function load(payload, check) {
            var current = ++version;
            back.hidden = !check;
            info.textContent = 'Загружаю из iiko…';
            area.innerHTML = '';
            ui.api('POST', '/api/explorer/report', payload, controller && controller.signal).then(function (data) {
                if (version !== current) return;
                if (!check) checks = data;
                draw(data, check);
            }).catch(function (error) {
                if (version === current && error.name !== 'AbortError') info.textContent = error.message;
            });
        }

        back.addEventListener('click', function () {
            version++;
            back.hidden = true;
            draw(checks, null);
        });
        area.addEventListener('click', function (event) {
            var button = event.target.closest('[data-check]');
            if (!button || !checks) return;
            var row = checks.rows[Number(button.dataset.check)];
            if (!row[3]) { info.textContent = 'У заказа нет идентификатора iiko.'; return; }
            var filters = detail.payload.filters.filter(function (f) {
                return f.field !== 'UniqOrderId.Id' && f.field !== 'Store.Name';
            });
            filters.push({ field: 'UniqOrderId.Id', op: 'in', values: [row[3]] });
            filters.push({ field: 'Store.Name', op: 'in', values: [row[1]] });
            if (filters.length > ui.limits.filters) { info.textContent = 'Слишком много фильтров для состава чека.'; return; }
            scroll = area.scrollTop;
            load(Object.assign({}, detail.payload, {
                date_from: row[0], date_to: row[0], filters: filters, rows: ['DishName']
            }), 'Чек № ' + row[2]);
        });
        load(detail.payload, null);
    }

    window.ExplorerChecks = { open: open };
})();
