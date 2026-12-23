/* Вкладка «Сводка» (ТЗ §14): ключевые показатели базы гостей. */

Guests.registerView('summary', function (pane) {
    var G = Guests, S = GSort;
    return G.api('/api/guests/summary').then(function (resp) {
        var d = resp.data, meta = resp.meta;
        // Период начался позже последнего полного дня данных (например, «Сегодня», выбранное на
        // дашборде): отчёт из одних нулей — вместо него подпись и кнопка, как на «Оттоке».
        if (meta.period_state === 'future') {
            pane.innerHTML = G.futureNote(meta);
            G.bindPeriodJumps(pane);
            return;
        }
        var nv = d.never || {};
        // Посчитано по бару: регистрации закреплены за баром первой покупки,
        // первый заказ — первый чек в этом баре (правило — «Как считается»).
        var byBar = !!meta.venue;

        // Регистрации и конверсия: если срез Orderia покрывает период, знаменатель полный —
        // купившие плюс не купившие. Если нет, остаётся прежняя картина, где источник видит
        // только купивших, и конверсия обречена быть ~100%; почему среза нет — nv.reason.
        var regsValue, regsSub, conv, convSub, convKey, neverValue, neverSub;
        if (nv.available) {
            regsValue = G.fmtNum(nv.registered_total);
            regsSub = 'купили ' + G.fmtNum(nv.bought) + ' · не купили ' + G.fmtNum(nv.never_period);
            conv = G.fmtPct(nv.conversion_pct);
            convSub = nv.registered_total
                ? G.fmtNum(nv.bought) + ' из ' + G.fmtNum(nv.registered_total) + ' зарегистрированных'
                : G.orderiaNote(null);
            convKey = 'never_conversion';
            neverValue = G.fmtNum(nv.never_period);
            neverSub = 'всего в базе ' + G.fmtNum(nv.never_total);
        } else {
            regsValue = G.fmtNum(d.registrations);
            regsSub = (byBar ? 'за баром первой покупки' : 'только купившие') +
                ' · YTD: ' + G.fmtNum(d.registrations_ytd);
            neverValue = '—';
            // Карта без покупок к бару не привязана: Orderia бар не передаёт,
            // а чека, по которому его можно было бы узнать, у неё нет.
            neverSub = G.orderiaNote(nv.reason, nv.source_status, nv.snapshot_day);
            if (nv.reason === 'after_snapshot') {
                // Срез Orderia старше периода: справочные ~100% витрины читались бы как настоящая
                // конверсия (так и было на проде с августа 2026) — прочерк и дата среза.
                conv = '—';
                convSub = neverSub;
                convKey = 'never_conversion';
            } else {
                conv = G.fmtPct(d.conversion_pct);
                convSub = d.conversion_pct === null
                    ? (meta.fallback_mode ? 'нет данных о регистрации' : G.orderiaNote(null))
                    : 'справочно: источник видит только купивших';
                convKey = 'conversion';
            }
        }

        var html = '<div class="metric-grid">' +
            G.metricCard('base_size', 'Размер базы', G.fmtNum(d.base_size),
                'купили хоть раз — на ' + G.fmtDate(meta.asof)) +
            G.metricCard('active_guests', 'Активные', G.fmtNum(d.active_guests),
                'визит за 30 дней на ' + G.fmtDate(meta.asof)) +
            G.metricCard('registrations', 'Новые регистрации', regsValue, regsSub) +
            G.metricCard('first_orders', 'Новые гости', G.fmtNum(d.first_orders),
                (byBar ? 'первый чек в баре · ' : '') + 'YTD: ' + G.fmtNum(d.first_orders_ytd)) +
            G.metricCard('never_buyers', 'Не купили ни разу', neverValue, neverSub) +
            G.metricCard(convKey, 'Конверсия в заказ', conv, convSub) +
            G.metricCard('avg_frequency', 'Средняя частота', G.fmtDec1(d.avg_frequency),
                'визитов на гостя за период') +
            G.metricCard('avg_check', 'Средний чек', G.fmtMoney(d.avg_check),
                'YTD: ' + G.fmtMoney(d.avg_check_ytd)) +
            G.metricCard('ltv', 'Средний LTV', G.fmtMoney(d.avg_ltv),
                'на гостя на ' + G.fmtDate(d.avg_ltv_asof)) +
            G.metricCard('revenue', 'Выручка по картам', G.fmtMoney(d.revenue_period),
                G.fmtNum(d.orders_period) + ' чеков за период') +
            '</div>';
        // Пояснения — у своего блока (правило проекта): карточкам — под сеткой.
        html += G.howBlock(['base_size', 'active_guests', 'registrations', 'first_orders',
                            'never_buyers', convKey, 'avg_frequency', 'avg_check', 'ltv', 'revenue',
                            'visit', 'order', 'coverage'], meta);

        var activityCard = '<div class="gcard"><h3>Активность базы' + G.helpIcon('activity_status') +
                '</h3><div class="chart-box"><canvas id="sumActivityChart"></canvas></div>' +
                G.howBlock(['activity_status'], meta) + '</div>';
        if (byBar) {
            // «Регистраций на точку» — сравнение баров: при выбранном баре его нет,
            // как профиля баров на «Фасовке» и «Кухне».
            html += activityCard;
        } else {
            html += '<div class="gcard-grid-2">' + activityCard;
            // Сортировка по клику на заголовок (sort.js): сервер отдаёт точки по числу регистраций.
            html += '<div class="gcard"><h3>Регистраций на точку' + G.helpIcon('regs_by_store') +
                    '</h3><div class="gtable-wrap"><table class="gtable" data-sort-id="sumRegsByStore" ' +
                    'data-sort-default="count:desc"><thead><tr>' +
                    S.th('Точка', 'text', { col: 'store' }) +
                    S.th('Регистраций за период', 'num', { col: 'count' }) + '</tr></thead><tbody>';
            // Не купившие из Orderia бара не имеют — отдельной строкой, иначе сумма таблицы
            // не сходится с карточкой «Новые регистрации».
            var neverRow = nv.available && nv.never_period ? nv.never_period : 0;
            var rows = d.registrations_by_store;
            if (rows.length === 0 && !neverRow) {
                html += '<tr><td colspan="2" class="dim">Нет регистраций за период</td></tr>';
            }
            var total = 0;
            rows.forEach(function (r) {
                total += r.count;
                html += '<tr><td>' + (r.store_name ? G.esc(r.store_name) : 'Без бара') +
                    '</td><td class="num"' + S.v(r.count) + '>' + G.fmtNum(r.count) + '</td></tr>';
            });
            if (neverRow) {
                total += neverRow;
                // Не бар: при сортировке остаётся внизу, над «Итого».
                html += '<tr data-sort-pin><td class="dim td-wrap">Не купили — бар неизвестен</td>' +
                    '<td class="num">' + G.fmtNum(neverRow) + '</td></tr>';
            }
            if (total) {
                html += '<tr class="row-total"><td>Итого</td><td class="num">' + G.fmtNum(total) +
                    '</td></tr>';
            }
            html += '</tbody></table></div>' + G.howBlock(['regs_by_store'], meta) + '</div></div>';
        }
        pane.innerHTML = html;

        var p = GCharts.palette();
        var segNames = { active: 'Активные (до 30 дн)', sleeping: 'Засыпают (31-90)',
                         at_risk: 'Под угрозой (91-180)', lost: 'Потеряны (181+)' };
        GCharts.doughnut('sumActivityChart',
            d.activity_segments.map(function (s) { return segNames[s.segment] || s.segment; }),
            d.activity_segments.map(function (s) { return s.count; }),
            [p.success, p.warning, p.accent, p.danger]);
    });
});
