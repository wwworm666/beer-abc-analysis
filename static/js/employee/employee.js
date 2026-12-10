/**
 * «Дашборд сотрудника» (/employee) — вид с 2026-12-10, как у /draft и /me.
 *
 * Бар и период — полоса «Бар и период» (window.KStrip, общий выбор сайта: выбрал на любой
 * странице — тот же здесь). Своих календарей и списка баров у страницы нет. Сотрудник —
 * единственный выбор страницы; он же в адресе (?employee=), чтобы перезагрузка и ссылка
 * открывали тот же анализ. Считается сразу, без кнопок (ответ владельца Р5): серия
 * изменений — один запрос после паузы, устаревший ответ отбрасывается
 * (static/js/shared/strip_runner.js).
 *
 * Вкладки (с 2026-12-10 (3) страница открывается на «Сравнении», выбраны все):
 *   «Сравнение» — /api/employee-compare: люди строками, показатели колонками, сортировка
 *     кликом по заголовку (как бармены на «Розливе»), по умолчанию — по KPI; клик по
 *     строке открывает этого человека во вкладке «Сотрудник»;
 *   «Сотрудник» — /api/employee-analytics: KPI, продажи, доли, план, смены, чеки, топ.
 * KPI — процент выполнения как множитель ЗП, всегда по всей сети (бар полосы на него не
 * влияет), тот же расчёт, что на «Расчёт ЗП» (routes/employee.py, _kpi_by_employee).
 * Пояснения расчётов свёрнуты в «Как считается» у своего блока (CLAUDE.md, п. 1).
 * Имена и названия из iiko — только через esc(). Без эмодзи. Формулы — docs/employee.md.
 */
