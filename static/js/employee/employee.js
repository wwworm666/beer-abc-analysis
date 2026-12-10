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
 * Вкладки:
 *   «Сотрудник» — /api/employee-analytics: продажи, доли, план, смены, чеки и скидки, топ;
 *   «Сравнение» — /api/employee-compare: таблица «показатель x человек».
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
    let activeTab = 'analysis';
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

    function switchTab(tab) {
        activeTab = tab;
        document.querySelectorAll('#emTabs .av-tab').forEach(btn => {
            const on = btn.dataset.tab === tab;
            btn.setAttribute('aria-selected', on ? 'true' : 'false');
            btn.tabIndex = on ? 0 : -1;
        });
        $('emPanelOne').hidden = tab !== 'analysis';
        $('emPanelCmp').hidden = tab !== 'compare';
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
            + '<div class="av-hero-r"><div class="av-kv">' + planRow + ownRow + shiftRow + lateRow + '</div></div>'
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
            + '<div class="av-row av-two">' + mixCard(d) + checksCard(d) + '</div>'
            + topCard(d);
        box.hidden = false;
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
    // Тот же период и бар полосы, что у анализа (отдельного календаря нет). Считается сразу,
    // когда выбрано двое и больше, и при смене бара или периода.

    function renderEmployeeChips() {
        const grid = $('employees-grid');
        compareNames = employeesList.slice();
        selectedEmployees.forEach(n => {
            if (compareNames.indexOf(n) === -1) compareNames.push(n);
        });
        if (!compareNames.length) {
            grid.innerHTML = '<span class="em-chips-empty">Нет сотрудников за период</span>';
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
        $('emCmpN').textContent = n ? String(n) : '';
        $('emCmpCaption').textContent = n < 2
            ? 'выбрано ' + n + ' — нужно двое и больше'
            : 'выбрано ' + n + ' — сравнение за бар и период из полосы';
    }

    function toggleEmployee(n, el) {
        if (selectedEmployees.has(n)) selectedEmployees.delete(n); else selectedEmployees.add(n);
        el.setAttribute('aria-pressed', selectedEmployees.has(n) ? 'true' : 'false');
        updateCompareCaption();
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
                + '<span class="em-msg-s">живой запрос в iiko</span>', 'busy');
        },
        onDone: (res) => renderComparison(res.data, res.sc),
        onError: (error) => {
            console.error('Error:', error);
            showMsg($('emCmpMsg'), 'Не посчиталось: ' + esc(error.message), 'err');
        }
    });

    function requestComparison() {
        if (selectedEmployees.size < 2) {
            compareRunner.cancel();
            compareDirty = false;
            $('comparison-results').hidden = true;
            $('emCmpWarn').hidden = true;
            hideMsg($('emCmpMsg'));
            return;
        }
        if (activeTab !== 'compare') {
            compareDirty = true;
            return;
        }
        compareDirty = false;
        compareRunner.schedule();
    }

    // Строки сравнения. best: 1 — лучше больше, -1 — лучше меньше, null — без оценки.
    // Лучший отмечается только у показателей качества: выручка, чеки, смены и часы зависят
    // от того, сколько человек работал, а доли — структура продаж, а не оценка.
    // value(e) — число для сравнения (null — нечего сравнивать), show(e) — текст ячейки.
    const COMPARE_ROWS = [
        { group: 'Качество', note: 'сравнимо при разном числе смен' },
        { key: 'avg_check', label: 'Средний чек', show: e => rub(e.avg_check), best: 1 },
        { key: 'revenue_per_hour', label: 'Продажи в час', show: e => rub(e.revenue_per_hour),
            value: e => (Number(e.work_hours) > 0 ? Number(e.revenue_per_hour) : null), best: 1 },
        { key: 'revenue_per_shift', label: 'Продажи за смену', show: e => rub(e.revenue_per_shift),
            value: e => (Number(e.shifts_count) > 0 ? Number(e.revenue_per_shift) : null), best: 1 },
        { key: 'shift_plan_percent', label: 'План смен', show: e => pct(e.shift_plan_percent),
            value: e => (Number(e.plan_revenue) > 0 ? Number(e.shift_plan_percent) : null), best: 1 },
        { key: 'avg_markup', label: 'Наценка', show: e => pct0(e.avg_markup), best: 1 },
        { key: 'late_count', label: 'Опоздания', show: e => n0(e.late_count) + ' из ' + n0(e.shifts_count),
            value: e => (Number(e.shifts_count) > 0 ? Number(e.late_count) / Number(e.shifts_count) : null), best: -1 },
        { group: 'Объём', note: 'зависит от того, сколько человек работал' },
        { key: 'total_revenue', label: 'Личные продажи', show: e => rub(e.total_revenue), best: null },
        { key: 'total_checks', label: 'Чеков', show: e => n0(e.total_checks), best: null },
        { key: 'shifts_count', label: 'Смен', show: e => n0(e.shifts_count), best: null },
        { key: 'work_hours', label: 'Часов', show: e => hrs(e.work_hours), best: null },
        { key: 'plan_fact_percent', label: 'Личный вклад в план', show: e => pct(e.plan_fact_percent),
            value: e => (Number(e.plan_revenue) > 0 ? Number(e.plan_fact_percent) : null), best: null },
        { key: 'loyalty_cards_count', label: 'Новые карты', show: e => n0(e.loyalty_cards_count), best: null },
        { group: 'Структура продаж', note: 'доля личных продаж, без оценки' },
        { key: 'draft_share', label: 'Розлив', show: e => pct(e.draft_share), best: null },
        { key: 'bottles_share', label: 'Фасовка', show: e => pct(e.bottles_share), best: null },
        { key: 'kitchen_share', label: 'Кухня', show: e => pct(e.kitchen_share), best: null },
        { key: 'other_share', label: 'Прочее', show: e => pct(e.other_share), best: null },
        { key: 'discount_percent', label: 'Скидки', show: e => pct(e.discount_percent), best: null },
        { key: 'cancelled_count', label: 'Отмены', show: e => n0(e.cancelled_count), best: null }
    ];

    // Индекс единственного лучшего или -1 (меньше двух значений или ничья — без отметки).
    function bestIndex(values, dir) {
        const valid = values.map((v, i) => ({ v: v, i: i })).filter(x => x.v !== null && isFinite(x.v));
        if (!dir || valid.length < 2) return -1;
        const top = dir > 0 ? Math.max.apply(null, valid.map(x => x.v)) : Math.min.apply(null, valid.map(x => x.v));
        const winners = valid.filter(x => x.v === top);
        return winners.length === 1 ? winners[0].i : -1;
    }

    function compareTable(emps) {
        const cols = emps.length + 1;
        const head = '<tr><th></th>' + emps.map(e =>
            '<th>' + esc(e.name) + '<small>' + count(e.shifts_count, 'смена', 'смены', 'смен') + ' · '
            + hrs(e.work_hours) + '</small></th>').join('') + '</tr>';
        const body = COMPARE_ROWS.map(row => {
            if (row.group) {
                return '<tr class="is-group"><th colspan="' + cols + '">' + row.group
                    + '<span>' + row.note + '</span></th></tr>';
            }
            const values = emps.map(e => {
                const v = row.value ? row.value(e) : Number(e[row.key]);
                return v === null || v === undefined || isNaN(v) ? null : v;
            });
            const best = bestIndex(values, row.best);
            const max = row.best === 1 ? Math.max.apply(null, values.filter(v => v !== null).concat([0])) : 0;
            const cells = emps.map((e, i) => {
                if (values[i] === null && row.value) return '<td class="dash">—</td>';
                const bar = row.best === 1 && max > 0 && values[i] !== null
                    ? '<span class="em-cbar"><i style="width:' + (Math.max(0, values[i]) / max * 100).toFixed(1) + '%"></i></span>'
                    : '';
                return '<td' + (i === best ? ' class="is-best"' : '') + '><span class="em-cv">' + row.show(e)
                    + '</span>' + bar + '</td>';
            }).join('');
            return '<tr><th scope="row">' + row.label + '</th>' + cells + '</tr>';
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
            + esc(periodPhrase(sc)) + ' · ' + esc(sc.barName) + '</span></div>'
            + compareTable(emps)
            + '<details class="av-how"><summary>Как считается</summary><div class="av-how-in">'
            + '<p>Точка — лучший в строке. Ставится только у показателей качества: они не зависят от того, '
            + 'сколько человек работал. Ничья или меньше двух значений — без точки.</p>'
            + '<p>Объём (продажи, чеки, смены, часы) и структура продаж — без оценки: больше смен — больше '
            + 'продаж, а доли зависят от бара и гостей. Личный вклад в план — в объёме: в смену вдвоём у '
            + 'каждого он меньше.</p>'
            + '<p>Опоздания — доля смен, где касса открыта позже 14:30; лучше меньше. Шкала под числом — '
            + 'доля от лучшего значения строки. Формулы показателей — во вкладке «Сотрудник».</p>'
            + '</div></details>'
            + '</article>';
        box.hidden = false;
    }

    // ===================== СТАРТ =====================
    const urlEmployee = new URLSearchParams(window.location.search).get('employee') || '';

    function start() {
        wireTabs();
        const select = $('employee-select');
        select.addEventListener('change', () => {
            K.writeUrl({ employee: selectedEmployee() || null });
            requestAnalysis();
        });
        $('emBackdrop').addEventListener('click', closeDrawer);
        document.addEventListener('keydown', ev => {
            if (ev.key === 'Escape' && !$('emDrawer').hidden) closeDrawer();
        });
        if (urlEmployee) {
            renderEmployeeSelect();
            requestAnalysis(true);   // открытие страницы — сразу, без паузы
        }
        listRunner.now();
        if (strip) {
            // Бар и период — общий выбор сайта: любая смена пересчитывает список, анализ и
            // сравнение (у скрытой вкладки — при её открытии).
            strip.onChange(() => {
                listRunner.schedule();
                requestAnalysis();
                requestComparison();
            });
        }
    }

    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
    else start();
})();
