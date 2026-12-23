/* Вкладка «Рост базы» (ТЗ §1): регистрации, первые заказы, конверсия — приток гостей.
   Баланс базы (новые, вернувшиеся, ушедшие) с 2026-10-27 — на вкладке «Отток» (§17).

   «Регистрации по шагам» (2026-12-15, просьба владельца: «динамику регистраций за выбранный
   период нужной длины по нужному кол-ву баров»): выбранный в полосе период по шагам, столбик
   шага — регистрации по бару первой покупки (/api/guests/registrations). Шаг — по длине
   периода, как у «Оттока», или кнопкой; бары — переключателями над графиком (они же легенда).
   Выбор живёт в pane.dataset и переживает смену периода; переключатель бара не делает запроса:
   ответ один на все бары. */

Guests.registerView('growth', function (pane) {
    var G = Guests;
    var STEP_NAMES = { day: 'дням', week: 'неделям', month: 'месяцам', year: 'годам' };
    var STEP_BUTTONS = { day: 'Дни', week: 'Недели', month: 'Месяцы', year: 'Годы' };
    var STEP_PART = { day: 'неполный день', week: 'неполная неделя', month: 'неполный месяц',
                      year: 'неполный год' };
    // Слои не-баров: ключи — не ключи баров. Цвета — GCharts (проверены рядом с цветами баров).
    var NEVER = '_never';     // не купившие из Orderia: бара у них нет
    var OTHER = '_other';     // склады вне таблицы баров сайта, если их больше одного
    // Таблица под графиком открыта, пока шагов с данными не больше 12 (год по месяцам, квартал
    // по неделям). Длиннее (месяц по дням, годы по месяцам) — свёрнута под строкой с итогом:
    // 30–120 строк удлиняли бы страницу. Открыл или закрыл её владелец — так и остаётся при
    // переключении баров, шага и периода (pane.dataset.regsTable).
    var TABLE_OPEN_ROWS = 12;

    // Шаг, выбранный кнопкой; '' — по длине периода.
    function chosenStep() {
        return pane.dataset.regsStep || '';
    }

    function count(r, key) {
        return (r.by_bar && r.by_bar[key]) || 0;
    }
    // Слои графика: бары сайта (их цвет — как на всём сайте), склады вне таблицы баров
    // (закрытый бар, «Без бара»), затем некупившие — только если срез Orderia покрывает период.
    // Складов вне таблицы больше одного — они одним слоем «Другие склады» (имена — в подсказке):
    // это редкость, а различимых рядом с цветами баров цветов на каждый нет.
    function layers(d) {
        var out = [], extra = [];
        d.bars.forEach(function (b) {
            var color = GCharts.barColor(b.key);
            if (!color) {
                extra.push(b);
                return;
            }
            out.push({ key: b.key, name: b.name, short: b.short, title: b.name, color: color,
                       value: function (r) { return count(r, b.key); } });
        });
        if (extra.length === 1) {
            out.push({ key: extra[0].key, name: extra[0].name, short: extra[0].short,
                       title: extra[0].name, color: GCharts.OTHER_STORES_COLOR,
                       value: function (r) { return count(r, extra[0].key); } });
        } else if (extra.length) {
            out.push({ key: OTHER, name: 'Другие склады', short: 'Другие',
                       title: 'Другие склады: ' + extra.map(function (b) { return b.name; }).join(', '),
                       color: GCharts.OTHER_STORES_COLOR,
                       value: function (r) {
                           return extra.reduce(function (sum, b) { return sum + count(r, b.key); }, 0);
                       } });
        }
        if (d.orderia && d.orderia.covered) {
            out.push({ key: NEVER, name: 'Не купили — бар неизвестен', short: 'Не купили',
                       title: 'Не купили — бар неизвестен', color: GCharts.UNKNOWN_BAR_COLOR,
                       value: function (r) { return r.never || 0; } });
        }
        return out;
    }
    // Выключенные слои. Храним выключенные, а не включённые: бар, появившийся в новом
    // периоде, виден сразу. Выключено всё, что есть (бары сменились), — считаем, что ничего:
    // пустой график ничего не говорит.
    function hiddenKeys(d) {
        var off;
        try {
            off = JSON.parse(pane.dataset.regsHidden || '[]');
        } catch (e) {
            off = [];
        }
        if (!Array.isArray(off)) off = [];
        var keys = layers(d).map(function (l) { return l.key; });
        var effective = keys.filter(function (k) { return off.indexOf(k) >= 0; });
        return effective.length === keys.length ? [] : off;
    }
    function shown(d) {
        var off = hiddenKeys(d);
        return layers(d).filter(function (l) { return off.indexOf(l.key) < 0; });
    }

    function shortLabel(r, type) {
        return G.periodShort(r.p_start, type);
    }
    // Строка таблицы: неделя и обрезанный границей периода шаг — датами.
    function rowLabel(r, type) {
        return (type === 'week' || r.clipped) ? G.rangeLabel(r.p_start, r.p_end) : shortLabel(r, type);
    }

    // Кнопки шага — только те, что дают на периоде от 2 до 120 точек (data.steps_allowed).
    function stepSwitch(d) {
        var allowed = d.steps_allowed || [];
        if (allowed.length < 2) return '';
        return '<div class="sub-switch regs-steps"><span class="sub-label">Шаг:</span>' +
            allowed.map(function (s) {
                return '<button type="button" class="sub-btn' + (s === d.step ? ' active' : '') +
                    '" data-step="' + s + '">' + STEP_BUTTONS[s] + '</button>';
            }).join('') + '</div>';
    }

    // Переключатели слоёв — они же легенда: цвет и имя бара.
    function chips(d) {
        var all = layers(d);
        if (all.length < 2) return '';
        var off = hiddenKeys(d);
        return '<div class="regs-chips" role="group" aria-label="Что показать на графике">' +
            all.map(function (l, i) {
                var on = off.indexOf(l.key) < 0;
                return '<button type="button" class="regs-chip' + (on ? ' active' : '') +
                    '" data-idx="' + i + '" aria-pressed="' + on + '" title="' + G.esc(l.title) + '">' +
                    '<span class="regs-swatch" style="background:' + l.color + '"></span>' +
                    G.esc(l.name) + '</button>';
            }).join('') + '</div>';
    }

    // Под графиком: шаги короче остальных — их столбик ниже не от спада.
    function stepNotes(d) {
        var type = d.step, notes = [];
        var cut = d.series.filter(function (r) { return r.clipped && r.state !== 'future'; });
        if (cut.length) {
            notes.push((STEP_PART[type] || 'неполный шаг').replace(/^./, function (c) {
                return c.toUpperCase();
            }) + ' по краю периода: ' + cut.map(function (r) {
                return G.rangeLabel(r.p_start, r.p_end);
            }).join(', '));
        }
        var partial = d.series.filter(function (r) { return r.state === 'partial'; })[0];
        if (partial) {
            notes.push(rowLabel(partial, type) + ' ещё идёт: данные по ' + G.fmtDate(partial.asof));
        }
        return notes.length ? '<div class="note-line">' + notes.join('. ') + '.</div>' : '';
    }

    // Сколько регистраций в видимых слоях за период (шаги без данных не в счёт).
    function shownTotal(d, on) {
        return d.series.reduce(function (sum, r) {
            if (r.state === 'future') return sum;
            return sum + on.reduce(function (a, l) { return a + l.value(r); }, 0);
        }, 0);
    }
    function tableBox(d, on) {
        var rows = d.series.filter(function (r) { return r.state !== 'future'; }).length;
        var saved = pane.dataset.regsTable;
        var open = saved ? saved === 'open' : rows <= TABLE_OPEN_ROWS;
        return '<details class="regs-table-box"' + (open ? ' open' : '') + '><summary>Числа по ' +
            'шагам · итого ' + G.fmtNum(shownTotal(d, on)) + '</summary>' + table(d, on) + '</details>';
    }

    // Таблица под графиком: те же слои, новые шаги сверху, «Итого» по слоям и по шагу.
    // Сортировка по клику на заголовок (sort.js); «Итого» всегда внизу.
    function table(d, on) {
        var type = d.step;
        var html = '<div class="gtable-wrap"><table class="gtable regs-table" data-sort-id="growthRegs" ' +
            'data-sort-default="period:desc"><thead><tr>' +
            GSort.th('Период', 'date', { col: 'period' }) + on.map(function (l) {
                return GSort.th(l.short, 'num', { col: 'l_' + l.key, title: l.title });
            }).join('') + GSort.th('Итого', 'num', { col: 'total' }) + '</tr></thead><tbody>';
        var sums = on.map(function () { return 0; });
        var total = 0;
        d.series.slice().reverse().forEach(function (r) {
            if (r.state === 'future') return;
            var partial = r.state === 'partial';
            var cells = on.map(function (l, i) {
                var v = l.value(r);
                sums[i] += v;
                return v;
            });
            var rowSum = cells.reduce(function (a, b) { return a + b; }, 0);
            total += rowSum;
            html += '<tr' + (partial || r.clipped ? ' class="row-partial"' : '') + '><td' +
                GSort.v(r.p_start) + '>' +
                rowLabel(r, type) + (partial ? ' · по ' + G.fmtDate(r.asof).slice(0, 5) : '') +
                (r.clipped && !partial ? ' · ' + (STEP_PART[type] || '') : '') + '</td>' +
                cells.map(function (v) {
                    return '<td class="num"' + GSort.v(v) + '>' + G.fmtNum(v) + '</td>';
                }).join('') +
                '<td class="num"' + GSort.v(rowSum) + '><b>' + G.fmtNum(rowSum) + '</b></td></tr>';
        });
        html += '<tr class="row-total"><td>Итого</td>' +
            sums.map(function (v) { return '<td class="num">' + G.fmtNum(v) + '</td>'; }).join('') +
            '<td class="num">' + G.fmtNum(total) + '</td></tr>';
        return html + '</tbody></table></div>';
    }

    // «Как считается» карточки; почему не видно некупивших — первым пунктом (причина живая:
    // срез устарел, период старше данных Orderia, интеграция не настроена).
    function how(d, meta) {
        var block = G.howBlock(['regs_dynamics', 'regs_by_store', 'registrations'], meta);
        if (meta.venue || !d.orderia || d.orderia.covered) return block;
        var why = 'Не купившие на графике не показаны: ' +
            G.orderiaNote(d.orderia.reason, d.orderia.status, d.orderia.snapshot_day) +
            '. Они видны, когда срез Orderia покрывает весь выбранный период.';
        return block.replace('</summary>', '</summary><div class="how-item">' + G.esc(why) + '</div>');
    }

    function regsCard(d, meta) {
        var head = '<div class="gcard" id="regsDyn"><h3>Регистрации по ' +
            (STEP_NAMES[d.step] || STEP_NAMES.month) + G.helpIcon('regs_dynamics') + '</h3>';
        if (!d.available) {
            return head + '<div class="note-line">Нет данных о регистрации: источник считает ' +
                'регистрацией первую покупку.</div>' + how(d, meta) + '</div>';
        }
        if (!d.series.length) {
            return head + '<div class="note-line">Регистраций за период нет.</div>' +
                how(d, meta) + '</div>';
        }
        var cap = 'по бару первой покупки · ' + (d.orderia && d.orderia.covered
            ? 'не купившие — отдельно' : 'только купившие');
        return head + '<div class="note-line">' + cap + '</div>' + stepSwitch(d) + chips(d) +
            '<div class="chart-box tall"><canvas id="regsDynChart"></canvas></div>' +
            stepNotes(d) + tableBox(d, shown(d)) + how(d, meta) + '</div>';
    }

    function drawRegs(d) {
        if (!d.available || !d.series.length) return;
        var type = d.step;
        var labels = d.series.map(function (r) { return shortLabel(r, type); });
        GCharts.bar('regsDynChart', labels, shown(d).map(function (l) {
            return {
                label: l.name,
                data: d.series.map(function (r) { return r.state === 'future' ? null : l.value(r); }),
                backgroundColor: l.color,
                stack: 'regs'
            };
        }), { stacked: true, compactX: true, noLegend: true, stackTotal: true, segmentGaps: true,
            integerY: true });
    }

    function regsError(e) {
        return '<div class="gcard" id="regsDyn"><h3>Регистрации по шагам</h3>' +
            '<div class="pane-error">Ошибка: ' + G.esc(e.message) + '</div></div>';
    }

    // Перерисовка одной карточки: по готовому ответу (переключатели слоёв) или по новому (шаг).
    function mountRegs(d, meta) {
        var card = pane.querySelector('#regsDyn');
        if (!card) return;
        card.outerHTML = regsCard(d, meta);
        drawRegs(d);
        bindRegs(d, meta);
    }

    function bindRegs(d, meta) {
        var card = pane.querySelector('#regsDyn');
        if (!card) return;
        card.querySelectorAll('.regs-steps .sub-btn').forEach(function (b) {
            b.addEventListener('click', function () {
                if (b.dataset.step === d.step) return;
                pane.dataset.regsStep = b.dataset.step;
                loadRegs().then(function (r) { mountRegs(r.data, r.meta); }, function (e) {
                    var c = pane.querySelector('#regsDyn');
                    if (c) c.outerHTML = regsError(e);
                });
            });
        });
        // Выбор владельца — по щелчку (событие toggle приходит и при вставке открытой таблицы).
        var box = card.querySelector('.regs-table-box');
        if (box) {
            box.querySelector('summary').addEventListener('click', function () {
                pane.dataset.regsTable = box.open ? 'closed' : 'open';
            });
        }
        var all = layers(d);
        card.querySelectorAll('.regs-chip').forEach(function (b) {
            b.addEventListener('click', function () {
                var key = all[+b.dataset.idx].key;
                var off = hiddenKeys(d).filter(function (k) { return k !== key; });
                if (hiddenKeys(d).indexOf(key) < 0) {
                    // Последний видимый слой не выключается: пустой график ничего не говорит.
                    if (shown(d).length === 1) return;
                    off.push(key);
                }
                pane.dataset.regsHidden = JSON.stringify(off);
                mountRegs(d, meta);
            });
        });
    }

    // Ряд с выбранным шагом. Выбор держится, пока подходит периоду: шаг, слишком мелкий для
    // нового периода (больше 120 точек), сервер отвергает (400), а слишком крупный даёт одну
    // точку (его нет в steps_allowed). Тогда шаг сбрасывается на «по длине периода» и запрос
    // повторяется.
    function loadRegs() {
        var step = chosenStep();
        if (!step) return G.api('/api/guests/registrations');
        return G.api('/api/guests/registrations', { step: step }).then(function (r) {
            if ((r.data.steps_allowed || []).indexOf(r.data.step) < 0) {
                throw new Error('шаг не подходит периоду');
            }
            return r;
        }).catch(function () {
            pane.dataset.regsStep = '';
            return G.api('/api/guests/registrations');
        });
    }

    return Promise.all([
        G.api('/api/guests/base-growth'),
        // Ошибка ряда не роняет вкладку: карточки остаются, в карточке ряда — текст ошибки.
        loadRegs().catch(function (e) { return { error: e }; })
    ]).then(function (answers) {
        var resp = answers[0], regs = answers[1];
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

        html += G.howBlock(['registrations', 'first_orders', convKey,
                            'avg_days_to_first', 'base_size'], meta);

        // Динамика — сразу под карточками, как графики «Оттока» (владелец 2026-11-01).
        html += regs.error ? regsError(regs.error) : regsCard(regs.data, regs.meta);

        html += '<div class="note-line">Сколько гостей база теряет и сколько возвращается — ' +
            'на вкладке «Отток».</div>';
        pane.innerHTML = html;
        if (!regs.error) {
            drawRegs(regs.data);
            bindRegs(regs.data, regs.meta);
        }
    });
});
