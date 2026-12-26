/* Вкладка «Товары»: анализ покупок (§9) и сочетаемость (§10). */

Guests.registerView('products', function (pane) {
    var G = Guests, S = GSort;
    var mode = pane.dataset.pmode || 'top';

    var MODES = [['top', 'Топ за период'], ['first', 'Первые покупки'],
                 ['repeat', 'Повторные'], ['trend', 'Динамика'], ['pairs', 'Сочетаемость']];

    function switcher() {
        return '<div class="sub-switch">' + MODES.map(function (m) {
            return '<button class="sub-btn' + (mode === m[0] ? ' active' : '') +
                '" data-pmode="' + m[0] + '">' + m[1] + '</button>';
        }).join('') + '</div>';
    }
    function bind() {
        pane.querySelectorAll('.sub-btn[data-pmode]').forEach(function (b) {
            b.addEventListener('click', function () {
                pane.dataset.pmode = b.dataset.pmode; render();
            });
        });
    }

    // Таблицы «Топ», «Первые покупки», «Повторные» (sort.js, режим data): страница берёт весь
    // список позиций (limit=all) и сортирует его целиком, на экране — первые PAGE строк и кнопка
    // «Показать все». Иначе клик по «Кол-во» переставлял бы только топ-30 по выручке. «#» — место
    // в текущем порядке. Исходный порядок — как отдаёт сервер (главный показатель режима, равные
    // — по названию), его колонка — в DEFAULT_COL.
    var PAGE = 30;
    var DEFAULT_COL = { top: 'revenue', first: 'guests', repeat: 'revenue' };
    var COLS = {
        dish: { type: 'text', value: function (it) { return it.dish_name; } },
        amount: { type: 'num', value: function (it) { return it.amount; } },
        revenue: { type: 'num', value: function (it) { return it.revenue; } },
        guests: { type: 'num', value: function (it) { return it.guests; } }
    };

    function renderTable(resp, title, helpKey, rankNote) {
        var items = resp.data.items;
        var id = 'prod-' + mode;
        var html = switcher() + '<div class="gcard"><h3>' + title + G.helpIcon(helpKey) +
            '</h3><div class="gtable-wrap"><table class="gtable" id="prodTable" data-sort-id="' + id +
            '" data-sort-mode="data" data-sort-default="' + DEFAULT_COL[mode] + ':desc"><thead><tr>' +
            '<th>#</th>' + S.th('Товар', 'text', { col: 'dish' }) + S.th('Кол-во', 'num', { col: 'amount' }) +
            S.th('Выручка', 'num', { col: 'revenue' }) + S.th('Гостей', 'num', { col: 'guests' }) +
            '</tr></thead><tbody id="prodRows"></tbody></table></div>' +
            '<div class="note-line" id="prodMore"></div>' +
            (rankNote ? '<div class="note-line">' + rankNote + '</div>' : '') + '</div>' +
            G.howBlock([helpKey, 'revenue'], resp.meta);
        pane.innerHTML = html;
        bind();

        var tbody = document.getElementById('prodRows');
        var more = document.getElementById('prodMore');
        if (!tbody || !more) return;
        function draw() {
            var rows = S.sortList(items, S.get(id), COLS);
            var showAll = pane.dataset.prodall === '1';
            var shown = showAll ? rows : rows.slice(0, PAGE);
            tbody.innerHTML = shown.length ? shown.map(function (it, i) {
                return '<tr><td class="dim">' + (i + 1) + '</td>' +
                    '<td>' + G.esc(it.dish_name) + '</td>' +
                    '<td class="num">' + G.fmtNum(it.amount) + '</td>' +
                    '<td class="num">' + G.fmtMoney(it.revenue) + '</td>' +
                    '<td class="num">' + G.fmtNum(it.guests) + '</td></tr>';
            }).join('') : '<tr><td colspan="5" class="dim">Нет данных за период</td></tr>';
            more.innerHTML = !rows.length ? '' : (rows.length > shown.length
                ? 'Показаны первые ' + G.fmtNum(shown.length) + ' из ' + G.fmtNum(rows.length) +
                  ' позиций · <button class="gmore" id="prodShowAll">показать все ' +
                  G.fmtNum(rows.length) + '</button>'
                : 'Позиций: ' + G.fmtNum(rows.length) + '.');
            var all = document.getElementById('prodShowAll');
            if (all) all.addEventListener('click', function () {
                pane.dataset.prodall = '1';
                draw();
            });
        }
        S.bind(document.getElementById('prodTable'), draw);
        draw();
    }

    function render() {
        mode = pane.dataset.pmode || 'top';
        pane.innerHTML = '<div class="pane-loading">Загрузка…</div>';

        if (mode === 'pairs') {
            var scope = pane.dataset.pscope || 'lifetime';
            return G.api('/api/guests/product-pairs', { scope: scope }).then(function (resp) {
                var d = resp.data;
                var html = switcher() +
                    '<div class="gcard"><h3>Сочетаемость товаров' + G.helpIcon('pairs') + '</h3>' +
                    '<div class="sub-switch">' +
                    '<button class="sub-btn' + (scope === 'lifetime' ? ' active' : '') +
                    '" data-pscope="lifetime">За всю историю</button>' +
                    '<button class="sub-btn' + (scope === 'period' ? ' active' : '') +
                    '" data-pscope="period">За период</button></div>' +
                    // 30 пар, чаще всего встречающихся в одном чеке: сортировка по заголовку (sort.js)
                    // — внутри них. По всем парам наверх всплыли бы пары, встреченные один раз, со 100%.
                    '<div class="gtable-wrap"><table class="gtable" data-sort-id="prodPairs" ' +
                    'data-sort-default="checks:desc"><thead><tr>' +
                    S.th('Пара', 'text', { col: 'pair' }) + S.th('Чеков вместе', 'num', { col: 'checks' }) +
                    S.th('Поддержка', 'num', { col: 'support' }) + S.th('A→B', 'num', { col: 'ab' }) +
                    S.th('B→A', 'num', { col: 'ba' }) + '</tr></thead><tbody>';
                if (!d.pairs.length) html += '<tr><td colspan="5" class="dim">Нет данных</td></tr>';
                d.pairs.forEach(function (p) {
                    html += '<tr><td' + S.v(p.dish_a + ' + ' + p.dish_b) + '>' + G.esc(p.dish_a) +
                        ' <span class="dim">+</span> ' + G.esc(p.dish_b) + '</td>' +
                        '<td class="num"' + S.v(p.checks) + '><b>' + G.fmtNum(p.checks) + '</b></td>' +
                        '<td class="num"' + S.v(p.support_pct) + '>' + G.fmtPct(p.support_pct) + '</td>' +
                        '<td class="num"' + S.v(p.confidence_a_to_b_pct) + '>' +
                        G.fmtPct(p.confidence_a_to_b_pct) + '</td>' +
                        '<td class="num"' + S.v(p.confidence_b_to_a_pct) + '>' +
                        G.fmtPct(p.confidence_b_to_a_pct) + '</td></tr>';
                });
                html += '</tbody></table></div>' +
                    (d.pairs.length ? '<div class="note-line">' + G.fmtNum(d.pairs.length) +
                        ' пар, которые чаще всего встречаются в одном чеке; сортировка — внутри них.</div>'
                        : '') +
                    '<div class="note-line">Чеков с 2+ разными позициями: ' +
                    G.fmtNum(d.checks_with_2plus_items) + '. A→B — доля чеков с товаром A, ' +
                    'где есть и B.</div></div>' + G.howBlock(['pairs', 'order'], resp.meta);
                pane.innerHTML = html;
                bind();
                pane.querySelectorAll('.sub-btn[data-pscope]').forEach(function (b) {
                    b.addEventListener('click', function () {
                        pane.dataset.pscope = b.dataset.pscope; render();
                    });
                });
            });
        }

        if (mode === 'trend') {
            return G.api('/api/guests/products', { mode: 'trend' }).then(function (resp) {
                var d = resp.data;
                var html = switcher() +
                    '<div class="gcard"><h3>Динамика популярности (топ-10 за 12 месяцев, шт)</h3>' +
                    '<div class="chart-box tall"><canvas id="trendChart"></canvas></div></div>' +
                    G.howBlock(['revenue'], resp.meta);
                pane.innerHTML = html;
                bind();
                if (!d.series.length) return;
                var pal = GCharts.palette();
                var colors = [pal.accent, pal.success, pal.warning, pal.danger, pal.text,
                              '#7C6BAF', '#4A90A4', '#B0803C', '#8A9A5B', '#A75D67'];
                GCharts.line('trendChart',
                    d.months.map(G.fmtMonth),
                    d.series.map(function (s, i) {
                        return { label: s.dish_name, data: s.points,
                                 borderColor: colors[i % colors.length],
                                 backgroundColor: colors[i % colors.length],
                                 tension: 0.3, pointRadius: 2 };
                    }), {});
            });
        }

        var titles = {
            top: ['Топ товаров за период', 'revenue', ''],
            first: ['Первые покупки новых гостей', 'products_first',
                    'Что берут гости в день своего первого заказа (первый заказ в выбранном периоде).'],
            repeat: ['Повторные покупки', 'products_repeat',
                     'Позиции чеков после дня первого заказа гостя, внутри периода.']
        };
        var t = titles[mode];
        return G.api('/api/guests/products', { mode: mode, limit: 'all' }).then(function (resp) {
            renderTable(resp, t[0], t[1], t[2]);
        });
    }

    return render();
});
