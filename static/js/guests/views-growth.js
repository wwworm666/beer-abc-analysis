/* Вкладка «Рост базы» (ТЗ §1): регистрации, первые заказы, конверсия — приток гостей.
   Баланс базы (новые, вернувшиеся, ушедшие) с 2026-10-27 — на вкладке «Отток» (§17). */

Guests.registerView('growth', function (pane) {
    var G = Guests;
    return G.api('/api/guests/base-growth').then(function (resp) {
        var growth = resp.data;
        var meta = resp.meta;
        // Период начался позже последнего полного дня данных — вместо нулей подпись и кнопка.
        if (meta.period_state === 'future') {
            pane.innerHTML = G.futureNote(meta);
            G.bindPeriodJumps(pane);
            return;
        }
        var p = growth.period, y = growth.ytd;
        var o = growth.orderia;          // срез Orderia (§15); null — выбран бар
        // Посчитано по бару: подписи говорят, к чему привязаны регистрации и
        // первые заказы — иначе число бара читается как «сетевое».
        var byBar = !!meta.venue;

        // Регистрации и конверсия — те же, что в «Сводке»: срез Orderia покрывает период —
        // знаменатель полный (купившие + не купившие); не покрывает — витрина, где видны
        // только купившие, и конверсия справочная (~100%).
        var regsValue, regsSub, conv, convSub, convKey;
        if (o && o.period.covered) {
            regsValue = G.fmtNum(o.period.registered_total);
            regsSub = 'купили ' + G.fmtNum(o.period.bought) + ' · не купили ' +
                G.fmtNum(o.period.never) + ' · YTD: ' +
                (o.ytd.covered ? G.fmtNum(o.ytd.registered_total) : '—');
            conv = G.fmtPct(o.period.conversion_pct);
            convSub = o.period.registered_total
                ? 'YTD: ' + (o.ytd.covered ? G.fmtPct(o.ytd.conversion_pct) : '—')
                : G.orderiaNote(null);
            convKey = 'never_conversion';
        } else {
            regsValue = G.fmtNum(p.registrations);
            regsSub = (byBar ? 'за баром первой покупки' : 'только купившие') +
                ' · YTD: ' + G.fmtNum(y.registrations);
            if (o && o.period.reason === 'after_snapshot') {
                // Срез Orderia старше периода: справочные ~100% читались бы как настоящая конверсия.
                conv = '—';
                convSub = G.orderiaNote(o.period.reason, o.status, o.snapshot_day);
                convKey = 'never_conversion';
            } else {
                conv = G.fmtPct(p.conversion_pct);
                convSub = p.conversion_pct === null
                    ? (meta.fallback_mode ? 'нет данных о регистрации' : G.orderiaNote(null))
                    : 'справочно · YTD: ' + G.fmtPct(y.conversion_pct);
                convKey = 'conversion';
            }
        }

        var html = '<div class="metric-grid">' +
            G.metricCard('registrations', 'Регистрации за период', regsValue, regsSub) +
            G.metricCard('first_orders', 'Новые гости за период',
                G.fmtNum(p.first_orders),
                (byBar ? 'первый чек в баре · ' : '') + 'YTD: ' + G.fmtNum(y.first_orders)) +
            G.metricCard(convKey, 'Конверсия в заказ', conv, convSub) +
            G.metricCard('avg_days_to_first', 'Дней до первого заказа',
                G.fmtDec1(p.avg_days_to_first_order),
                'YTD: ' + G.fmtDec1(y.avg_days_to_first_order)) +
            G.metricCard('base_size', 'Размер базы', G.fmtNum(growth.lifetime.base_size),
                (byBar ? 'все, у кого был чек в баре' : 'купили хоть раз') + ' — на ' +
                G.fmtDate(meta.asof)) +
            '</div>';

        html += '<div class="note-line">Сколько гостей база теряет и сколько возвращается — ' +
            'на вкладке «Отток».</div>';

        html += G.howBlock(['registrations', 'first_orders', convKey,
                            'avg_days_to_first', 'base_size'], meta);
        pane.innerHTML = html;
    });
});
