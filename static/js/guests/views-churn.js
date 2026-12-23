/* Вкладка «Отток» (§17): гость жив, пока с последнего визита прошло не больше X дней.
   Отток за период, баланс базы по периодам и кто уходит. Порог X — подпереключатель
   вкладки (pane.dataset, как у «Когорт»); сервер считает все пороги разом и отдаёт один.
   С 2026-10-30 (статья Unisender о churn rate): ущерб от оттока в рублях, «Стали ходить
   реже» (скрытый отток) и подсказка к порогу. Плитки с группами гостей и строки «Кто уходит»
   кликабельны: карточка списка показывает этих гостей поимённо (/api/guests/churn-guests).
   При «Все бары» — «Отток по барам» и «Бары рядом»: тот же маршрут по каждому бару.

   Период и бар — из общей полосы сайта (решение владельца 2026-11-01: «почему я не могу
   посмотреть график в выбранном собой периоде»). Плитки — итог за весь выбранный период,
   графики — он же по шагам (data.step: до 7 дней — дни, до 92 — недели, до 5 лет — месяцы,
   дальше — годы); своих кнопок периода («Графики за») у вкладки нет. Порядок блоков: плитки,
   сразу под ними графики («Отток», «Отток по барам», «Баланс базы»), потом «Бары рядом»,
   «Кто уходит» и список гостей. */

