/* Вкладка «Активность и частота» (ТЗ §3 + §4). */

Guests.registerView('activity', function (pane) {
    var G = Guests, S = GSort;
    return Promise.all([
        G.api('/api/guests/activity'),
        G.api('/api/guests/frequency')
    ]).then(function (results) {
        var act = results[0].data;
        var freq = results[1].data;
        var segNames = { active: 'Активные', sleeping: 'Засыпают', at_risk: 'Под угрозой',
                         lost: 'Потеряны' };
        var segDesc = { active: 'визит за 30 дней', sleeping: '31-90 дней',
                        at_risk: '91-180 дней', lost: 'более 180 дней' };

        var html = '<div class="gcard"><h3>Статусы базы на ' + G.fmtDate(act.asof) +
            G.helpIcon('activity_status') + '</h3><div class="gtable-wrap">' +
            // Сортировка по клику на заголовок (sort.js); «Сегмент» — по смыслу: от активных к
            // потерянным. «Определение» — пояснение сегмента, не сортируется.
            '<table class="gtable" data-sort-id="actStatus" data-sort-default="seg:asc"><thead><tr>' +
            S.th('Сегмент', 'ord', { col: 'seg' }) + '<th>Определение</th>' +
            S.th('Гостей', 'num', { col: 'count' }) + S.th('Доля', 'num', { col: 'share' }) +
            S.th('Прошлый период', 'num', { col: 'prev' }) + S.th('Изменение', 'num', { col: 'delta' }) +
            '</tr></thead><tbody>';
        act.segments.forEach(function (s, i) {
            // Рост хорош только у «Активных»: в остальные статусы попадают те, кто перестал
            // ходить, поэтому их рост красный (раньше «Засыпают +7» горело зелёным).
            var deltaCls = s.delta > 0 ? 'delta-up' : (s.delta < 0 ? 'delta-down' : 'dim');
            if (s.segment !== 'active') {
                deltaCls = s.delta > 0 ? 'delta-down' : (s.delta < 0 ? 'delta-up' : 'dim');
            }
            html += '<tr><td' + S.v(i) + '><span class="gbadge ' + s.segment + '">' +
                segNames[s.segment] + '</span></td>' +
                '<td class="dim">' + segDesc[s.segment] + '</td>' +
                '<td class="num"' + S.v(s.count) + '><b>' + G.fmtNum(s.count) + '</b></td>' +
                '<td class="num"' + S.v(s.share_pct) + '>' + G.fmtPct(s.share_pct) + '</td>' +
                '<td class="num dim"' + S.v(s.prev_count) + '>' + G.fmtNum(s.prev_count) + '</td>' +
                '<td class="num ' + deltaCls + '"' + S.v(s.delta) + '>' + (s.delta > 0 ? '+' : '') +
                G.fmtNum(s.delta) + '</td></tr>';
        });
        html += '</tbody></table></div>' +
            '<div class="note-line">Население: гости с первым заказом не позже даты среза. ' +
            'Сравнение — с тем же расчётом на конец предыдущего периода (' +
            G.fmtDate(act.prev_asof) + ').</div></div>';

        html += '<div class="gcard-grid-2">';
        html += '<div class="gcard"><h3>Частота визитов за период' + G.helpIcon('avg_frequency') +
            '</h3><div class="chart-box"><canvas id="freqChart"></canvas></div>' +
            '<div class="note-line">Гостей с визитами за период: <b>' +
            G.fmtNum(freq.period.guests_with_visits) + '</b> · визитов: <b>' +
            G.fmtNum(freq.period.total_visits) + '</b> · средняя частота: <b>' +
            G.fmtDec1(freq.period.avg_visits_per_guest) + '</b></div></div>';

        // «Сегмент» — по числу визитов (1, 2, 3…), а не по алфавиту.
        html += '<div class="gcard"><h3>Частота YTD</h3><div class="gtable-wrap">' +
            '<table class="gtable" data-sort-id="actFreqYtd" data-sort-default="seg:asc"><thead><tr>' +
            S.th('Сегмент', 'ord', { col: 'seg' }) + S.th('Гостей', 'num', { col: 'count' }) +
            S.th('Доля', 'num', { col: 'share' }) + '</tr></thead><tbody>';
        freq.ytd.segments.forEach(function (s, i) {
            html += '<tr><td' + S.v(i) + '>' + s.segment + ' ' +
                (s.segment === '1' ? 'визит' : 'визитов') + '</td>' +
                '<td class="num"' + S.v(s.count) + '>' + G.fmtNum(s.count) + '</td>' +
                '<td class="num"' + S.v(s.share_pct) + '>' + G.fmtPct(s.share_pct) + '</td></tr>';
        });
        html += '</tbody></table>' +
            '<div class="note-line">С начала года: гостей с визитами <b>' +
            G.fmtNum(freq.ytd.guests_with_visits) + '</b>, средняя частота <b>' +
            G.fmtDec1(freq.ytd.avg_visits_per_guest) + '</b>.</div></div></div>';

        html += G.howBlock(['activity_status', 'visit', 'avg_frequency'], results[0].meta);
        pane.innerHTML = html;

        var pal = GCharts.palette();
        GCharts.bar('freqChart',
            freq.period.segments.map(function (s) { return s.segment + (s.segment === '1' ? ' визит' : ' визитов'); }),
            [{ label: 'Гостей', data: freq.period.segments.map(function (s) { return s.count; }),
               backgroundColor: pal.accent, borderRadius: 6 }],
            {});
    });
});
