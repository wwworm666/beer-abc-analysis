/* Вкладка «Не купившие» (§15): карты Orderia без единого чека.

   Единственная вкладка раздела, где источник — не iiko: OLAP видит гостя только
   с первой покупкой, поэтому слой «карта выдана, покупок нет» приходит из
   внешней системы лояльности. Список сверяется с витриной, ложные срабатывания
   счётчика Orderia показываются отдельно и в выгрузку не попадают. */

Guests.registerView('never', function (pane) {
    var G = Guests, S = GSort;
    return G.api('/api/guests/never').then(function (resp) {
        var d = resp.data;
        var t = d.totals;

        // Источник не настроен или ни разу не отвечал — показываем причину,
        // а не пустые нули: пустой отчёт выглядел бы как «все покупают».
        if (!t.reported && d.source.status !== 'ok') {
            var reason = d.source.status === 'never_run'
                ? 'Интеграция с Orderia не настроена: нет ORDERIA_LOGIN / ORDERIA_PASSWORD в окружении.'
                : 'Последняя попытка обновления не удалась: ' + G.esc(d.source.error || 'причина неизвестна');
            pane.innerHTML = '<div class="gcard"><h3>Зарегистрировались, но не купили' +
                G.helpIcon('never_buyers') + '</h3><div class="note-line">' + reason +
                '</div></div>' + G.howBlock(['never_buyers']);
            return;
        }

        var fetched = d.source.fetched_at
            ? d.source.fetched_at.replace('T', ' ').slice(0, 16) : '—';

        // Данные есть, но последняя попытка обновления не удалась — предупреждаем.
        // Без этого срез выглядел бы свежим, хотя обновления не проходят: срез
        // намеренно НЕ затирается при ошибке источника, и молчать об этом нельзя.
        var staleWarning = d.source.status === 'error'
            ? '<div class="gcard"><div class="note-line">Показан сохранённый срез от ' +
              G.esc(fetched) + '. Последнее обновление не удалось: ' +
              G.esc(d.source.error || 'причина неизвестна') +
              ' Цифры не устареют молча — дата среза выше.</div></div>'
            : '';

        // Выбран бар, а отчёт по всей сети: карта без покупок к бару не привязана
        // (сервер ?store= здесь не читает и отвечает meta.venue = null).
        var scope = G.state.bar && !resp.meta.venue
            ? G.scopeNote('Не купившие — по всей сети: карта без покупок к бару не ' +
                          'привязана (Orderia бар не передаёт).')
            : '';
        var html = scope + staleWarning + '<div class="metric-grid">';
        html += G.metricCard('never_buyers', 'Не купили ни разу', G.fmtNum(t.confirmed),
            'подтверждено витриной');
        html += G.metricCard('never_false_positive', 'Ложных срабатываний',
            G.fmtNum(t.false_positives),
            t.false_positives ? 'за ними ' + G.fmtMoney(t.fp_revenue) + ' выручки' : 'нет');
        html += G.metricCard('never_reach', 'Есть Telegram', G.fmtNum(t.reachable_telegram),
            t.confirmed ? G.fmtPct(100 * t.reachable_telegram / t.confirmed) + ' от подтверждённых' : '—');
        // Конверсия — только там, где срез покрывает период целиком (снизу — месяц самой ранней
        // карты, сверху — последний полный день среза); иначе причина: по устаревшему срезу
        // свежие периоды показывали бы ложные 100%.
        var pr = d.period;
        html += G.metricCard('never_conversion', 'Конверсия за период',
            G.fmtPct(pr.conversion_pct),
            pr.conversion_available
                ? G.fmtNum(pr.bought) + ' из ' + G.fmtNum(pr.registered_total) + ' зарегистрированных'
                : G.orderiaNote(pr.reason, d.source.status, d.source.snapshot_day));
        html += '</div>';

        // --- динамика по месяцу регистрации ---
        html += '<div class="gcard"><h3>Когда зарегистрировались те, кто так и не купил' +
            G.helpIcon('never_buyers') + '</h3>' +
            '<div class="chart-box"><canvas id="neverChart"></canvas></div>' +
            '<div class="note-line">Срез Orderia от ' + G.esc(fetched) +
            (d.source.snapshot_day ? ' (полные дни по ' + G.fmtDate(d.source.snapshot_day) + ')' : '') +
            ' · всего в источнике ' + G.fmtNum(t.reported) + ' карт' +
            (t.junk ? ' · отброшено мусорных записей: ' + G.fmtNum(t.junk) : '') +
            (d.coverage.from ? ' · данные с ' + G.fmtDate(d.coverage.from) : '') +
            '</div></div>';

        // --- ложные срабатывания ---
        // Сервер отдаёт до 20 карт с наибольшей выручкой: сортировка по заголовку (sort.js) — внутри
        // них, номера карт — не величина и не сортируются.
        if (d.false_positives.length) {
            html += '<div class="gcard"><h3>Числятся непокупавшими, но чеки есть' +
                G.helpIcon('never_false_positive') + '</h3>' +
                '<div class="gtable-wrap"><table class="gtable" data-sort-id="neverFalsePositives" ' +
                'data-sort-default="revenue:desc"><thead><tr>' +
                '<th>Карта в Orderia</th>' + S.th('Причина', 'text', { col: 'kind' }) +
                '<th>Карта в iiko</th>' + S.th('Чеков', 'num', { col: 'orders' }) +
                S.th('Выручка', 'num', { col: 'revenue' }) +
                S.th('Последняя покупка', 'date', { col: 'last' }) + '</tr></thead><tbody>';
            d.false_positives.forEach(function (f) {
                var kind = f.kind === 'same_card'
                    ? 'счётчик Orderia не сработал'
                    : 'покупки по другой карте';
                html += '<tr><td>' + G.esc(f.card_number) + '</td>' +
                    '<td class="dim">' + kind + '</td>' +
                    '<td class="dim">' + G.esc(f.iiko_card) + '</td>' +
                    '<td class="num"' + S.v(f.orders) + '>' + G.fmtNum(f.orders) + '</td>' +
                    '<td class="num"' + S.v(f.revenue) + '>' + G.fmtMoney(f.revenue) + '</td>' +
                    '<td' + S.v(f.last_visit_date) + '>' + G.fmtDate(f.last_visit_date) + '</td></tr>';
            });
            html += '</tbody></table></div>' +
                '<div class="note-line">' + (t.false_positives > d.false_positives.length
                    ? 'В таблице — ' + G.fmtNum(d.false_positives.length) + ' с наибольшей выручкой. '
                    : '') + 'Всего ' + G.fmtNum(t.false_positives) +
                ' (тот же номер карты: ' + G.fmtNum(t.fp_same_card) +
                ', другая карта: ' + G.fmtNum(t.fp_other_card) +
                '). Эти карты исключены из счётчика «не купили ни разу» и из выгрузки.</div></div>';
        }

        // --- выгрузка для реактивации ---
        html += '<div class="gcard"><h3>Выгрузка для реактивации</h3>' +
            '<div class="guest-search"><a class="sync-btn" href="/api/guests/never?date_from=' +
            resp.meta.p_start + '&date_to=' + resp.meta.p_end + '&export=csv">Скачать CSV</a></div>' +
            '<div class="note-line">В файл попадут только подтверждённые витриной карты (' +
            G.fmtNum(t.confirmed) + ') — без мусорных записей и без тех, кто на самом деле покупает. ' +
            'Колонки: карта, имя, телефон, Telegram ID, дата регистрации, бонусный баланс.</div></div>';

        html += G.howBlock(['never_buyers', 'never_false_positive', 'never_conversion', 'never_reach']);
        pane.innerHTML = html;

        var pal = GCharts.palette();
        GCharts.bar('neverChart',
            d.by_month.map(function (m) { return G.fmtMonth(m.month); }),
            [{ label: 'Зарегистрировались и не купили',
               data: d.by_month.map(function (m) { return m.count; }),
               backgroundColor: pal.warning, borderRadius: 6 }],
            {});
    });
});