Guests.registerView('churn', function (pane) {
    var G = Guests, S = GSort;
    var DEFAULT_DAYS = 30;              // зеркало CHURN_DEAD_DAYS_DEFAULT (решение владельца)
    var CHOICES = [30, 60, 90, 180];    // зеркало CHURN_DEAD_DAYS_CHOICES; ответ несёт data.choices
    // Строк списка гостей в ответе — самые ценные в группе; видно первые LIST_SHOW, остальные —
    // по кнопке; весь список — CSV.
    var LIST_LIMIT = 50;
    var LIST_SHOW = 10;
    // Шаг ряда (data.step) -> подписи: заголовок графика и неполный крайний шаг в таблице.
    var STEP_NAMES = { day: 'дням', week: 'неделям', month: 'месяцам', year: 'годам' };
    var STEP_PART = { day: 'неполный день', week: 'неполная неделя', month: 'неполный месяц',
                      year: 'неполный год' };
    // «В среднем за месяц» под оттоком — только у ряда по месяцам и от двух полных месяцев.
    var AVG_MIN_STEPS = 2;
    var DEFAULT_GROUP = 'left';
    var OTHER_LIST = 'Другая группа — плитка вверху или строка «Кто уходит».';
    // Колонки списка: заголовок, число ли, ячейка.
    var COLS = {
        favorite_store: ['Любимая точка', false, function (g) { return G.esc(g.favorite_store_name || '—'); }],
        visits_total: ['Визитов за всё время', true, function (g) { return G.fmtNum(g.visits_total); }],
        first_visit: ['Первый визит', false, function (g) { return G.fmtDate(g.first_visit); }],
        last_visit: ['Последний визит', false, function (g) { return G.fmtDate(g.last_visit); }],
        damage_month: ['Ущерб в месяц', true, function (g) { return G.fmtMoney(g.damage_month); }],
        ltv: ['LTV', true, function (g) { return G.fmtMoney(g.ltv); }],
        pause_days: ['Пауза перед возвратом, дней', true, function (g) { return G.fmtNum(g.pause_days); }],
        visits_period: ['Визитов в периоде', true, function (g) { return G.fmtNum(g.visits_period); }],
        revenue_period: ['Выручка в периоде', true, function (g) { return G.fmtMoney(g.revenue_period); }],
        revenue_12m: ['Выручка за 12 мес', true, function (g) { return G.fmtMoney(g.revenue_12m); }],
        visits_change: ['Визитов: было → стало', true, function (g) {
            return G.fmtNum(g.visits_prev) + ' → ' + G.fmtNum(g.visits_recent);
        }]
    };
    // Сортировка списка по клику на заголовок (sort.js, режим data): на странице первые
    // LIST_LIMIT гостей группы, поэтому порядок всей группы задаёт сервер (?sort=&dir=,
    // core/guest_analytics.CHURN_GUEST_SORTS), а страница просит список заново. Колонка ->
    // [тип, ключ сервера, свои подписи направлений]. Телефон — не величина, без сортировки.
    var LIST_SORT = {
        name: ['text', 'name'],
        favorite_store: ['text', 'favorite_store_name'],
        visits_total: ['num', 'visits_total'],
        first_visit: ['date', 'first_visit'],
        last_visit: ['date', 'last_visit'],
        damage_month: ['num', 'damage_month'],
        ltv: ['num', 'ltv'],
        pause_days: ['num', 'pause_days'],
        visits_period: ['num', 'visits_period'],
        revenue_period: ['num', 'revenue_period'],
        revenue_12m: ['num', 'revenue_12m'],
        // «было → стало»: на сколько визитов меньше (visits_prev - visits_recent).
        visits_change: ['num', 'visits_drop', { desc: 'сначала сильнее упали',
                                                asc: 'сначала меньше упали' }]
    };
    // Группы плиток: заголовок списка, порядок, колонки и формулы «Как считается». sort —
    // колонка порядка «самые ценные» (стрелка у неё сразу).
    var GROUPS = {
        left: { title: 'Ушли', order: 'по ущербу в месяц', sort: 'damage_month',
                cols: ['visits_total', 'last_visit', 'damage_month', 'ltv'],
                keys: ['churn_balance', 'churn_damage'] },
        reactivated: { title: 'Вернулись после паузы', order: 'по выручке в периоде',
                sort: 'revenue_period',
                cols: ['pause_days', 'last_visit', 'visits_period', 'revenue_period'],
                keys: ['churn_balance'] },
        'new': { title: 'Новые гости', order: 'по выручке в периоде', sort: 'revenue_period',
                cols: ['first_visit', 'visits_period', 'revenue_period'],
                keys: ['churn_balance'] },
        newbie_no_return: { title: 'Не вернулись после первого визита', order: 'по LTV',
                sort: 'ltv', cols: ['first_visit', 'ltv'], keys: ['churn_newbie'] },
        slowing: { title: 'Стали ходить реже', order: 'по выручке за 12 мес', sort: 'revenue_12m',
                cols: ['visits_change', 'last_visit', 'revenue_12m'], keys: ['churn_slowing'] }
    };
    var LEAVER_NAMES = {
        '1': '1 визит — пришёл и не вернулся',
        '2-3': '2–3 визита',
        '4-8': '4–8 визитов',
        '9+': '9 визитов и больше'
    };

    function currentGroup() {
        var g = pane.dataset.group || DEFAULT_GROUP;
        return GROUPS[g] ? g : DEFAULT_GROUP;
    }

    function currentBucket() {
        return currentGroup() === 'left' ? (pane.dataset.bucket || '') : '';
    }

    // Плитка, по которой открывается список её гостей.
    function pick(group, html) {
        return '<div class="churn-pick' + activeIf(group === currentGroup() && !currentBucket()) +
            '" data-group="' + group + '" role="button" tabindex="0" title="Показать гостей">' +
            html + '</div>';
    }

    function deadDays() {
        var v = parseInt(pane.dataset.deadDays || String(DEFAULT_DAYS), 10);
        return CHOICES.indexOf(v) >= 0 ? v : DEFAULT_DAYS;
    }

    // Подпись точки ряда на оси: «16.03», «мар 26», «2026» (type — шаг ряда, data.step).
    function shortLabel(row, type) {
        return G.periodShort(row.p_start, type);
    }
    // Подпись строки таблицы: неделя и обрезанный границей периода шаг — датами.
    function rowLabel(row, type) {
        return (type === 'week' || row.clipped) ? G.rangeLabel(row.p_start, row.p_end) : shortLabel(row, type);
    }
    // Точка линии оттока: только полный шаг — у неполного (идёт или обрезан границей периода)
    // смертей меньше, и отток занижен.
    function churnPoint(row) {
        return row.state === 'complete' && !row.clipped ? row.churn_pct : null;
    }

    function activeIf(on) {
        return on ? ' active' : '';
    }

    // На телефоне — одна строка: единица «дней» уходит из кнопок в подпись (guests.css, до 480 px).
    function switcher(current, choices) {
        return '<div class="sub-switch"><span class="sub-label">Ушёл, если нет визита' +
            '<span class="sub-unit-l">, дней</span>:</span>' +
            choices.map(function (x) {
                return '<button class="sub-btn' + activeIf(x === current) +
                    '" data-days="' + x + '">' + x + '<span class="sub-unit"> дней</span></button>';
            }).join('') + '</div>';
    }

    // Подпись под графиком: неполные шаги по краям периода на линии оттока не показаны.
    function clippedNote(rows, type) {
        var cut = rows.filter(function (r) { return r.clipped && r.state !== 'future'; });
        if (!cut.length) return '';
        return '<div class="note-line">' + (STEP_PART[type] || 'неполный шаг').replace(/^./, function (c) {
            return c.toUpperCase();
        }) + ' по краю периода (' + cut.map(function (r) { return G.rangeLabel(r.p_start, r.p_end); })
            .join(', ') + ') на линии оттока не показана: её отток не сравним с полным шагом; ' +
            'числа — в таблице «Баланс базы».</div>';
    }

    // Подсказка к порогу: какая доля возвратов за год случилась позже каждого порога —
    // столько «ушедших» этот порог потом увидит в «Вернулись после паузы».
    function thresholdHint(gaps, current, meta) {
        if (!gaps || !gaps.returns) return '';
        var parts = gaps.later_than.map(function (r) {
            var text = r.days + ' дн — ' + G.fmtPct(r.pct);
            return r.days === current ? '<b>' + text + '</b>' : text;
        });
        var days = {};
        gaps.percentiles.forEach(function (p) { days[p.pct] = p.days; });
        var text = 'Возвратов позже порога: ' + parts.join(' · ') +
            '. Половина гостей возвращается за ' + G.fmtNum(days[50]) + ' дн, 9 из 10 — за ' +
            G.fmtNum(days[90]) + ' дн.';
        // На телефоне строка подсказки уходит в «Как считается» первым пунктом (guests.css):
        // на узком экране она занимала четыре строки над плитками.
        return '<div class="note-line churn-hint">' + text + G.helpIcon('churn_threshold') + '</div>' +
            G.howBlock(['churn_threshold'], meta).replace('</summary>',
                '</summary><div class="how-item churn-hint-item">' + text + '</div>');
    }

    // Подпись под графиком: где кончается каждая линия и почему (владелец 2026-10-30: «почему
    // линия обрывается»). Отток рисуется по полным периодам, «Не вернулись» — по созревшим;
    // «Стали ходить реже» — снимок на дату, доходит до конца. Обе линии до конца — подписи нет.
    function lineEndsNote(rows, dataTo, type) {
        var lastChurn = -1, lastNewbie = -1;
        rows.forEach(function (r, i) {
            // Обрезанный последний шаг объясняет clippedNote — здесь он не «обрыв».
            if (churnPoint(r) !== null || (r.clipped && r.state === 'complete')) lastChurn = i;
            if (r.newbie_no_return_pct !== null) lastNewbie = i;
        });
        var end = rows.length - 1;
        function why(r) {
            if (r.state === 'future') return shortLabel(r, type) + ' ещё не начался';
            if (r.state === 'partial') return shortLabel(r, type) + ' не закончен';
            return '';
        }
        function whyNewbie(r) {
            if (r.state !== 'future' && r.new === 0) return 'в ' + shortLabel(r, type) + ' новых не было';
            if (r.state !== 'future' && r.newbie_matures_on && r.newbie_matures_on > dataTo) {
                return shortLabel(r, type) + ' созреет ' + G.fmtDate(r.newbie_matures_on);
            }
            return why(r);
        }
        function part(name, last, reason) {
            return name + ' — ' + (last >= 0 ? shortLabel(rows[last], type) : 'пока ни одного периода') +
                (reason ? ' (' + reason + ')' : '');
        }
        var parts = [];
        if (rows.length && lastChurn < end) parts.push(part('отток', lastChurn, why(rows[lastChurn + 1])));
        if (rows.length && lastNewbie < end) {
            parts.push(part('«Не вернулись»', lastNewbie, whyNewbie(rows[lastNewbie + 1])));
        }
        return parts.length ? '<div class="note-line">Последняя точка: ' + parts.join('; ') + '.</div>' : '';
    }

    function leftCount(row) {
        return row.died + row.new_died;
    }

    // Средний отток за месяц: среднее арифметическое оттока полных месяцев ряда (1 знак) — у
    // длинного периода отток за весь период несравним с привычным месячным. null — ряд не по
    // месяцам или полных месяцев меньше AVG_MIN_STEPS.
    function monthlyAverage(rows, type) {
        if (type !== 'month') return null;
        var vals = rows.map(churnPoint).filter(function (v) { return v !== null; });
        if (vals.length < AVG_MIN_STEPS) return null;
        var sum = vals.reduce(function (a, b) { return a + b; }, 0);
        return Math.round(sum / vals.length * 10) / 10;
    }

    function tiles(d, type) {
        var p = d.period;
        // Прошлый период — той же длины перед выбранным (у недели, месяца, года — прошлый такой же).
        var prev = d.prev && d.prev.state !== 'future' ? d.prev : null;
        var prevName = prev ? G.rangeLabel(prev.p_start, prev.p_end) : '';
        function prevNum(key) {
            return prev ? prevName + ': ' + G.fmtNum(prev[key]) : '';
        }
        var one = d.leavers.buckets.length ? d.leavers.buckets[0].count : 0;
        var avg = monthlyAverage(d.series, type);
        var churnSub = 'ушли ' + G.fmtNum(p.died) + ' из ' + G.fmtNum(p.start_alive) +
            ' живых на начало' +
            (avg !== null ? ' · в среднем за месяц ' + G.fmtPct(avg)
                : (prev ? ' · ' + prevName + ': ' + G.fmtPct(prev.churn_pct) : ''));
        var slowingSub = p.slowing_base
            ? 'из ' + G.fmtNum(p.slowing_base) + ' ходивших раз в месяц и чаще (' +
              G.fmtPct(p.slowing_pct) + ')'
            : 'нет живых, кто ходил раз в месяц и чаще';
        var newbieValue = G.fmtPct(p.newbie_no_return_pct);
        var newbieSub;
        if (p.newbie_no_return_pct !== null) {
            newbieSub = G.fmtNum(p.newbie_no_return) + ' из ' + G.fmtNum(p.new) + ' новых';
        } else if (p.new) {
            newbieSub = 'созреет ' + G.fmtDate(p.newbie_matures_on);
        } else {
            newbieSub = 'новых нет';
        }
        // Два ряда по четыре: сверху потери (качество), снизу приток и база (количество).
        return '<div class="metric-grid metric-grid-4">' +
            G.metricCard('churn_rate', 'Отток за период', G.fmtPct(p.churn_pct), churnSub) +
            pick('left', G.metricCard('churn_balance', 'Ушли', G.fmtNum(leftCount(p)),
                'из них после одного визита: ' + G.fmtNum(one))) +
            pick('left', G.metricCard('churn_damage', 'Ущерб от оттока', G.fmtMoney(p.damage_month),
                'в месяц · в год: ' + G.fmtMoney(p.damage_year))) +
            pick('slowing', G.metricCard('churn_slowing', 'Стали ходить реже', G.fmtNum(p.slowing),
                slowingSub)) +
            pick('new', G.metricCard('churn_balance', 'Новые гости', G.fmtNum(p.new),
                prevNum('new'))) +
            pick('reactivated', G.metricCard('churn_balance', 'Вернулись после паузы',
                G.fmtNum(p.reactivated), prevNum('reactivated'))) +
            G.metricCard('churn_balance', 'Живые на конец', G.fmtNum(p.end_alive),
                'на начало: ' + G.fmtNum(p.start_alive)) +
            (p.newbie_no_return_pct !== null
                ? pick('newbie_no_return', G.metricCard('churn_newbie',
                    'Не вернулись после первого визита', newbieValue, newbieSub))
                : G.metricCard('churn_newbie', 'Не вернулись после первого визита', newbieValue,
                    newbieSub)) +
            '</div>';
    }

    // Сортировка по клику на заголовок (sort.js): исходно — новые шаги сверху.
    function balanceTable(rows, type) {
        var html = '<div class="gtable-wrap"><table class="gtable" data-sort-id="churnBalance" ' +
            'data-sort-default="period:desc"><thead><tr>' +
            S.th('Период', 'date', { col: 'period' }) + S.th('Живые на начало', 'num', { col: 'start' }) +
            S.th('Новые гости', 'num', { col: 'new' }) +
            S.th('Вернулись после паузы', 'num', { col: 'back' }) + S.th('Ушли', 'num', { col: 'left' }) +
            S.th('Живые на конец', 'num', { col: 'end' }) + S.th('Отток', 'num', { col: 'churn' }) +
            S.th('Не вернулись после 1-го визита', 'num', { col: 'newbie' }) + '</tr></thead><tbody>';
        rows.slice().reverse().forEach(function (r) {
            if (r.state === 'future') return;
            var partial = r.state === 'partial';
            html += '<tr' + (partial || r.clipped ? ' class="row-partial"' : '') + '><td' +
                S.v(r.p_start) + '>' +
                rowLabel(r, type) + (partial ? ' · по ' + G.fmtDate(r.asof).slice(0, 5) : '') +
                (r.clipped && !partial ? ' · ' + (STEP_PART[type] || '') : '') +
                '</td>' +
                '<td class="num"' + S.v(r.start_alive) + '>' + G.fmtNum(r.start_alive) + '</td>' +
                '<td class="num delta-up"' + S.v(r.new) + '>+' + G.fmtNum(r.new) + '</td>' +
                '<td class="num"' + S.v(r.reactivated) + '>+' + G.fmtNum(r.reactivated) + '</td>' +
                '<td class="num delta-down"' + S.v(leftCount(r)) + '>-' + G.fmtNum(leftCount(r)) + '</td>' +
                '<td class="num"' + S.v(r.end_alive) + '><b>' + G.fmtNum(r.end_alive) + '</b></td>' +
                '<td class="num"' + S.v(r.churn_pct) + '>' + G.fmtPct(r.churn_pct) + '</td>' +
                '<td class="num"' + S.v(r.newbie_no_return_pct) + '>' +
                G.fmtPct(r.newbie_no_return_pct) + '</td></tr>';
        });
        return html + '</tbody></table></div>';
    }

    function leaversTable(leavers) {
        if (!leavers.total) {
            return '<div class="note-line">За период никто не ушёл.</div>';
        }
        // Группы — по смыслу (1 визит -> 9+): колонка «Визитов» сортирует их по порядку, не по алфавиту.
        var html = '<div class="gtable-wrap"><table class="gtable" data-sort-id="churnLeavers" ' +
            'data-sort-default="bucket:asc"><thead><tr>' +
            S.th('Визитов за всю жизнь', 'ord', { col: 'bucket' }) + S.th('Гостей', 'num', { col: 'count' }) +
            S.th('Доля', 'num', { col: 'share' }) + S.th('Средний LTV', 'num', { col: 'ltv' }) +
            S.th('Ущерб в месяц', 'num', { col: 'damage' }) + '</tr></thead><tbody>';
        leavers.buckets.forEach(function (b, i) {
            var on = currentGroup() === 'left' && currentBucket() === b.segment;
            html += '<tr class="churn-bucket-pick' + activeIf(on) + '" data-bucket="' +
                G.esc(b.segment) + '" tabindex="0" title="Показать гостей">' +
                '<td' + S.v(i) + '>' + G.esc(LEAVER_NAMES[b.segment] || b.segment) + '</td>' +
                '<td class="num"' + S.v(b.count) + '><b>' + G.fmtNum(b.count) + '</b></td>' +
                '<td class="num"' + S.v(b.share_pct) + '>' + G.fmtPct(b.share_pct) + '</td>' +
                '<td class="num"' + S.v(b.avg_ltv) + '>' + G.fmtMoney(b.avg_ltv) + '</td>' +
                '<td class="num"' + S.v(b.damage_month) + '>' + G.fmtMoney(b.damage_month) + '</td></tr>';
        });
        return html + '</tbody></table></div>';
    }

    // Колонки списка группы. По всей сети — любимая точка гостя: какой бар его возвращает.
    // С баром не нужна. venue — бар (meta.venue ответа или бар полосы: полоса берёт только
    // бары сайта, поэтому оба совпадают).
    function listCols(group, venue) {
        var spec = GROUPS[group] || GROUPS[DEFAULT_GROUP];
        return (venue ? [] : ['favorite_store']).concat(spec.cols);
    }
    function listId(group) {
        return 'churnList-' + (GROUPS[group] ? group : DEFAULT_GROUP);
    }
    // Выбор сортировки списка группы, если его колонка в списке есть; иначе — «самые ценные»
    // (сам выбор не стирается: вернётся, когда колонка снова появится).
    function listSort(group, venue) {
        var st = S.get(listId(group));
        if (!st || !LIST_SORT[st.col]) return null;
        return st.col === 'name' || listCols(group, venue).indexOf(st.col) >= 0 ? st : null;
    }
    function sortHints(col) {
        var h = LIST_SORT[col] && LIST_SORT[col][2];
        return h ? h.desc + '|' + h.asc : null;
    }

    function listCard(list, days, meta) {
        var spec = GROUPS[list.group] || GROUPS[DEFAULT_GROUP];
        var cols = listCols(list.group, meta.venue);
        var st = listSort(list.group, meta.venue);
        var expanded = pane.dataset.listall === '1';
        var title = spec.title + (list.bucket ? ' · ' + (LEAVER_NAMES[list.bucket] || list.bucket) : '');
        var html = '<div class="gcard" id="churnList"><h3>' + G.esc(title) +
            (list.total !== null && list.total !== undefined ? ' · ' + G.fmtNum(list.total) : '') +
            G.helpIcon('churn_list') + '</h3>';
        if (!list.mature) {
            html += '<div class="note-line">Список появится ' + G.fmtDate(list.matures_on) +
                ': у последних новичков периода ещё не прошло ' + days + ' дней.</div>';
        } else if (!list.total) {
            html += '<div class="note-line">Таких гостей нет. ' + OTHER_LIST + '</div>';
        } else {
            // Порядок и выгрузка — как сделал сервер (ответ повторяет sort и dir).
            var sorted = list.sort ? Object.keys(LIST_SORT).filter(function (c) {
                return LIST_SORT[c][1] === list.sort;
            })[0] : null;
            var csvUrl = '/api/guests/churn-guests?date_from=' + meta.p_start + '&date_to=' +
                meta.p_end + (meta.venue ? '&store=' + encodeURIComponent(meta.venue) : '') +
                '&group=' + list.group + '&dead_days=' + days +
                (list.bucket ? '&bucket=' + encodeURIComponent(list.bucket) : '') +
                (list.sort ? '&sort=' + list.sort + '&dir=' + list.dir : '') + '&export=csv';
            var more = expanded ? 0 : list.guests.length - LIST_SHOW;
            var orderText = sorted
                ? 'Порядок: «' + (sorted === 'name' ? 'Гость' : COLS[sorted][0]) + '», ' +
                  S.hint(LIST_SORT[sorted][0], list.dir, sortHints(sorted)) + ' — по всей группе'
                : 'Сверху — самые ценные: ' + spec.order;
            html += '<div class="guest-search"><div class="note-line">' + orderText + '; всего ' +
                G.fmtNum(list.total) + ', все с телефонами — в CSV' +
                (sorted ? ' (в том же порядке)' : '') + '. ' + OTHER_LIST + '</div>' +
                '<a class="sync-btn" href="' + csvUrl + '">Скачать CSV</a></div>' +
                '<div class="gtable-wrap"><table class="gtable" data-sort-id="' + listId(list.group) +
                '" data-sort-mode="data" data-sort-default="' + spec.sort + ':desc"><thead><tr>' +
                S.th('Гость', 'text', { col: 'name' }) + '<th>Телефон</th>' +
                cols.map(function (c) {
                    var h = LIST_SORT[c][2];
                    return S.th(COLS[c][0], LIST_SORT[c][0], { col: c, hints: h });
                }).join('') + '</tr></thead><tbody>';
            list.guests.forEach(function (g, i) {
                // Без имени в карте — как в RFM: номер уже стоит в колонке «Телефон».
                html += '<tr' + (i >= LIST_SHOW && !expanded ? ' class="churn-more" hidden' : '') + '><td>' +
                    (G.esc(g.name) || '<span class="dim">без имени</span>') + '</td>' +
                    '<td>' + G.esc(g.phone || '—') + '</td>' +
                    cols.map(function (c) {
                        return '<td' + (COLS[c][1] ? ' class="num"' : '') + '>' + COLS[c][2](g) + '</td>';
                    }).join('') + '</tr>';
            });
            html += '</tbody></table></div>';
            if (more > 0) {
                html += '<button type="button" class="sync-btn churn-more-btn">Показать ещё ' +
                    G.fmtNum(more) + '</button>';
            }
        }
        return html + G.howBlock(['churn_list'].concat(spec.keys), meta) + '</div>';
    }

    function listParams(days) {
        var group = currentGroup();
        var params = { group: group, dead_days: days, limit: LIST_LIMIT };
        if (currentBucket()) params.bucket = currentBucket();
        var st = listSort(group, G.state.bar);
        if (st) {
            params.sort = LIST_SORT[st.col][1];
            params.dir = st.dir;
        }
        return params;
    }

    // Список заново (другая группа или другой порядок), без перерисовки вкладки. Поздний ответ
    // старого запроса не рисуем: быстрые клики по заголовкам — последний выбор.
    var listSeq = 0;
    function reloadList(meta, scroll) {
        var days = deadDays();
        var seq = ++listSeq;
        // Фокус клавиатуры — обратно на кнопку той же колонки: карточка рисуется заново.
        var active = document.activeElement;
        var th = active && active.closest ? active.closest('#churnList th[data-sort-col]') : null;
        var focusCol = th ? th.getAttribute('data-sort-col') : null;
        return G.api('/api/guests/churn-guests', listParams(days)).then(function (resp) {
            if (seq !== listSeq) return;
            var card = pane.querySelector('#churnList');
            if (!card) return;
            card.outerHTML = listCard(resp.data, days, meta);
            bindList(meta);
            var fresh = pane.querySelector('#churnList');
            if (scroll && fresh && fresh.scrollIntoView) fresh.scrollIntoView({ behavior: 'smooth', block: 'start' });
            var btn = focusCol && fresh
                ? fresh.querySelector('th[data-sort-col="' + focusCol + '"] button.gsort') : null;
            if (btn && btn.focus) btn.focus({ preventScroll: true });
        }).catch(function (e) {
            if (seq !== listSeq) return;
            var card = pane.querySelector('#churnList');
            if (card) card.innerHTML = '<div class="pane-error">Ошибка: ' + G.esc(e.message) + '</div>';
        });
    }
    function bindList(meta) {
        bindMore();
        var table = pane.querySelector('#churnList table[data-sort-id]');
        if (!table) return;
        S.bind(table, function () {
            table.classList.add('is-busy');
            reloadList(meta, false);
        });
    }

    // Клик по плитке или строке «Кто уходит»: список этих гостей, без перерисовки вкладки.
    function choose(group, bucket, meta) {
        pane.dataset.group = group;
        pane.dataset.bucket = bucket || '';
        pane.querySelectorAll('.churn-pick').forEach(function (el) {
            el.classList.toggle('active', !bucket && el.dataset.group === group);
        });
        pane.querySelectorAll('.churn-bucket-pick').forEach(function (el) {
            el.classList.toggle('active', !!bucket && el.dataset.bucket === bucket);
        });
        pane.dataset.listall = '';
        return reloadList(meta, true);
    }

    // «Показать ещё»: остальные строки ответа (до LIST_LIMIT) — без нового запроса.
    function bindMore() {
        var btn = pane.querySelector('#churnList .churn-more-btn');
        if (!btn) return;
        btn.addEventListener('click', function () {
            pane.querySelectorAll('#churnList .churn-more').forEach(function (tr) { tr.hidden = false; });
            pane.dataset.listall = '1';   // другой порядок — тоже все строки, до смены группы
            btn.remove();
        });
    }

    function bindPicks(meta) {
        function onActivate(el, fn) {
            el.addEventListener('click', fn);
            el.addEventListener('keydown', function (e) {
                if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); fn(); }
            });
        }
        pane.querySelectorAll('.churn-pick').forEach(function (el) {
            onActivate(el, function () { choose(el.dataset.group, '', meta); });
        });
        pane.querySelectorAll('.churn-bucket-pick').forEach(function (el) {
            onActivate(el, function () { choose('left', el.dataset.bucket, meta); });
        });
    }

    function drawCharts(rows, type) {
        var pal = GCharts.palette();
        var labels = rows.map(function (r) { return shortLabel(r, type); });
        // Неполный период занижает отток (смертей ещё не набралось) — на линии его нет,
        // число неполного периода видно в плитках и таблице с пометкой. «Стали ходить реже» —
        // снимок на дату среза, неполный период его не занижает: точка есть.
        GCharts.line('churnRateChart', labels, [
            { label: 'Отток базы, %',
              data: rows.map(churnPoint),
              borderColor: pal.danger, backgroundColor: pal.danger, tension: 0.3, pointRadius: 2 },
            { label: 'Не вернулись после первого визита, %',
              data: rows.map(function (r) { return r.newbie_no_return_pct; }),
              borderColor: pal.warning, backgroundColor: pal.warning, tension: 0.3, pointRadius: 2 },
            // Прозрачная заливка — в легенде пустой пунктирный квадрат, а не серое пятно;
            // точки линии залиты отдельно (pointBackgroundColor).
            { label: 'Стали ходить реже, %',
              data: rows.map(function (r) { return r.state === 'future' ? null : r.slowing_pct; }),
              borderColor: pal.text, backgroundColor: 'transparent', pointBackgroundColor: pal.text,
              borderDash: [5, 4], tension: 0.3, pointRadius: 2 }
        ], { beginAtZero: true, compactX: true });
        GCharts.bar('churnFlowChart', labels, [
            { label: 'Новые гости', data: rows.map(function (r) { return r.new; }),
              backgroundColor: pal.accent, stack: 'flow' },
            { label: 'Вернулись после паузы', data: rows.map(function (r) { return r.reactivated; }),
              backgroundColor: pal.success, stack: 'flow' },
            { label: 'Ушли',
              data: rows.map(function (r) { return r.state === 'future' ? null : -leftCount(r); }),
              backgroundColor: pal.danger, stack: 'flow' },
            { label: 'Живые на конец', type: 'line',
              data: rows.map(function (r) { return r.end_alive; }),
              borderColor: pal.text, backgroundColor: pal.text, tension: 0.3, pointRadius: 2,
              stack: 'line' }
        ], { stacked: true, compactX: true });
    }

    // «Бары рядом» (только «Все бары»): те же числа, что в плитках, по каждому бару и по сети;
    // под таблицей — столбики «Ушли / Новые / Вернулись» по барам.
    function barsCard(net, perBar, type, meta) {
        // Значение ячейки — для сортировки (sort.js), текст — формат колонки; бар без ответа —
        // прочерки, при сортировке внизу. «Вся сеть» — строка итога, всегда последняя.
        var FMT = [G.fmtPct, G.fmtNum, G.fmtMoney, G.fmtNum, G.fmtNum, G.fmtNum, G.fmtNum, G.fmtPct];
        function row(name, q, total) {
            var vals = q && q.state !== 'future'
                ? [q.churn_pct, leftCount(q), q.damage_month, q.slowing, q.new, q.reactivated,
                   q.end_alive, q.newbie_no_return_pct]
                : [null, null, null, null, null, null, null, null];
            return '<tr' + (total ? ' class="row-total"' : '') + '><td>' + G.esc(name) + '</td>' +
                vals.map(function (x, i) {
                    return '<td class="num"' + S.v(x) + '>' + FMT[i](x) + '</td>';
                }).join('') + '</tr>';
        }
        var html = '<div class="gcard"><h3>Бары рядом · ' + G.rangeLabel(net.period.p_start, net.period.p_end) +
            G.helpIcon('churn_bars') + '</h3><div class="gtable-wrap"><table class="gtable churn-bars-table" ' +
            'data-sort-id="churnBars"><thead><tr>' +
            S.th('Бар', 'text', { col: 'bar' }) + S.th('Отток', 'num', { col: 'churn' }) +
            S.th('Ушли', 'num', { col: 'left' }) + S.th('Ущерб в месяц', 'num', { col: 'damage' }) +
            S.th('Стали ходить реже', 'num', { col: 'slowing' }) + S.th('Новые гости', 'num', { col: 'new' }) +
            S.th('Вернулись после паузы', 'num', { col: 'back' }) +
            S.th('Живые на конец', 'num', { col: 'end' }) +
            S.th('Не вернулись после 1-го визита', 'num', { col: 'newbie' }) + '</tr></thead><tbody>';
        perBar.forEach(function (b) { html += row(b.name, b.data && b.data.period, false); });
        return html + row('Вся сеть', net.period, true) + '</tbody></table></div>' +
            '<div class="note-line">Бары не складываются в сеть: гость нескольких баров считается ' +
            'в каждом.</div>' +
            '<div class="chart-box"><canvas id="churnBarsChart"></canvas></div>' +
            G.howBlock(['churn_bars', 'churn_balance'], meta) + '</div>';
    }

    // «Отток по барам» (только «Все бары»): малый график на бар, одна шкала и одна легенда.
    function barsTrendCard(perBar, meta, endsNote) {
        var html = '<div class="gcard"><h3>Отток по барам' + G.helpIcon('churn_bars') + '</h3>' +
            '<div class="churn-legend">' +
            '<span class="churn-legend-item"><span class="churn-swatch churn-swatch-danger"></span>' +
            'Отток базы, %</span>' +
            '<span class="churn-legend-item"><span class="churn-swatch churn-swatch-warning"></span>' +
            'Не вернулись после первого визита, %</span></div><div class="churn-bars-grid">';
        perBar.forEach(function (b) {
            html += '<div class="churn-bar-cell"><div class="churn-bar-name">' + G.esc(b.name) +
                '</div><div class="chart-box short"><canvas id="churnBarChart-' + b.key +
                '"></canvas></div></div>';
        });
        // Подпись — та же, что под «Отток по периодам»: последний полный день у баров общий с сетью.
        return html + '</div>' + (endsNote || '') +
            G.howBlock(['churn_bars', 'churn_rate', 'churn_newbie', 'churn_range'], meta) + '</div>';
    }

    function drawBarCharts(rows, perBar, type) {
        var pal = GCharts.palette();
        var shown = perBar.filter(function (b) { return b.data && b.data.period; });
        GCharts.bar('churnBarsChart', shown.map(function (b) { return b.name; }), [
            { label: 'Ушли', data: shown.map(function (b) { return leftCount(b.data.period); }),
              backgroundColor: pal.danger },
            { label: 'Новые гости', data: shown.map(function (b) { return b.data.period.new; }),
              backgroundColor: pal.accent },
            { label: 'Вернулись после паузы',
              data: shown.map(function (b) { return b.data.period.reactivated; }),
              backgroundColor: pal.success }
        ], {});
        // Ось X — периоды сети (самый длинный ряд); у бара, открытого позже, начало пустое.
        var labels = rows.map(function (r) { return shortLabel(r, type); });
        var lines = {};
        var top = 0;
        perBar.forEach(function (b) {
            var byStart = {};
            ((b.data && b.data.series) || []).forEach(function (r) { byStart[r.p_start] = r; });
            var churn = rows.map(function (r) {
                var q = byStart[r.p_start];
                return q ? churnPoint(q) : null;
            });
            var newbie = rows.map(function (r) {
                var q = byStart[r.p_start];
                return q ? q.newbie_no_return_pct : null;
            });
            churn.concat(newbie).forEach(function (v) { if (v !== null && v > top) top = v; });
            lines[b.key] = [churn, newbie];
        });
        // Одна шкала на все бары: одинаковая высота линии — одинаковый процент.
        var yMax = Math.max(10, Math.ceil(top / 10) * 10);
        perBar.forEach(function (b) {
            GCharts.line('churnBarChart-' + b.key, labels, [
                { label: 'Отток базы, %', data: lines[b.key][0], borderColor: pal.danger,
                  backgroundColor: pal.danger, tension: 0.3, pointRadius: 1.5 },
                { label: 'Не вернулись после первого визита, %', data: lines[b.key][1],
                  borderColor: pal.warning, backgroundColor: pal.warning, tension: 0.3,
                  pointRadius: 1.5 }
            ], { beginAtZero: true, yMax: yMax, noLegend: true, compactX: true });
        });
    }

    function render() {
        var days = deadDays();
        pane.dataset.listall = '';
        // «Все бары»: тот же отчёт по каждому бару — для «Отток по барам» и «Бары рядом».
        var barList = G.state.bar ? [] : G.bars();
        var calls = [
            G.api('/api/guests/churn', { dead_days: days }),
            G.api('/api/guests/churn-guests', listParams(days))
        ].concat(barList.map(function (b) {
            // Бар без ответа не роняет вкладку: в его строке прочерки.
            return G.api('/api/guests/churn', { dead_days: days, store: b.key })
                .then(function (r) { return r.data; }, function () { return null; });
        }));
        return Promise.all(calls).then(function (answers) {
            var resp = answers[0];
            var list = answers[1].data;
            var d = resp.data, meta = resp.meta;
            var type = d.step;
            var choices = d.choices && d.choices.length ? d.choices : CHOICES;
            var p = d.period;
            var perBar = barList.map(function (b, i) {
                return { key: b.key, name: b.name, data: answers[2 + i] };
            });
            var showBars = !meta.venue && perBar.length > 0 && p && p.state !== 'future';
            var html = switcher(d.dead_days, choices);

            if (!p) {
                html += '<div class="gcard"><div class="note-line">Данных для отчёта нет: ' +
                    'в витрине нет чеков за этот период.</div></div>';
            } else if (p.state === 'future') {
                // Без графиков: у периода без данных считать нечего. Кнопка выбирает в полосе
                // период того же шага, где лежит последний полный день данных.
                html += '<div class="gcard"><div class="note-line">Период начался позже ' +
                    'последнего полного дня данных (' + G.fmtDate(d.data_to) + ') — считать ' +
                    'пока нечего.</div>' + (d.data_to
                        ? '<button type="button" class="sync-btn churn-jump" data-day="' +
                          G.esc(d.data_to) + '">Открыть последний период с данными</button>'
                        : '') + '</div>';
            } else {
                html += thresholdHint(d.return_gaps, d.dead_days, meta);
                html += tiles(d, type);
                if (p.state === 'partial') {
                    html += '<div class="note-line">Период не закончен: данные по ' +
                        G.fmtDate(p.asof) + ' — последний полный день, витрина обновляется ' +
                        'ночью.</div>';
                }
                // Графики — сразу под плитками (владелец 2026-11-01): выбранный период по шагам.
                var endsNote = lineEndsNote(d.series, d.data_to, type);
                html += '<div class="gcard"><h3>Отток по ' + (STEP_NAMES[type] || STEP_NAMES.month) +
                    G.helpIcon('churn_rate') + '</h3><div class="chart-box"><canvas id="churnRateChart">' +
                    '</canvas></div>' + endsNote + clippedNote(d.series, type) +
                    G.howBlock(['churn_alive', 'churn_rate', 'churn_newbie', 'churn_slowing',
                                'churn_range'], meta) + '</div>';
                if (showBars) html += barsTrendCard(perBar, meta, endsNote);
                html += '<div class="gcard"><h3>Баланс базы' + G.helpIcon('churn_balance') +
                    '</h3><div class="chart-box tall"><canvas id="churnFlowChart"></canvas></div>' +
                    balanceTable(d.series, type) +
                    G.howBlock(['churn_balance', 'churn_range'], meta) + '</div>';
                // Потом — бары рядом и люди (кого вернуть).
                if (showBars) {
                    html += barsCard(d, perBar, type, meta);
                } else if (meta.venue) {
                    html += '<div class="note-line">Сравнение баров — при выборе «Все бары».</div>';
                }
                html += '<div class="gcard"><h3>Кто уходит · ' + G.rangeLabel(p.p_start, p.p_end) +
                    G.helpIcon('churn_leavers') + '</h3>' + leaversTable(d.leavers) +
                    G.howBlock(['churn_leavers', 'churn_damage'], meta) + '</div>';
                html += listCard(list, d.dead_days, meta);
            }

            pane.innerHTML = html;
            pane.querySelectorAll('.sub-btn[data-days]').forEach(function (b) {
                b.addEventListener('click', function () {
                    pane.dataset.deadDays = b.dataset.days;
                    render().catch(function (e) {
                        pane.innerHTML = '<div class="pane-error">Ошибка: ' + G.esc(e.message) + '</div>';
                    });
                });
            });
            pane.querySelectorAll('.churn-jump').forEach(function (b) {
                b.addEventListener('click', function () { G.showPeriodOf(b.dataset.day); });
            });
            bindPicks(meta);
            bindList(meta);
            if (p && p.state !== 'future') drawCharts(d.series, type);
            if (showBars) drawBarCharts(d.series, perBar, type);
        });
    }

    return render();
});
