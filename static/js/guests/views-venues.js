/* Вкладка «Точки» (ТЗ §11): первая/любимая точка, распределение, миграции.

   Отчёт межбарный, поэтому при выбранном баре он не сужается до чеков бара, а
   показывает ГОСТЕЙ бара и их визиты во все бары (core/guest_analytics.py,
   venues_analytics) — об этом видимая подпись сверху. */

Guests.registerView('venues', function (pane) {
    var G = Guests, S = GSort;
    return G.api('/api/guests/venues').then(function (resp) {
        var d = resp.data;
        var meta = resp.meta;

        var html = meta.venue
            ? G.scopeNote('Гости бара «' + G.esc(meta.venue_name) + '» — все, у кого есть ' +
                          'хоть один чек в нём (' + G.fmtNum(d.guests_total) + '), и их визиты ' +
                          'во все бары сети.')
            : '';
        html += '<div class="gcard-grid-2">';
        html += '<div class="gcard"><h3>Первая точка гостей' + G.helpIcon('first_store') +
            '</h3><div class="chart-box"><canvas id="firstStoreChart"></canvas></div></div>';
        html += '<div class="gcard"><h3>Любимая точка гостей' + G.helpIcon('favorite_store') +
            '</h3><div class="chart-box"><canvas id="favStoreChart"></canvas></div></div>';
        html += '</div>';

        // Сортировка по клику на заголовок (sort.js): исходно — по визитам за период; точки без
        // визитов в периоде («—») — внизу. Матрицу миграций ниже не сортируем: строки и столбцы —
        // одни и те же бары в одном порядке, иначе не читается диагональ.
        html += '<div class="gcard"><h3>Распределение визитов по точкам</h3>' +
            '<div class="gtable-wrap"><table class="gtable" data-sort-id="venuesDist" ' +
            'data-sort-default="visits_p:desc"><thead><tr>' + S.th('Точка', 'text', { col: 'store' }) +
            S.th('Визиты за период', 'num', { col: 'visits_p' }) + S.th('Доля', 'num', { col: 'share_p' }) +
            S.th('Визиты за всю историю', 'num', { col: 'visits_l' }) +
            S.th('Доля', 'num', { col: 'share_l' }) + '</tr></thead><tbody>';
        var lifeByStore = {};
        d.distribution_lifetime.forEach(function (r) { lifeByStore[r.store] = r; });
        var seen = {};
        d.distribution_period.concat(d.distribution_lifetime).forEach(function (r) {
            if (seen[r.store]) return;
            seen[r.store] = true;
            var perRow = null;
            d.distribution_period.forEach(function (x) { if (x.store === r.store) perRow = x; });
            var lifeRow = lifeByStore[r.store];
            html += '<tr><td>' + G.esc(r.store_name) + '</td>' +
                '<td class="num"' + S.v(perRow && perRow.visits) + '>' +
                (perRow ? G.fmtNum(perRow.visits) : '—') + '</td>' +
                '<td class="num"' + S.v(perRow && perRow.share_pct) + '>' +
                (perRow ? G.fmtPct(perRow.share_pct) : '—') + '</td>' +
                '<td class="num"' + S.v(lifeRow && lifeRow.visits) + '>' +
                (lifeRow ? G.fmtNum(lifeRow.visits) : '—') + '</td>' +
                '<td class="num"' + S.v(lifeRow && lifeRow.share_pct) + '>' +
                (lifeRow ? G.fmtPct(lifeRow.share_pct) : '—') + '</td></tr>';
        });
        html += '</tbody></table></div></div>';

        html += '<div class="gcard"><h3>Миграции между точками' + G.helpIcon('migrations') +
            '</h3><div class="note-line" style="margin-bottom:10px">Гостей с визитами в 2+ бара: <b>' +
            G.fmtNum(d.multi_store_guests) + '</b> (' + G.fmtPct(d.multi_store_share_pct) +
            (meta.venue ? ' гостей бара' : ' базы') +
            '). Матрица: строка — первая точка, столбец — любимая.</div>';

        var stores = d.first_store.map(function (r) { return r.store; });
        var names = {};
        d.first_store.forEach(function (r) { names[r.store] = r.store_name; });
        html += '<div class="gtable-wrap"><table class="gtable"><thead><tr><th>Первая \\ Любимая</th>' +
            stores.map(function (s) { return '<th class="num">' + G.esc(names[s] || s) + '</th>'; }).join('') +
            '</tr></thead><tbody>';
        stores.forEach(function (fs) {
            var row = d.migration_matrix[fs] || {};
            var total = 0;
            stores.forEach(function (ts) { total += row[ts] || 0; });
            html += '<tr><td>' + G.esc(names[fs] || fs) + '</td>' +
                stores.map(function (ts) {
                    var n = row[ts] || 0;
                    var alpha = total ? Math.round(n / total * 55) : 0;
                    var diag = fs === ts ? ' dim' : '';
                    return '<td class="num' + diag + '" style="background: color-mix(in srgb, var(--accent) ' +
                        alpha + '%, transparent)">' + G.fmtNum(n) + '</td>';
                }).join('') + '</tr>';
        });
        html += '</tbody></table></div></div>';

        // Не howBlock(keys, meta): правило «только чеки бара» к этому отчёту не
        // относится, у него своё — venue_guests.
        html += G.howBlock((meta.venue ? ['venue_guests'] : []).concat(
            ['first_store', 'favorite_store', 'migrations', 'visit']));
        pane.innerHTML = html;

        var pal = GCharts.palette();
        GCharts.hbar('firstStoreChart',
            d.first_store.map(function (r) { return r.store_name; }),
            [{ label: 'Гостей', data: d.first_store.map(function (r) { return r.guests; }),
               backgroundColor: pal.accent, borderRadius: 4 }], {});
        GCharts.hbar('favStoreChart',
            d.favorite_store.map(function (r) { return r.store_name; }),
            [{ label: 'Гостей', data: d.favorite_store.map(function (r) { return r.guests; }),
               backgroundColor: pal.success, borderRadius: 4 }], {});
    });
});
