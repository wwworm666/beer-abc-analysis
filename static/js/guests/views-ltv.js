/* Вкладка «LTV» (ТЗ §8): LTV на дату конца периода, из чего он состоит (средний чек ×
   чеков на гостя), ряд по шагам выбранного периода с разложением изменения, YTD и LTV по
   точкам. Период — из общей полосы сайта; шаг ряда — data.step (как у «Оттока»). */

Guests.registerView('ltv', function (pane) {
    var G = Guests, S = GSort;

    function fmtRatio(n) {
        if (n === null || n === undefined) return '—';
        return n.toFixed(2).replace('.', ',');
    }
    // Изменение в рублях со знаком: «+614 ₽», «−400 ₽».
    function fmtSigned(n) {
        if (n === null || n === undefined) return '—';
        if (n > 0) return '+' + G.fmtMoney(n);
        if (n < 0) return '−' + G.fmtMoney(-n);
        return G.fmtMoney(0);
    }

    var STEP_NAMES = { day: 'дням', week: 'неделям', month: 'месяцам', year: 'годам' };

    // Подпись строки: неделя и обрезанный границей периода шаг — датами.
    function rowLabel(r, type) {
        return (type === 'week' || r.clipped) ? G.rangeLabel(r.p_start, r.p_end) : G.periodShort(r.p_start, type);
    }

    // Сортировка по клику на заголовок (sort.js): исходно — новые шаги сверху.
    function seriesTable(rows, type) {
        var html = '<div class="gtable-wrap"><table class="gtable" data-sort-id="ltvSeries" ' +
            'data-sort-default="period:desc"><thead><tr>' +
            S.th('На конец', 'date', { col: 'period' }) + S.th('LTV', 'num', { col: 'ltv' }) +
            S.th('Изменение', 'num', { col: 'delta' }) + S.th('от чека', 'num', { col: 'check' }) +
            S.th('от чеков на гостя', 'num', { col: 'freq' }) +
            S.th('Средний чек', 'num', { col: 'avg' }) + S.th('Чеков на гостя', 'num', { col: 'per' }) +
            S.th('Гостей', 'num', { col: 'guests' }) + '</tr></thead><tbody>';
        rows.slice().reverse().forEach(function (r) {
            if (r.state === 'future') return;
            var partial = r.state === 'partial';
            html += '<tr' + (partial ? ' class="row-partial"' : '') + '><td' + S.v(r.p_start) + '>' +
                rowLabel(r, type) +
                (partial ? ' · по ' + G.fmtDate(r.asof).slice(0, 5) : '') + '</td>' +
                '<td class="num"' + S.v(r.ltv) + '><b>' + G.fmtMoney(r.ltv) + '</b></td>' +
                '<td class="num"' + S.v(r.delta) + '>' + fmtSigned(r.delta) + '</td>' +
                '<td class="num"' + S.v(r.check_effect) + '>' + fmtSigned(r.check_effect) + '</td>' +
                '<td class="num"' + S.v(r.frequency_effect) + '>' + fmtSigned(r.frequency_effect) + '</td>' +
                '<td class="num"' + S.v(r.avg_check) + '>' + G.fmtMoney(r.avg_check) + '</td>' +
                '<td class="num"' + S.v(r.checks_per_guest) + '>' + fmtRatio(r.checks_per_guest) + '</td>' +
                '<td class="num"' + S.v(r.guests) + '>' + G.fmtNum(r.guests) + '</td></tr>';
        });
        return html + '</tbody></table></div>';
    }

    return G.api('/api/guests/ltv').then(function (resp) {
        var d = resp.data, meta = resp.meta;
        var type = d.step;
        var life = d.lifetime;
        var series = d.series || [];
        // Посчитано по бару: LTV гостя в этом баре. Сравнение баров между собой
        // (LTV по точке первого заказа) есть только у всей сети — сервер отдаёт
        // пустой by_venue, как профиль баров на «Фасовке» и «Кухне».
        var byBar = !!meta.venue;
        var html = '<div class="metric-grid">' +
            G.metricCard('ltv', 'LTV на ' + G.fmtDate(d.asof), G.fmtMoney(life.avg_ltv),
                G.fmtNum(life.guests) + ' гостей · ' + G.fmtMoney(life.revenue) + ' всего') +
            G.metricCard('ltv_structure', 'Средний чек', G.fmtMoney(life.avg_check),
                'выручка / ' + G.fmtNum(life.checks) + ' чеков') +
            G.metricCard('ltv_structure', 'Чеков на гостя', fmtRatio(life.checks_per_guest),
                'LTV = средний чек × чеков на гостя') +
            G.metricCard('ytd_ltv', 'Выручка на гостя YTD',
                G.fmtMoney(d.ytd.avg_revenue_per_guest),
                G.fmtNum(d.ytd.guests) + ' гостей с визитами YTD') +
            '</div>' +
            G.howBlock(['ltv', 'ltv_structure', 'ytd_ltv'], meta);

        if (series.length) {
            html += '<div class="gcard"><h3>LTV по ' + (STEP_NAMES[type] || STEP_NAMES.month) +
                G.helpIcon('ltv_change') +
                '</h3><div class="chart-box"><canvas id="ltvTrendChart"></canvas></div>' +
                seriesTable(series, type) + G.howBlock(['ltv_change'], meta) + '</div>';
        }

        if (byBar) {
            html += '<div class="note-line">Сравнение баров по LTV — при выборе «Все бары».</div>';
        } else {
            html += '<div class="gcard-grid-2">';
            html += '<div class="gcard"><h3>LTV по точкам' + G.helpIcon('ltv_venue') +
                '</h3><div class="chart-box"><canvas id="ltvVenueChart"></canvas></div>' +
                G.howBlock(['ltv_venue', 'first_store'], meta) + '</div>';
            // Исходно — по выручке точки (её колонки нет), поэтому стрелки сразу нет ни у одной.
            html += '<div class="gcard"><h3>Таблица по точкам</h3><div class="gtable-wrap">' +
                '<table class="gtable" data-sort-id="ltvVenues"><thead><tr>' +
                S.th('Точка', 'text', { col: 'store' }) + S.th('Гостей', 'num', { col: 'guests' }) +
                S.th('LTV', 'num', { col: 'ltv' }) + '</tr></thead><tbody>';
            d.by_venue.forEach(function (v) {
                html += '<tr><td>' + G.esc(v.store_name) + '</td>' +
                    '<td class="num"' + S.v(v.guests) + '>' + G.fmtNum(v.guests) + '</td>' +
                    '<td class="num"' + S.v(v.ltv) + '><b>' + G.fmtMoney(v.ltv) + '</b></td></tr>';
            });
            html += '</tbody></table></div></div></div>';
        }

        html += '<div class="note-line">LTV по когортам — на вкладке «Когорты» → «Доходы».</div>';
        pane.innerHTML = html;

        var pal = GCharts.palette();
        if (series.length) {
            GCharts.line('ltvTrendChart',
                series.map(function (r) { return G.periodShort(r.p_start, type); }),
                [{ label: 'LTV, ₽', data: series.map(function (r) { return r.ltv; }),
                   borderColor: pal.accent, backgroundColor: pal.accent, tension: 0.3,
                   pointRadius: 2 }],
                { beginAtZero: true });
        }
        if (byBar) return;
        GCharts.hbar('ltvVenueChart',
            d.by_venue.map(function (v) { return v.store_name; }),
            [{ label: 'LTV, ₽', data: d.by_venue.map(function (v) { return v.ltv; }),
               backgroundColor: pal.accent, borderRadius: 4 }],
            {});
    });
});
