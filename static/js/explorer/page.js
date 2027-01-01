/* Конструктор отчётов (/explorer) — конструктор OLAP-отчётов iiko в сервисе.

   Что делает страница: пользователь собирает отчёт как в iikoOffice — тип отчёта,
   поля в «Строки», «Столбцы», «Показатели» и «Фильтры» (перетаскиванием или кнопками), —
   и сервер строит сводную по данным iiko (POST /api/explorer/report, format=pivot).
   Отчёт строится сам (с 2026-11-01, ответ владельца Р5): сразу при открытии, через
   секунду после правки полей и фильтров, через 350 мс после смены бара или периода.
   Кнопки «Построить» нет; после ошибки в карточке сообщения — «Повторить».

   Бар и период — общая полоса сайта (window.KStrip). При выборе периода вручную
   в запрос уходят даты. Для открытого отчёта с относительным периодом передаём
   имя пресета. В проводках можно выбрать склад, счёт или сеть, в остальных
   отчётах действует поле соответствующего типа. Свой фильтр имеет приоритет.

   Каталог полей — живой список iiko (GET /api/explorer/columns). Отчёт можно выгрузить
   в Excel, сохранить в сервисе и открыть снова, а также открыть отчёт, сохранённый в
   iikoOffice.

   Числа на клиенте не считаются (см. static/js/explorer/grid.js): итоги приходят с
   сервера. Страница всегда шлёт include_deleted=true, а фильтры «не удалено» показывает
   обычными фишками (их добавляет шаблон нового отчёта о продажах, как в iikoOffice) —
   так видно, что именно отфильтровано, и фильтр можно снять.

   У каждого пользователя свой черновик раскладки без периода. Личные отчёты
   не сохраняются в localStorage. При недоступном хранилище доступна вся страница.
*/
(function () {
    'use strict';

    var boot = JSON.parse(document.getElementById('exBoot').textContent || '{}');
    var Grid = window.ExplorerGrid;
    var View = window.ExplorerView;
    var workspace, journal;
    var Cube = window.ExplorerCube;   // куб OLAP — схема раскладки (static/js/explorer/cube.js)
    var LS_KEY = 'explorer.draft.v1' + (boot.user_id == null ? '' : '.' + boot.user_id);
    var ZONES = ['rows', 'columns', 'measures'];
    var ZONE_TITLES = { rows: 'строки', columns: 'столбцы', measures: 'показатели', filters: 'фильтры' };
    var TYPE_BADGES = {
        DATE: 'дата', DATETIME: 'время', MONEY: '₽', AMOUNT: 'кол.', PERCENT: '%', INTEGER: 'число',
        ENUM: 'список', STRING: 'текст', ID: 'id', ID_STRING: 'id', DURATION_IN_SECONDS: 'длит.',
        OBJECT: 'объект'
    };
    // Строк таблицы за раз: DOM на десятках тысяч строк заметно тормозит.
    var ROWS_STEP = 2000;
    // Пауза перед построением (ответ владельца Р5 — «считать сразу, без кнопок»): серия правок
    // полей и фильтров — одно построение через секунду; смена бара или периода — через 350 мс.
    var EDIT_PAUSE_MS = 1000;
    var STRIP_PAUSE_MS = 350;
    // Пресеты сервера «текущего» периода: у сервера они по сегодня (this_week — пн..сегодня), у
    // полосы — целые неделя, месяц, год с пометкой «идёт». Совпадают по началу и шагу.
    var CURRENT_PRESETS = { this_week: 'week', this_month: 'month', this_year: 'year' };
    // Без полосы (её скрипты не загрузились) — прошлая неделя пресетом сервера, как раньше.
    var FALLBACK_PRESET = 'last_week';
    var K = window.KPeriod || null;
    var Strip = window.KStrip || null;

    var state = {
        type: 'SALES',
        catalogs: {},
        rows: [], columns: [], measures: [], filters: [],
        saved: null,             // {id, name} — открытый сохранённый отчёт
        origin: null,            // подпись «откуда отчёт» (iikoOffice)
        result: null,
        resultKey: null,
        building: false,
        buildId: 0, openId: 0, retry: null, request: null,
        listOnly: false, barField: 'auto', paused: false, reviewing: null, nativeId: null,
        loadedView: null, sourcePeriod: null,
        buildTimer: null,        // отложенное построение (пауза после правки или выбора в полосе)
        unfold: false,           // свежий ответ: строки таблицы «ложатся» из куба
        shares: 'none',
        sort: null,
        expanded: {}, rowDepth: null,
        columnExpanded: {}, columnDepth: null, visibleMeasures: null,
        frozen: null, exporting: false,
        defaultOpen: true,
        maxRows: ROWS_STEP,
        search: '',
        openGroups: {},
        pendingZone: null,       // целевая зона для добавления из каталога
        drag: null
    };
    var el = {};

    // ==================== мелочи ====================

    function esc(text) {
        return String(text === null || text === undefined ? '' : text)
            .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
    }
    function $(id) { return document.getElementById(id); }
    function plural(n, one, few, many) {
        var abs = Math.abs(Math.round(n)) % 100;
        var tail = abs % 10;
        if (abs > 10 && abs < 20) return many;
        if (tail > 1 && tail < 5) return few;
        if (tail === 1) return one;
        return many;
    }
    function ruDate(iso) {
        if (!iso) return '';
        var p = String(iso).split('-');
        return p[2] + '.' + p[1] + '.' + p[0];
    }
    function isNarrow() { return window.matchMedia('(max-width: 900px)').matches; }

    var toastTimer = null;
    function toast(text, ms) {
        el.toast.textContent = text;
        el.toast.hidden = false;
        clearTimeout(toastTimer);
        toastTimer = setTimeout(function () { el.toast.hidden = true; }, ms || 3800);
    }

    function api(method, url, body, signal) {
        var init = { method: method, headers: { 'Accept': 'application/json' },
            credentials: 'same-origin', cache: 'no-store' };
        if (signal) init.signal = signal;
        if (body !== undefined) {
            init.headers['Content-Type'] = 'application/json';
            init.body = JSON.stringify(body);
        }
        return fetch(url, init).then(function (response) {
            return response.text().then(function (text) {
                var data = null;
                try { data = text ? JSON.parse(text) : null; } catch { data = null; }
                if (!response.ok) {
                    var error = new Error((data && data.error) ||
                        ('Сервер ответил ' + response.status + (text && !data ? ': ' + text.slice(0, 200) : '')));
                    error.code = data && data.code;
                    error.status = response.status;
                    error.data = data;
                    throw error;
                }
                return data;
            });
        });
    }

    // ==================== каталог полей ====================

    function catalog() { return state.catalogs[state.type] || null; }
    function fieldOf(id) {
        var cat = catalog();
        return cat ? cat.byId[id] || null : null;
    }
    function fieldName(id) {
        var f = fieldOf(id);
        return f ? f.name : id;
    }

    function loadCatalog(type) {
        if (state.catalogs[type]) return Promise.resolve(state.catalogs[type]);
        if (type === state.type) {
            el.fieldList.innerHTML = '<div class="ex-empty-list">Загружаю список полей из iiko…</div>';
        }
        return api('GET', '/api/explorer/columns?report_type=' + encodeURIComponent(type))
            .then(function (data) {
                data.byId = Object.create(null);
                data.fields.forEach(function (f) { data.byId[f.id] = f; });
                state.catalogs[type] = data;
                return data;
            });
    }

    // ==================== конфигурация ====================

    function guardFilters(type) {
        if ((boot.guarded_types || []).indexOf(type) < 0) return [];
        var filters = JSON.parse(JSON.stringify(boot.guard_filters || []));
        if (type === 'DELIVERIES') filters.push(boot.delivery_filter ||
            { field: 'Delivery.IsDelivery', op: 'in', values: ['DELIVERY_ORDER'] });
        return filters;
    }

    // ---- период: общий выбор полосы «Бар и период» ----

    function presetRow(id) {
        return (boot.periods || []).filter(function (p) { return p.id === id; })[0] || null;
    }
    // Период запроса: {from, to, title, period}. Полоса есть — её период; нет — запасной пресет.
    function periodDates() {
        var p = Strip ? Strip.get().period : null;
        var source = state.sourcePeriod;
        if (source && (!p || (source.start === p.start && source.end === p.end))) {
            // Полоса рисует месяц целиком, а отчёт «С начала месяца» заканчивается сегодня.
            // Отправляем сам пресет и в сводную, и в фильтры, и в Excel.
            var saved = presetRow(source.config.preset);
            if (saved) return { from: saved.date_from, to: saved.date_to, title: saved.title,
                preset: saved.id, period: p };
            if (!p) return { from: source.start, to: source.end,
                title: ruDate(source.start) + ' — ' + ruDate(source.end) };
        }
        if (p) return { from: p.start, to: p.end, period: p, title: K ? K.periodTitle(p) : ruDate(p.start) + ' — ' + ruDate(p.end) };
        var row = presetRow(FALLBACK_PRESET);
        return row ? { from: row.date_from, to: row.date_to, title: row.title, preset: FALLBACK_PRESET } : null;
    }
    // Пресет сервера с теми же датами: так сохранённый отчёт «Прошлая неделя» остаётся
    // относительным — при открытии даты пересчитаются (пресеты — синонимы быстрого выбора).
    function presetOf(dates) {
        if (!dates) return null;
        if (dates.preset) return dates.preset;
        var rows = boot.periods || [];
        for (var i = 0; i < rows.length; i++) {
            var row = rows[i];
            if (row.date_from !== dates.from) continue;
            // Те же даты — тот же пресет («С начала года» = this_year); «текущий» пресет — ещё и
            // целая неделя, месяц или год полосы с тем же началом.
            var step = CURRENT_PRESETS[row.id];
            if (row.date_to === dates.to || (step && dates.period && dates.period.granularity === step)) return row.id;
        }
        return null;
    }
    // Период сохранённого отчёта -> период полосы. Пресет — даты на сегодня из таблицы сервера;
    // «текущий» пресет — целый период шага (неделя пн–вс «идёт, по …»), как его рисует полоса.
    function stripPeriodOf(p) {
        if (!p || !K) return null;
        if (p.preset) {
            var row = presetRow(p.preset);
            if (!row) return null;
            if (CURRENT_PRESETS[p.preset]) return K.currentPeriod(CURRENT_PRESETS[p.preset]);
            return K.fromBounds(K.fromISO(row.date_from), K.fromISO(row.date_to));
        }
        var from = K.fromISO(String(p.from || '').slice(0, 10)), to = K.fromISO(String(p.to || '').slice(0, 10));
        return from && to && from <= to ? K.fromBounds(from, to) : null;
    }
    // Открыт сохранённый отчёт (или отчёт iikoOffice со своим периодом): его период становится
    // общим выбором сайта — как выбор в полосе (сохраняется на час и пишется в адрес).
    function applyReportPeriod(p) {
        var next = stripPeriodOf(p);
        if (!next || !Strip || !Strip.setPeriod) {
            var row = presetRow(p.preset);
            state.sourcePeriod = { config: p, start: row ? row.date_from : p.from, end: row ? row.date_to : p.to };
            return;
        }
        var cur = Strip.get().period;
        if (!cur || cur.start !== next.start || cur.end !== next.end) Strip.setPeriod(next);
        // Сохранённая ссылка без ручной правки дат должна остаться относительной
        // и после перезагрузки. В полосе и общем выборе период уже установлен.
        state.sourcePeriod = { config: p, start: next.start, end: next.end };
        if (state.saved && p.preset && K && K.writeUrlPeriod) K.writeUrlPeriod(null);
    }

    // ---- бар: фильтр отчёта по полю бара его типа ----

    function autoBarField() {
        var dims = state.rows.concat(state.columns);
        if (state.type === 'TRANSACTIONS' && (dims.indexOf('Store') >= 0 ||
            state.filters.some(function (f) { return f.field === 'Store' || f.field === 'Account.Group'; }) ||
            state.measures.indexOf('Sum.PartOfIncome') >= 0)) return 'Store';
        return (boot.bar_fields || {})[state.type] || null;
    }

    // {state: 'all' | 'applied' | 'own' | 'network', label, field, fieldName, value}
    //   all — в полосе «Все бары»; applied — фильтр бара уйдёт в запрос; own — в отчёте свой
    //   фильтр по полю бара (он сильнее полосы); network — у типа отчёта поля бара нет.
    function barScope() {
        if (state.nativeId) return { state: 'all' };
        var bar = Strip ? Strip.get().bar : '';
        if (!bar) return { state: 'all' };
        var info = (Strip.barInfo && Strip.barInfo(bar)) || {};
        var label = info.name || bar;
        var field = state.barField === 'auto' ? autoBarField() : state.barField;
        if (field === 'network') return { state: 'network', label: label, explicit: true };
        var cat = catalog();
        var f = field && cat ? cat.byId[field] : null;
        if (!field || (cat && (!f || f.blocked || f.filter_op !== 'values'))) return { state: 'network', label: label };
        var fieldName = f ? f.name : field;
        if (state.filters.some(function (flt) { return flt.field === field; })) {
            return { state: 'own', label: label, field: field, fieldName: fieldName };
        }
        return { state: 'applied', label: label, field: field, fieldName: fieldName, value: info.iiko_name || label };
    }

    function viewConfig() { return View.config(state); }

    function restoreView(data, view) {
        View.restore(state, data, view);
        journal.sync();
    }

    // В черновике сохраняется раскладка без общего периода полосы.
    function layoutConfig() {
        return {
            report_type: state.type,
            rows: state.rows.slice(),
            columns: state.columns.slice(),
            measures: state.measures.slice(),
            filters: JSON.parse(JSON.stringify(state.filters)),
            include_deleted: true, include_non_delivery: state.type === 'DELIVERIES',
            list_only: state.listOnly, view: viewConfig()
        };
    }
    // Заявка для сохранения отчёта: раскладка и период полосы — пресетом, если даты совпали с
    // пресетом сервера, иначе датами. Бар полосы не сохраняется: он общий выбор сайта.
    function currentConfig() {
        var config = layoutConfig();
        var dates = periodDates() || {};
        var preset = presetOf(dates);
        var source = state.sourcePeriod;
        config.period = source && source.start === dates.from && source.end === dates.to ? source.config :
            (preset ? { preset: preset } : { from: dates.from, to: dates.to });
        return config;
    }

    // Заявка запроса: фильтр бара из полосы добавляется к фильтрам отчёта (в черновик и
    // сохранённый отчёт он не попадает), период — даты полосы.
    function requestPayload(format) {
        var bar = barScope();
        var filters = state.filters.slice();
        if (bar.state === 'applied') filters.push({ field: bar.field, op: 'in', values: [bar.value] });
        var payload = {
            report_type: state.type,
            rows: state.rows, columns: state.columns, measures: state.measures,
            filters: filters, include_deleted: true
        };
        if (state.type === 'DELIVERIES') payload.include_non_delivery = true;
        if (state.nativeId) payload.source_preset = state.nativeId;
        if (state.listOnly) payload.list_only = true;
        if (format) payload.format = format;
        else payload.view = viewConfig();
        var dates = periodDates() || {};
        if (dates.preset) payload.period = dates.preset;
        else { payload.date_from = dates.from; payload.date_to = dates.to; }
        return payload;
    }

    // Что построено: раскладка, период и бар. Сменилось — отчёт устарел и перестроится.
    function configKey() { return JSON.stringify(requestPayload('pivot')); }

    function persist() {
        journal.sync();
        if (state.nativeId) return;
        try {
            if (state.saved && state.saved.visibility === 'private') {
                localStorage.removeItem(LS_KEY);
                return;
            }
            localStorage.setItem(LS_KEY, JSON.stringify({ config: layoutConfig(), saved: state.saved,
                reviewing: state.reviewing, origin: state.origin }));
        } catch { /* приватный режим или запрет хранилища: черновик просто не запомнится */ }
    }
    function restoreDraft() {
        try {
            var raw = localStorage.getItem(LS_KEY);
            var draft = raw ? JSON.parse(raw) : null;
            if (draft && draft.config && draft.config.report_type === 'DELIVERIES' &&
                    draft.config.include_non_delivery === undefined) draft.config.include_non_delivery = true;
            return draft;
        } catch {
            return null;
        }
    }

    function layoutProblem() {
        if (state.nativeId) return Strip && Strip.get().bar ?
            'Оригинал iikoOffice выполняется для всей сети. Выберите «Все бары» или настройте копию.' : '';
        var limits = boot.limits || {};
        var selected = state.rows.concat(state.columns, state.measures);
        if (new Set(selected).size !== selected.length) return 'Удалите повторяющиеся поля в раскладке.';
        var bad = selected.filter(function (id) {
            var f = fieldOf(id);
            return !f || f.blocked || (state.measures.indexOf(id) >= 0 ? !f.agg : !f.group);
        });
        var filters = new Set();
        for (var i = 0; i < state.filters.length; i++) {
            var flt = state.filters[i], field = fieldOf(flt.field);
            if (filters.has(flt.field)) return 'Объедините фильтры по полю «' + fieldName(flt.field) + '».';
            filters.add(flt.field);
            var values = flt.op === 'in' || flt.op === 'not_in';
            if (!field || field.blocked || !field.filter_op || field.filter_op !== (values ? 'values' : flt.op)) {
                bad.push(flt.field);
            }
            if (values && (!Array.isArray(flt.values) || !flt.values.length || flt.values.length > (limits.values || 500))) {
                return 'В фильтре «' + fieldName(flt.field) + '» выберите от 1 до ' + (limits.values || 500) + ' значений.';
            }
        }
        if (bad.length) return 'Недоступные поля сохранены в схеме. Замените или удалите их — ' + bad.join(', ') + '.';
        if (state.filters.length + (barScope().state === 'applied' ? 1 : 0) > limits.filters) {
            return 'Лимит ' + limits.filters + ' фильтров с учётом бара. Уберите один фильтр или выберите «Все бары».';
        }
        if (state.measures.length && isShareField(state.measures[0])) {
            return 'Перед долей iiko поставьте исходный показатель.';
        }
        return '';
    }

    function isShareField(id) {
        return id === 'PercentOfSummary.ByCol' || id === 'PercentOfSummary.ByRow';
    }

    // Сначала получить каталог. До успеха тип, поля, URL и сохранённый отчёт не меняются.
    function openConfig(config, meta) {
        meta = meta || {};
        var type = String(config.report_type || 'SALES').toUpperCase();
        if (!(boot.report_types || []).some(function (t) { return t.id === type; })) {
            toast('Тип отчёта «' + type + '» конструктор не строит.');
            return Promise.resolve(false);
        }
        var id = ++state.openId;
        // Пока загружается новый каталог, ответ по старой схеме уже не актуален.
        cancelBuild();
        return loadCatalog(type).then(function () {
            if (id !== state.openId) return false;
            var filters = JSON.parse(JSON.stringify(config.filters || []));
            guardFilters(type).forEach(function (guard) {
                var off = guard.field === 'Delivery.IsDelivery' ? config.include_non_delivery : config.include_deleted;
                if (!off && !filters.some(function (flt) { return flt.field === guard.field; })) filters.push(guard);
            });
            cancelBuild();
            resetResult();
            state.type = type;
            state.rows = (config.rows || []).slice();
            state.columns = (config.columns || []).slice();
            state.measures = (config.measures || []).slice();
            state.filters = filters;
            state.listOnly = !!config.list_only;
            state.sourcePeriod = null;
            state.saved = meta.saved || null;
            state.origin = meta.origin || null;
            state.reviewing = meta.reviewing || null;
            state.nativeId = meta.nativeId || null;
            state.search = '';
            View.reset(state, config.view);
            journal.clear();
            state.pendingZone = null;
            el.fields.classList.remove('is-open');
            if (workspace) workspace.open();
            state.retry = null;
            el.fieldSearch.value = '';
            if (meta.updateUrl) setUrlReport(state.saved ? state.saved.id : null);
            if (config.period && !meta.keepPeriod) applyReportPeriod(config.period);
            renderAll();
            persist();
            scheduleBuild(0);
            return true;
        }).catch(function (err) {
            if (id !== state.openId) return false;
            if (!catalog()) el.fieldList.innerHTML = '<div class="ex-empty-list">Список полей не загрузился.</div>';
            showError(err, function () { openConfig(config, meta); });
            return false;
        });
    }

    // ==================== панель полей ====================

    function usedIds() {
        var used = {};
        state.rows.concat(state.columns, state.measures).forEach(function (id) { used[id] = true; });
        state.filters.forEach(function (f) { used[f.field] = true; });
        return used;
    }

    function fieldButton(f, used) {
        var badge = TYPE_BADGES[f.type] || f.type.toLowerCase();
        var hint = f.blocked ? 'недоступно' : (f.hint || '');
        return '<button type="button" class="ex-field' + (used[f.id] ? ' is-used' : '') +
            (f.blocked ? ' is-blocked' : '') + '" data-id="' + esc(f.id) + '"' +
            (f.blocked ? '' : ' draggable="true"') + ' title="' + esc(f.name + ' · ' + f.id) + '">' +
            '<span class="ex-field-n">' + esc(f.name) +
            (hint ? '<span class="ex-field-h">' + esc(hint) + '</span>' : '') + '</span>' +
            '<span class="ex-field-t">' + esc(badge) + (f.agg ? ' Σ' : '') + '</span></button>';
    }

    function renderFields() {
        var cat = catalog();
        if (!cat) return;
        var used = usedIds();
        el.fieldsSrc.textContent = cat.field_count + ' ' + plural(cat.field_count, 'поле', 'поля', 'полей') +
            (cat.source !== 'live' ? ' · запасная копия' : '');
        el.fieldsSrc.title = cat.source !== 'live'
            ? 'iiko не отдал живой список полей (' + (cat.live_error || '') + '). Показана копия от ' + cat.fetched_at + '.'
            : 'Живой список полей iiko на ' + cat.fetched_at;
        var zone = state.pendingZone;
        function allowed(f) { return !zone || !checkAdd(zone, f); }
        $('exFieldTitle').textContent = zone ? 'В ' + ZONE_TITLES[zone].toUpperCase() : 'КАТАЛОГ';
        el.fieldsClose.hidden = !zone && !isNarrow();
        el.zones.querySelectorAll('.ex-zone').forEach(function (z) {
            z.classList.toggle('is-picking', z.dataset.zone === zone);
        });
        var query = state.search.trim().toLowerCase();
        var html = '';
        if (query) {
            var found = cat.fields.filter(function (f) {
                if (!allowed(f)) return false;
                return f.name.toLowerCase().indexOf(query) >= 0 || f.id.toLowerCase().indexOf(query) >= 0 ||
                    (f.tags || []).some(function (t) { return t.toLowerCase().indexOf(query) >= 0; });
            });
            html = found.length
                ? found.map(function (f) { return fieldButton(f, used); }).join('')
                : '<div class="ex-empty-list">Ничего не найдено. Ищется по названию, id поля и категории.</div>';
        } else {
            (cat.groups || []).forEach(function (group, index) {
                var ids = group.ids.filter(function (id) { return allowed(cat.byId[id]); });
                if (!ids.length) return;
                var open = Object.prototype.hasOwnProperty.call(state.openGroups, group.title)
                    ? state.openGroups[group.title] : index === 0;
                html += '<details class="ex-group" data-group="' + esc(group.title) + '"' + (open ? ' open' : '') + '>' +
                    '<summary>' + esc(group.title) + '<span class="ex-group-n">' + ids.length + '</span></summary>' +
                    ids.map(function (id) { return fieldButton(cat.byId[id], used); }).join('') + '</details>';
            });
        }
        el.fieldList.innerHTML = html || '<div class="ex-empty-list">Нет доступных полей для добавления.</div>';
    }

    // ==================== зоны ====================

    function filterSummary(flt) {
        var f = fieldOf(flt.field);
        if (flt.field === 'Delivery.IsDelivery' && flt.op === 'in' &&
                flt.values && flt.values.length === 1 && flt.values[0] === 'DELIVERY_ORDER') return 'Только доставка';
        if (flt.op === 'in' || flt.op === 'not_in') {
            if (flt.field === 'SessionID') {
                var count = Array.isArray(flt.values) ? flt.values.length : 0;
                return (flt.op === 'not_in' ? 'кроме ' : '') + count + ' ' + plural(count, 'смена', 'смены', 'смен');
            }
            var labels = (Array.isArray(flt.values) ? flt.values : []).map(function (v) {
                return v === null ? '(пусто)' : Grid.fmtDimText(v, f);
            });
            var text = labels.slice(0, 2).join(', ') + (labels.length > 2 ? ' +' + (labels.length - 2) : '');
            return (flt.op === 'not_in' ? 'кроме ' : '') + text;
        }
        var from = flt.op === 'date_range' ? Grid.isoDate(flt.from) : flt.from;
        var to = flt.op === 'date_range' ? Grid.isoDate(flt.to) : flt.to;
        return (flt.include_low === false ? '> ' : '≥ ') + from + (flt.include_high === false ? ' и < ' : ' и ≤ ') + to;
    }

    function chip(zone, id, index, count) {
        var f = fieldOf(id);
        var name = f ? f.name : id;
        var title = name;
        if (zone === 'measures' && f) {
            title += f.kind === 'sum' ? ' — итоги сложением строк' : ' — итоги считает iiko (не складываются)';
        }
        var filter = zone !== 'measures' && f && f.filter_op && !f.blocked && !state.nativeId;
        if (filter) title += ' · нажмите для отбора значений';
        var label = filter ? '<button type="button" class="ex-chip-t" data-act="filter" aria-label="Фильтр по полю ' +
            esc(name) + '">' + esc(name) + '<span class="ex-chip-arrow" aria-hidden="true"></span></button>' : '<span class="ex-chip-t">' + esc(name) + '</span>';
        return '<span class="ex-chip' + (!f || f.blocked ? ' is-unavailable' : '') +
            '" draggable="true" data-zone="' + zone + '" data-index="' + index + '" data-id="' +
            esc(id) + '" title="' + esc(title) + '">' + label +
            (index > 0 ? '<button type="button" data-act="left" title="Переместить к началу" aria-label="Переместить к началу">‹</button>' : '') +
            (index < count - 1 ? '<button type="button" data-act="right" title="Переместить к концу" aria-label="Переместить к концу">›</button>' : '') +
            '<button type="button" data-act="remove" aria-label="Убрать">×</button></span>';
    }

    function renderZones() {
        var limits = boot.limits || {};
        el.listOnly.hidden = !!state.measures.length;
        el.listOnly.textContent = state.listOnly ? 'Вернуть сводную' : 'Список без показателей';
        el.listOnly.setAttribute('aria-pressed', String(state.listOnly));
        ZONES.forEach(function (zone) {
            var list = state[zone];
            var body = el.zoneBody[zone];
            body.innerHTML = list.length
                ? list.map(function (id, i) { return chip(zone, id, i, list.length); }).join('')
                : '<span class="ex-zone-hint">' + (zone === 'measures'
                    ? (state.listOnly ? 'Показываем уникальные сочетания полей' : 'Перетащите сюда суммы, количества, чеки…')
                    : 'Перетащите поле или нажмите на него в списке') + '</span>';
            el.zoneCount[zone].textContent = list.length ? list.length + ' из ' + limits[zone] : '';
        });
        var filters = state.filters;
        el.sessions.hidden = !fieldOf('SessionID') || !fieldOf('SessionID').filter_op ||
            (state.type !== 'SALES' && state.type !== 'DELIVERIES') || !!state.nativeId;
        el.zoneBody.filters.innerHTML = filters.length
            ? filters.map(function (flt, i) {
                var bad = !fieldOf(flt.field) || !fieldOf(flt.field).filter_op;
                return '<span class="ex-chip ex-chip-filter' + (bad ? ' is-unavailable' : '') +
                    '" data-zone="filters" data-index="' + i + '" data-id="' +
                    esc(flt.field) + '" title="' + esc(fieldName(flt.field) + ' · ' + filterSummary(flt)) +
                    '"><button type="button" class="ex-chip-t" data-act="edit">' + esc(fieldName(flt.field)) +
                    ': <small>' + esc(filterSummary(flt)) + '</small></button>' +
                    '<button type="button" data-act="remove" aria-label="Убрать фильтр">×</button></span>';
            }).join('')
            : '<span class="ex-zone-hint">Без фильтров — все данные за период</span>';
        el.zoneCount.filters.textContent = filters.length ? String(filters.length) : '';
    }

    // ==================== шапка, период, контекст ====================

    function typeTitle(type) {
        var t = (boot.report_types || []).filter(function (x) { return x.id === type; })[0];
        return t ? t.title : type;
    }

    function renderBar() {
        el.typeLabel.textContent = typeTitle(state.type);
        var locked = !!state.nativeId;
        el.save.disabled = locked;
        el.copyNative.hidden = !locked;
        el.fields.inert = locked;
        el.zones.inert = locked;
        el.zones.classList.toggle('is-locked', locked);
        var choices = state.type === 'TRANSACTIONS' ? ['Store', 'Account.Name'] :
            (state.type === 'STOCK' ? ['StoreFrom'] : []);
        el.scopeBox.hidden = !choices.length;
        var automatic = autoBarField();
        el.scope.innerHTML = '<option value="auto">Авто · ' + esc(automatic ? fieldName(automatic) : 'вся сеть') + '</option>' +
            choices.filter(function (id) {
                var f = fieldOf(id);
                return f && f.filter_op === 'values' && !f.blocked;
            }).map(function (id) {
                return '<option value="' + esc(id) + '">' + esc(fieldName(id)) + '</option>';
            }).join('') + '<option value="network">Вся сеть</option>';
        el.scope.value = state.barField;
    }

    function renderContext() {
        var parts = [];
        if (state.nativeId) parts.push('<span class="ex-tag">Оригинал iikoOffice · все бары · только просмотр</span>');
        if (state.saved) parts.push('<span class="ex-tag">' +
            (state.saved.visibility === 'private' ? 'Личный отчёт' : 'Отчёт') +
            ' · <b>' + esc(state.saved.name) + '</b></span>');
        else if (state.origin) parts.push('<span class="ex-tag">' + esc(state.origin) + '</span>');
        else parts.push('<span class="ex-tag">Новый отчёт</span>');
        // Бар из полосы: каким фильтром он стал или почему не применён.
        var bar = barScope();
        if (bar.state === 'applied') {
            parts.push('<span class="ex-tag">Бар: <b>' + esc(bar.label) + '</b> — фильтр «' + esc(bar.fieldName) + '»</span>');
        } else if (bar.state === 'own') {
            parts.push('<span class="ex-tag is-warn">Бар из полосы (' + esc(bar.label) + ') не применён: в отчёте свой фильтр «' +
                esc(bar.fieldName) + '»</span>');
        } else if (bar.state === 'network') {
            parts.push('<span class="ex-tag is-warn">' + (bar.explicit ? 'Выбрана вся сеть' :
                'Бар не применён. Для этого отчёта задана вся сеть') + '</span>');
        }
        if (state.type === 'DELIVERIES' && !state.filters.some(function (filter) {
            return filter.field === 'Delivery.IsDelivery';
        })) parts.push('<span class="ex-tag is-warn">Включены обычные заказы без доставки</span>');
        if (state.reviewing) parts.push('<span class="ex-tag is-warn">' + esc(state.reviewing) + '</span>');
        if (state.paused) parts.push('<span class="ex-tag is-warn">Автообновление на паузе</span>');
        var stale = !!state.frozen || !!(state.result && state.resultKey !== configKey());
        el.excel.disabled = state.exporting || stale;
        if (workspace) workspace.status(stale);
        if (state.result && state.result.meta) {
            var meta = state.result.meta;
            parts.push('<span class="ex-tag">Данные iiko на ' + esc(meta.fetched_at || '—') +
                (meta.cached ? ' · из кэша (до 10 мин)' : '') + '</span>');
        }
        el.context.innerHTML = parts.join('');
        el.result.classList.toggle('is-stale', !!stale);
    }

    function renderAll() {
        renderBar();
        renderFields();
        renderZones();
        renderContext();
        renderCube();
        if (!state.result) showIdle();
    }

    function changed(fromHistory) {
        state.openId++;
        state.retry = null;
        if (state.measures.length) state.listOnly = false;
        if (!fromHistory) journal.edit();
        renderBar();
        renderZones();
        renderFields();
        renderContext();
        renderCube();
        persist();
        scheduleBuild(EDIT_PAUSE_MS);
    }

    // Куб OLAP повторяет раскладку зон (правила — в static/js/explorer/cube.js). Поле
    // переехало между строками и столбцами при видимом кубе — он поворачивается (pivot).
    var cubeLayout = null;
    function renderCube() {
        if (!el.cube) return;
        var schema = {
            rows: state.rows.map(fieldName), columns: state.columns.map(fieldName),
            measures: state.measures.map(fieldName), filters: state.filters.length,
            period: (periodDates() || {}).title || ''
        };
        var layout = { rows: state.rows.slice(), columns: state.columns.slice() };
        var turn = !el.msg.hidden && Cube.pivoted(cubeLayout, layout);
        cubeLayout = layout;
        if (turn) el.cube.pivot(schema);
        else el.cube.update(schema);
    }

    // Карточка сообщения: kind 'cube' — сборка, готовность и построение (с кубом),
    // 'error' — ошибка (без куба).
    function setMsg(kind, html) {
        el.msg.hidden = false;
        el.msg.className = 'ex-msg ex-card' + (kind === 'error' ? ' is-error' : (el.cube ? ' is-cube' : ''));
        el.msgBody.innerHTML = html;
    }

    // ==================== меню ====================

    function closeMenus() {
        el.typeMenu.hidden = true;
        el.catcher.hidden = true;
    }
    function openMenu(menu) {
        closeMenus();
        closePop();
        menu.hidden = false;
        el.catcher.hidden = false;
    }

    function buildTypeMenu() {
        el.typeMenu.innerHTML = (boot.report_types || []).map(function (t) {
            return '<button type="button" class="ex-mi' + (t.id === state.type ? ' is-on' : '') + '" data-type="' +
                esc(t.id) + '"><span class="ex-mi-t">' + esc(t.title) + '<span class="ex-mi-sub">' +
                esc(t.hint) + '</span></span></button>';
        }).join('');
    }

    function changeType(type) {
        closeMenus();
        if (type === state.type) return;
        var hasFields = state.rows.length || state.columns.length || state.measures.length;
        var go = function () {
            openConfig({ report_type: type }, { updateUrl: true });
        };
        if (!hasFields) { go(); return; }
        confirmBox('Сменить тип отчёта на «' + typeTitle(type) + '»?',
                   'У типов разные поля: строки, столбцы, показатели и фильтры очистятся.', 'Сменить')
            .then(function (ok) { if (ok) go(); });
    }

    // ==================== добавление полей ====================

    function checkAdd(zone, f) {
        if (!f) return 'Поле не найдено в каталоге.';
        if (f.blocked) return f.blocked;
        var limits = boot.limits || {};
        if (zone === 'rows' || zone === 'columns') {
            if (!f.group) return 'Это показатель: его место — в «Показателях».';
            if (state.measures.indexOf(f.id) >= 0) return 'Поле уже в показателях: iiko не отдаёт одно поле и разрезом, и показателем.';
            if (state[zone].length >= limits[zone] && state[zone].indexOf(f.id) < 0) {
                return 'В «' + (zone === 'rows' ? 'Строках' : 'Столбцах') + '» не больше ' + limits[zone] + ' полей.';
            }
        } else if (zone === 'measures') {
            if (!f.agg) return 'Это не показатель: поставьте поле в строки или столбцы.';
            if (isShareField(f.id) && !state.measures.length) return 'Сначала добавьте исходный показатель.';
            if (state.rows.indexOf(f.id) >= 0 || state.columns.indexOf(f.id) >= 0) {
                return 'Поле уже в строках или столбцах: iiko не отдаёт одно поле и разрезом, и показателем.';
            }
            if (state.measures.length >= limits.measures && state.measures.indexOf(f.id) < 0) {
                return 'Показателей не больше ' + limits.measures + '.';
            }
        } else if (zone === 'filters') {
            if (!f.filter_op) return f.filter_note || 'По этому полю фильтр нельзя.';
        }
        return null;
    }

    function addField(zone, id, index) {
        var f = fieldOf(id);
        var problem = checkAdd(zone, f);
        if (problem) { toast(problem, 5000); return false; }
        if (zone === 'filters') {
            var existing = -1;
            state.filters.forEach(function (flt, i) { if (flt.field === id) existing = i; });
            openFilterEditor(id, existing >= 0 ? existing : null);
            return true;
        }
        // Поле переезжает между строками и столбцами, а не дублируется.
        ['rows', 'columns'].forEach(function (z) {
            if (z !== zone) {
                var at = state[z].indexOf(id);
                if (at >= 0) state[z].splice(at, 1);
            }
        });
        var list = state[zone];
        var current = list.indexOf(id);
        if (current >= 0) list.splice(current, 1);
        if (index === undefined || index === null || index > list.length) index = list.length;
        if (current >= 0 && current < index) index -= 1;
        list.splice(Math.max(0, index), 0, id);
        changed();
        return true;
    }

    function removeFromZone(zone, index) {
        if (zone === 'filters') state.filters.splice(index, 1);
        else state[zone].splice(index, 1);
        changed();
    }

    function moveInZone(zone, index, delta) {
        var list = state[zone];
        var target = index + delta;
        if (target < 0 || target >= list.length) return;
        var item = list.splice(index, 1)[0];
        list.splice(target, 0, item);
        changed();
    }

    // ==================== поповер поля ====================

    function closePop() {
        el.pop.hidden = true;
        el.pop.innerHTML = '';
    }

    function openFieldPop(id, anchor) {
        var f = fieldOf(id);
        if (!f) return;
        closeMenus();
        var actions = [['rows', 'В строки'], ['columns', 'В столбцы'], ['measures', 'В показатели'], ['filters', 'Фильтр…']];
        var html = '<div class="ex-pop-h"><div class="ex-pop-n">' + esc(f.name) + '</div><div class="ex-pop-id">' +
            esc(f.id) + ' · ' + esc(f.type) + '</div></div>';
        actions.forEach(function (a) {
            var problem = checkAdd(a[0], f);
            html += '<button type="button" class="ex-mi" data-add="' + a[0] + '"' + (problem ? ' disabled title="' + esc(problem) + '"' : '') +
                '><span class="ex-mi-t">' + a[1] + '</span></button>';
        });
        var notes = [];
        if (f.blocked) notes.push(f.blocked);
        if (f.hint) notes.push(f.hint);
        if (f.agg) notes.push(f.kind === 'sum' ? 'Показатель можно складывать.' : 'Итоги считает iiko по исходным данным.');
        if (!f.filter_op && f.filter_note && !f.blocked) notes.push('Фильтр: ' + f.filter_note);
        if (notes.length) html += '<div class="ex-pop-note">' + notes.map(esc).join('<br>') + '</div>';
        el.pop.innerHTML = html;
        el.pop.dataset.id = id;
        placePop(anchor);
    }

    function placePop(anchor) {
        el.pop.hidden = false;
        var rect = anchor.getBoundingClientRect();
        var width = el.pop.offsetWidth;
        var height = el.pop.offsetHeight;
        var left = Math.min(rect.right + 8, window.innerWidth - width - 8);
        if (left < 8) left = 8;
        var top = Math.min(rect.top, window.innerHeight - height - 8);
        if (top < 8) top = 8;
        if (isNarrow()) { left = Math.max(8, (window.innerWidth - width) / 2); top = Math.max(8, rect.top - height - 8); }
        el.pop.style.left = left + 'px';
        el.pop.style.top = top + 'px';
    }

    // ==================== модальные окна ====================

    var modalClose = null, modalTrigger = null;
    // Каждое окно — новый узел внутри #exModal, и обработчики окна вешаются на него.
    // С закрытием узел уходит вместе с ними: обработчики прошлого окна (фильтр, «Открыть»)
    // не срабатывают в следующем, а запоздавший ответ сервера пишет в отсоединённый узел.
    function openModal(title, subtitle, bodyHtml, footHtml, onClose) {
        closeMenus();
        closePop();
        var box = document.createElement('div');
        box.className = 'ex-modal-in';
        box.innerHTML = '<div class="ex-modal-h"><div class="ex-modal-t">' + esc(title) +
            (subtitle ? '<span class="ex-modal-s">' + esc(subtitle) + '</span>' : '') + '</div>' +
            '<button type="button" class="ex-x" data-close aria-label="Закрыть">×</button></div>' +
            '<div class="ex-modal-b">' + bodyHtml + '</div>' +
            (footHtml ? '<div class="ex-modal-f">' + footHtml + '</div>' : '');
        if (el.modal.hidden) modalTrigger = document.activeElement;
        var background = document.querySelector('.explorer-page > .container');
        if (background) background.inert = true;
        el.modal.setAttribute('aria-label', title);
        el.modal.innerHTML = '';
        el.modal.appendChild(box);
        el.modal.hidden = false;
        el.modalBack.hidden = false;
        modalClose = onClose || null;
        var focus = box.querySelector('input:not([disabled]), button:not([data-close]):not([disabled])') ||
            box.querySelector('[data-close]');
        if (focus) focus.focus({ preventScroll: true });
        return box;
    }
    function closeModal(result) {
        if (el.modal.hidden) return;
        el.modal.hidden = true;
        el.modalBack.hidden = true;
        el.modal.innerHTML = '';
        var background = document.querySelector('.explorer-page > .container');
        if (background) background.inert = false;
        if (modalTrigger && modalTrigger.isConnected) modalTrigger.focus({ preventScroll: true });
        modalTrigger = null;
        var fn = modalClose;
        modalClose = null;
        if (fn) fn(result);
    }

    function confirmBox(title, text, okLabel) {
        return new Promise(function (resolve) {
            var modal = openModal(title, '', '<p class="ex-note">' + esc(text) + '</p>',
                '<span class="ex-grow"></span><button type="button" class="ex-btn" data-close>Отмена</button>' +
                '<button type="button" class="ex-run" data-ok>' + esc(okLabel || 'Да') + '</button>',
                function (result) { resolve(result === true); });
            modal.querySelector('[data-ok]').addEventListener('click', function () { closeModal(true); });
        });
    }

    // ==================== редактор фильтра ====================

    function openFilterEditor(id, index) {
        var f = fieldOf(id);
        if (!f || !f.filter_op) return;
        var existing = index !== null && index !== undefined ? state.filters[index] : null;
        var dates = periodDates() || {};
        if (f.filter_op === 'values') {
            openValuesEditor(f, existing, index, dates);
        } else {
            openRangeEditor(f, existing, index);
        }
    }

    function saveFilter(filter, index) {
        var future = state.filters.slice();
        if (index !== null && index !== undefined) future[index] = filter;
        else future.push(filter);
        var bar = barScope();
        var extra = bar.state === 'applied' && !future.some(function (item) { return item.field === bar.field; });
        if (future.length + (extra ? 1 : 0) > boot.limits.filters) {
            toast('Не больше ' + boot.limits.filters + ' фильтров вместе с баром. Уберите один фильтр или выберите «Все бары».', 5500);
            return;
        }
        if (index !== null && index !== undefined) state.filters[index] = filter;
        else state.filters.push(filter);
        closeModal();
        changed();
    }

    function removeButton(index) {
        return index !== null && index !== undefined
            ? '<button type="button" class="ex-btn" data-remove>Убрать фильтр</button>' : '';
    }

    function openValuesEditor(f, existing, index, dates) {
        var selected = {};
        if (existing && Array.isArray(existing.values)) {
            existing.values.forEach(function (v) { selected[JSON.stringify(v)] = v; });
        }
        var mode = existing ? existing.op : 'in';
        var values = [], known = new Set(), remote = false, sequence = 0, timer = null, pending = null;
        var limit = boot.limits.values || 500;
        var body = '<div class="ex-row"><span class="ex-seg" data-mode>' +
            '<button type="button" data-op="in"' + (mode === 'in' ? ' class="is-on"' : '') + '>Только выбранные</button>' +
            '<button type="button" data-op="not_in"' + (mode === 'not_in' ? ' class="is-on"' : '') + '>Все, кроме выбранных</button></span></div>' +
            '<input type="search" class="ex-search" data-q placeholder="найти значение…" autocomplete="off">' +
            '<div class="ex-row"><button type="button" class="ex-link" data-all>Выбрать все видимые</button>' +
            '<button type="button" class="ex-link" data-none>Снять все</button><span class="ex-grow"></span>' +
            '<span class="ex-note" data-count></span></div>' +
            '<div class="ex-note" data-found></div><div class="ex-note is-error" data-limit role="alert"></div>' +
            '<div class="ex-values" data-list><div class="ex-note">Загружаю значения за ' +
            esc(ruDate(dates.from)) + ' — ' + esc(ruDate(dates.to)) + '…</div></div>' +
            '<div class="ex-row"><input type="text" class="ex-input" data-manual placeholder="добавить значение вручную" ' +
            'style="flex:1"><button type="button" class="ex-btn" data-add-manual>Добавить</button></div>';
        var foot = removeButton(index) + '<span class="ex-grow"></span><button type="button" class="ex-btn" data-close>Отмена</button>' +
            '<button type="button" class="ex-run" data-apply>Применить</button>';
        var modal = openModal('Фильтр: ' + f.name, 'Список за выбранный период. До ' + limit + ' значений.', body, foot,
            function () { clearTimeout(timer); sequence++; if (pending) pending.abort(); });
        var list = modal.querySelector('[data-list]');
        var query = modal.querySelector('[data-q]');

        function count() {
            var n = Object.keys(selected).length;
            modal.querySelector('[data-count]').textContent = 'выбрано ' + n + ' из ' + limit;
            modal.querySelector('[data-apply]').disabled = n === 0 || n > limit;
            if (n < limit) modal.querySelector('[data-limit]').textContent = '';
        }
        function draw() {
            var q = query.value.trim().toLowerCase();
            var html = '';
            values.forEach(function (item) {
                var label = item.label;
                if (q && label.toLowerCase().indexOf(q) < 0 && String(item.value).toLowerCase().indexOf(q) < 0) return;
                var key = JSON.stringify(item.value);
                html += '<div class="ex-value"><label class="ex-check"><input type="checkbox" data-key="' + esc(key) + '"' +
                    (Object.prototype.hasOwnProperty.call(selected, key) ? ' checked' : '') + '><span>' + esc(label) +
                    '</span>' + (item.code ? '<small>' + esc(item.code) + '</small>' : '') + '</label>' +
                    '<button type="button" class="ex-only" data-pick-only="' + esc(key) +
                    '" aria-label="Только ' + esc(label) + '">Только</button></div>';
            });
            list.innerHTML = html || '<div class="ex-note">Нет значений' + (q ? ' по запросу' : ' за период') + '.</div>';
            count();
        }
        function addValue(value, label, code) {
            var key = JSON.stringify(value);
            if (!known.has(key)) {
                known.add(key);
                values.push({ value: value, label: label, code: code });
            }
        }
        var params = 'report_type=' + encodeURIComponent(state.type) + '&field=' + encodeURIComponent(f.id);
        if (dates.preset) params += '&period=' + encodeURIComponent(dates.preset);
        else params += '&date_from=' + encodeURIComponent(dates.from) + '&date_to=' + encodeURIComponent(dates.to);
        function selectedValues() {
            Object.keys(selected).forEach(function (key) {
                var v = selected[key];
                addValue(v, v === null ? '(пусто)' : Grid.fmtDimText(v, f));
            });
        }
        function loadValues(q) {
            var id = ++sequence;
            var url = '/api/explorer/values?' + params + (q ? '&q=' + encodeURIComponent(q) : '');
            pending = typeof AbortController !== 'undefined' ? new AbortController() : null;
            api('GET', url, undefined, pending && pending.signal).then(function (data) {
                if (id !== sequence) return;
                if (!q) remote = !!data.truncated;
                values = [];
                known.clear();
                if (data.has_empty) addValue(null, '(пусто)');
                data.values.forEach(function (item) {
                    addValue(item.value, item.label, item.label !== String(item.value) ? String(item.value) : '');
                });
                selectedValues();
                modal.querySelector('[data-found]').textContent = data.truncated ?
                    'Показаны первые ' + data.values.length + ' из ' + data.total + '. Поиск по всем значениям.' : '';
                draw();
                // Запрос могли набрать до первой загрузки.
                if (remote && q !== query.value.trim()) search();
            }).catch(function (err) {
                if (id !== sequence) return;
                remote = true;
                selectedValues();
                draw();
                modal.querySelector('[data-found]').textContent = 'Список из iiko не загрузился. ' + err.message +
                    ' Уточните поиск или добавьте значение вручную.';
            });
        }
        function search() {
            draw();
            if (!remote) return;
            clearTimeout(timer);
            if (pending) pending.abort();
            sequence++;
            modal.querySelector('[data-found]').textContent = 'Ищу в iiko…';
            timer = setTimeout(function () { loadValues(query.value.trim()); }, 250);
        }
        function overLimit() {
            modal.querySelector('[data-limit]').textContent = 'Можно выбрать до ' + limit +
                ' значений. Уточните поиск или исключите ненужные значения.';
        }
        count();
        loadValues('');

        modal.addEventListener('click', function (event) {
            var target = event.target;
            var only = target.closest('[data-pick-only]');
            if (only) {
                saveFilter({ field: f.id, op: 'in', values: [JSON.parse(only.dataset.pickOnly)] }, index);
                return;
            }
            if (target.closest('[data-op]')) {
                mode = target.closest('[data-op]').dataset.op;
                modal.querySelectorAll('[data-op]').forEach(function (b) { b.classList.toggle('is-on', b.dataset.op === mode); });
            } else if (target.closest('[data-all]')) {
                var next = Object.assign({}, selected);
                modal.querySelectorAll('[data-key]').forEach(function (box) { next[box.dataset.key] = JSON.parse(box.dataset.key); });
                if (Object.keys(next).length > limit) { overLimit(); return; }
                selected = next;
                draw();
            } else if (target.closest('[data-none]')) {
                selected = {};
                draw();
            } else if (target.closest('[data-add-manual]')) {
                var input = modal.querySelector('[data-manual]');
                var text = input.value.trim();
                if (!text) return;
                if (Object.keys(selected).length >= limit && !(JSON.stringify(text) in selected)) { overLimit(); return; }
                addValue(text, text);
                selected[JSON.stringify(text)] = text;
                input.value = '';
                draw();
            } else if (target.closest('[data-remove]')) {
                state.filters.splice(index, 1);
                closeModal();
                changed();
            } else if (target.closest('[data-apply]')) {
                var chosen = Object.keys(selected).map(function (key) { return selected[key]; });
                if (!chosen.length || chosen.length > limit) return;
                saveFilter({ field: f.id, op: mode, values: chosen }, index);
            }
        });
        modal.addEventListener('change', function (event) {
            var box = event.target.closest('[data-key]');
            if (!box) return;
            if (box.checked && Object.keys(selected).length >= limit) {
                box.checked = false;
                overLimit();
                return;
            }
            if (box.checked) selected[box.dataset.key] = JSON.parse(box.dataset.key);
            else delete selected[box.dataset.key];
            count();
        });
        query.addEventListener('input', search);
    }

    function openRangeEditor(f, existing, index) {
        var isDate = f.filter_op === 'date_range';
        var from = existing ? existing.from : '';
        var to = existing ? existing.to : '';
        if (isDate) {
            from = String(from || '').replace(' ', 'T');
            to = String(to || '').replace(' ', 'T');
        }
        var type = isDate ? (f.type === 'DATE' ? 'date' : 'datetime-local') : 'number';
        if (isDate && f.type === 'DATE') { from = from.slice(0, 10); to = to.slice(0, 10); }
        var includeLow = existing ? existing.include_low !== false : true;
        var includeHigh = existing ? existing.include_high !== false : true;
        var body = '<div class="ex-row"><span class="ex-label">ОТ</span><input class="ex-input" data-from type="' + type +
            '" step="any" value="' + esc(from) + '" style="flex:1"></div>' +
            '<label class="ex-check"><input type="checkbox" data-il' + (includeLow ? ' checked' : '') + '><span>включая нижнюю границу</span></label>' +
            '<div class="ex-row"><span class="ex-label">ДО</span><input class="ex-input" data-to type="' + type +
            '" step="any" value="' + esc(to) + '" style="flex:1"></div>' +
            '<label class="ex-check"><input type="checkbox" data-ih' + (includeHigh ? ' checked' : '') + '><span>включая верхнюю границу</span></label>' +
            '<p class="ex-note" data-err></p>';
        var foot = removeButton(index) + '<span class="ex-grow"></span><button type="button" class="ex-btn" data-close>Отмена</button>' +
            '<button type="button" class="ex-run" data-apply>Применить</button>';
        var modal = openModal('Фильтр: ' + f.name, isDate ? 'Диапазон дат и времени.' : 'Диапазон значений.', body, foot);
        // datetime-local удаляет нулевые секунды при чтении value. При открытии без
        // изменений сохраняем точную исходную границу, включая 00:00:00.000.
        var initialFrom = modal.querySelector('[data-from]').value;
        var initialTo = modal.querySelector('[data-to]').value;
        modal.addEventListener('click', function (event) {
            if (event.target.closest('[data-remove]')) {
                state.filters.splice(index, 1);
                closeModal();
                changed();
                return;
            }
            if (!event.target.closest('[data-apply]')) return;
            var low = modal.querySelector('[data-from]').value;
            var high = modal.querySelector('[data-to]').value;
            var err = modal.querySelector('[data-err]');
            if (low === '' || high === '') { err.textContent = 'Заполните обе границы.'; err.classList.add('is-error'); return; }
            if (existing && type === 'datetime-local') {
                if (low === initialFrom) low = from;
                if (high === initialTo) high = to;
            }
            var filter = {
                field: f.id, op: f.filter_op,
                from: isDate ? low : Number(low), to: isDate ? high : Number(high),
                include_low: modal.querySelector('[data-il]').checked,
                include_high: modal.querySelector('[data-ih]').checked
            };
            if (!isDate && (isNaN(filter.from) || isNaN(filter.to))) { err.textContent = 'Нужны числа.'; err.classList.add('is-error'); return; }
            if (filter.to < filter.from) { err.textContent = '«До» меньше «от».'; err.classList.add('is-error'); return; }
            saveFilter(filter, index);
        });
    }

    // ==================== построение ====================

    function setBuilding(on) {
        state.building = on;
        el.refresh.disabled = on;
        el.refresh.textContent = on ? 'Обновляю…' : 'Обновить';
    }

    function cancelBuild() {
        clearTimeout(state.buildTimer);
        state.buildTimer = null;
        state.buildId++;
        if (state.request) state.request.abort();
        state.request = null;
        setBuilding(false);
    }

    function ready() {
        return (state.rows.length || state.columns.length) && (state.measures.length || state.listOnly);
    }

    function showIdle() {
        if (state.building) return;
        var problem = layoutProblem();
        if (problem || state.reviewing) {
            setMsg('error', '<span class="ex-msg-t">Проверьте схему отчёта</span>' +
                esc(problem || state.reviewing) +
                (!problem && state.reviewing ? '<br><button type="button" class="ex-btn" data-accept>Применить изменения к копии</button>' : ''));
        } else if (ready() && state.paused) {
            setMsg('cube', '<span class="ex-msg-t">Расчёт на паузе</span>Нажмите «Обновить» для расчёта по выбранным полям.');
        } else {
            setMsg('cube', '<span class="ex-msg-t">Соберите отчёт</span>Выберите поля в строках или столбцах. ' +
                'Отчёт построится сам после добавления показателя. Для уникальных сочетаний выберите «Список без показателей».');
        }
        if (el.cube) el.cube.setMode('idle');
    }

    // Текст ошибки: сервер прислал причину — она (тайм-аут iiko сервер называет сам: «iiko не
    // ответил за 120 с. Сузьте период…», core/olap_client.py); ответа нет совсем или прокси не
    // дождался сервера (5xx без JSON) — просьба сократить период.
    function errorText(err) {
        if (err.data && err.data.error) return err.data.error;
        if (!err.status || err.status >= 500) return 'iiko не успел ответить — сократите период';
        return err.message;
    }

    function showError(err, retry) {
        state.retry = retry || null;
        var extra = '';
        if (err.code === 'too_many_rows' || err.code === 'too_many_cells') {
            extra = '<br><button type="button" class="ex-btn" data-export>Выгрузить в Excel</button>';
        } else if (err.status === 401) {
            extra = '<br><a class="ex-btn" href="/login?next=/explorer">Войти заново</a>';
        } else if (err.status !== 400) {
            // Кнопки «Построить» нет: после сбоя (iiko не ответил, сеть) — повтор того же отчёта.
            extra = '<br><button type="button" class="ex-btn" data-retry>Повторить</button>';
        }
        var title = retry ? 'Не удалось открыть отчёт' : 'Отчёт не построен';
        setMsg('error', '<span class="ex-msg-t">' + title + '</span>' +
            esc(retry ? (err.message || 'Не удалось загрузить список полей.') : errorText(err)) + extra);
    }

    // Построить через паузу: серия правок или шагов полосы — одно построение (Р5). Отчёт без поля
    // или показателя не строится — на его месте подсказка «Соберите отчёт».
    function scheduleBuild(ms) {
        cancelBuild();
        if (!ready() || layoutProblem() || state.reviewing) {
            resetResult();
            renderContext();
            showIdle();
            return;
        }
        var key = configKey();
        if (state.frozen && state.frozen.key === key) {
            state.result = state.frozen.data;
            state.resultKey = key;
            state.frozen = null;
        }
        if (state.result && state.resultKey === key) {
            el.msg.hidden = true;
            if (state.loadedView) {
                restoreView(state.result, state.loadedView);
                renderResult();
            }
            renderContext();
            return;
        }
        if (state.paused) {
            if (state.result) {
                state.loadedView = viewConfig();
                state.frozen = { key: state.resultKey, data: state.result };
                state.result = null;
                state.resultKey = null;
            }
            if (state.frozen) el.msg.hidden = true;
            else showIdle();
            renderContext();
            return;
        }
        state.buildTimer = setTimeout(function () { state.buildTimer = null; build(); }, ms || 0);
    }

    function build(manual) {
        if (state.building) return;
        cancelBuild();
        state.retry = null;
        if (!ready() || layoutProblem() || state.reviewing) {
            showIdle();
            return;
        }
        var id = state.buildId;
        var key = configKey();
        var view = state.loadedView || (state.result ? viewConfig() : null);
        var payload = requestPayload('pivot');
        if (manual) payload.refresh = true;
        state.request = typeof AbortController !== 'undefined' ? new AbortController() : null;
        function current() { return id === state.buildId && key === configKey() && ready(); }
        setBuilding(true);
        renderContext();
        if (!state.result && !state.frozen) setMsg('cube', '<span class="ex-msg-t">Строю отчёт за ' + esc((periodDates() || {}).title || 'период') +
            '…</span>Сервер запрашивает данные у iiko. Большие отчёты за год строятся до минуты.');
        if (el.cube) el.cube.setMode('building');
        api('POST', '/api/explorer/report', payload, state.request && state.request.signal).then(function (data) {
            if (!current()) return;
            state.frozen = null;
            state.result = Grid.prepare(data);
            state.resultKey = key;
            restoreView(state.result, state.loadedView || view);
            persist();
            state.maxRows = ROWS_STEP;
            state.unfold = true;
            el.msg.hidden = true;
            renderResult();
            renderContext();
        }).catch(function (err) {
            if (!current()) return;
            resetResult();
            el.result.hidden = true;
            showError(err);
            renderContext();
        }).then(function () {
            if (id !== state.buildId) return;
            state.request = null;
            setBuilding(false);
            renderContext();
        });
    }

    function renderResult() {
        var result = state.result;
        if (!result) return;
        el.result.hidden = false;
        var fields = result.fields;
        // Пустой ответ iiko — прямое сообщение вместо таблицы из одной строки «Итого —».
        var empty = result.list_only ? !result.list_rows.length :
            (fields.rows.length ? !(result.tree.ch && result.tree.ch.length) : !result.columns.length);
        var shown = { shown: 0, visible: 0 };
        var drill = !!window.ExplorerChecks && !empty && !result.list_only && !state.nativeId &&
            (state.type === 'SALES' || state.type === 'DELIVERIES');
        el.drillNote.hidden = !drill;
        el.chart.hidden = empty || !!result.list_only || !Grid.chart;
        if (!el.chart.hidden && state.unfold) {
            var previous = el.chartMeasure.value;
            el.chartMeasure.innerHTML = fields.measures.map(function (item) {
                return '<option value="' + esc(item.id) + '">' + esc(item.name) + '</option>';
            }).join('');
            if (state.measures.indexOf(previous) >= 0) el.chartMeasure.value = previous;
        }
        if (empty) {
            if (window.ExplorerViewport) window.ExplorerViewport.dispose(el.gridWrap);
            el.gridWrap.innerHTML = '<div class="ex-msg"><span class="ex-msg-t">Нет данных</span>За ' +
                esc(ruDate(result.meta.date_from)) + ' — ' + esc(ruDate(result.meta.date_to)) + ' в iiko нет строк с ' +
                'такими фильтрами. Проверьте период и фильтры (в том числе «не удалено»).</div>';
        } else {
            var projection = !result.list_only && Grid.project ? Grid.project(result, state) : null;
            shown = Grid.render(el.gridWrap, result, {
                shares: state.shares, sort: state.sort, expanded: state.expanded, rowDepth: state.rowDepth,
                defaultOpen: state.defaultOpen, maxRows: state.maxRows, drill: drill,
                filterable: workspace && workspace.filterable, projection: projection,
                selectedOnly: workspace && workspace.selectedOnly, onWindow: workspace && workspace.onWindow
            });
            // Только свежий ответ: сортировка, раскрытие групп и «Показать ещё» — без анимации.
            if (state.unfold && Cube) Cube.unfold(el.gridWrap);
        }
        state.unfold = false;
        var leaves = result.leaf_count || 0;
        var parts = [];
        if (fields.rows.length || result.list_only) parts.push(leaves + ' ' + plural(leaves, 'строка', 'строки', 'строк'));
        if (projection) {
            var numeric = (projection.columns.length + 1) * projection.measures.length;
            var full = (result.columns.length + 1) * fields.measures.length;
            parts.push(numeric === full ? numeric + ' ' + plural(numeric, 'столбец', 'столбца', 'столбцов') :
                numeric + ' из ' + full + ' столбцов');
        }
        var meta = result.meta;
        el.resultT.title = 'Учётный период ' + ruDate(meta.date_from) + ' — ' + ruDate(meta.date_to);
        el.resultT.textContent = parts.join(' · ');
        el.shares.querySelectorAll('[data-share]').forEach(function (b) {
            b.classList.toggle('is-on', b.dataset.share === state.shares);
            b.setAttribute('aria-pressed', String(b.dataset.share === state.shares));
        });
        el.shares.hidden = empty || result.list_only || !fields.measures.some(function (m) { return m.shareable || m.kind === 'sum'; });
        var hasGroups = !empty && !result.list_only && fields.rows.length > 1;
        el.expand.hidden = !hasGroups;
        el.collapse.hidden = !hasGroups;
        if (shown.visible > shown.shown) {
            el.more.hidden = false;
            el.more.innerHTML = 'Показаны первые ' + shown.shown + ' строк из ' + shown.visible + '. ' +
                '<button type="button" class="ex-link" data-more>Показать ещё ' + ROWS_STEP + '</button> или ' +
                '<button type="button" class="ex-link" data-export>выгрузить в Excel</button>.';
        } else {
            el.more.hidden = true;
        }
        el.warnings.innerHTML = (result.warnings || []).map(function (w) {
            return '<div class="ex-warn">' + esc(w) + '</div>';
        }).join('');
        el.how.innerHTML = howHtml(result);
        if (workspace) workspace.draw(projection, empty);
        renderChart();
        renderContext();
    }

    function renderChart() {
        if (!el.chart.open || el.chart.hidden || !state.result) return;
        var index = Math.max(0, state.measures.indexOf(el.chartMeasure.value));
        Grid.chart(el.chartRows, state.result, index, state.shares);
    }

    function howHtml(result) {
        var meta = result.meta;
        var fields = result.fields;
        var names = function (ids) {
            return ids.map(function (id) {
                var f = fields.measures.filter(function (m) { return m.id === id; })[0];
                return '«' + esc(f ? f.name : id) + '»';
            }).join(', ');
        };
        var html = '<p><b>Период:</b> ' + esc(ruDate(meta.date_from)) + ' — ' + esc(ruDate(meta.date_to)) +
            ' включительно' + (meta.period_title ? ' (' + esc(meta.period_title) + ')' : '') + ', по полю «' +
            esc(meta.date_field_name) + '». В iiko уходит граница «до ' + esc(ruDate(meta.date_to_exclusive)) +
            '»: iiko её не включает, поэтому к последнему дню прибавляется день.</p>';
        html += '<p><b>Фильтры:</b> ' + (meta.filters.length ? '</p><ul>' + meta.filters.map(function (f) {
            return '<li>' + esc(f) + '</li>';
        }).join('') + '</ul>' : 'нет.</p>');
        if (meta.totals.sum.length) {
            html += '<p><b>Суммируемые показатели</b> ' + names(meta.totals.sum) +
                '. При наличии сводных итогов используется ответ iiko.</p>';
        }
        if (meta.totals.server.length) {
            html += '<p><b>Итоги iiko</b> ' + names(meta.totals.server) +
                '. В P&amp;L учитывается знак вклада счёта. Одно блюдо или чек могут входить в несколько групп.</p>';
        }
        if (result.list_only) html += '<p>По одной строке на уникальное сочетание полей. Итоги не рассчитываются.</p>';
        else html += '<p>Доли считаются от ближайшего подытога строки или столбца. Для доли рядом с суммой ' +
            'добавьте после неё показатель «% по столбцу» или «% по строке».</p>';
        if (!state.nativeId) html += '<p><b>Запрос к iiko</b> (POST /v2/reports/olap). Строки и столбцы передаются раздельно.</p>';
        if (state.nativeId) html += '<p>Использован GET /v2/reports/olap/byPresetId. Отбор и раскладку задаёт iikoOffice.</p>';
        meta.requests.forEach(function (r) {
            html += '<p>' + esc(r.name) + ' — ' + esc(r.purpose) + ':</p><pre class="ex-code">' +
                esc(JSON.stringify(r.body, null, 2)) + '</pre>';
        });
        html += '<p>Данные iiko на ' + esc(meta.fetched_at || '—') + ' МСК' + (meta.cached ? ' (из кэша сервера, не старше 10 минут)' : '') +
            '. ' + (meta.catalog_note ? esc(meta.catalog_note) : 'Каталог полей — живой список iiko.') + '</p>';
        return html;
    }

    // ==================== Excel ====================

    function exportExcel() {
        if (state.exporting || state.frozen || (state.result && state.resultKey !== configKey())) return;
        if (!state.rows.length && !state.columns.length) { toast('Добавьте поле в строки или столбцы.'); return; }
        if (!ready() || state.reviewing || layoutProblem()) {
            toast(layoutProblem() || 'Сначала проверьте схему отчёта.'); return;
        }
        var payload = requestPayload(null);
        var meta = state.result && state.result.meta;
        if (meta && meta.snapshot_id && state.resultKey === configKey()) payload.snapshot_id = meta.snapshot_id;
        state.exporting = true;
        el.excel.disabled = true;
        toast('Готовлю Excel — строю отчёт в iiko…', 60000);
        fetch('/api/explorer/export', {
            method: 'POST', credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        }).then(function (response) {
            if (!response.ok) {
                return response.json().catch(function () { return {}; }).then(function (data) {
                    throw new Error(data.error || ('Сервер ответил ' + response.status));
                });
            }
            var disposition = response.headers.get('Content-Disposition') || '';
            var match = /filename="([^"]+)"/.exec(disposition);
            return response.blob().then(function (blob) {
                var url = URL.createObjectURL(blob);
                var link = document.createElement('a');
                link.href = url;
                link.download = match ? match[1] : 'olap.xlsx';
                document.body.appendChild(link);
                link.click();
                link.remove();
                setTimeout(function () { URL.revokeObjectURL(url); }, 2000);
                toast('Файл сохранён: ' + link.download);
            });
        }).catch(function (err) {
            toast('Excel не выгружен: ' + err.message, 7000);
        }).then(function () { state.exporting = false; renderContext(); });
    }

    // ==================== сохранение и открытие ====================

    // «Сумма со скидкой, Чеков · Группа блюда 1-го уровня / Со склада» — черновик имени.
    function suggestName() {
        var parts = state.measures.slice(0, 2).map(fieldName);
        if (state.listOnly) parts = ['Список'];
        var by = state.rows.concat(state.columns).slice(0, 3).map(fieldName);
        return (parts.join(', ') + (by.length ? ' · ' + by.join(' / ') : '')).slice(0, 120);
    }

    function savedMeta(report) {
        return { id: report.id, name: report.name, visibility: report.visibility || 'shared',
            can_edit: report.can_edit !== false };
    }

    function openSave() {
        if (!ready() || state.reviewing || layoutProblem()) {
            toast(layoutProblem() || 'Сначала проверьте схему отчёта.');
            return;
        }
        var saved = state.saved;
        var copyOnly = saved && saved.can_edit === false;
        var saveDates = periodDates() || {};
        var savePreset = currentConfig().period.preset;
        var body = '<input type="text" class="ex-input" data-name maxlength="120" value="' +
            esc(saved ? saved.name : suggestName()) + '" aria-label="Название отчёта">' +
            (copyOnly ? '<p class="ex-note">Общий отчёт другого автора. Вы сохраните свою копию.</p>' :
                (saved ? '<label class="ex-check"><input type="checkbox" data-new><span>Сохранить как новый отчёт ' +
                '(«' + esc(saved.name) + '» не изменится)</span></label>' : '')) +
            (boot.user_id == null ? '' : '<label class="ex-check"><input type="checkbox" data-private' +
                (saved && saved.visibility === 'private' ? ' checked' : '') +
                '><span>Личный отчёт — виден только мне</span></label>' +
                '<p class="ex-note">Общий отчёт и выбранные значения фильтров видят все пользователи сервиса. ' +
                'Новый отчёт может менять и удалять его автор.</p>') +
            '<p class="ex-note">Сохраняются поля, фильтры, доли, сортировка, раскрытие групп и период полосы' + (savePreset
                ? ' — как «' + esc((presetRow(savePreset) || {}).title || savePreset) + '»: при открытии даты пересчитаются.'
                : ' — как даты ' + esc(ruDate(saveDates.from)) + ' — ' + esc(ruDate(saveDates.to)) + '.') +
            ' При открытии период отчёта станет общим выбором сайта. В отчёт попадёт бар, выбранный в полосе, ' +
            'с учётом настроек фильтра. Данные при открытии строятся заново из iiko.</p>' +
            '<p class="ex-note is-error" data-err></p>';
        var foot = '<span class="ex-grow"></span><button type="button" class="ex-btn" data-close>Отмена</button>' +
            '<button type="button" class="ex-run" data-ok>Сохранить</button>';
        var modal = openModal(saved ? 'Сохранить отчёт' : 'Сохранить новый отчёт', '', body, foot);
        modal.querySelector('[data-ok]').addEventListener('click', function () {
            var name = modal.querySelector('[data-name]').value.trim();
            var asNew = copyOnly || (modal.querySelector('[data-new]') && modal.querySelector('[data-new]').checked);
            if (!name) { modal.querySelector('[data-err]').textContent = 'Введите название.'; return; }
            var payload = { name: name, config: currentConfig() };
            if (saved && !asNew) payload.id = saved.id;
            var privacy = modal.querySelector('[data-private]');
            if (privacy) payload.visibility = privacy.checked ? 'private' : 'shared';
            var submit = modal.querySelector('[data-ok]');
            if (submit.disabled) return;
            submit.disabled = true;
            api('POST', '/api/explorer/saved', payload).then(function (data) {
                if (!modal.isConnected) return;
                state.saved = savedMeta(data.report);
                state.origin = null;
                closeModal();
                setUrlReport(data.report.id);
                if (payload.config.period.preset && K && K.writeUrlPeriod) K.writeUrlPeriod(null);
                persist();
                renderContext();
                toast('Отчёт «' + data.report.name + '» сохранён.');
            }).catch(function (err) {
                submit.disabled = false;
                modal.querySelector('[data-err]').textContent = err.message;
            });
        });
    }

    function setUrlReport(id) {
        try {
            var url = new URL(window.location.href);
            if (id) url.searchParams.set('report', id);
            else url.searchParams.delete('report');
            window.history.replaceState(null, '', url.toString());
        } catch { /* старый браузер: ссылка просто не обновится */ }
    }

    function periodText(config) {
        var p = config.period;
        if (!p) return 'период панели';
        if (p.preset) {
            var found = (boot.periods || []).filter(function (x) { return x.id === p.preset; })[0];
            return found ? found.title : p.preset;
        }
        return ruDate(p.from) + ' — ' + ruDate(p.to);
    }

    function openOpen() {
        var body = '<div class="ex-row"><span class="ex-seg" data-tabs>' +
            '<button type="button" data-tab="saved" class="is-on">Сохранённые в сервисе</button>' +
            '<button type="button" data-tab="iiko">Из iikoOffice</button></span></div>' +
            '<input class="ex-search" type="search" data-find-report autocomplete="off" placeholder="Найти отчёт…" aria-label="Найти отчёт">' +
            '<div class="ex-library-controls"><button type="button" data-list-mode="all" aria-pressed="true">Все</button>' +
            '<button type="button" data-list-mode="pinned">Закреплённые</button>' +
            '<button type="button" data-list-mode="recent">Недавние</button><span data-found-reports role="status"></span></div>' +
            '<div data-pane><div class="ex-note">Загружаю…</div></div>';
        var modal = openModal('Открыть отчёт', '', body, '');
        var pane = modal.querySelector('[data-pane]');
        var library = window.ExplorerLibrary.create(modal, boot.user_id);
        var tab = 'saved';
        var cache = {};

        function drawSaved(reports) {
            if (!reports.length) {
                pane.innerHTML = '<div class="ex-note">Сохранённых отчётов пока нет. Соберите отчёт и нажмите «Сохранить».</div>';
                return;
            }
            pane.innerHTML = reports.map(function (r) {
                return '<div class="ex-saved-row"><button type="button" class="ex-list-item" data-open="' + esc(r.id) + '">' +
                    '<span class="ex-list-t">' + esc(r.name) + '<span class="ex-list-s">' +
                    (r.visibility === 'private' ? 'Личный' : 'Общий') + (r.can_edit === false ? ' · только копия' : '') +
                    ' · ' + esc(typeTitle(r.config.report_type)) + ' · ' + esc(periodText(r.config)) +
                    ' · изменён ' + esc(r.updated_at || '') + ', ' + esc(r.updated_by || '') + '</span></span></button>' +
                    (r.can_edit === false ? '' : '<button type="button" class="ex-x ex-list-del" data-del="' + esc(r.id) +
                    '" aria-label="Удалить" title="Удалить отчёт">×</button>') + '</div>';
            }).join('');
        }
        function drawIiko(data) {
            var presets = data.presets || [];
            if (!presets.length) {
                pane.innerHTML = '<div class="ex-note">В iikoOffice нет сохранённых OLAP-отчётов. Соберите отчёт в ' +
                    'iikoOffice («OLAP-отчёт по продажам» → «Сохранить») — он появится здесь.</div>';
                return;
            }
            pane.innerHTML = '<div class="ex-note">Список iiko на ' + esc(data.fetched_at || '') +
                '. Для неполных шаблонов можно открыть копию для настройки. Запуск после проверки.</div>' +
                presets.map(function (p, i) {
                var status = p.status || (p.supported ? 'full' : 'unavailable');
                var label = { full: 'Все поля доступны', partial: 'Нужна настройка', unavailable: 'Недоступно' }[status];
                return '<div class="ex-preset">' + '<button type="button" class="ex-list-item" data-preset="' + i + '" data-status="' + esc(status) +
                    '"' + (status === 'unavailable' ? ' disabled' : '') + '>' +
                    '<span class="ex-list-t">' + esc(p.name) + '<span class="ex-list-s"><b>' + esc(label) +
                    '</b> · ' + esc(typeTitle(p.report_type)) + ' · ' + esc(periodText(p.config)) +
                    ((p.notes || []).length ? ' · ' + esc(p.notes.join(' ')) : '') + (p.native_available ? ' Для изменения откройте копию.' : '') + '</span></span></button>' +
                    (p.native_available ? '<button type="button" class="ex-btn" data-original="' + i +
                        '">Открыть оригинал · вся сеть</button>' : '') +
                    (p.turnover_config ? '<button type="button" class="ex-btn" data-turnover="' + i +
                        '">Только обороты · без остатков</button>' : '') + '</div>';
            }).join('');
        }
        function load() {
            // Вкладка запоминается на момент запроса: медленный ответ /presets, пришедший
            // после переключения на «Сохранённые», не ляжет в чужую вкладку.
            var requested = tab;
            pane.innerHTML = '';
            library.load(tab, []);
            pane.innerHTML = '<div class="ex-note">Загружаю' + (requested === 'iiko' ? ' список из iiko' : '') + '…</div>';
            var url = requested === 'saved' ? '/api/explorer/saved' : '/api/explorer/presets';
            api('GET', url).then(function (data) {
                cache[requested] = data;
                if (tab !== requested) return;
                if (requested === 'saved') drawSaved(data.reports || []);
                else drawIiko(data);
                library.load(tab, (tab === 'saved' ? data.reports : data.presets) || []);
            }).catch(function (err) {
                if (tab !== requested) return;
                pane.innerHTML = '<div class="ex-note is-error">' + esc(err.message) +
                    '</div><button type="button" class="ex-btn" data-reload>Повторить</button>';
            });
        }
        load();

        modal.addEventListener('click', function (event) {
            var t = event.target;
            if (t.closest('[data-reload]')) { load(); return; }
            var tabBtn = t.closest('[data-tab]');
            if (tabBtn) {
                tab = tabBtn.dataset.tab;
                modal.querySelectorAll('[data-tab]').forEach(function (b) { b.classList.toggle('is-on', b.dataset.tab === tab); });
                load();
                return;
            }
            var openBtn = t.closest('[data-open]');
            if (openBtn) {
                var report = (cache.saved.reports || []).filter(function (r) { return r.id === openBtn.dataset.open; })[0];
                if (!report) return;
                closeModal();
                library.opened('saved', report, openConfig(report.config, { saved: savedMeta(report), updateUrl: true }));
                return;
            }
            var delBtn = t.closest('[data-del]');
            if (delBtn) {
                var id = delBtn.dataset.del;
                var victim = (cache.saved.reports || []).filter(function (r) { return r.id === id; })[0];
                if (!victim || !window.confirm('Удалить отчёт «' + victim.name + '»? Данные iiko не затрагиваются.')) return;
                api('DELETE', '/api/explorer/saved/' + encodeURIComponent(id)).then(function () {
                    if (state.saved && state.saved.id === id) { state.saved = null; setUrlReport(null); renderContext(); persist(); }
                    toast('Отчёт удалён.');
                    load();
                }).catch(function (err) { toast(err.message, 6000); });
                return;
            }
            var turnover = t.closest('[data-turnover]');
            if (turnover) {
                var cash = cache.iiko.presets[Number(turnover.dataset.turnover)];
                closeModal();
                library.opened('iiko', cash, openConfig(cash.turnover_config, { updateUrl: true,
                    origin: 'Только обороты без остатков · «' + cash.name + '»' }));
                return;
            }
            var original = t.closest('[data-original]');
            if (original) {
                var source = cache.iiko.presets[Number(original.dataset.original)];
                closeModal();
                library.opened('iiko', source, openConfig(source.config, { updateUrl: true, nativeId: source.id,
                    origin: 'Из iikoOffice: «' + source.name + '»' }));
                return;
            }
            var presetBtn = t.closest('[data-preset]');
            if (presetBtn && !presetBtn.disabled) {
                var preset = cache.iiko.presets[Number(presetBtn.dataset.preset)];
                closeModal();
                var partial = !preset.supported || (preset.notes || []).length;
                library.opened('iiko', preset, openConfig(preset.config, { updateUrl: true,
                    origin: (partial ? 'Копия для настройки' : 'Из iikoOffice') + ': «' + preset.name + '»',
                    reviewing: partial ? (preset.notes || []).join(' ') || 'Проверьте условия шаблона.' : null
                }));
            }
        });
    }

    function resetResult() {
        if (window.ExplorerViewport) window.ExplorerViewport.dispose(el.gridWrap);
        state.frozen = null;
        state.result = null;
        state.resultKey = null;
        el.result.hidden = true;
    }

    // ==================== перетаскивание ====================

    function dropIndex(zone, event) {
        var chips = Array.prototype.slice.call(el.zoneBody[zone].querySelectorAll('.ex-chip'));
        for (var i = 0; i < chips.length; i++) {
            var rect = chips[i].getBoundingClientRect();
            var sameLine = event.clientY >= rect.top && event.clientY <= rect.bottom;
            if ((sameLine && event.clientX < rect.left + rect.width / 2) || event.clientY < rect.top) return i;
        }
        return chips.length;
    }

    // Перенос поля в другую зону (перетаскиванием): поле сначала снимается с прежнего
    // места, затем проверяется для новой зоны; не подошло — всё возвращается как было.
    function moveField(drag, zone, index) {
        var backup = { rows: state.rows.slice(), columns: state.columns.slice(), measures: state.measures.slice() };
        if (drag.from && drag.from !== zone) {
            var at = state[drag.from].indexOf(drag.id);
            if (at >= 0) state[drag.from].splice(at, 1);
        }
        var problem = checkAdd(zone, fieldOf(drag.id));
        if (problem) {
            state.rows = backup.rows;
            state.columns = backup.columns;
            state.measures = backup.measures;
            toast(problem, 5000);
            return;
        }
        addField(zone, drag.id, index);
    }

    function bindDrag() {
        document.addEventListener('dragstart', function (event) {
            var field = event.target.closest && event.target.closest('.ex-field[draggable="true"]');
            var chipEl = event.target.closest && event.target.closest('.ex-chip[draggable="true"]');
            if (field) {
                state.drag = { id: field.dataset.id, from: null };
            } else if (chipEl) {
                state.drag = { id: chipEl.dataset.id, from: chipEl.dataset.zone, index: Number(chipEl.dataset.index) };
                chipEl.classList.add('is-dragging');
            } else {
                return;
            }
            try { event.dataTransfer.setData('text/plain', state.drag.id); } catch { /* IE */ }
            event.dataTransfer.effectAllowed = 'move';
        });
        document.addEventListener('dragend', function () {
            state.drag = null;
            document.querySelectorAll('.ex-chip.is-dragging').forEach(function (c) { c.classList.remove('is-dragging'); });
            document.querySelectorAll('.ex-zone.is-drop').forEach(function (z) { z.classList.remove('is-drop'); });
        });
        document.querySelectorAll('.ex-zone').forEach(function (zoneEl) {
            var zone = zoneEl.dataset.zone;
            zoneEl.addEventListener('dragover', function (event) {
                if (!state.drag) return;
                event.preventDefault();
                zoneEl.classList.add('is-drop');
            });
            zoneEl.addEventListener('dragleave', function (event) {
                if (!zoneEl.contains(event.relatedTarget)) zoneEl.classList.remove('is-drop');
            });
            zoneEl.addEventListener('drop', function (event) {
                event.preventDefault();
                zoneEl.classList.remove('is-drop');
                var drag = state.drag;
                state.drag = null;
                if (!drag) return;
                if (zone === 'filters') {
                    if (drag.from === 'filters') return;
                    addField('filters', drag.id);
                    return;
                }
                var index = dropIndex(zone, event);
                if (drag.from === zone) {
                    var list = state[zone];
                    var item = list.splice(drag.index, 1)[0];
                    if (drag.index < index) index -= 1;
                    list.splice(index, 0, item);
                    changed();
                    return;
                }
                if (drag.from === 'filters') return;
                moveField(drag, zone, index);
            });
        });
    }

    // ==================== события ====================

    function closePicker() {
        state.pendingZone = null;
        el.fields.classList.remove('is-open');
        renderFields();
    }

    function bind() {
        el.catcher.addEventListener('click', closeMenus);
        el.typeBtn.addEventListener('click', function () {
            if (!el.typeMenu.hidden) { closeMenus(); return; }
            buildTypeMenu();
            openMenu(el.typeMenu);
        });
        el.typeMenu.addEventListener('click', function (event) {
            var btn = event.target.closest('[data-type]');
            if (btn) changeType(btn.dataset.type);
        });
        el.refresh.addEventListener('click', function () { build(true); });
        el.pause.addEventListener('click', function () {
            state.paused = !state.paused;
            el.pause.setAttribute('aria-pressed', String(state.paused));
            el.pause.textContent = state.paused ? 'Возобновить' : 'Пауза';
            if (state.paused && state.building) cancelBuild();
            renderContext();
            scheduleBuild(0);
        });
        el.listOnly.addEventListener('click', function () {
            if (state.measures.length) return;
            state.listOnly = !state.listOnly;
            state.shares = 'none';
            changed();
        });
        el.scope.addEventListener('change', function () {
            state.barField = el.scope.value;
            changed();
        });
        el.excel.addEventListener('click', exportExcel);
        el.save.addEventListener('click', openSave);
        el.copyNative.addEventListener('click', function () {
            if (!state.nativeId) return;
            state.nativeId = null;
            state.origin = 'Копия для настройки';
            state.reviewing = 'Оригинал не изменится. Проверьте поля и условия новой копии.';
            cancelBuild();
            resetResult();
            renderAll();
            persist();
        });
        el.open.addEventListener('click', openOpen);

        el.fieldSearch.addEventListener('input', function () {
            state.search = el.fieldSearch.value;
            renderFields();
        });
        el.fieldList.addEventListener('toggle', function (event) {
            var group = event.target.closest && event.target.closest('.ex-group');
            if (group) state.openGroups[group.dataset.group] = group.open;
        }, true);
        el.fieldList.addEventListener('click', function (event) {
            var btn = event.target.closest('.ex-field');
            if (!btn) return;
            if (state.pendingZone) {
                var zone = state.pendingZone;
                if (addField(zone, btn.dataset.id)) {
                    closePicker();
                }
                return;
            }
            openFieldPop(btn.dataset.id, btn);
        });
        el.pop.addEventListener('click', function (event) {
            var btn = event.target.closest('[data-add]');
            if (!btn || btn.disabled) return;
            var id = el.pop.dataset.id;
            closePop();
            addField(btn.dataset.add, id);
            if (isNarrow()) el.fields.classList.remove('is-open');
        });
        document.querySelectorAll('.ex-zone-body').forEach(function (body) {
            body.addEventListener('click', function (event) {
                var chipEl = event.target.closest('.ex-chip');
                if (!chipEl) return;
                var zone = chipEl.dataset.zone;
                var index = Number(chipEl.dataset.index);
                var act = event.target.closest('button') && event.target.closest('button').dataset.act;
                if (act === 'filter') { addField('filters', chipEl.dataset.id); return; }
                if (act === 'remove') { removeFromZone(zone, index); return; }
                if (act === 'left') { moveInZone(zone, index, -1); return; }
                if (act === 'right') { moveInZone(zone, index, 1); return; }
                if (zone === 'filters') openFilterEditor(chipEl.dataset.id, index);
            });
        });
        document.querySelectorAll('[data-add]').forEach(function (btn) {
            if (!btn.classList.contains('ex-zone-add')) return;
            btn.addEventListener('click', function () {
                if (state.pendingZone === btn.dataset.add) { closePicker(); return; }
                state.pendingZone = btn.dataset.add;
                state.search = el.fieldSearch.value = '';
                el.fields.classList.add('is-open');
                renderFields();
                el.fieldList.scrollTop = 0;
                el.fieldSearch.focus({ preventScroll: true });
            });
        });
        el.fieldsClose.addEventListener('click', closePicker);

        el.sessions.addEventListener('click', function () { addField('filters', 'SessionID'); });
        el.chart.addEventListener('toggle', renderChart);
        el.chartMeasure.addEventListener('change', renderChart);
        el.gridWrap.addEventListener('keydown', function (event) {
            if ((event.key === 'Enter' || event.key === ' ') && event.target.matches('[data-drill], th[tabindex]')) {
                event.preventDefault();
                event.target.click();
            }
        });
        el.shares.addEventListener('click', function (event) {
            var btn = event.target.closest('[data-share]');
            if (!btn) return;
            state.shares = btn.dataset.share;
            persist();
            renderResult();
        });
        el.expand.addEventListener('click', function () {
            state.rowDepth = null;
            state.defaultOpen = true;
            state.expanded = {};
            persist();
            renderResult();
        });
        el.collapse.addEventListener('click', function () {
            state.rowDepth = null;
            state.defaultOpen = false;
            state.expanded = {};
            persist();
            renderResult();
        });
        el.gridWrap.addEventListener('click', function (event) {
            if (workspace && workspace.handleGridClick(event)) return;
            var detail = event.target.closest('[data-drill]');
            if (detail && state.result && state.resultKey === configKey()) {
                var rowPath = JSON.parse(detail.closest('tr').dataset.keys || '[]');
                var colPath = state.result.columns[Number(detail.dataset.drill)] || [];
                window.ExplorerChecks.open(state.result, rowPath, colPath, JSON.parse(state.resultKey),
                    { api: api, fieldOf: fieldOf, openModal: openModal, esc: esc, grid: Grid, toast: toast, limits: boot.limits });
                return;
            }
            var th = event.target.closest('thead th');
            if (!th || (th.classList.contains('ex-colkey') && th.dataset.m === undefined)) return;
            if (th.dataset.listField) {
                var field = th.dataset.listField;
                state.sort = state.sort && state.sort.field === field
                    ? (state.sort.dir === 1 ? { type: 'list', dir: -1, field: field } : null)
                    : { type: 'list', dir: 1, field: field };
            } else if (th.dataset.sort === 'label') {
                state.sort = state.sort && state.sort.type === 'label'
                    ? (state.sort.dir === 1 ? { type: 'label', dir: -1 } : null)
                    : { type: 'label', dir: 1 };
            } else if (th.dataset.m !== undefined) {
                var col = Number(th.dataset.col);
                var m = Number(th.dataset.m);
                var same = state.sort && state.sort.type === 'measure' && state.sort.col === col && state.sort.m === m;
                state.sort = same ? (state.sort.dir === -1 ? { type: 'measure', col: col, m: m, dir: 1 } : null)
                    : { type: 'measure', col: col, m: m, dir: -1 };
            }
            persist();
            renderResult();
        });
        el.result.addEventListener('click', function (event) {
            if (event.target.closest('[data-more]')) {
                state.maxRows += ROWS_STEP;
                renderResult();
            } else if (event.target.closest('[data-export]')) {
                exportExcel();
            }
        });
        el.msg.addEventListener('click', function (event) {
            if (event.target.closest('[data-export]')) exportExcel();
            else if (event.target.closest('[data-accept]') && !layoutProblem()) {
                state.reviewing = null;
                state.saved = null;
                persist();
                renderContext();
                scheduleBuild(0);
            } else if (event.target.closest('[data-retry]')) {
                if (state.retry) state.retry();
                else build(true);
            }
        });
        el.modalBack.addEventListener('click', function () { closeModal(); });
        el.modal.addEventListener('click', function (event) {
            if (event.target.closest('[data-close]')) closeModal();
        });
        document.addEventListener('click', function (event) {
            if (!el.pop.hidden && !el.pop.contains(event.target) &&
                    !event.target.closest('.ex-field, [data-member], [data-column-member], #exMetricEdit, #exFilters')) closePop();
        });
        document.addEventListener('keydown', function (event) {
            if (event.key === 'Escape') {
                closeMenus();
                closePop();
                closeModal();
                if (el.fields.classList.contains('is-open')) {
                    closePicker();
                }
            } else if (event.key === 'Enter' && (event.ctrlKey || event.metaKey) && el.modal.hidden) {
                build(true);   // построить сейчас, не дожидаясь паузы
            }
        });
        bindDrag();
    }

    // ==================== старт ====================

    function init() {
        el = {
            catcher: $('exCatch'),
            typeBtn: $('exTypeBtn'), typeLabel: $('exTypeLabel'), typeMenu: $('exTypeMenu'),
            open: $('exOpenBtn'), save: $('exSaveBtn'), excel: $('exExcelBtn'),
            listOnly: $('exListOnly'), refresh: $('exRefresh'), pause: $('exPause'),
            scopeBox: $('exScopeBox'), scope: $('exBarField'),
            copyNative: $('exCopyNative'), zones: $('exZones'),
            sessions: $('exSessions'), drillNote: $('exDrillNote'), chart: $('exChart'),
            chartRows: $('exChartRows'), chartMeasure: $('exChartMeasure'),
            context: $('exContext'), fields: $('exFields'), fieldsSrc: $('exFieldsSrc'),
            fieldsClose: $('exFieldsClose'), fieldSearch: $('exFieldSearch'), fieldList: $('exFieldList'),
            msg: $('exMsg'), msgBody: $('exMsgBody'),
            result: $('exResult'), resultT: $('exResultT'), shares: $('exShares'),
            expand: $('exExpand'), collapse: $('exCollapse'), gridWrap: $('exGridWrap'),
            more: $('exMore'), warnings: $('exWarnings'), how: $('exHow'),
            pop: $('exPop'), modal: $('exModal'), modalBack: $('exModalBack'), toast: $('exToast'),
            zoneBody: {}, zoneCount: {}
        };
        ['rows', 'columns', 'measures', 'filters'].forEach(function (zone) {
            el.zoneBody[zone] = document.querySelector('[data-body="' + zone + '"]');
            el.zoneCount[zone] = document.querySelector('[data-count="' + zone + '"]');
        });
        // Без cube.js (не загрузился) страница работает как раньше — без куба.
        el.cube = Cube ? Cube.create($('exCube'), $('exCubeLegend')) : null;
        journal = View.history(state, layoutConfig, function (undo, redo) {
            $('exUndo').disabled = !undo;
            $('exRedo').disabled = !redo;
        });
        if (window.ExplorerWorkspace) {
            workspace = window.ExplorerWorkspace.create({
                state: state, el: el, boot: boot, fieldOf: fieldOf, fieldName: fieldName, esc: esc,
                configKey: configKey, barScope: barScope, saveFilter: saveFilter, addField: addField,
                filterSummary: filterSummary,
                closePop: closePop, placePop: placePop, toast: toast, changed: changed, renderFields: renderFields,
                redraw: function () { persist(); renderResult(); },
                step: function (forward) { if (journal.step(forward)) changed(true); },
                apply: function () { build(true); }
            });
        }
        bind();

        var reportId = null;
        try { reportId = new URL(window.location.href).searchParams.get('report'); } catch { reportId = null; }
        var draft = restoreDraft();
        var keepPeriod = hasUrlPeriod();
        function start() {
            if (!reportId) {
                if (draft && draft.config) return openConfig(draft.config, { saved: draft.saved,
                    reviewing: draft.reviewing, origin: draft.origin });
                return openConfig(boot.default);
            }
            var id = ++state.openId;
            return api('GET', '/api/explorer/saved').then(function (data) {
                if (id !== state.openId) return;
                var report = (data.reports || []).filter(function (r) { return r.id === reportId; })[0];
                if (!report) {
                    toast('Сохранённый отчёт по ссылке не найден — открыт отчёт по умолчанию.', 6000);
                    return openConfig(boot.default, { updateUrl: true });
                }
                return openConfig(report.config, { saved: savedMeta(report), keepPeriod: keepPeriod });
            }).catch(function (err) {
                if (id === state.openId) showError(err, start);
            });
        }
        start();
        if (Strip && Strip.onChange) {
            Strip.onChange(function () {
                var period = Strip.get().period;
                if (state.sourcePeriod && (!period || state.sourcePeriod.start !== period.start ||
                        state.sourcePeriod.end !== period.end)) {
                    state.sourcePeriod = null;
                }
                if (!catalog()) return;
                renderContext();
                renderCube();
                scheduleBuild(STRIP_PAUSE_MS);
            });
        }
        renderBar();
    }

    function hasUrlPeriod() {
        if (window.KULTURA_STRIP && window.KULTURA_STRIP.chosenSource !== undefined) {
            return window.KULTURA_STRIP.chosenSource === 'url';
        }
        try {
            var q = new URL(window.location.href).searchParams;
            return !!(q.get('date_from') && q.get('date_to'));
        } catch { return false; }
    }

    // Для теста исполнения (tests/test_explorer_runtime.mjs): связка с полосой и построение.
    window.__explorer = {
        state: state, periodDates: periodDates, presetOf: presetOf, stripPeriodOf: stripPeriodOf,
        applyReportPeriod: applyReportPeriod, barScope: barScope, requestPayload: requestPayload,
        currentConfig: currentConfig, layoutConfig: layoutConfig, changed: changed
    };

    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
    else init();
})();