(function () {
    'use strict';

    const K = window.KPeriod;
    const strip = window.KStrip || null;
    const ALL_BARS = (strip && strip.config && strip.config.allLabel) || 'Все бары';

    let employeesList = [];
    let currentParams = null;           // тело последнего анализа — для скидок по чекам
    let currentData = null;
    const selectedEmployees = new Set();
    let compareNames = [];              // имена в чипах сравнения (индекс — data-idx)
    // Ссылка с ?employee= открывает этого человека; без неё — сравнение всех.
    const urlEmployee = new URLSearchParams(window.location.search).get('employee') || '';
    let activeTab = urlEmployee ? 'analysis' : 'compare';
    // «Выбраны все»: пока человек сам не снял или не добавил кого-то, сравниваются все из
    // списка за бар и период — и при смене периода тоже все из нового списка.
    let compareAll = true;
    let cmpSort = { key: 'kpi', dir: -1 };
    let lastCompare = null;             // {data, sc} — перерисовать таблицу при сортировке
    // Бар или период сменились, пока вкладка была скрыта: досчитать при открытии вкладки,
    // а не гонять iiko за невидимый расчёт.
    let analysisDirty = false;
    let compareDirty = false;
    let drawerReturnFocus = null;

    // ===================== ФОРМАТ =====================

    function $(id) { return document.getElementById(id); }

    function esc(s) {
        if (s === undefined || s === null) return '';
        return String(s).replace(/[&<>"']/g, ch => ({
            '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
        }[ch]));
    }

    const NF0 = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 0 });
    const NF1 = new Intl.NumberFormat('ru-RU', { minimumFractionDigits: 1, maximumFractionDigits: 1 });
    const NBSP = ' ';

    function n0(v) { return NF0.format(Number(v) || 0); }
    function rub(v) { return n0(v) + NBSP + '₽'; }
    function pct(v) { return NF1.format(Number(v) || 0) + '%'; }
    function pct0(v) { return n0(v) + '%'; }
    function hrs(v) { return NF1.format(Number(v) || 0) + NBSP + 'ч'; }
    // 2026-12-01 -> 01.12.26; иное — как есть
    function shortDate(s) {
        const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(s || ''));
        return m ? m[3] + '.' + m[2] + '.' + m[1].slice(2) : String(s || '');
    }

    // 1 смена, 2 смены, 5 смен
    function plural(n, one, few, many) {
        const a = Math.abs(n) % 100, b = a % 10;
        if (a > 10 && a < 20) return many;
        if (b === 1) return one;
        if (b >= 2 && b <= 4) return few;
        return many;
    }
    function count(n, one, few, many) { return n0(n) + NBSP + plural(Number(n) || 0, one, few, many); }

    // ===================== БАР И ПЕРИОД =====================

    // Текущий выбор полосы: даты (включительно), подписи и имя бара для iiko.
    // Бар в API — имя склада iiko из таблицы баров (KStrip.barInfo), вся сеть — null.
    function scope() {
        const s = strip ? strip.get() : { bar: '', period: K.currentPeriod('week') };
        const info = s.bar && strip ? strip.barInfo(s.bar) : null;
        return {
            from: s.period.start,
            to: s.period.end,
            title: K.periodTitle(s.period),
            iikoBar: info ? info.iiko_name : null,
            barName: info ? info.name : ALL_BARS
        };
    }

    // Период строчными для фраз «за октябрь 2026»; у недели и своего периода — как есть.
    function periodPhrase(sc) {
        return sc.title.charAt(0).toLowerCase() + sc.title.slice(1);
    }

    function selectedEmployee() {
        return $('employee-select').value || '';
    }

    async function fetchJson(url, options) {
        const response = await fetch(url, options);
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(data.error || ('Ошибка ' + response.status));
        return data;
    }

    function postJson(url, body, signal) {
        return fetchJson(url, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body),
            signal: signal
        });
    }

    // ===================== СОСТОЯНИЯ =====================

    // kind: '' — подсказка или пусто, 'busy' — считается, 'err' — ошибка.
    function showMsg(el, html, kind) {
        el.className = 'em-msg' + (kind === 'busy' ? ' is-busy' : kind === 'err' ? ' err' : '');
        el.innerHTML = html;
        el.hidden = false;
    }
    function hideMsg(el) { el.hidden = true; }

    // Что не посчиталось — списком над результатом (вместо молчаливого нуля).
    function showWarn(el, list) {
        const items = (list || []).filter(Boolean);
        if (!items.length) { el.hidden = true; el.innerHTML = ''; return; }
        el.innerHTML = '<span class="em-warn-t">Посчитано не всё</span><ul>'
            + items.map(t => '<li>' + esc(t) + '</li>').join('') + '</ul>';
        el.hidden = false;
    }

    // ===================== ВКЛАДКИ =====================

    // keepUrl — открытие страницы: адрес уже такой, какой нужен (?employee= ещё не в списке).
    function switchTab(tab, keepUrl) {
        activeTab = tab;
        document.querySelectorAll('#emTabs .av-tab').forEach(btn => {
            const on = btn.dataset.tab === tab;
            btn.setAttribute('aria-selected', on ? 'true' : 'false');
            btn.tabIndex = on ? 0 : -1;
        });
        $('emPanelOne').hidden = tab !== 'analysis';
        $('emPanelCmp').hidden = tab !== 'compare';
        // Человек в адресе — только на его вкладке: перезагрузка открывает то же, что видно.
        if (!keepUrl) K.writeUrl({ employee: tab === 'analysis' ? (selectedEmployee() || null) : null });
        if (tab === 'analysis' && analysisDirty) requestAnalysis();
        if (tab === 'compare' && compareDirty) requestComparison();
    }

    function wireTabs() {
        const tabs = Array.from(document.querySelectorAll('#emTabs .av-tab'));
        tabs.forEach((btn, i) => {
            btn.tabIndex = btn.getAttribute('aria-selected') === 'true' ? 0 : -1;
            btn.addEventListener('click', () => switchTab(btn.dataset.tab));
            btn.addEventListener('keydown', ev => {
                if (ev.key !== 'ArrowRight' && ev.key !== 'ArrowLeft') return;
                const next = tabs[(i + (ev.key === 'ArrowRight' ? 1 : tabs.length - 1)) % tabs.length];
                next.focus();
                switchTab(next.dataset.tab);
            });
        });
    }

    // ===================== СПИСОК СОТРУДНИКОВ =====================
    // Кто продавал разливное за период и бар полосы (/api/employees?date_from&date_to&bar).
    const listRunner = KStripRunner.create({
        run: (signal) => {
            const sc = scope();
            const q = new URLSearchParams({ date_from: sc.from, date_to: sc.to });
            if (sc.iikoBar) q.set('bar', sc.iikoBar);
            return fetchJson('/api/employees?' + q.toString(), { signal: signal })
                .then(data => ({ data: data, sc: sc }));
        },
        onStart: () => {
            setListCaption('загружаю список за ' + periodPhrase(scope()) + '…');
        },
        onDone: (res) => {
            employeesList = (res.data && res.data.employees) || [];
            renderEmployeeSelect();
            renderEmployeeChips();
            // «Выбраны все» — сравнение по новому списку, сразу (первое открытие и смена периода)
            if (compareAll) requestComparison(true);
            const where = res.sc.iikoBar ? res.sc.barName : 'все бары';
            setListCaption(employeesList.length
                ? 'в списке ' + employeesList.length + ' — кто продавал разливное: '
                    + periodPhrase(res.sc) + ', ' + where
                : 'продаж разливного нет: ' + periodPhrase(res.sc) + ', ' + where);
        },
        onError: (error) => {
            console.error('Error loading employees:', error);
            employeesList = [];
            renderEmployeeSelect('Ошибка загрузки списка');
            renderEmployeeChips();
            if (compareAll) requestComparison();
            setListCaption('список не загрузился: ' + error.message);
        }
    });

    function setListCaption(text) {
        $('employees-caption').textContent = text || '';
    }

    function addOption(select, value, text) {
        const option = document.createElement('option');
        option.value = value;
        option.textContent = text;
        select.appendChild(option);
    }

    // Выбранный сотрудник остаётся выбранным, даже если в новом периоде его нет в списке:
    // список — кто продавал разливное, а у человека могли быть только фасовка и кухня.
    function renderEmployeeSelect(errorText) {
        const select = $('employee-select');
        const current = select.value || urlEmployee || '';
        select.innerHTML = '';
        addOption(select, '', errorText || (employeesList.length ? 'Выберите сотрудника' : 'Нет сотрудников за период'));
        employeesList.forEach(n => addOption(select, n, n));
        if (current && employeesList.indexOf(current) === -1) {
            addOption(select, current, current + ' — нет в списке за период');
        }
        select.value = current;
    }

    // ===================== АНАЛИЗ =====================
    // Считается сразу при выборе сотрудника и при любой смене бара или периода (ответ
    // владельца Р5): серия изменений — один запрос после паузы, пока считается — видно что.
    const analysisRunner = KStripRunner.create({
        run: (signal) => {
            const sc = scope();
            const body = {
                employee_name: selectedEmployee(),
                bar: sc.iikoBar,
                date_from: sc.from,
                date_to: sc.to
            };
            return postJson('/api/employee-analytics', body, signal)
                .then(data => ({ data: data, body: body, sc: sc }));
        },
        onStart: () => {
            const sc = scope();
            $('results').hidden = true;
            $('emWarn').hidden = true;
            showMsg($('emMsg'), 'Считаю показатели: <b>' + esc(selectedEmployee()) + '</b>, '
                + esc(periodPhrase(sc)) + '…<span class="em-msg-s">' + esc(sc.barName)
                + ' — живой запрос в iiko, обычно несколько секунд</span>', 'busy');
        },
        onDone: (res) => {
            currentData = res.data;
            currentParams = res.body;
            renderAnalysis(res.data, res.sc);
        },
        onError: (error) => {
            console.error('Error:', error);
            showMsg($('emMsg'), 'Не посчиталось: ' + esc(error.message), 'err');
        }
    });

    function requestAnalysis(immediate) {
        if (!selectedEmployee()) {
            analysisRunner.cancel();
            $('results').hidden = true;
            $('emWarn').hidden = true;
            showMsg($('emMsg'), 'Выберите сотрудника — показатели за бар и период из полосы сверху посчитаются сразу', '');
            analysisDirty = false;
            return;
        }
        if (activeTab !== 'analysis') {
            analysisDirty = true;
            return;
        }
        analysisDirty = false;
        if (immediate) analysisRunner.now(); else analysisRunner.schedule();
    }

    // Части продаж: розлив, фасовка, кухня, прочее (core/employee_analysis.py).
    function categoryParts(d) {
        return [
            { label: 'Розлив', cls: 'em-c-draft', rev: d.draft_revenue, share: d.draft_share },
            { label: 'Фасовка', cls: 'em-c-bottles', rev: d.bottles_revenue, share: d.bottles_share },
            { label: 'Кухня', cls: 'em-c-kitchen', rev: d.kitchen_revenue, share: d.kitchen_share },
            { label: 'Прочее', cls: 'em-c-other', rev: d.other_revenue, share: d.other_share }
        ].map(p => ({ ...p, rev: Number(p.rev) || 0, share: Number(p.share) || 0 }));
    }

    function kvRow(label, value, sub, valueCls, extra) {
        return '<div class="av-kv-r"><span class="av-kv-l">' + label + '</span>'
            + '<span class="av-kv-v' + (valueCls ? ' ' + valueCls : '') + '">' + value + '</span>'
            + (extra || '')
            + (sub ? '<span class="av-kv-s">' + sub + '</span>' : '') + '</div>';
    }

    // Шкала «% плана»: заливка, черта на 100%. Шкала до 120% или до факта, если он больше.
    function planMeter(percent) {
        const v = Math.max(0, Number(percent) || 0);
        const max = Math.max(120, v);
        const cls = v >= 100 ? 'em-meter-ok' : v >= 80 ? 'em-meter-under' : 'em-meter-low';
        return '<span class="av-meter"><i class="' + cls + '" style="width:' + (v / max * 100).toFixed(1)
            + '%"></i><b style="left:' + (100 / max * 100).toFixed(1) + '%"></b></span>';
    }

    // ===================== KPI =====================
    // Процент выполнения = множитель ЗП x 100: мин = 0 %, цель = 100 %, потолок 200 %.
    const KPI_STATUS = {
        no_shifts: 'кассовых смен за период нет — KPI не считается',
        no_target_shifts: 'смены только на точках без KPI-целей',
        no_targets: 'KPI-цели на этот месяц не заданы',
        error: 'iiko не ответил — KPI не посчитан'
    };

    function kpiPercent(e) {
        const k = e && e.kpi;
        return k && k.status === 'ok' && k.percent !== null && k.percent !== undefined ? Number(k.percent) : null;
    }

    function kpiReason(e) {
        if (!e.kpi) return e.employee_found === false ? 'нет в списке сотрудников iiko' : 'KPI не считался';
        return KPI_STATUS[e.kpi.status] || 'KPI не посчитан';
    }

    // Цвет KPI: цель выполнена (100 % и выше) — зелёный, между минимумом и целью — жёлтый,
    // минимум не достигнут (0 %) — красный.
    function kpiClass(v) {
        return v >= 100 ? 'em-meter-ok' : v > 0 ? 'em-meter-under' : 'em-meter-low';
    }

    // Шкала 0–200 % с чертой на 100 % (цель); выше 200 % множитель не растёт.
    function kpiMeter(percent) {
        const v = Math.min(200, Math.max(0, Number(percent) || 0));
        return '<span class="av-meter"><i class="' + kpiClass(v) + '" style="width:' + (v / 2).toFixed(1)
            + '%"></i><b style="left:50%"></b></span>';
    }

    function kpiNum(v, dec) {
        return new Intl.NumberFormat('ru-RU', { maximumFractionDigits: Math.max(0, dec || 0) }).format(Number(v) || 0);
    }

    // «60%», «2 650 ₽», «8 шт» — единица метрики; у штучных KPI — за смены человека.
    function kpiValue(v, dec, unit) {
        if (!unit) return kpiNum(v, dec);
        return kpiNum(v, dec) + (unit === '%' ? '' : NBSP) + unit;
    }

    function kpiSub(r) {
        if (r.no_dishes) return 'блюда для показателя не выбраны — 0%';
        if (r.no_targets) return 'на точках его смен цели нет — 0%';
        if (r.per_shift) {
            const unit = String(r.unit || '').replace('/смену', '');
            const dec = r.period_decimals || 0;
            return 'факт ' + kpiValue(r.fact_raw, dec, unit) + ' · цель ' + kpiValue(r.target_period, dec, unit)
                + ' · мин ' + kpiValue(r.min_period, dec, unit) + ' за '
                + count(r.shifts_divisor || 0, 'смену', 'смены', 'смен');
        }
        const dec = r.decimals == null ? 1 : r.decimals;
        return 'факт ' + kpiValue(r.fact, dec, r.unit) + ' · цель ' + kpiValue(r.target, dec, r.unit)
            + ' · мин ' + kpiValue(r.min, dec, r.unit);
    }

    function kpiKeys(kpis) {
        return Object.keys(kpis || {}).sort((a, b) =>
            (parseInt(a.replace(/\D/g, ''), 10) || 0) - (parseInt(b.replace(/\D/g, ''), 10) || 0));
    }

    function kpiRow(d) {
        const v = kpiPercent(d);
        if (v === null) return kvRow('KPI', '—', kpiReason(d), 'em-kv-v-dim');
        return kvRow('KPI', pct(v), 'выполнение по всей сети, как на «Расчёт ЗП»', '', kpiMeter(v));
    }

    // Карточка KPI: по каждому показателю — множитель в процентах и факт против цели.
    // Чек премии и линейки (общий блок «Расчёта ЗП») — в «Как считается».
    function kpiCard(d) {
        const k = d.kpi;
        const months = ((k && k.months) || []).filter(m => m.status === 'ok' && m.result);
        if (!months.length) return '';
        const several = months.length > 1;
        const blocks = months.map(m => {
            const r = m.result;
            const rows = kpiKeys(r.kpis).map(key => {
                const row = r.kpis[key];
                const v = (Number(row.capped_ratio) || 0) * 100;
                return '<div class="av-li"><span class="av-li-n"><span class="av-li-t">' + esc(row.name) + '</span>'
                    + '<span class="av-li-s">' + esc(kpiSub(row)) + '</span></span>'
                    + '<span class="av-bar em-tickbar"><i class="' + kpiClass(v) + '" style="width:'
                    + (Math.min(200, v) / 2).toFixed(1) + '%"></i><b></b></span>'
                    + '<span class="av-li-v em-w64">' + pct(v) + '</span></div>';
            }).join('');
            const head = several
                ? '<div class="em-sub"><span class="em-sub-t">' + esc(monthLabel(d, m.month)) + '</span>'
                    + '<span class="em-sub-line"></span><span class="em-sub-s">' + pct(m.percent) + ' · '
                    + count(m.total_shifts, 'смена', 'смены', 'смен') + '</span></div>'
                : '';
            return head + '<div class="av-list">' + rows + '</div>';
        });
        const kbHosts = months.map((m, mi) => '<div class="em-kb" data-kb="' + mi + '"></div>').join('');
        return '<article class="av-card">'
            + '<div class="av-card-h"><h3 class="av-card-t">KPI</h3><span class="av-card-s">'
            + pct(k.percent) + ' выполнения · по всей сети</span></div>'
            + blocks.join('')
            + '<details class="av-how"><summary>Как считается</summary><div class="av-how-in">'
            + '<p>Выполнение показателя — его множитель премии на «Расчёт ЗП» в процентах: '
            + '(факт − минимум) / (цель − минимум). Минимум — 0%, цель — 100%, больше 200% не засчитывается. '
            + 'Итог — среднее по всем показателям месяца; показатель без цели на точках его смен — 0%.</p>'
            + '<p>KPI всегда по всей сети: бар в полосе на него не влияет. Цели взвешены по его сменам на '
            + 'точках, продажи — со всех баров. Штучные показатели (карты, отзывы, отмены) — на кассовую '
            + 'смену: факт / смены против цели за смену; на экране — в штуках за его смены.</p>'
            + '<p>Цели месячные: период на стыке месяцев считается по каждому месяцу со своими целями, '
            + 'итог — среднее, взвешенное по сменам на точках с целями. Премия ниже — по формуле ЗП за '
            + 'выбранные дни; за неполный месяц она меньше месячной.</p>'
            + kbHosts
            + '</div></details>'
            + '</article>';
    }

    function monthLabel(d, month) {
        const meta = ((d.kpi_meta && d.kpi_meta.months) || []).find(m => m.month === month);
        const label = meta ? meta.label : month;
        return label.charAt(0).toUpperCase() + label.slice(1);
    }

    // Общий блок «Расчёта ЗП» (static/js/shared/kpi_breakdown.js): чек премии и линейки.
    function renderKpiBreakdowns(d, sc) {
        if (!window.KpiBreakdown || !d.kpi) return;
        const meta = d.kpi_meta || {};
        const defaults = meta.defaults || {};
        const months = (d.kpi.months || []).filter(m => m.status === 'ok' && m.result);
        months.forEach((m, mi) => {
            const host = document.querySelector('#results .em-kb[data-kb="' + mi + '"]');
            if (!host) return;
            const r = m.result;
            const mm = (meta.months || []).find(x => x.month === m.month) || {};
            const spl = r.shifts_per_location || {};
            window.KpiBreakdown.render(host, {
                title: 'KPI-премия за ' + (months.length > 1 ? mm.label || m.month : periodPhrase(sc)),
                total: r.total_premium,
                koef: r.koef,
                totalShifts: r.total_shifts,
                allShifts: Object.keys(spl).reduce((a, key) => a + (spl[key] || 0), 0),
                norm: defaults.norm_shifts || 15,
                pool: r.kpi_pool != null ? r.kpi_pool : null,
                basePerKpi: r.base_per_kpi || 0,
                maxRatio: defaults.max_ratio || 2,
                shiftsPerLocation: spl,
                catalog: meta.available_metrics || {},
                dishesNotFound: mm.dishes_not_found || [],
                discountsNotFound: mm.discounts_not_found || [],
                plan: null,
                items: kpiKeys(r.kpis).map(key => r.kpis[key])
            });
        });
    }

    function heroCard(d, sc) {
        const parts = categoryParts(d);
        const split = parts.filter(p => p.share > 0).map(p =>
            '<i class="' + p.cls + '" style="flex:' + p.share.toFixed(2) + ' 1 0" title="' + p.label + ' '
            + pct(p.share) + '"></i>').join('');
        const keys = parts.map(p =>
            '<span><i class="av-dot ' + p.cls + '"></i>' + p.label + ' <b>' + pct(p.share) + '</b></span>').join('');

        const hasPlan = (Number(d.plan_revenue) || 0) > 0;
        const shifts = Number(d.shifts_count) || 0;
        const late = Number(d.late_count) || 0;
        const noPlan = shifts ? 'плана бара в дни смен нет' : 'смен за период нет — плана нет';

        const planRow = hasPlan
            ? kvRow('План смен', pct(d.shift_plan_percent),
                'выручка его смен ' + rub(d.shift_revenue) + ' из плана ' + rub(d.plan_revenue)
                + ' — как на «Расчёт ЗП»', '', planMeter(d.shift_plan_percent))
            : kvRow('План смен', '—', noPlan, 'em-kv-v-dim');
        const ownRow = hasPlan
            ? kvRow('Личный вклад в план', pct(d.plan_fact_percent),
                'личные продажи ' + rub(d.total_revenue) + ' из того же плана')
            : '';
        let shiftSub = shifts
            ? hrs(d.work_hours) + ' · ' + rub(d.revenue_per_hour) + ' в час · ' + rub(d.revenue_per_shift) + ' за смену'
            : 'кассовых смен, открытых им, нет';
        if (Number(d.other_bar_shifts) > 0) {
            shiftSub += ' · ещё ' + count(d.other_bar_shifts, 'смена', 'смены', 'смен') + ' на других барах не в счёт';
        }
        const shiftRow = kvRow('Смены', n0(shifts), shiftSub);
        const lateRow = kvRow('Опоздания', shifts ? n0(late) + ' из ' + n0(shifts) : '—',
            'касса открыта позже 14:30', shifts ? (late > 0 ? 'em-kv-v-bad' : 'em-kv-v-ok') : 'em-kv-v-dim');

        return '<article class="av-card">'
            + '<div class="av-hero">'
            + '<div class="av-hero-l"><div>'
            + '<div class="av-label">Личные продажи · ' + esc(periodPhrase(sc)) + '</div>'
            + '<div class="av-big">' + n0(d.total_revenue) + '<small>₽</small></div>'
            + '<div class="av-sub">' + esc(d.employee_name) + ' · ' + esc(sc.barName) + ' · '
            + count(d.total_checks, 'чек', 'чека', 'чеков') + ' · средний чек ' + rub(d.avg_check) + '</div>'
            + '</div>'
            + (split ? '<div class="av-split" role="img" aria-label="Доли продаж">' + split + '</div>' : '')
            + '<div class="av-keys">' + keys + '</div>'
            + '</div>'
            + '<div class="av-hero-r"><div class="av-kv">' + kpiRow(d) + planRow + ownRow + shiftRow + lateRow
            + '</div></div>'
            + '</div>'
            + '<details class="av-how"><summary>Как считается</summary><div class="av-how-in"><ul>'
            + '<li><b>Личные продажи</b> — чеки, которые сотрудник пробил сам (поле iiko «Авторизовал»), '
            + 'с учётом скидок; с выбранным баром — только на нём. Средний чек = продажи / чеки.</li>'
            + '<li><b>Смены</b> — кассовые смены iiko, которые он открыл; с выбранным баром — только '
            + 'смены этого бара. Часы — от открытия до закрытия кассы. В час = личные продажи / часы, '
            + 'за смену = личные продажи / смены.</li>'
            + '<li><b>План</b> — сумма дневных планов бара в дни его смен (те же дневные планы, что на «Расчёт ЗП»).</li>'
            + '<li><b>План смен</b> = выручка кассовых смен, которые он открыл (всё, что бар продал за смену) / план. '
            + 'Так выполнение плана считает «Расчёт ЗП».</li>'
            + '<li><b>Личный вклад в план</b> = личные продажи / тот же план. В смену вдвоём у каждого меньше 100%.</li>'
            + '<li><b>Опоздание</b> — касса открыта позже 14:30.</li>'
            + '<li><b>KPI</b> — выполнение целей месяца по всей сети, как множитель премии на «Расчёт ЗП»: '
            + 'цель = 100%, минимум = 0%; подробно — в карточке KPI.</li>'
            + '</ul></div></details>'
            + '</article>';
    }

    function mixCard(d) {
        const rows = categoryParts(d).map(p =>
            '<div class="av-li"><span class="av-li-n"><span class="av-li-t"><i class="av-dot ' + p.cls + '"></i>'
            + p.label + '</span><span class="av-li-s">' + rub(p.rev) + '</span></span>'
            + '<span class="av-bar"><i class="' + p.cls + '" style="width:' + Math.min(100, p.share).toFixed(1) + '%"></i></span>'
            + '<span class="av-li-v av-w64">' + pct(p.share) + '</span></div>').join('');
        return '<article class="av-card">'
            + '<div class="av-card-h"><h3 class="av-card-t">Из чего продажи</h3><span class="av-card-s">доля личных продаж</span></div>'
            + '<div class="av-list">' + rows + '</div>'
            + '<details class="av-how"><summary>Как считается</summary><div class="av-how-in">'
            + '<p>Розлив и фасовка — группы напитков iiko «Напитки Розлив» и «Напитки Фасовка», кухня — группа «ЕДА», '
            + 'прочее — всё остальное: наборы, чай и кофе, газировка, крепкий алкоголь.</p>'
            + '<p>Доля = продажи части / личные продажи x 100. Суммы — со скидкой.</p>'
            + '</div></details>'
            + '</article>';
    }

    function checksCard(d) {
        const disc = Number(d.discount_sum) || 0;
        const discBtn = disc > 0
            ? '<button type="button" class="av-link" id="emDiscBtn">Чеки со скидкой</button>' : '';
        return '<article class="av-card">'
            + '<div class="av-card-h"><h3 class="av-card-t">Чеки и скидки</h3></div>'
            + '<div class="av-kv">'
            + kvRow('Чеков', n0(d.total_checks), 'средний чек ' + rub(d.avg_check))
            + kvRow('Наценка', pct0(d.avg_markup), 'средняя по себестоимости проданного')
            + kvRow('Скидки', pct(d.discount_percent), rub(disc) + ' от полной суммы чеков')
            + kvRow('Отмены', n0(d.cancelled_count), 'чеки с удалёнными позициями')
            + kvRow('Новые карты', n0(d.loyalty_cards_count), 'гости, которым он завёл карту лояльности')
            + '</div>'
            + discBtn
            + '<details class="av-how"><summary>Как считается</summary><div class="av-how-in">'
            + '<p>Скидки, % = скидки / (продажи + скидки) x 100 — доля от полной суммы чеков.</p>'
            + '<p>Наценка — средняя по всем проданным позициям, взвешенная по себестоимости.</p>'
            + '<p>Отмены — удалённые чеки, где он авторизовал продажу. Новые карты — гости, чья карта '
            + 'лояльности создана в этом периоде (по телефону).</p>'
            + '</div></details>'
            + '</article>';
    }

    function topCard(d) {
        const top = d.top_beers || [];
        if (!top.length) {
            return '<article class="av-card"><div class="av-card-h"><h3 class="av-card-t">Топ напитков</h3></div>'
                + '<p class="av-sub">Продаж розлива и фасовки за период нет.</p></article>';
        }
        const max = Math.max.apply(null, top.map(b => Number(b.revenue) || 0)) || 1;
        const total = Number(d.total_revenue) || 0;
        const rows = top.map((b, i) => {
            const rev = Number(b.revenue) || 0;
            return '<div class="av-li"><span class="av-li-n"><span class="av-li-t"><span class="em-rank">' + (i + 1)
                + '</span>' + esc(b.name) + '</span><span class="av-li-s">кол-во ' + n0(b.quantity) + '</span></span>'
                + '<span class="av-bar"><i style="width:' + (rev / max * 100).toFixed(1) + '%"></i></span>'
                + '<span class="av-li-v em-w96">' + rub(rev)
                + (total > 0 ? '<small>' + pct(rev / total * 100) + ' продаж</small>' : '') + '</span></div>';
        }).join('');
        return '<article class="av-card">'
            + '<div class="av-card-h"><h3 class="av-card-t">Топ напитков</h3><span class="av-card-s">розлив и фасовка, по выручке</span></div>'
            + '<div class="av-list">' + rows + '</div>'
            + '</article>';
    }

    function renderAnalysis(d, sc) {
        const box = $('results');
        showWarn($('emWarn'), d.warnings);
        if (!(Number(d.total_revenue) > 0) && !(Number(d.shifts_count) > 0)) {
            box.hidden = true;
            box.innerHTML = '';
            showMsg($('emMsg'), 'Нет продаж и смен: <b>' + esc(d.employee_name) + '</b>, '
                + esc(periodPhrase(sc)) + ', ' + esc(sc.barName), '');
            return;
        }
        hideMsg($('emMsg'));
        box.innerHTML = heroCard(d, sc)
            + kpiCard(d)
            + '<div class="av-row av-two">' + mixCard(d) + checksCard(d) + '</div>'
            + topCard(d);
        box.hidden = false;
        renderKpiBreakdowns(d, sc);
        const btn = $('emDiscBtn');
        if (btn) btn.addEventListener('click', () => openDiscounts(btn));
    }

    // ===================== СКИДКИ ПО ЧЕКАМ =====================

    const CLOSE_ICON = '<svg width="14" height="14" viewBox="0 0 14 14" fill="none" aria-hidden="true">'
        + '<path d="M3 3l8 8M11 3l-8 8" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></svg>';

    function drawerHead(title, sub) {
        return '<div class="em-dr-head"><div class="em-dr-t">' + title
            + '<span class="em-dr-s">' + sub + '</span></div>'
            + '<button type="button" class="em-close" id="emClose" aria-label="Закрыть">' + CLOSE_ICON + '</button></div>';
    }

    function openDrawer(html) {
        const drawer = $('emDrawer');
        drawer.innerHTML = '<div class="em-dr-in">' + html + '</div>';
        drawer.hidden = false;
        $('emBackdrop').hidden = false;
        const close = $('emClose');
        if (close) { close.addEventListener('click', closeDrawer); close.focus(); }
    }

    function closeDrawer() {
        $('emDrawer').hidden = true;
        $('emBackdrop').hidden = true;
        if (drawerReturnFocus) drawerReturnFocus.focus();
        drawerReturnFocus = null;
    }

    async function openDiscounts(trigger) {
        if (!currentParams || !currentData) return;
        drawerReturnFocus = trigger || null;
        const sc = scope();
        const sub = esc(currentData.employee_name) + ' · ' + esc(periodPhrase(sc)) + ' · ' + esc(sc.barName);
        openDrawer(drawerHead('Скидки по чекам', sub)
            + '<div class="em-msg is-busy">Загружаю чеки со скидкой…</div>');
        try {
            const data = await postJson('/api/employee-discount-checks', currentParams);
            if ($('emDrawer').hidden) return;
            openDrawer(drawerHead('Скидки по чекам', sub) + discountBody(data));
        } catch (error) {
            console.error('Error:', error);
            if ($('emDrawer').hidden) return;
            openDrawer(drawerHead('Скидки по чекам', sub)
                + '<div class="em-msg err">Не загрузилось: ' + esc(error.message) + '</div>');
        }
    }

    function discountBody(data) {
        const checks = data.checks || [];
        if (!checks.length) {
            return '<div class="em-msg">За период чеков со скидкой нет.</div>';
        }
        const total = Number(data.total_discount) || 0;
        const cells = '<div class="em-cells">'
            + '<div class="em-cell"><div class="em-cell-cap">Скидки</div><div class="em-cell-v">' + n0(total)
            + '<small>₽</small></div><div class="em-cell-s">' + pct(data.total_discount_pct) + ' от полной суммы</div></div>'
            + '<div class="em-cell"><div class="em-cell-cap">Чеков</div><div class="em-cell-v">' + n0(data.total_checks)
            + '</div><div class="em-cell-s">с картой лояльности: ' + n0(data.loyalty_checks || 0) + '</div></div>'
            + '<div class="em-cell"><div class="em-cell-cap">Полная сумма</div><div class="em-cell-v">' + n0(data.total_gross)
            + '<small>₽</small></div><div class="em-cell-s">до скидки</div></div>'
            + '</div>';
        const types = (data.by_type || []).map(t => {
            const share = total > 0 ? (Number(t.discount) || 0) / total * 100 : 0;
            return '<div class="av-li"><span class="av-li-n"><span class="av-li-t">' + esc(t.type) + '</span>'
                + '<span class="av-li-s">' + count(t.count, 'чек', 'чека', 'чеков') + ' · скидка ' + pct(t.discount_pct) + '</span></span>'
                + '<span class="av-bar"><i style="width:' + Math.min(100, share).toFixed(1) + '%"></i></span>'
                + '<span class="av-li-v em-w96">' + rub(t.discount) + '<small>' + pct(share) + ' скидок</small></span></div>';
        }).join('');
        const dash = '<span class="dash">—</span>';
        // Гость и карта — одной ячейкой, скидка и её % — одной: таблица влезает в карточку.
        const rows = checks.map(c => '<tr>'
            + '<td>' + esc(shortDate(c.date)) + '<small>' + esc(c.store) + '</small></td>'
            + '<td>' + esc(c.check) + '</td>'
            + '<td class="t">' + esc(c.type) + '</td>'
            + '<td class="t">' + (c.guest_name || c.guest_card
                ? esc(c.guest_name || '') + (c.guest_card ? '<small>' + esc(c.guest_card) + '</small>' : '')
                : dash) + '</td>'
            + '<td class="r">' + rub(c.discount) + '<small>' + pct(c.discount_pct) + '</small></td>'
            + '<td class="r">' + rub(c.check_gross) + '</td></tr>').join('');
        return cells
            + '<div class="em-sub"><span class="em-sub-t">По типам скидок</span><span class="em-sub-line"></span></div>'
            + '<div class="av-list">' + types + '</div>'
            + '<div class="em-sub"><span class="em-sub-t">Все чеки</span><span class="em-sub-line"></span>'
            + '<span class="em-sub-s">' + n0(checks.length) + '</span></div>'
            + '<div class="em-checks"><table><thead><tr><th>Дата, бар</th><th>Чек</th><th>Тип скидки</th>'
            + '<th>Гость, карта</th><th class="r">Скидка</th><th class="r">Чек полный</th>'
            + '</tr></thead><tbody>' + rows + '</tbody></table></div>'
            + '<details class="av-how is-bare"><summary>Как считается</summary><div class="av-how-in">'
            + '<p>Только действующие чеки — без удалённых и сторно; удаления «за счёт заведения» — отдельный механизм.</p>'
            + '<p>% скидки = скидка / полная сумма чека x 100. Гость пуст — карта лояльности на чеке не проводилась.</p>'
            + '</div></details>';
    }

    // ===================== СРАВНЕНИЕ =====================
    // Тот же период и бар полосы, что у анализа (отдельного календаря нет). По умолчанию
    // выбраны все из списка за бар и период; считается сразу, когда выбрано двое и больше.

    function renderEmployeeChips() {
        const grid = $('employees-grid');
        if (compareAll) {
            selectedEmployees.clear();
            employeesList.forEach(n => selectedEmployees.add(n));
        }
        compareNames = employeesList.slice();
        selectedEmployees.forEach(n => {
            if (compareNames.indexOf(n) === -1) compareNames.push(n);
        });
        if (!compareNames.length) {
            grid.innerHTML = '<span class="em-chips-empty">Нет сотрудников за период</span>';
            updateCompareCaption();
            return;
        }
        grid.innerHTML = compareNames.map((n, i) =>
            '<button type="button" class="av-chip" data-idx="' + i + '" aria-pressed="'
            + (selectedEmployees.has(n) ? 'true' : 'false') + '">' + esc(n) + '</button>').join('');
        grid.querySelectorAll('.av-chip').forEach(el => {
            el.addEventListener('click', () => toggleEmployee(compareNames[Number(el.dataset.idx)], el));
        });
        updateCompareCaption();
    }

    function updateCompareCaption() {
        const n = selectedEmployees.size;
        const total = compareNames.length;
        $('emCmpN').textContent = n ? String(n) : '';
        $('emCmpCaption').textContent = n < 2
            ? 'выбрано ' + n + ' — нужно двое и больше'
            : (n === total ? 'выбраны все — ' + n : 'выбрано ' + n + ' из ' + total);
        $('emCmpAll').disabled = total > 0 && n === total;
        $('emCmpNone').disabled = n === 0;
    }

    function toggleEmployee(n, el) {
        if (selectedEmployees.has(n)) selectedEmployees.delete(n); else selectedEmployees.add(n);
        el.setAttribute('aria-pressed', selectedEmployees.has(n) ? 'true' : 'false');
        compareAll = employeesList.length > 0 && employeesList.every(x => selectedEmployees.has(x));
        updateCompareCaption();
        requestComparison();
    }

    function selectAll(all) {
        compareAll = all;
        selectedEmployees.clear();
        renderEmployeeChips();
        requestComparison();
    }

    const compareRunner = KStripRunner.create({
        run: (signal) => {
            const sc = scope();
            return postJson('/api/employee-compare', {
                employee_names: Array.from(selectedEmployees),
                bar: sc.iikoBar,
                date_from: sc.from,
                date_to: sc.to
            }, signal).then(data => ({ data: data, sc: sc }));
        },
        onStart: () => {
            const sc = scope();
            $('comparison-results').hidden = true;
            $('emCmpWarn').hidden = true;
            showMsg($('emCmpMsg'), 'Сравниваю ' + count(selectedEmployees.size, 'сотрудника', 'сотрудников', 'сотрудников')
                + ': ' + esc(periodPhrase(sc)) + ', ' + esc(sc.barName) + '…'
                + '<span class="em-msg-s">живой запрос в iiko: продажи, смены и KPI — обычно до минуты</span>', 'busy');
        },
        onDone: (res) => {
            lastCompare = res;
            renderComparison(res.data, res.sc);
        },
        onError: (error) => {
            console.error('Error:', error);
            showMsg($('emCmpMsg'), 'Не посчиталось: ' + esc(error.message), 'err');
        }
    });

    function requestComparison(immediate) {
        if (selectedEmployees.size < 2) {
            compareRunner.cancel();
            compareDirty = false;
            lastCompare = null;
            $('comparison-results').hidden = true;
            $('emCmpWarn').hidden = true;
            if (compareNames.length === 1) {
                showMsg($('emCmpMsg'), 'За период в списке один сотрудник — сравнивать не с кем', '');
            } else {
                hideMsg($('emCmpMsg'));
            }
            return;
        }
        if (activeTab !== 'compare') {
            compareDirty = true;
            return;
        }
        compareDirty = false;
        if (immediate) compareRunner.now(); else compareRunner.schedule();
    }

    // Колонки сравнения: люди — строки, показатели — колонки (как бармены на «Розливе»).
    // best: 1 — лучше больше, -1 — лучше меньше, null — без оценки. Лучший отмечается только
    // у показателей качества: продажи, чеки и смены зависят от того, сколько человек работал,
    // а доли — структура продаж, а не оценка. value(e) — число для сравнения и сортировки
    // (null — нечего сравнивать, такие строки при сортировке всегда внизу), show(e) — ячейка.
    const COMPARE_COLS = [
        { group: 'Качество', note: 'сравнимо при разном числе смен' },
        { key: 'kpi', label: 'KPI', sub: 'вся сеть', show: e => pct(kpiPercent(e)), value: kpiPercent,
            best: 1, meter: 'kpi' },
        { key: 'shift_plan_percent', label: 'План смен', show: e => pct(e.shift_plan_percent),
            value: e => (Number(e.plan_revenue) > 0 ? Number(e.shift_plan_percent) : null), best: 1 },
        { key: 'avg_check', label: 'Средний чек', show: e => rub(e.avg_check),
            value: e => (Number(e.total_checks) > 0 ? Number(e.avg_check) : null), best: 1 },
        { key: 'revenue_per_hour', label: 'В час', show: e => rub(e.revenue_per_hour),
            value: e => (Number(e.work_hours) > 0 ? Number(e.revenue_per_hour) : null), best: 1 },
        { key: 'avg_markup', label: 'Наценка', show: e => pct0(e.avg_markup),
            value: e => (Number(e.total_revenue) > 0 ? Number(e.avg_markup) : null), best: 1 },
        { key: 'late_count', label: 'Опоздания', show: e => n0(e.late_count) + ' из ' + n0(e.shifts_count),
            value: e => (Number(e.shifts_count) > 0 ? Number(e.late_count) / Number(e.shifts_count) : null), best: -1 },
        { group: 'Объём', note: 'зависит от числа смен' },
        { key: 'total_revenue', label: 'Продажи', show: e => rub(e.total_revenue), best: null },
        { key: 'total_checks', label: 'Чеков', show: e => n0(e.total_checks), best: null },
        { key: 'shifts_count', label: 'Смен', show: e => n0(e.shifts_count) + '<small>' + hrs(e.work_hours) + '</small>',
            best: null },
        { key: 'loyalty_cards_count', label: 'Новые карты', show: e => n0(e.loyalty_cards_count), best: null },
        { group: 'Структура', note: 'без оценки' },
        { key: 'draft_share', label: 'Розлив', sub: 'и доли', show: e => pct(e.draft_share), best: null,
            meter: 'split' },
        { key: 'discount_percent', label: 'Скидки', show: e => pct(e.discount_percent), best: null },
        { key: 'cancelled_count', label: 'Отмены', show: e => n0(e.cancelled_count), best: null }
    ];
    const NAME_COL = { key: 'name', label: 'Сотрудник', best: null };

    function colValue(col, e) {
        if (col.key === 'name') return e.name;
        const v = col.value ? col.value(e) : Number(e[col.key]);
        return v === null || v === undefined || (typeof v === 'number' && isNaN(v)) ? null : v;
    }

    // Индекс единственного лучшего или -1 (меньше двух значений или ничья — без отметки).
    function bestIndex(values, dir) {
        const valid = values.map((v, i) => ({ v: v, i: i })).filter(x => x.v !== null && isFinite(x.v));
        if (!dir || valid.length < 2) return -1;
        const top = dir > 0 ? Math.max.apply(null, valid.map(x => x.v)) : Math.min.apply(null, valid.map(x => x.v));
        const winners = valid.filter(x => x.v === top);
        return winners.length === 1 ? winners[0].i : -1;
    }

    // Порядок строк: по выбранной колонке; пустые значения — всегда внизу, ничья — по имени.
    function sortedPeople(emps) {
        const col = cmpSort.key === 'name' ? NAME_COL : COMPARE_COLS.find(c => c.key === cmpSort.key) || NAME_COL;
        return emps.slice().sort((a, b) => {
            const av = colValue(col, a), bv = colValue(col, b);
            if (av === null && bv === null) return a.name.localeCompare(b.name, 'ru');
            if (av === null) return 1;
            if (bv === null) return -1;
            const diff = typeof av === 'string' ? av.localeCompare(bv, 'ru') : av - bv;
            return diff ? diff * cmpSort.dir : a.name.localeCompare(b.name, 'ru');
        });
    }

    function sortHead(col) {
        const on = cmpSort.key === col.key;
        const arrow = on ? (cmpSort.dir < 0 ? ' ↓' : ' ↑') : '';
        return '<th scope="col"' + (col.key === 'name' ? ' class="em-cmp-nh"' : '')
            + ' aria-sort="' + (on ? (cmpSort.dir < 0 ? 'descending' : 'ascending') : 'none') + '">'
            + '<button type="button" class="em-sort' + (on ? ' is-on' : '') + '" data-sort="' + col.key + '">'
            + col.label + arrow + '</button>'
            + (col.sub ? '<small>' + col.sub + '</small>' : '') + '</th>';
    }

    function splitMini(e) {
        const parts = categoryParts(e).filter(p => p.share > 0);
        if (!parts.length) return '';
        return '<span class="em-cmix" title="' + parts.map(p => p.label + ' ' + pct(p.share)).join(', ') + '">'
            + parts.map(p => '<i class="' + p.cls + '" style="flex:' + p.share.toFixed(2) + ' 1 0"></i>').join('')
            + '</span>';
    }

    function compareTable(emps) {
        const cols = COMPARE_COLS.filter(c => !c.group);
        const groups = [];
        COMPARE_COLS.forEach(c => {
            if (c.group) groups.push({ label: c.group, note: c.note, span: 0 });
            else groups[groups.length - 1].span += 1;
        });
        const people = sortedPeople(emps);
        const values = {};
        const best = {};
        const max = {};
        cols.forEach(col => {
            values[col.key] = people.map(e => colValue(col, e));
            best[col.key] = bestIndex(values[col.key], col.best);
            max[col.key] = Math.max.apply(null, values[col.key].filter(v => v !== null).concat([0]));
        });

        const head = '<tr class="is-group"><th class="em-cmp-nh" rowspan="2" scope="col" aria-sort="'
            + (cmpSort.key === 'name' ? (cmpSort.dir < 0 ? 'descending' : 'ascending') : 'none') + '">'
            + '<button type="button" class="em-sort' + (cmpSort.key === 'name' ? ' is-on' : '') + '" data-sort="name">'
            + 'Сотрудник' + (cmpSort.key === 'name' ? (cmpSort.dir < 0 ? ' ↓' : ' ↑') : '') + '</button></th>'
            + groups.map(g => '<th colspan="' + g.span + '" scope="colgroup">' + g.label
                + '<span>' + g.note + '</span></th>').join('') + '</tr>'
            + '<tr>' + cols.map(sortHead).join('') + '</tr>';

        const body = people.map((e, i) => {
            const cells = cols.map(col => {
                const v = values[col.key][i];
                if (v === null && col.value) {
                    const why = col.key === 'kpi' ? kpiReason(e) : 'нечего сравнивать';
                    return '<td class="dash" title="' + esc(why) + '">—</td>';
                }
                let bar = '';
                if (col.meter === 'kpi') {
                    const w = Math.min(200, Math.max(0, v)) / 2;
                    bar = '<span class="em-cbar em-cbar-t"><i class="' + kpiClass(v) + '" style="width:'
                        + w.toFixed(1) + '%"></i><b></b></span>';
                } else if (col.meter === 'split') {
                    bar = splitMini(e);
                } else if (col.best === 1 && max[col.key] > 0) {
                    bar = '<span class="em-cbar"><i style="width:'
                        + (Math.max(0, v) / max[col.key] * 100).toFixed(1) + '%"></i></span>';
                }
                return '<td' + (i === best[col.key] ? ' class="is-best"' : '') + '><span class="em-cv">'
                    + col.show(e) + '</span>' + bar + '</td>';
            }).join('');
            return '<tr data-idx="' + emps.indexOf(e) + '"><th scope="row"><span class="em-cmp-who">'
                + '<span class="em-rank">' + (i + 1) + '</span>'
                + '<button type="button" class="em-cmp-name" title="Открыть во вкладке «Сотрудник»">'
                + esc(e.name) + '</button></span></th>' + cells + '</tr>';
        }).join('');
        return '<div class="em-cmp"><table><thead>' + head + '</thead><tbody>' + body + '</tbody></table></div>';
    }

    function renderComparison(data, sc) {
        const emps = (data && data.employees) || [];
        const warns = ((data && data.warnings) || []).slice();
        emps.forEach(e => (e.warnings || []).forEach(w => warns.push(e.name + ': ' + w)));
        showWarn($('emCmpWarn'), warns);
        if (emps.length < 2) {
            $('comparison-results').hidden = true;
            showMsg($('emCmpMsg'), 'Недостаточно данных для сравнения', 'err');
            return;
        }
        hideMsg($('emCmpMsg'));
        const box = $('comparison-results');
        box.innerHTML = '<article class="av-card">'
            + '<div class="av-card-h"><h3 class="av-card-t">Сравнение</h3><span class="av-card-s">'
            + count(emps.length, 'сотрудник', 'сотрудника', 'сотрудников') + ' · '
            + esc(periodPhrase(sc)) + ' · ' + esc(sc.barName) + ' · клик по строке — карточка</span></div>'
            + compareTable(emps)
            + '<details class="av-how"><summary>Как считается</summary><div class="av-how-in">'
            + '<p><b>KPI</b> — выполнение целей месяца, как множитель премии на «Расчёт ЗП»: минимум — 0%, '
            + 'цель — 100%, больше 200% не засчитывается; итог — среднее по показателям. Всегда по всей '
            + 'сети: бар в полосе меняет продажи и смены в таблице, но не KPI. Прочерк — KPI не считался '
            + '(наведите на него: почему).</p>'
            + '<p>Сортировка — клик по заголовку колонки; пустые значения всегда внизу. Точка — лучший в '
            + 'колонке, только у показателей качества: они не зависят от того, сколько человек работал. '
            + 'Ничья или меньше двух значений — без точки. Шкала под числом — доля от лучшего значения '
            + 'колонки; у KPI — от 0 до 200% с чертой на 100%: зелёный — цель выполнена, жёлтый — '
            + 'между минимумом и целью, красный — минимум не достигнут.</p>'
            + '<p>Объём (продажи, чеки, смены, новые карты) и структура продаж — без оценки: больше смен — '
            + 'больше продаж, а доли зависят от бара и гостей. Опоздания — доля смен, где касса открыта '
            + 'позже 14:30; лучше меньше. Формулы показателей — во вкладке «Сотрудник».</p>'
            + '</div></details>'
            + '</article>';
        box.hidden = false;
    }

    // Клик по заголовку — сортировка; клик по строке — этот человек во вкладке «Сотрудник».
    function onCompareClick(ev) {
        const sortBtn = ev.target.closest('[data-sort]');
        if (sortBtn) {
            const key = sortBtn.dataset.sort;
            if (cmpSort.key === key) {
                cmpSort.dir = -cmpSort.dir;
            } else {
                const col = COMPARE_COLS.find(c => c.key === key);
                // Имя и «меньше лучше» — по возрастанию, остальное — сначала большие
                cmpSort = { key: key, dir: key === 'name' || (col && col.best === -1) ? 1 : -1 };
            }
            if (lastCompare) renderComparison(lastCompare.data, lastCompare.sc);
            const again = document.querySelector('#comparison-results [data-sort="' + key + '"]');
            if (again) again.focus();
            return;
        }
        const row = ev.target.closest('tr[data-idx]');
        if (!row || !lastCompare) return;
        const e = (lastCompare.data.employees || [])[Number(row.dataset.idx)];
        if (e) openEmployee(e.name);
    }

    function openEmployee(name) {
        const select = $('employee-select');
        if (!Array.from(select.options).some(o => o.value === name)) {
            addOption(select, name, name + ' — нет в списке за период');
        }
        select.value = name;
        analysisDirty = false;
        switchTab('analysis');
        requestAnalysis(true);
        $('emTabs').scrollIntoView({ block: 'nearest' });
    }

    // ===================== СТАРТ =====================

    function start() {
        wireTabs();
        switchTab(activeTab, true);
        const select = $('employee-select');
        select.addEventListener('change', () => {
            K.writeUrl({ employee: selectedEmployee() || null });
            requestAnalysis();
        });
        $('emCmpAll').addEventListener('click', () => selectAll(true));
        $('emCmpNone').addEventListener('click', () => selectAll(false));
        $('comparison-results').addEventListener('click', onCompareClick);
        $('emBackdrop').addEventListener('click', closeDrawer);
        document.addEventListener('keydown', ev => {
            if (ev.key === 'Escape' && !$('emDrawer').hidden) closeDrawer();
        });
        if (urlEmployee) {
            renderEmployeeSelect();
            requestAnalysis(true);   // открытие страницы — сразу, без паузы
        } else {
            requestAnalysis();       // подсказка «выберите сотрудника»
        }
        listRunner.now();
        if (strip) {
            // Бар и период — общий выбор сайта: любая смена пересчитывает список, анализ и
            // сравнение (у скрытой вкладки — при её открытии). При «выбраны все» сравнение
            // ждёт новый список: в другом периоде могут быть другие люди.
            strip.onChange(() => {
                listRunner.schedule();
                requestAnalysis();
                if (!compareAll) requestComparison();
            });
        }
    }

    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
    else start();
})();
