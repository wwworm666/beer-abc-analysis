/**
 * ЗАПУСК видов страницы «Маркетинг» в Node с минимальным DOM-стабом.
 *
 *     node tests/test_marketing_runtime.mjs
 *
 * Зачем отдельно от test_marketing_render.mjs: тот проверяет ТЕКСТ файлов
 * (вкладка объявлена, класс описан в CSS, ключ формулы есть). Такой проверкой
 * нельзя поймать ошибку времени выполнения — и она реально прошла мимо:
 * при открытии вкладки «Акции» падало `Cannot read properties of undefined
 * (reading 'from')`, потому что функция вызывалась без обязательного аргумента.
 *
 * Здесь виды по-настоящему исполняются: подставляем document/window/fetch,
 * прогоняем formulas -> common -> charts -> вид, дёргаем Guests.activateTab и
 * проверяем, что в пейне появилась разметка, а не исключение.
 *
 * С 2026-11-01 бар и период страницы — из общей полосы сайта (window.KStrip,
 * templates/shared/scope_strip.html): здесь её заменяет заглушка makeStrip.
 */

import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const read = (p) => fs.readFileSync(path.join(ROOT, p), 'utf8');

let passed = 0;
let failed = 0;
function test(name, fn) {
    try {
        fn();
        passed++;
        console.log(`  ok  ${name}`);
    } catch (e) {
        failed++;
        console.log(`FAIL  ${name}`);
        console.log(`      ${e && e.message}`);
    }
}

// ---------------------------------------------------------------- DOM-стаб
function makeEl(tag) {
    const el = {
        tagName: tag || 'div',
        dataset: {},
        classList: {
            _s: new Set(),
            add(c) { this._s.add(c); },
            remove(c) { this._s.delete(c); },
            toggle(c, on) { if (on) this._s.add(c); else this._s.delete(c); },
            contains(c) { return this._s.has(c); },
        },
        style: {},
        value: '',
        textContent: '',
        innerHTML: '',
        hidden: false,
        listeners: {},
        children: [],
        addEventListener(ev, fn) { (this.listeners[ev] = this.listeners[ev] || []).push(fn); },
        removeEventListener() {},
        appendChild(c) { this.children.push(c); return c; },
        querySelector() { return null; },
        querySelectorAll() { return []; },
        scrollIntoView() {},
        getContext() { return {}; },
        setAttribute() {},
        getAttribute() { return null; },
        click() { (this.listeners.click || []).forEach((f) => f({})); },
    };
    return el;
}

function makeDom() {
    const byId = {};
    // Элементы, которые ищет common.js при инициализации и виды при рендере.
    for (const id of ['pane-summary', 'pane-growth', 'pane-churn', 'pane-activity', 'pane-cohorts',
                      'pane-rfm', 'pane-ltv', 'pane-promo', 'pane-products', 'pane-venues',
                      'pane-never', 'pane-guest',
                      'promoName', 'promoLoad', 'promoGuestRows',
                      'promoGuestNote', 'promoFilter', 'rfmFilter', 'rfmTbody',
                      'rfmMore', 'rfmScatterNote', 'prodRows', 'prodMore']) {
        byId[id] = makeEl(id.startsWith('pane') ? 'div' : 'input');
    }
    // DOMContentLoaded копим: тесты общего бара запускают init страницы сами.
    const ready = [];
    const document = {
        getElementById(id) { return byId[id] || null; },
        querySelector() { return makeEl(); },
        querySelectorAll() { return []; },
        createElement: makeEl,
        addEventListener(ev, fn) { if (ev === 'DOMContentLoaded') ready.push(fn); },
        documentElement: makeEl(),
    };
    return { document, byId, ready };
}

// Заглушка общей полосы сайта (window.KStrip, static/js/shared/period/scope_strip.js): бар и
// период, их смена (setBar / setPeriod — как выбор владельца) и таблица баров сайта.
const AUGUST = { start: '2026-08-01', end: '2026-08-31', granularity: 'month', key: '2026-08-01_2026-08-31' };
function makeStrip(initial) {
    const o = initial || {};
    const strip = {
        bar: o.bar || '',
        period: o.period || AUGUST,
        listeners: [],
        setCalls: [],
        periodCalls: [],
        config: { bars: [
            { key: 'bolshoy', name: 'Большой пр. В.О', short: 'ВО', iiko_name: 'Большой пр. В.О' },
            { key: 'ligovskiy', name: 'Лиговский', short: 'Лиг', iiko_name: 'Лиговский' },
            { key: 'kremenchugskaya', name: 'Кременчугская', short: 'Крем', iiko_name: 'Кременчугская' },
            { key: 'varshavskaya', name: 'Варшавская', short: 'Вар', iiko_name: 'Варшавская' },
        ] },
        get() { return { bar: strip.bar, period: strip.period }; },
        onChange(fn) { strip.listeners.push(fn); },
        emit(type) {
            strip.listeners.forEach((fn) => fn({ type, bar: strip.bar, period: strip.period, cause: 'user' }));
        },
        setBar(key) { strip.setCalls.push(key); strip.bar = key || ''; strip.emit('bar'); },
        setPeriod(period) { strip.periodCalls.push(period); strip.period = period; strip.emit('period'); },
        barInfo(key) { return strip.config.bars.find((b) => b.key === key) || null; },
    };
    return strip;
}

function loadGuests(opts) {
    const { document, byId, ready } = makeDom();
    const fetchCalls = [];
    const sandbox = {
        console,
        setTimeout,
        clearTimeout,
        Promise,
        URLSearchParams,
        JSON,
        Math,
        Date,
        Object,
        Array,
        String,
        Number,
        isNaN,
        parseInt,
        parseFloat,
        document,
        // activateTab пишет хеш через history.replaceState.
        history: { replaceState() {}, pushState() {} },
        location: { hash: '' },
        getComputedStyle: () => ({ getPropertyValue: () => '' }),
        Chart: function () { return { destroy() {} }; },
        fetch(url, init) {
            fetchCalls.push({ url, init });
            const body = (opts && opts.respond && opts.respond(url, init)) || {};
            return Promise.resolve({
                ok: true,
                status: 200,
                json: () => Promise.resolve(body),
            });
        },
    };
    sandbox.window = sandbox;
    sandbox.globalThis = sandbox;
    sandbox.GUESTS_CONFIG = Object.assign({ bars: ['Лиговский', 'Варшавская'] },
                                          (opts && opts.config) || {});
    sandbox.window.GUESTS_CONFIG = sandbox.GUESTS_CONFIG;
    if (opts && opts.strip) sandbox.KStrip = opts.strip;

    const ctx = vm.createContext(sandbox);
    for (const f of ['static/js/shared/period/period_core.js',
                     'static/js/guests/formulas.js',
                     'static/js/guests/common.js',
                     'static/js/guests/sort.js',
                     'static/js/guests/charts.js',
                     ...(opts && opts.views ? opts.views : [])]) {
        vm.runInContext(read(f), ctx, { filename: f });
    }
    // init страницы (как по DOMContentLoaded) — только если тест просит.
    if (opts && opts.init) ready.forEach((fn) => fn());
    return { sandbox, byId, fetchCalls };
}

// Параметры запроса: '/api/guests/rfm?period_type=month&store=x' -> URLSearchParams.
function query(url) {
    return new URLSearchParams(String(url).split('?')[1] || '');
}

// Ответ витрины с meta: venue — бар, по которому сервер посчитал отчёт.
function metaOf(venue, venueName) {
    return { period_label: 'Август 2026', p_start: '2026-08-01', p_end: '2026-08-31', asof: '2026-08-13',
             coverage_from: '2017-12-18', coverage_to: '2026-08-12',
             last_synced_at: '2026-08-13T05:10:00',
             venue: venue || null, venue_name: venueName || null };
}

// ---------------------------------------------------------------- вкладка «Акции»
// Ответ /api/discount-analyze: одна акция «Часы» в Лиговском.
const PROMO_ANSWER = {
    discount_names: ['Часы'],
    total_rows: 2,
    stores_summary: {
        'Часы': [{ store: 'Лиговский', orders_count: 1, guests_count: 1,
                   sum_with_discount: 900, discount_sum: 100 }],
        '__all__': [{ store: 'Лиговский', orders_count: 1, guests_count: 1,
                      sum_with_discount: 900, discount_sum: 100 }],
    },
    discounts: {
        'Часы': [{ card_number: '2001', customer_name: 'Гость', visits: 1,
                   orders: 1, visit_dates: ['2026-07-01'], last_visit: '2026-07-01',
                   first_visit: '2026-07-01', recency_days: 0,
                   frequency_per_week: 1, avg_check: 900,
                   sum_with_discount: 900, discount_sum: 100,
                   stores: ['Лиговский'],
                   dishes: [{ name: 'Пиво', sum_with_discount: 900,
                              discount_sum: 100, store: 'Лиговский',
                              order_num: '1', date: '2026-07-01' }] }],
        '__all__': [{ card_number: '2001', customer_name: 'Гость', visits: 1,
                      orders: 1, visit_dates: ['2026-07-01'],
                      last_visit: '2026-07-01', first_visit: '2026-07-01',
                      recency_days: 0, frequency_per_week: 1, avg_check: 900,
                      sum_with_discount: 900, discount_sum: 100,
                      stores: ['Лиговский'], dishes: [] }],
    },
};
function promoAfter(fn, tag) {
    return new Promise((resolve) => setTimeout(() => {
        try { fn(); } catch (e) {
            failed++;
            passed--;
            console.log('      (' + tag + ') ' + e.message);
        }
        resolve();
    }, 30));
}

test('«Акции»: считаются сразу — за период и бар полосы (имя точки iiko), без своих полей', () => {
    const { sandbox, byId, fetchCalls } = loadGuests({
        views: ['static/js/guests/views-promo.js'], strip: makeStrip({ bar: 'ligovskiy' }), init: true,
        respond: () => PROMO_ANSWER,
    });
    sandbox.Guests.activateTab('promo');
    assert.equal(fetchCalls.length, 1, 'вкладка не пошла в iiko сразу (ответ Р5)');
    assert.ok(fetchCalls[0].url.includes('/api/discount-analyze'), 'запрос ушёл не туда: ' + fetchCalls[0].url);
    assert.equal(fetchCalls[0].init.method, 'POST', 'должен быть POST');
    assert.deepEqual(JSON.parse(fetchCalls[0].init.body),
        { bar: 'Лиговский', date_from: '2026-08-01', date_to: '2026-08-31' },
        'период и точка — из полосы, имя точки — iiko');
    const loading = byId['pane-promo'].innerHTML;
    assert.ok(loading.includes('Запрашиваю iiko за 01.08.2026 — 31.08.2026'), 'нет подписи загрузки');
    for (const gone of ['promoFrom', 'promoTo', 'promoBar', 'Анализировать']) {
        assert.ok(!loading.includes(gone), 'у вкладки снова своё поле: ' + gone);
    }
    return promoAfter(() => {
        const html = byId['pane-promo'].innerHTML;
        assert.ok(html.includes('Выручка без скидки'), 'нет метрик');
        assert.ok(html.includes('По точкам'), 'нет разбивки по точкам');
        assert.ok(html.includes('Гости акции'), 'нет таблицы гостей');
        assert.ok(html.includes('точка: Лиговский'), 'не подписано, по какой точке');
        assert.ok(html.includes('<option value="Часы">Часы</option>'), 'список акций не заполнен');
    }, 'Акции');
});

test('«Акции»: тот же период и бар — из памяти, смена периода в полосе — новый запрос', () => {
    const strip = makeStrip();
    const { sandbox, fetchCalls } = loadGuests({
        views: ['static/js/guests/views-promo.js', 'static/js/guests/views-rfm.js'], strip, init: true,
        respond: (url) => (String(url).includes('discount-analyze') ? PROMO_ANSWER : { meta: metaOf(), data: {} }),
    });
    sandbox.Guests.activateTab('promo');
    return promoAfter(() => {
        sandbox.Guests.activateTab('rfm');
        sandbox.Guests.activateTab('promo');
        const promoCalls = () => fetchCalls.filter((c) => String(c.url).includes('discount-analyze'));
        assert.equal(promoCalls().length, 1, 'возврат на вкладку с тем же выбором снова пошёл в iiko');
        strip.setPeriod({ start: '2026-07-01', end: '2026-07-31', granularity: 'month',
                          key: '2026-07-01_2026-07-31' });
        assert.equal(promoCalls().length, 2, 'смена периода в полосе не пересчитала «Акции»');
        assert.equal(JSON.parse(promoCalls()[1].init.body).date_from, '2026-07-01');
        assert.equal(JSON.parse(promoCalls()[1].init.body).bar, null, '«Все бары» — все точки');
    }, 'Акции, память');
});

test('«Акции»: период длиннее года — не сам, а по кнопке с числом дней', () => {
    const strip = makeStrip({ period: { start: '2024-01-01', end: '2026-08-31', granularity: 'custom',
                                        key: '2024-01-01_2026-08-31' } });
    const { sandbox, byId, fetchCalls } = loadGuests({
        views: ['static/js/guests/views-promo.js'], strip, init: true, respond: () => PROMO_ANSWER,
    });
    sandbox.Guests.activateTab('promo');
    assert.equal(fetchCalls.length, 0, 'многоминутный запрос в iiko ушёл без кнопки');
    const html = byId['pane-promo'].innerHTML.replace(/[\u2009\u00a0]/g, ' ');
    assert.ok(html.includes('сразу — за период до 366 дней') && html.includes('Посчитать за 974 дней'),
        'нет объяснения и кнопки: ' + html.slice(0, 300));
    byId.promoLoad.click();
    assert.equal(fetchCalls.length, 1, 'кнопка не отправила запрос');
    assert.equal(JSON.parse(fetchCalls[0].init.body).date_from, '2024-01-01');
});

test('«Акции»: бар не из списка точек iiko — все точки и подпись об этом', () => {
    const { sandbox, byId, fetchCalls } = loadGuests({
        views: ['static/js/guests/views-promo.js'], strip: makeStrip({ bar: 'bolshoy' }), init: true,
        respond: () => PROMO_ANSWER,
    });
    sandbox.Guests.activateTab('promo');
    // config.bars теста — только Лиговский и Варшавская: имя Большого iiko не знает.
    assert.equal(JSON.parse(fetchCalls[0].init.body).bar, null, 'подставлено имя, которого нет в списке точек');
    return promoAfter(() => {
        assert.ok(byId['pane-promo'].innerHTML.includes('все точки: бар не найден среди точек iiko'),
            'не подписано, что посчитано по всем точкам');
    }, 'Акции, чужой бар');
});

// ---------------------------------------------------------------- вкладка RFM
test('вкладка RFM открывается, запрашивает витрину и рисует таблицу', () => {
    const rfmAnswer = {
        meta: { period_label: 'Август 2026', p_end: '2026-08-31',
                asof: '2026-08-13', coverage_from: '2017-12-18',
                coverage_to: '2026-08-12', last_synced_at: '2026-08-13T05:10:00' },
        data: {
            asof: '2026-08-13', window_start: '2025-08-14', window_days: 365,
            total_guests: 2, venue: null, venue_name: null,
            venues: [{ key: 'bolshoy', name: 'Большой пр. В.О' },
                     { key: 'ligovskiy', name: 'Лиговский' }],
            r_thresholds: [7, 14, 30, 60], f_thresholds: [260, 104, 52, 12],
            segments: [{ segment: 'CHAMPIONS', count: 1, share_pct: 50, revenue: 5000 },
                       { segment: 'CHURNED', count: 1, share_pct: 50, revenue: 1000 }],
            guests: [
                { guest_id: '79001', name: 'Аня', phone: '79001',
                  card_number: '2001', last_visit: '2026-08-12', recency_days: 1,
                  frequency: 120, orders: 130, avg_check: 400, monetary: 52000,
                  r: 'R5', f: 'F4', segment: 'CHAMPIONS' },
                { guest_id: '79002', name: 'Боб', phone: '79002',
                  card_number: '2002', last_visit: '2026-01-01', recency_days: 224,
                  frequency: 60, orders: 60, avg_check: 200, monetary: 12000,
                  r: 'R1', f: 'F3', segment: 'CHURNED' },
            ],
        },
    };
    const { sandbox, byId, fetchCalls } = loadGuests({
        views: ['static/js/guests/views-rfm.js'],
        respond: () => rfmAnswer,
    });
    sandbox.Guests.activateTab('rfm');
    return new Promise((resolve) => setTimeout(() => {
        try {
            assert.ok(fetchCalls.length >= 1, 'запроса не было');
            assert.ok(fetchCalls[0].url.includes('/api/guests/rfm'),
                'не тот эндпоинт: ' + fetchCalls[0].url);
            const html = byId['pane-rfm'].innerHTML;
            assert.ok(html.includes('Чемпионы'), 'нет карточек сегментов');
            // Своего переключателя точек у RFM больше нет (2026-09-29): бар общий
            // для страницы, и без выбранного бара store в запрос не уходит.
            assert.ok(!html.includes('data-rvenue'), 'у RFM снова свой переключатель точек');
            assert.ok(!query(fetchCalls[0].url).has('store'), 'store без выбранного бара');
            assert.ok(html.includes('Давность последнего визита'), 'нет гистограммы');
            assert.ok(html.includes('Частота против давности'), 'нет диаграммы');
            assert.ok(html.includes('rfmTbody'), 'нет таблицы гостей');
            assert.ok(html.includes('Последний визит'), 'потеряна колонка даты визита');
            assert.ok(html.includes('Ср. чек'), 'потеряна колонка среднего чека');
            resolve();
        } catch (e) {
            failed++;
            passed--;
            console.log('      (RFM) ' + e.message);
            resolve();
        }
    }, 30));
});

// ---------------------------------------------------------------- общая полоса (2026-11-01)
// Бар и период — из общей полосы сайта (KStrip). Страница берёт их при init, шлёт периодом
// (date_from/date_to) и параметром store во все отчёты и пересчитывается при смене в полосе.

const SUMMARY = {
    base_size: 100, active_guests: 10, registrations: 5, registrations_ytd: 50,
    first_orders: 6, first_orders_ytd: 60, conversion_pct: 100, avg_days_to_first_order: 0,
    avg_frequency: 1.5, avg_check: 1500, avg_check_ytd: 1400, avg_ltv: 9000,
    revenue_period: 150000, orders_period: 100,
    activity_segments: [{ segment: 'active', count: 10 }],
    registrations_by_store: [{ store: 'bolshoy', store_name: 'Большой пр. В.О', count: 5 }],
    // Период раньше начала данных Orderia: регистрации и конверсия — из витрины (справочно).
    never: { available: false, reason: 'before_coverage', source_status: 'ok',
             snapshot_day: '2026-08-12' },
};

// Шаг асинхронного сценария: ждём, пока fetch-промисы и отрисовка отработают.
function later(fn) {
    return new Promise((resolve) => setTimeout(() => {
        try {
            fn();
        } catch (e) {
            failed++;
            passed--;
            console.log('      (общий бар) ' + e.message);
        }
        resolve();
    }, 30));
}

test('полоса: период датами и бар в запросах, смена в полосе пересчитывает вкладку', () => {
    const strip = makeStrip({ bar: 'ligovskiy' });
    const { sandbox, byId, fetchCalls } = loadGuests({
        views: ['static/js/guests/views-summary.js'], strip, init: true,
        respond: (url) => {
            const store = query(url).get('store');
            const name = store ? strip.barInfo(store).name : null;
            // Сервер с баром отдаёт пустое сравнение баров и never с reason=venue.
            const data = store
                ? Object.assign({}, SUMMARY, { registrations_by_store: [],
                                               never: { available: false, reason: 'venue' } })
                : SUMMARY;
            return { meta: metaOf(store, name), data };
        },
    });
    const first = query(fetchCalls[0].url);
    assert.deepEqual([first.get('date_from'), first.get('date_to'), first.get('store')],
        ['2026-08-01', '2026-08-31', 'ligovskiy'], 'первая загрузка — не по выбору полосы: ' + fetchCalls[0].url);
    assert.ok(!first.has('period_type') && !first.has('anchor'), 'старые параметры периода в запросе');
    return later(() => {
        const html = byId['pane-summary'].innerHTML;
        assert.ok(html.includes('за баром первой покупки'), 'у регистраций нет подписи бара');
        assert.ok(html.includes('по барам не делится'), 'Orderia не помечена «по барам не делится»');
        assert.ok(!html.includes('Регистраций на точку'), 'сравнение баров показано в режиме бара');
        assert.ok(html.includes('Выбран бар'), 'в «Как считается» нет правила бара');
        strip.setBar('varshavskaya');
        let last = query(fetchCalls[fetchCalls.length - 1].url);
        assert.equal(last.get('store'), 'varshavskaya', 'вкладка не перезагрузилась по бару');
        strip.setBar('');
        last = query(fetchCalls[fetchCalls.length - 1].url);
        assert.ok(!last.has('store'), '«Все бары» отправили store');
        strip.setPeriod({ start: '2025-03-01', end: '2026-08-31', granularity: 'custom',
                          key: '2025-03-01_2026-08-31' });
        last = query(fetchCalls[fetchCalls.length - 1].url);
        assert.deepEqual([last.get('date_from'), last.get('date_to')], ['2025-03-01', '2026-08-31'],
            'свой период полосы не ушёл в запрос');
    });
});

test('без полосы страница работает по всей сети — за месяц последнего полного дня', () => {
    const { sandbox, fetchCalls } = loadGuests({
        views: ['static/js/guests/views-summary.js'], init: true,
        config: { last_full_day: '2026-10-31' },
        respond: () => ({ meta: metaOf(null), data: SUMMARY }),
    });
    assert.equal(sandbox.Guests.state.bar, '');
    const q = query(fetchCalls[0].url);
    assert.ok(!q.has('store'));
    assert.deepEqual([q.get('date_from'), q.get('date_to')], ['2026-10-01', '2026-10-31'],
        '1 ноября страница должна открыть октябрь (данные по 31.10), а не пустой ноябрь');
});

test('«Не купившие» при выбранном баре подписаны «по всей сети»', () => {
    const never = {
        source: { status: 'ok', fetched_at: '2026-08-13T05:10:00', error: null, reported: 3 },
        coverage: { from: '2024-02-29', to: '2026-08-12' },
        totals: { reported: 3, confirmed: 2, junk: 0, false_positives: 1, fp_same_card: 1,
                  fp_other_card: 0, fp_guests: 1, fp_revenue: 1000, reachable_telegram: 2 },
        period: { registered_total: 5, bought: 3, never: 2, conversion_pct: 60,
                  conversion_available: true },
        by_month: [], by_balance: [], false_positives: [],
    };
    const { sandbox, byId } = loadGuests({
        views: ['static/js/guests/views-never.js'], strip: makeStrip({ bar: 'bolshoy' }), init: true,
        // Сервер ?store= у этого отчёта не читает: meta.venue = null.
        respond: () => ({ meta: metaOf(null), data: never }),
    });
    sandbox.Guests.activateTab('never');
    return later(() => {
        const html = byId['pane-never'].innerHTML;
        assert.ok(html.includes('scope-note') && html.includes('по всей сети'),
            'нет подписи, что отчёт по всей сети');
    });
});

// ---------------------------------------------------------------- «Сводка» и «Рост базы»: срез Orderia
// Значение карточки по её подписи: '<div class="gmetric-value">…</div>' после метки.
function cardValue(html, label) {
    const at = html.indexOf('>' + label);
    if (at < 0) return null;
    const m = /class="gmetric-value">([^<]*)</.exec(html.slice(at));
    return m ? m[1].replace(/[  ]/g, ' ') : null;
}
// Ответ сводки по всей сети с блоком never (остальное — SUMMARY).
function summaryWith(over) {
    return Object.assign({}, SUMMARY, over || {});
}
function renderSummary(data, meta) {
    return loadGuests({
        views: ['static/js/guests/views-summary.js'], init: true,
        respond: () => ({ meta: meta || metaOf(null), data }),
    });
}

test('«Сводка»: срез Orderia старше периода — прочерк и дата среза, а не 100%', () => {
    const { byId } = renderSummary(summaryWith({
        conversion_pct: 100,
        never: { available: false, reason: 'after_snapshot', source_status: 'error',
                 snapshot_day: '2026-08-10', registered_total: null, bought: null,
                 never_period: null, never_total: 277, conversion_pct: null },
    }));
    return later(() => {
        const html = byId['pane-summary'].innerHTML;
        assert.equal(cardValue(html, 'Конверсия в заказ'), '—', 'устаревший срез снова дал конверсию');
        assert.equal(cardValue(html, 'Не купили ни разу'), '—');
        assert.ok(html.includes('срез Orderia по 10.08.2026 — обновление не проходит'),
            'нет даты среза Orderia и того, что обновление не проходит');
        assert.ok(html.includes('Конверсия регистрация - покупка (честная)'),
            'в «Как считается» нет правила честной конверсии');
    });
});

test('«Сводка»: срез покрывает период без регистраций — нули, а не «период старше данных»', () => {
    const { byId } = renderSummary(summaryWith({
        registrations: 0, conversion_pct: null, registrations_by_store: [],
        never: { available: true, reason: null, source_status: 'ok', snapshot_day: '2026-08-12',
                 registered_total: 0, bought: 0, never_period: 0, never_total: 277,
                 conversion_pct: null },
    }));
    return later(() => {
        const html = byId['pane-summary'].innerHTML;
        assert.equal(cardValue(html, 'Не купили ни разу'), '0');
        assert.equal(cardValue(html, 'Новые регистрации'), '0');
        assert.equal(cardValue(html, 'Конверсия в заказ'), '—');
        assert.ok(html.includes('нет регистраций за период'), 'нет причины прочерка');
        assert.ok(!html.includes('период старше данных Orderia'), 'неверная причина');
    });
});

test('«Сводка»: «Регистраций на точку» сходится с карточкой — не купившие отдельной строкой', () => {
    const { byId } = renderSummary(summaryWith({
        never: { available: true, reason: null, source_status: 'ok', snapshot_day: '2026-08-12',
                 registered_total: 7, bought: 5, never_period: 2, never_total: 277,
                 conversion_pct: 71.4 },
    }));
    return later(() => {
        const html = byId['pane-summary'].innerHTML;
        assert.equal(cardValue(html, 'Новые регистрации'), '7');
        assert.equal(cardValue(html, 'Конверсия в заказ'), '71,4%');
        assert.ok(/Не купили — бар неизвестен<\/td><td class="num">2</.test(html),
            'нет строки не купивших');
        assert.ok(/<tr class="row-total"><td>Итого<\/td><td class="num">7</.test(html),
            'итог таблицы не равен карточке');
        // «Как считается» — у своего блока: у кольца и у таблицы свои раскрывашки.
        assert.ok((html.match(/<details class="how-block">/g) || []).length >= 3,
            'пояснения не у своих блоков');
    });
});

test('«Сводка»: пустые средние — прочерк, частота с одним знаком', () => {
    const { byId } = renderSummary(summaryWith({ avg_frequency: 2, avg_check: null,
                                                 avg_check_ytd: null, avg_ltv: null }));
    return later(() => {
        const html = byId['pane-summary'].innerHTML;
        assert.equal(cardValue(html, 'Средняя частота'), '2,0');
        assert.equal(cardValue(html, 'Средний чек'), '—', 'средний чек без чеков — не 0 ₽');
        assert.equal(cardValue(html, 'Средний LTV'), '—');
    });
});

test('«Сводка»: период позже последнего полного дня — подпись и кнопка, а не нули', () => {
    const meta = Object.assign(metaOf(null), { period_state: 'future', data_to: '2026-08-12' });
    const { byId } = renderSummary(summaryWith({ avg_check: null, avg_frequency: null }), meta);
    return later(() => {
        const html = byId['pane-summary'].innerHTML;
        assert.ok(html.includes('считать пока нечего'), 'нет подписи про период без данных');
        assert.ok(html.includes('class="sync-btn period-jump" data-day="2026-08-12">Открыть последний ' +
            'период с данными<'), 'нет кнопки к последнему периоду с данными');
        assert.ok(!html.includes('metric-grid'), 'у периода без данных показаны нули');
    });
});

// Ответ /api/guests/registrations: август 2026 по неделям, данные по 12.08. Неделя 10–16.08
// идёт, с 17.08 — будущее; 01–02.08 и 31.08 обрезаны границами месяца. Склад '' — «Без бара».
const REG_BARS = [
    { key: 'bolshoy', name: 'Большой пр. В.О', short: 'ВО' },
    { key: 'ligovskiy', name: 'Лиговский', short: 'Лиг' },
    { key: 'kremenchugskaya', name: 'Кременчугская', short: 'Крем' },
    { key: 'varshavskaya', name: 'Варшавская', short: 'Вар' },
    { key: '', name: 'Без бара', short: 'Без бара' },
];
function regsRow(start, end, clipped, state, byBar, never) {
    if (state === 'future') {
        return { p_start: start, p_end: end, label: start, clipped, state, asof: null,
                 by_bar: null, total: null, never: null };
    }
    return { p_start: start, p_end: end, label: start, clipped, state,
             asof: end < '2026-08-12' ? end : '2026-08-12', by_bar: byBar,
             total: Object.values(byBar).reduce((a, b) => a + b, 0), never };
}
// По слоям: ВО 8, Лиг 4, Крем 2, Вар 2, без бара 1 — 17 купивших; не купили 3; всего 20.
function regsBody(over) {
    return Object.assign({
        available: true, step: 'week', steps_allowed: ['day', 'week'],
        data_to: '2026-08-12', scope_from: '2024-02-29', bars: REG_BARS,
        series: [
            regsRow('2026-08-01', '2026-08-02', true, 'complete', { bolshoy: 2, ligovskiy: 1 }, 1),
            regsRow('2026-08-03', '2026-08-09', false, 'complete',
                    { bolshoy: 5, ligovskiy: 3, varshavskaya: 2, '': 1 }, 2),
            regsRow('2026-08-10', '2026-08-16', false, 'partial', { bolshoy: 1, kremenchugskaya: 2 }, 0),
            regsRow('2026-08-17', '2026-08-23', false, 'future'),
            regsRow('2026-08-24', '2026-08-30', false, 'future'),
            regsRow('2026-08-31', '2026-08-31', true, 'future'),
        ],
        totals: { by_bar: { bolshoy: 8, ligovskiy: 4, kremenchugskaya: 2, varshavskaya: 2, '': 1 },
                  total: 17, never: 3 },
        orderia: { covered: true, reason: null, status: 'ok', snapshot_day: '2026-08-12',
                   coverage_month_start: '2024-02-01' },
    }, over || {});
}
// Срез Orderia не покрывает период: never у шагов и в итоге — null (как отдаёт сервер).
function regsUncovered(reason, status, snapshotDay) {
    const body = regsBody({ orderia: { covered: false, reason, status, snapshot_day: snapshotDay,
                                       coverage_month_start: '2024-02-01' } });
    body.series = body.series.map((r) => Object.assign({}, r, { never: null }));
    body.totals = Object.assign({}, body.totals, { never: null });
    return body;
}
// Ответ base-growth к тем же числам: срез покрывает — 20 регистраций (17 купили, 3 нет).
function growthBody(covered) {
    const slice = covered
        ? { registered_total: 20, bought: 17, never: 3, conversion_pct: 85, conversion_available: true,
            covered: true, reason: null }
        : { registered_total: null, bought: 17, never: null, conversion_pct: null,
            conversion_available: false, covered: false, reason: 'after_snapshot' };
    return {
        period: { registrations: 17, first_orders: 17, conversion_pct: 100, avg_days_to_first_order: 0 },
        ytd: { registrations: 50, first_orders: 60, conversion_pct: 100, avg_days_to_first_order: 0.2 },
        lifetime: { base_size: 100 },
        orderia: { status: covered ? 'ok' : 'error', error: null, fetched_at: '2026-08-13T08:10:00+03:00',
                   snapshot_day: covered ? '2026-08-12' : '2026-08-10', coverage_from: '2024-02-29',
                   never_total: 277, period: slice, ytd: slice },
    };
}
// Вкладка «Рост базы» с ответами по адресу. regs — тело ряда или функция (url) -> ответ;
// before(pane) — выбор, сохранённый в пейне до открытия (шаг, выключенные слои).
function renderGrowth(regs, opts) {
    const o = opts || {};
    const loaded = loadGuests({
        views: ['static/js/guests/views-growth.js'], init: true, strip: o.strip || makeStrip(),
        respond: (url) => {
            if (!String(url).includes('/api/guests/registrations')) {
                return { meta: metaOf(null), data: o.growth || growthBody(true) };
            }
            return typeof regs === 'function' ? regs(url) : { meta: metaOf(null), data: regs };
        },
    });
    if (o.before) o.before(loaded.byId['pane-growth']);
    loaded.sandbox.Guests.activateTab('growth');
    return loaded;
}
const regsCalls = (fetchCalls) => fetchCalls.filter((c) => String(c.url).includes('/api/guests/registrations'));
// Заголовок колонки с сортировкой (static/js/guests/sort.js, GSort.th): подпись — в кнопке;
// у числовой колонки стрелка — перед подписью.
function sortLabel(label) {
    return '<span class="gsort-label">' + label + '</span>';
}
const NUM_ICON = '<span class="gsort-ico" aria-hidden="true">↕</span>';
// Итоговая строка таблицы ряда: числа по слоям и «Итого».
function regsTotalRow(nums) {
    return '<tr class="row-total"><td>Итого</td>' +
        nums.map((n) => '<td class="num">' + n + '</td>').join('') + '</tr>';
}

test('«Рост базы»: регистрации и конверсия — те же, что в «Сводке» (срез Orderia)', () => {
    const slice = (total, bought, never, pct) => ({ registered_total: total, bought, never,
        conversion_pct: pct, conversion_available: pct !== null, covered: true, reason: null });
    const growth = {
        period: { registrations: 5, first_orders: 6, conversion_pct: 100, avg_days_to_first_order: 0 },
        ytd: { registrations: 50, first_orders: 60, conversion_pct: 100, avg_days_to_first_order: 0.2 },
        lifetime: { base_size: 100 },
        orderia: { status: 'ok', error: null, fetched_at: '2026-08-13T08:10:00+03:00',
                   snapshot_day: '2026-08-12', coverage_from: '2024-02-29', never_total: 277,
                   period: slice(7, 5, 2, 71.4), ytd: slice(80, 50, 30, 62.5) },
    };
    const { sandbox, byId } = loadGuests({
        views: ['static/js/guests/views-growth.js'], init: true,
        respond: (url) => ({ meta: metaOf(null),
                             data: String(url).includes('/registrations') ? regsBody() : growth }),
    });
    sandbox.Guests.activateTab('growth');
    return later(() => {
        const html = byId['pane-growth'].innerHTML;
        assert.equal(cardValue(html, 'Регистрации за период'), '7');
        assert.ok(html.includes('не купили 2'), 'нет не купивших в регистрациях');
        assert.equal(cardValue(html, 'Конверсия в заказ'), '71,4%', 'справочные 100% вместо честной');
        assert.ok(html.includes('YTD: 62,5%'));
        assert.equal(cardValue(html, 'Дней до первого заказа'), '0,0');
    });
});

// ---------------------------------------------------------------- «Рост базы»: регистрации по шагам
test('«Рост базы»: регистрации по шагам — бары и не купившие, итог таблицы равен карточке', () => {
    const { byId, fetchCalls } = renderGrowth(regsBody());
    const calls = regsCalls(fetchCalls);
    assert.equal(calls.length, 1, 'ряд регистраций не запрошен');
    const q = query(calls[0].url);
    assert.deepEqual([q.get('date_from'), q.get('date_to'), q.has('step')],
        ['2026-08-01', '2026-08-31', false], 'период не из полосы или шаг без выбора: ' + calls[0].url);
    return later(() => {
        const html = byId['pane-growth'].innerHTML;
        const at = html.indexOf('id="regsDyn"');
        // Конец вкладки — строка-ссылка на «Отток» (слова «на вкладке «Отток»» есть и в формулах).
        const tail = html.indexOf('<div class="note-line">Сколько гостей база теряет');
        assert.ok(at > html.indexOf('metric-grid') && at < tail, 'карточка ряда не под карточками роста');
        assert.ok(html.includes('<h3>Регистрации по неделям'), 'в заголовке нет шага');
        assert.ok(html.includes('по бару первой покупки · не купившие — отдельно'), 'нет подписи');
        // Кнопки шага — ровно steps_allowed ответа, активна кнопка шага ответа.
        assert.ok(html.includes('class="sub-btn" data-step="day">Дни<'), 'нет кнопки «Дни»');
        assert.ok(html.includes('class="sub-btn active" data-step="week">Недели<'), 'не отмечен шаг ответа');
        assert.ok(!html.includes('data-step="month"'), 'кнопка шага, которого нет в steps_allowed');
        // Переключатели — 5 баров и не купившие, все включены; они же легенда (цвет бара сайта).
        assert.equal((html.match(/class="regs-chip active"/g) || []).length, 6, 'не все слои включены');
        assert.ok(html.includes('background:#D957A8"></span>Большой пр. В.О</button>'),
            'у бара не его фирменный цвет');
        assert.ok(html.includes('Не купили — бар неизвестен</button>'), 'нет слоя не купивших');
        assert.ok(html.includes('Неполная неделя по краю периода: 01.08–02.08.26. ' +
            '10.08–16.08.26 ещё идёт: данные по 12.08.2026.'), 'неполные шаги не подписаны');
        // Таблица: новые шаги сверху, будущих нет, неполные подписаны.
        const tbl = html.slice(html.indexOf('regs-table'));
        assert.ok(tbl.includes('data-sort-title="Не купили — бар неизвестен" aria-sort="none">' +
            '<button type="button" class="gsort" title="Не купили — бар неизвестен · Сортировать: ' +
            'сначала большие">' + NUM_ICON + sortLabel('Не купили')), 'в таблице нет колонки не купивших');
        assert.ok(tbl.includes('<table class="gtable regs-table" data-sort-id="growthRegs" ' +
            'data-sort-default="period:desc">'), 'таблица ряда без сортировки и исходного порядка');
        assert.ok(tbl.indexOf('<td data-v="2026-08-10">10.08–16.08.26 · по 12.08</td>') <
                  tbl.indexOf('<td data-v="2026-08-03">03.08–09.08.26</td>'), 'новые шаги не сверху');
        assert.ok(tbl.includes('<td data-v="2026-08-01">01.08–02.08.26 · неполная неделя</td>'),
            'обрезанная неделя');
        assert.ok(!tbl.includes('17.08–23.08.26'), 'будущая неделя в таблице');
        // Итог: 17 купивших по барам + 3 не купивших = 20 — столько же, сколько в карточке.
        assert.ok(tbl.includes(regsTotalRow([8, 4, 2, 2, 1, 3, 20])), 'итог таблицы не сходится');
        assert.equal(cardValue(html, 'Регистрации за период'), '20');
        // Три шага с данными — таблица открыта, итог виден и в строке над ней.
        assert.ok(html.includes('<details class="regs-table-box" open><summary>Числа по шагам · итого 20' +
            '</summary>'), 'короткая таблица свёрнута или без итога');
        // «Как считается» — у своей карточки.
        const card = html.slice(at, tail);
        assert.ok(card.includes('<details class="how-block"><summary>Как считается</summary>' +
            '<div class="how-item"><b>Регистрации по шагам.</b>'), 'нет пояснения у карточки');
    });
});

test('«Рост базы»: срез Orderia не покрывает период — только купившие, причина в «Как считается»', () => {
    const { byId } = renderGrowth(regsUncovered('after_snapshot', 'error', '2026-08-10'),
                                  { growth: growthBody(false) });
    return later(() => {
        const html = byId['pane-growth'].innerHTML;
        const card = html.slice(html.indexOf('id="regsDyn"'));
        assert.ok(card.includes('по бару первой покупки · только купившие'), 'нет подписи');
        assert.ok(!html.includes('Не купили — бар неизвестен</button>') && !card.includes('>Не купили<'),
            'слой не купивших без среза');
        assert.equal((html.match(/class="regs-chip active"/g) || []).length, 5);
        assert.ok(card.includes('<summary>Как считается</summary><div class="how-item">Не купившие на ' +
            'графике не показаны: срез Orderia по 10.08.2026 — обновление не проходит. Они видны, ' +
            'когда срез Orderia покрывает весь выбранный период.</div>'), 'нет причины первым пунктом');
        // Без среза итог таблицы — купившие, как карточка «Регистрации за период».
        assert.ok(card.includes(regsTotalRow([8, 4, 2, 2, 1, 17])), 'итог таблицы без среза');
        assert.equal(cardValue(html, 'Регистрации за период'), '17');
    });
});

test('«Рост базы»: выключенный слой уходит из таблицы; выключено всё — видно всё', () => {
    const first = renderGrowth(regsBody(), { before: (pane) => {
        pane.dataset.regsHidden = JSON.stringify(['bolshoy', '_never']);
    } });
    return later(() => {
        const html = first.byId['pane-growth'].innerHTML;
        assert.ok(html.includes('class="regs-chip" data-idx="0" aria-pressed="false" title="Большой пр. В.О">'),
            'выключенный бар не отмечен');
        assert.ok(html.includes('class="regs-chip" data-idx="5" aria-pressed="false" ' +
            'title="Не купили — бар неизвестен">'),
            'выключенные не купившие не отмечены');
        assert.equal((html.match(/class="regs-chip active"/g) || []).length, 4);
        const tbl = html.slice(html.indexOf('regs-table'));
        assert.ok(!tbl.includes('>ВО<') && !tbl.includes('>Не купили<'), 'выключенный слой в таблице');
        assert.ok(tbl.includes(regsTotalRow([4, 2, 2, 1, 9])), 'итог без выключенных слоёв');
        assert.ok(html.includes('<summary>Числа по шагам · итого 9</summary>'), 'итог над таблицей');
    }).then(() => {
        // Выбор с другого периода выключил все слои — пустой график ничего не говорит.
        const all = JSON.stringify(REG_BARS.map((b) => b.key).concat(['_never']));
        const second = renderGrowth(regsBody(), { before: (pane) => { pane.dataset.regsHidden = all; } });
        return later(() => {
            const html = second.byId['pane-growth'].innerHTML;
            assert.equal((html.match(/class="regs-chip active"/g) || []).length, 6, 'все слои выключены');
            assert.ok(html.includes(regsTotalRow([8, 4, 2, 2, 1, 3, 20])));
        });
    });
});

test('«Рост базы»: несколько складов вне таблицы баров — один слой «Другие склады»', () => {
    const body = regsBody();
    body.bars = REG_BARS.concat([{ key: 'Старый бар', name: 'Старый бар', short: 'Старый бар' }]);
    body.series = body.series.map((r) => (r.state === 'future' ? r : Object.assign({}, r, {
        by_bar: Object.assign({ 'Старый бар': 2 }, r.by_bar), total: r.total + 2 })));
    const { byId } = renderGrowth(body);
    return later(() => {
        const html = byId['pane-growth'].innerHTML;
        assert.ok(html.includes('title="Другие склады: Без бара, Старый бар">' +
            '<span class="regs-swatch" style="background:#7C6BD0"></span>Другие склады</button>'),
            'склады вне таблицы не сведены в один слой');
        assert.ok(!html.includes('>Без бара</button>') && !html.includes('>Старый бар</button>'));
        const tbl = html.slice(html.indexOf('regs-table'));
        assert.ok(tbl.includes('data-sort-title="Другие склады: Без бара, Старый бар" aria-sort="none">' +
            '<button type="button" class="gsort" title="Другие склады: Без бара, Старый бар · ' +
            'Сортировать: сначала большие">' + NUM_ICON + sortLabel('Другие')));
        // «Без бара» 1 + «Старый бар» 2 x 3 шага = 7 в слое «Другие»; итог 20 + 6 = 26.
        assert.ok(tbl.includes(regsTotalRow([8, 4, 2, 2, 7, 3, 26])), 'итог со слоем «Другие склады»');
    });
});

test('«Рост базы»: длинный ряд — таблица свёрнута под строкой с итогом, выбор владельца держится', () => {
    // Две недели по дням: 14 шагов с данными — больше 12.
    const days = [];
    for (let i = 1; i <= 14; i++) {
        const day = '2026-08-' + String(i).padStart(2, '0');
        days.push(regsRow(day, day, false, 'complete', { bolshoy: 1 }, 0));
    }
    const body = regsBody({ step: 'day', series: days });
    const closed = renderGrowth(body);
    const opened = renderGrowth(body, { before: (pane) => { pane.dataset.regsTable = 'open'; } });
    return later(() => {
        assert.ok(closed.byId['pane-growth'].innerHTML.includes('<details class="regs-table-box">' +
            '<summary>Числа по шагам · итого 14</summary>'), 'длинная таблица не свёрнута');
        assert.ok(opened.byId['pane-growth'].innerHTML.includes('<details class="regs-table-box" open>'),
            'открытая владельцем таблица свернулась');
    });
});

test('«Рост базы»: выбранный шаг уходит в запрос и держится, пока подходит периоду', () => {
    const body = regsBody({ step: 'day' });
    const { byId, fetchCalls } = renderGrowth(body, { before: (pane) => { pane.dataset.regsStep = 'day'; } });
    return later(() => {
        const calls = regsCalls(fetchCalls);
        assert.equal(calls.length, 1, 'лишний запрос ряда');
        assert.equal(query(calls[0].url).get('step'), 'day', 'выбранный шаг не ушёл в запрос');
        assert.equal(byId['pane-growth'].dataset.regsStep, 'day', 'выбор шага сброшен');
        assert.ok(byId['pane-growth'].innerHTML.includes('<h3>Регистрации по дням'));
    });
});

test('«Рост базы»: шаг одной точкой на новом периоде — снова по длине периода', () => {
    // «Годы», выбранные на длинном периоде, для августа дают одну точку: их нет в steps_allowed.
    const { byId, fetchCalls } = renderGrowth((url) => {
        const step = query(url).get('step');
        return { meta: metaOf(null), data: step ? regsBody({ step }) : regsBody() };
    }, { before: (pane) => { pane.dataset.regsStep = 'year'; } });
    return later(() => {
        const steps = regsCalls(fetchCalls).map((c) => query(c.url).get('step'));
        assert.deepEqual(steps, ['year', null], 'шаг не сброшен на «по длине периода»');
        assert.equal(byId['pane-growth'].dataset.regsStep, '');
        assert.ok(byId['pane-growth'].innerHTML.includes('<h3>Регистрации по неделям'));
    });
});

test('«Рост базы»: шаг больше чем на 120 точек — сервер отказал, шаг по длине периода', () => {
    const { byId, fetchCalls } = renderGrowth((url) => (query(url).get('step')
        ? { error: 'Слишком много точек (больше 120) — укрупните шаг или сократите период' }
        : { meta: metaOf(null), data: regsBody() }),
    { before: (pane) => { pane.dataset.regsStep = 'day'; } });
    return later(() => {
        const steps = regsCalls(fetchCalls).map((c) => query(c.url).get('step'));
        assert.deepEqual(steps, ['day', null]);
        const html = byId['pane-growth'].innerHTML;
        assert.ok(html.includes('<h3>Регистрации по неделям') && !html.includes('Ошибка'),
            'отказ по шагу показан ошибкой вместо ряда');
    });
});

test('«Рост базы»: ошибка ряда — в его карточке, остальная вкладка на месте', () => {
    const { byId } = renderGrowth(() => ({ error: 'База занята' }));
    return later(() => {
        const html = byId['pane-growth'].innerHTML;
        assert.equal(cardValue(html, 'Регистрации за период'), '20', 'вкладка упала вместе с рядом');
        assert.ok(html.includes('<div class="gcard" id="regsDyn"><h3>Регистрации по шагам</h3>' +
            '<div class="pane-error">Ошибка: База занята</div></div>'), 'нет ошибки в карточке ряда');
    });
});

test('«Рост базы»: источник без дат регистрации и период без регистраций — подписи, не график', () => {
    const fallback = renderGrowth(regsBody({ available: false, series: [], bars: [], steps_allowed: ['week'],
                                             totals: { by_bar: {}, total: null, never: null } }));
    const empty = renderGrowth(regsBody({ series: [], bars: [], steps_allowed: ['week'],
                                          totals: { by_bar: {}, total: 0, never: 0 } }));
    return later(() => {
        const a = fallback.byId['pane-growth'].innerHTML;
        assert.ok(a.includes('Нет данных о регистрации') && !a.includes('regsDynChart'));
        const b = empty.byId['pane-growth'].innerHTML;
        assert.ok(b.includes('Регистраций за период нет.') && !b.includes('regsDynChart'));
    });
});

test('«Не купившие»: срез старше периода — причина у конверсии и граница среза', () => {
    const never = {
        source: { status: 'error', fetched_at: '2026-08-11T22:06:00', snapshot_day: '2026-08-10',
                  error: 'HTTP 404', reported: 326 },
        coverage: { from: '2024-02-29', to: '2026-08-11' },
        totals: { reported: 326, confirmed: 277, junk: 9, false_positives: 40, fp_same_card: 30,
                  fp_other_card: 10, fp_guests: 38, fp_revenue: 100000, reachable_telegram: 270 },
        period: { registered_total: null, bought: 102, never: null, conversion_pct: null,
                  conversion_available: false, covered: false, reason: 'after_snapshot' },
        by_month: [], by_balance: [], false_positives: [],
    };
    const { sandbox, byId } = loadGuests({
        views: ['static/js/guests/views-never.js'], init: true,
        respond: () => ({ meta: metaOf(null), data: never }),
    });
    sandbox.Guests.activateTab('never');
    return later(() => {
        const html = byId['pane-never'].innerHTML;
        assert.equal(cardValue(html, 'Конверсия за период'), '—');
        assert.ok(html.includes('срез Orderia по 10.08.2026 — обновление не проходит'),
            'нет причины прочерка');
        assert.ok(html.includes('полные дни по 10.08.2026'), 'нет границы среза');
    });
});

// ---------------------------------------------------------------- вкладка «Отток»
function churnRow(over) {
    return Object.assign({
        p_start: '2026-08-01', p_end: '2026-08-31', label: 'Август 2026',
        asof: '2026-08-31', state: 'complete', start_alive: 100, died: 12, reactivated: 5,
        bounced: 0, new: 20, new_died: 0, end_alive: 113, churn_pct: 12.0,
        newbie_no_return: 9, newbie_no_return_pct: 45.0, newbie_matures_on: '2026-10-01',
        damage_month: 2500, damage_year: 30000, slowing: 4, slowing_base: 40, slowing_pct: 10.0,
    }, over || {});
}
// Выбранный период — август 2026, ряд по неделям (data.step): 01–02.08 (сб–вс) и 31.08 (пн) —
// недели, обрезанные границами месяца (clipped).
const AUG_WEEKS = [['2026-08-01', '2026-08-02', true], ['2026-08-03', '2026-08-09', false],
                   ['2026-08-10', '2026-08-16', false], ['2026-08-17', '2026-08-23', false],
                   ['2026-08-24', '2026-08-30', false], ['2026-08-31', '2026-08-31', true]];
function weekRows(over) {
    return AUG_WEEKS.map(([start, end, clipped], i) => churnRow(Object.assign({
        p_start: start, p_end: end, clipped: clipped, label: start, churn_pct: 3 + i,
        start_alive: 100 + i, died: 2, new: 3, reactivated: 1, end_alive: 102 + i,
    }, over || {})));
}
function churnData(period) {
    return {
        dead_days: 30, choices: [30, 60, 90, 180], data_to: '2026-09-12', step: 'week',
        // Прошлый период — июль (у месяца — прошлый месяц): сравнение в плитках.
        prev: churnRow({ p_start: '2026-07-01', p_end: '2026-07-31', label: 'Июль 2026',
                         churn_pct: 10.0, new: 18, reactivated: 6 }),
        series: weekRows(),
        period: period,
        leavers: { total: 12, damage_month: 2500, damage_year: 30000, buckets: [
            { segment: '1', visits_from: 1, visits_to: 1, count: 7, share_pct: 58.3, avg_ltv: 1500,
              damage_month: 900 },
            { segment: '2-3', visits_from: 2, visits_to: 3, count: 3, share_pct: 25.0, avg_ltv: 4200,
              damage_month: 700 },
            { segment: '4-8', visits_from: 4, visits_to: 8, count: 2, share_pct: 16.7, avg_ltv: 9000,
              damage_month: 900 },
            { segment: '9+', visits_from: 9, visits_to: null, count: 0, share_pct: 0.0, avg_ltv: null,
              damage_month: 0 },
        ] },
        return_gaps: { window_from: '2025-09-01', window_to: '2026-08-31', returns: 300,
                       percentiles: [{ pct: 50, days: 9 }, { pct: 90, days: 75 }],
                       later_than: [{ days: 30, pct: 27.1 }, { days: 60, pct: 12.0 },
                                    { days: 90, pct: 6.2 }, { days: 180, pct: 2.1 }] },
    };
}
// Ответ /api/guests/churn-guests для группы из запроса: limit 50 отдал 2 строки из 4.
function guestList(group, bucket) {
    return { asof: '2026-08-31', dead_days: 30, group: group, bucket: bucket || null, mature: true,
             matures_on: null, total: 4, returned: 2, limit: 50, guests: [
        { guest_id: 'g1', name: 'Анна', phone: '79110000001', card_number: '1001',
          first_visit: '2025-02-01', last_visit: '2026-07-20', recency_days: 42, visits_total: 31,
          ltv: 64000, visits_period: 0, revenue_period: 0, revenue_12m: 52000, pause_days: null,
          visits_prev: 6, visits_recent: 3, damage_month: 4300 },
        { guest_id: 'g2', name: '', phone: '79110000002', card_number: '1002',
          first_visit: '2026-03-01', last_visit: '2026-07-02', recency_days: 60, visits_total: 5,
          ltv: 9000, visits_period: 0, revenue_period: 0, revenue_12m: 9000, pause_days: null,
          visits_prev: 3, visits_recent: 1, damage_month: 750 },
    ] };
}
// Два запроса вкладки: отток и список гостей выбранной плитки — каждому свой ответ.
function churnRespond(meta, data) {
    return (url) => {
        if (String(url).startsWith('/api/guests/churn-guests?')) {
            const q = query(url);
            return { meta: meta, data: guestList(q.get('group'), q.get('bucket')) };
        }
        return { meta: meta, data: data };
    };
}

test('«Отток»: открывается, просит порог 30 и бар страницы, рисует плитки и «Кто уходит»', () => {
    const { sandbox, byId, fetchCalls } = loadGuests({
        views: ['static/js/guests/views-churn.js'], strip: makeStrip({ bar: 'ligovskiy' }), init: true,
        respond: churnRespond(Object.assign(metaOf('ligovskiy', 'Лиговский'),
                                            { period_type: 'month' }),
                              churnData(churnRow())),
    });
    sandbox.Guests.activateTab('churn');
    return later(() => {
        const call = fetchCalls.find((c) => String(c.url).startsWith('/api/guests/churn?'));
        assert.ok(call, 'вкладка не запросила /api/guests/churn');
        assert.equal(query(call.url).get('dead_days'), '30', 'порог по умолчанию — 30');
        assert.equal(query(call.url).get('store'), 'ligovskiy', 'бар страницы не ушёл в запрос');
        const html = byId['pane-churn'].innerHTML.replace(/[  ]/g, ' ');
        assert.ok(html.includes('Отток за период') && html.includes('12%'), 'нет плитки оттока');
        assert.ok(html.includes('июл 26: 10%'), 'нет сравнения с прошлым периодом');
        assert.ok(html.includes('пришёл и не вернулся'), 'нет таблицы «Кто уходит»');
        assert.ok(html.includes('data-days="90"'), 'нет переключателя порога');
        assert.equal((html.match(/class="gmetric"/g) || []).length, 8,
            'восемь плиток: потери и приток с базой');
        assert.ok(html.includes('Новые гости') && html.includes('июл 26: 18'),
            '«Новые гости» без сравнения с прошлым периодом');
        assert.ok(html.includes('Вернулись после паузы') && html.includes('июл 26: 6'),
            'нет отдельной плитки «Вернулись после паузы»');
        assert.equal((html.match(/class="how-block"/g) || []).length, 5,
            '«Как считается» — у подсказки к порогу и у каждой из четырёх карточек');
    });
});

test('«Отток»: ущерб, подсказка к порогу и кликабельные плитки со списком гостей', () => {
    const { sandbox, byId, fetchCalls } = loadGuests({
        views: ['static/js/guests/views-churn.js'], strip: makeStrip({ bar: 'ligovskiy' }), init: true,
        respond: churnRespond(Object.assign(metaOf('ligovskiy', 'Лиговский'),
                                            { period_type: 'month', p_end: '2026-08-31' }),
                              churnData(churnRow())),
    });
    sandbox.Guests.activateTab('churn');
    return later(() => {
        const call = fetchCalls.find((c) => String(c.url).startsWith('/api/guests/churn-guests?'));
        assert.ok(call, 'вкладка не запросила список гостей');
        const q = query(call.url);
        assert.deepEqual([q.get('group'), q.get('dead_days'), q.get('limit'), q.get('store')],
            ['left', '30', '50', 'ligovskiy'], 'по умолчанию — «Ушли», тот же порог и бар, 50 строк');
        assert.equal(q.get('bucket'), null, 'без выбранной строки «Кто уходит» корзины нет');
        const html = byId['pane-churn'].innerHTML.replace(/[\u2009\u00a0]/g, ' ');
        assert.ok(html.includes('Ущерб от оттока') && html.includes('2 500 ₽') &&
            html.includes('в год: 30 000 ₽'), 'нет плитки ущерба');
        assert.ok(html.includes('Ущерб в месяц') && html.includes('900 ₽'),
            'нет колонки ущерба в «Кто уходит»');
        assert.ok(html.includes('из 40 ходивших раз в месяц и чаще (10%)'),
            'нет плитки «Стали ходить реже»');
        assert.ok(html.includes('Возвратов позже порога') && html.includes('<b>30 дн — 27,1%</b>') &&
            html.includes('90 дн — 6,2%') && html.includes('9 из 10 — за 75 дн'),
            'нет подсказки к порогу или выбранный порог не выделен');
        // Плитки с гостями кликабельны: «Ушли» и «Ущерб» (одна группа), «Стали ходить реже»,
        // «Новые гости», «Вернулись после паузы» и созревшая «Не вернулись»; «Ушли» выбраны.
        assert.equal((html.match(/class="churn-pick/g) || []).length, 6, 'кликабельных плиток не 6');
        assert.equal((html.match(/class="churn-pick active" data-group="left"/g) || []).length, 2,
            'выбранная группа «Ушли» не подсвечена');
        for (const group of ['slowing', 'new', 'reactivated', 'newbie_no_return']) {
            assert.ok(html.includes('data-group="' + group + '"'), 'не кликается: ' + group);
        }
        assert.equal((html.match(/class="churn-bucket-pick/g) || []).length, 4,
            'строки «Кто уходит» не кликаются');
        assert.ok(html.includes('data-bucket="9+"'), 'нет строки «9 визитов и больше»');
        assert.ok(html.includes('<td><span class="dim">без имени</span></td>') && !html.includes('<td>g2</td>'),
            'гость без имени показан номером, а не «без имени», как в RFM');
        assert.ok(html.includes('Ушли · 4') && html.includes('Анна') && html.includes('4 300 ₽') &&
            html.includes('всего 4, все с телефонами — в CSV') && html.includes('Другая группа'),
            'нет списка «Ушли»');
        // С баром: колонки «Любимая точка» нет (все визиты в нём), сравнения баров — тоже.
        assert.ok(!html.includes(sortLabel('Любимая точка')) && !html.includes('<h3>Бары рядом'),
            'в режиме бара — колонка любимой точки или сравнение баров');
        assert.ok(html.includes('Сравнение баров — при выборе «Все бары».'), 'нет подсказки про «Все бары»');
        assert.ok(!html.includes('churn-more-btn'), '2 строки — без кнопки «Показать ещё»');
        assert.ok(!html.includes('Последняя точка'), 'обе линии до конца — подпись не нужна');
        // Период — из полосы, шаг ряда выбирает сервер: своих кнопок периода у вкладки нет.
        const main = fetchCalls.find((c) => String(c.url).startsWith('/api/guests/churn?'));
        const mq = query(main.url);
        assert.deepEqual([mq.get('date_from'), mq.get('date_to'), mq.get('periods'), mq.get('step')],
            ['2026-08-01', '2026-08-31', null, null], 'период — датами полосы, без длины ряда');
        assert.ok(!html.includes('data-range=') && !html.includes('Графики за'), '«Графики за» вернулись');
        assert.ok(html.includes('<h3>Отток по неделям'), 'график не называет шаг ряда');
        assert.ok(html.includes('Неполная неделя по краю периода (01.08–02.08.26, 31.08.26) на линии ' +
            'оттока не показана'), 'нет подписи про обрезанные недели');
        assert.ok(html.includes('01.08–02.08.26 · неполная неделя'), 'в таблице обрезанная неделя не помечена');
        assert.ok(html.indexOf('data-days=') < html.indexOf('class="metric-grid'),
            'порог — вверху вкладки, над плитками');
        assert.ok(html.includes('/api/guests/churn-guests?date_from=2026-08-01&date_to=2026-08-31' +
            '&store=ligovskiy&group=left&dead_days=30&export=csv'), 'нет выгрузки CSV по тем же условиям');
    });
});

// «Все бары»: тот же отчёт по каждому бару — у каждого свои числа; Варшавская не ответила.
function barRow(over) {
    return churnRow(Object.assign({ p_start: '2026-08-01', p_end: '2026-08-31' }, over));
}
const BAR_PERIODS = {
    bolshoy: barRow({ churn_pct: 61.6, died: 98, new_died: 0, damage_month: 74238 }),
    ligovskiy: barRow({ churn_pct: 48.1, died: 77, new_died: 0, damage_month: 71233 }),
    kremenchugskaya: barRow({ churn_pct: 30.0, died: 20, new_died: 1, damage_month: 9000 }),
};

test('«Отток» во всей сети: «Бары рядом», «Отток по барам» и любимая точка в списке', () => {
    const net = churnRow({ p_start: '2026-08-01', p_end: '2026-08-31' });
    const { sandbox, byId, fetchCalls } = loadGuests({
        views: ['static/js/guests/views-churn.js'], strip: makeStrip(), init: true,
        respond: (url) => {
            const q = query(url);
            const meta = Object.assign(metaOf(q.get('store')), { period_type: 'month',
                                                                  p_end: '2026-08-31' });
            if (String(url).startsWith('/api/guests/churn-guests?')) {
                const list = guestList(q.get('group'), q.get('bucket'));
                list.guests[0].favorite_store = 'ligovskiy';
                list.guests[0].favorite_store_name = 'Лиговский';
                return { meta: meta, data: list };
            }
            const store = q.get('store');
            if (store === 'varshavskaya') return { error: 'TypeError: boom' };
            const period = store ? BAR_PERIODS[store] : net;
            return { meta: meta, data: churnData(period) };
        },
    });
    sandbox.Guests.activateTab('churn');
    return later(() => {
        const churnCalls = fetchCalls.filter((c) => String(c.url).startsWith('/api/guests/churn?'));
        assert.deepEqual(churnCalls.map((c) => query(c.url).get('store')),
            [null, 'bolshoy', 'ligovskiy', 'kremenchugskaya', 'varshavskaya'],
            'сеть и каждый бар — тем же маршрутом');
        for (const c of churnCalls) {
            assert.deepEqual([query(c.url).get('dead_days'), query(c.url).get('date_from'),
                              query(c.url).get('date_to')], ['30', '2026-08-01', '2026-08-31'],
                'у баров тот же порог и тот же период');
        }
        const html = byId['pane-churn'].innerHTML.replace(/[\u2009\u00a0]/g, ' ');
        assert.ok(!html.includes('pane-error'), 'вкладка упала из-за бара без ответа');
        assert.ok(html.includes('Бары рядом · авг 26'), 'нет сравнения баров');
        for (const needle of ['<td>Большой пр. В.О</td><td class="num" data-v="61.6">61,6%</td>' +
                                  '<td class="num" data-v="98">98</td>',
                              '<td>Лиговский</td><td class="num" data-v="48.1">48,1%</td>',
                              '<td>Кременчугская</td><td class="num" data-v="30">30%</td>' +
                                  '<td class="num" data-v="21">21</td>',
                              '<td>Варшавская</td><td class="num" data-v="">—</td>',
                              '<tr class="row-total"><td>Вся сеть</td><td class="num" data-v="12">12%</td>']) {
            assert.ok(html.includes(needle), 'в таблице баров нет: ' + needle);
        }
        assert.ok(html.includes('Бары не складываются в сеть'), 'нет подписи, что бары не складываются');
        assert.ok(html.includes('id="churnBarsChart"'), 'нет столбиков по барам');
        assert.ok(html.includes('Отток по барам'), 'нет малых графиков по барам');
        for (const key of ['bolshoy', 'ligovskiy', 'kremenchugskaya', 'varshavskaya']) {
            assert.ok(html.includes('id="churnBarChart-' + key + '"'), 'нет графика бара ' + key);
        }
        assert.ok(html.includes(sortLabel('Любимая точка')) && html.includes('<td>Лиговский</td>'),
            'в списке по сети нет любимой точки гостя');
        // Порядок (владелец 2026-11-01): плитки, сразу под ними графики (отток, по барам, баланс),
        // потом бары рядом, кто уходит и список.
        const order = ['class="metric-grid', '<h3>Отток по неделям', '<h3>Отток по барам',
                       '<h3>Баланс базы', '<h3>Бары рядом', '<h3>Кто уходит', 'id="churnList"']
            .map((t) => html.indexOf(t));
        assert.ok(order.every((v, i) => v >= 0 && (i === 0 || v > order[i - 1])),
            'карточки не в том порядке: ' + order.join(', '));
    });
});

test('«Отток»: список — первые 10 гостей, остальные по кнопке «Показать ещё»', () => {
    const many = (group, bucket) => {
        const list = guestList(group, bucket);
        list.total = 82;
        list.returned = 12;
        list.guests = Array.from({ length: 12 }, (_, i) => Object.assign({}, list.guests[0],
            { guest_id: 'g' + i, name: 'Гость ' + i }));
        return list;
    };
    const { sandbox, byId } = loadGuests({
        views: ['static/js/guests/views-churn.js'], strip: makeStrip({ bar: 'ligovskiy' }), init: true,
        respond: (url) => {
            const meta = Object.assign(metaOf('ligovskiy', 'Лиговский'), { period_type: 'month' });
            const q = query(url);
            return String(url).startsWith('/api/guests/churn-guests?')
                ? { meta: meta, data: many(q.get('group'), q.get('bucket')) }
                : { meta: meta, data: churnData(churnRow()) };
        },
    });
    sandbox.Guests.activateTab('churn');
    return later(() => {
        const html = byId['pane-churn'].innerHTML;
        assert.equal((html.match(/<tr class="churn-more" hidden>/g) || []).length, 2,
            'строки после десятой не спрятаны');
        assert.ok(html.includes('class="sync-btn churn-more-btn">Показать ещё 2<'),
            'нет кнопки «Показать ещё 2»');
        assert.ok(html.includes('всего 82, все с телефонами — в CSV'), 'нет числа всех гостей группы');
    });
});

// Подпись под графиком (владелец: «почему линия обрывается»): срез 12.09 — сентябрь идёт,
// новички августа созреют 30.09.
function endsNoteHtml(series) {
    const { sandbox, byId } = loadGuests({
        views: ['static/js/guests/views-churn.js'], strip: makeStrip({ bar: 'ligovskiy' }), init: true,
        respond: churnRespond(Object.assign(metaOf('ligovskiy', 'Лиговский'), { period_type: 'custom' }),
                              Object.assign(churnData(series[series.length - 1]),
                                            { series: series, step: 'month' })),
    });
    sandbox.Guests.activateTab('churn');
    return byId;
}

test('«Отток»: подпись «Последняя точка» — где и почему кончаются линии', () => {
    const byId = endsNoteHtml([
        churnRow({ p_start: '2026-07-01', p_end: '2026-07-31', churn_pct: 10.0, newbie_no_return_pct: 40.0 }),
        churnRow({ newbie_no_return: null, newbie_no_return_pct: null, newbie_matures_on: '2026-09-30' }),
        churnRow({ p_start: '2026-09-01', p_end: '2026-09-30', asof: '2026-09-12', state: 'partial',
                   churn_pct: 8.0, newbie_no_return: null, newbie_no_return_pct: null,
                   newbie_matures_on: '2026-10-31' }),
    ]);
    return later(() => {
        const html = byId['pane-churn'].innerHTML;
        const note = 'Последняя точка: отток — авг 26 (сен 26 не закончен); «Не вернулись» — июл 26 ' +
            '(авг 26 созреет 30.09.2026).';
        assert.ok(html.includes(note), 'нет подписи под графиком: ' +
            (html.match(/Последняя точка[^<]*/) || ['—'])[0]);
        assert.ok(html.indexOf(note) > html.indexOf('id="churnRateChart"') &&
            html.indexOf(note) < html.indexOf('<h3>Баланс базы'), 'подпись не под «Отток по месяцам»');
    });
});

test('«Отток»: подпись — созревший период без новых гостей, а не «созреет» в прошлом', () => {
    const byId = endsNoteHtml([
        churnRow({ p_start: '2026-07-01', p_end: '2026-07-31' }),
        churnRow({ new: 0, newbie_no_return: null, newbie_no_return_pct: null,
                   newbie_matures_on: '2026-09-30' }),
    ]);
    return later(() => {
        const html = byId['pane-churn'].innerHTML;
        assert.ok(html.includes('Последняя точка: «Не вернулись» — июл 26 (в авг 26 новых не было).'),
            'подпись для месяца без новых: ' + (html.match(/Последняя точка[^<]*/) || ['—'])[0]);
    });
});

test('«Отток»: будущий период — подпись вместо плиток, без исключения', () => {
    const future = churnRow({ p_start: '2026-10-01', p_end: '2026-10-31', label: 'Октябрь 2026',
                              asof: null, state: 'future', start_alive: null, died: null,
                              reactivated: null, bounced: null, new: null, new_died: null,
                              end_alive: null, churn_pct: null, newbie_no_return: null,
                              newbie_no_return_pct: null, newbie_matures_on: null,
                              damage_month: null, damage_year: null, slowing: null,
                              slowing_base: null, slowing_pct: null });
    const { sandbox, byId } = loadGuests({
        views: ['static/js/guests/views-churn.js'], init: true,
        respond: churnRespond(Object.assign(metaOf(), { period_type: 'month' }),
                              Object.assign(churnData(future), { return_gaps: null })),
    });
    sandbox.Guests.activateTab('churn');
    return later(() => {
        const html = byId['pane-churn'].innerHTML;
        assert.ok(!html.includes('pane-error'), 'вид упал на будущем периоде');
        assert.ok(html.includes('считать пока нечего'), 'нет подписи про будущий период');
        assert.ok(!html.includes('<h3>Кто уходит'), 'у будущего периода нечего разбирать');
        assert.ok(!html.includes('<h3>Бары рядом'), 'у будущего периода нечего сравнивать');
        assert.ok(!html.includes('id="churnRateChart"'),
            'у будущего периода графики с пустым концом спорят с подписью «считать нечего»');
        assert.ok(html.includes('class="sync-btn churn-jump" data-day="2026-09-12">Открыть последний ' +
            'период с данными<'), 'нет кнопки к последнему периоду с данными');
    });
});

test('«Открыть последний период с данными» выбирает в полосе период того же шага', () => {
    const strip = makeStrip();
    const { sandbox } = loadGuests({ views: [], strip, init: true });
    sandbox.Guests.showPeriodOf('2026-09-12');
    assert.equal(strip.periodCalls.length, 1, 'выбор не ушёл в полосу');
    const p = strip.periodCalls[0];
    assert.deepEqual([p.start, p.end, p.granularity], ['2026-09-01', '2026-09-30', 'month'],
        'у месяца — месяц, где лежит последний полный день данных');
});

// ---------------------------------------------------------------- вкладка «LTV»
function ltvRow(over) {
    return Object.assign({
        p_start: '2026-08-01', p_end: '2026-08-31', label: 'Август 2026', asof: '2026-08-31',
        state: 'complete', guests: 10, checks: 40, revenue: 50000, ltv: 5000, avg_check: 1250,
        checks_per_guest: 4.0, delta: 614, check_effect: 332, frequency_effect: 282,
    }, over || {});
}
function ltvData(byVenue) {
    return {
        asof: '2026-08-31', step: 'month',
        lifetime: { guests: 10, revenue: 50000, avg_ltv: 5000, checks: 40, avg_check: 1250,
                    checks_per_guest: 4.0 },
        ytd: { guests: 5, revenue: 10000, avg_revenue_per_guest: 2000 },
        by_venue: byVenue,
        series: [ltvRow({ p_start: '2026-07-01', p_end: '2026-07-31', label: 'Июль 2026',
                          ltv: 4386, delta: null, check_effect: null, frequency_effect: null }),
                 ltvRow(),
                 ltvRow({ p_start: '2026-09-01', p_end: '2026-09-30', state: 'partial',
                          asof: '2026-09-12', delta: -400, check_effect: 0,
                          frequency_effect: -400 })],
    };
}

test('LTV: дата среза, из чего состоит и ряд с разложением изменения', () => {
    const { sandbox, byId } = loadGuests({
        views: ['static/js/guests/views-ltv.js'], init: true,
        respond: () => ({ meta: Object.assign(metaOf(), { period_type: 'month' }),
                          data: ltvData([{ store: 'bolshoy', store_name: 'Большой пр. В.О',
                                           guests: 10, ltv: 5000 }]) }),
    });
    sandbox.Guests.activateTab('ltv');
    return later(() => {
        // fmtMoney ставит перед «₽» узкий пробел — сравниваем без оглядки на вид пробела.
        const html = byId['pane-ltv'].innerHTML.replace(/[\u2009\u00a0]/g, ' ');
        assert.ok(html.includes('LTV на 31.08.2026'), 'нет даты среза у LTV');
        assert.ok(html.includes('Чеков на гостя') && html.includes('4,00'), 'нет частоты');
        assert.ok(html.includes('+614 ₽') && html.includes('+332 ₽') && html.includes('+282 ₽'),
            'нет разложения изменения');
        assert.ok(html.includes('−400 ₽'), 'отрицательное изменение без знака');
        assert.ok(html.includes('row-partial') && html.includes('по 12.09'),
            'неполный период не помечен');
        assert.ok(html.includes('LTV по точкам'), 'у сети есть сравнение баров');
    });
});

test('LTV при выбранном баре не рисует сравнение баров', () => {
    const { sandbox, byId } = loadGuests({
        views: ['static/js/guests/views-ltv.js'], strip: makeStrip({ bar: 'ligovskiy' }), init: true,
        respond: () => ({ meta: metaOf('ligovskiy', 'Лиговский'), data: ltvData([]) }),
    });
    sandbox.Guests.activateTab('ltv');
    return later(() => {
        const html = byId['pane-ltv'].innerHTML;
        assert.ok(!html.includes('LTV по точкам'), 'сравнение баров показано в режиме бара');
        assert.ok(html.includes('при выборе «Все бары»'), 'нет подсказки, где сравнение');
    });
});

// ---------------------------------------------------------------- сортировка таблиц (2026-12-23)
// static/js/guests/sort.js: первый клик — по типу колонки, второй — обратно, третий — исходный
// порядок; пустые и закреплённые строки внизу; равные — в исходном порядке таблицы. Длинные
// списки сортируются целиком до обрезки (RFM, гости акции, «Товары»), список гостей «Оттока» —
// на сервере (?sort=&dir=). Правила — docs/guests.md, «Сортировка таблиц».

const J = (x) => JSON.parse(JSON.stringify(x));   // значения из VM — в объекты этого мира

test('сортировка: цикл кликов — по типу колонки, обратно, исходный порядок', () => {
    const S = loadGuests({}).sandbox.GSort;
    const next = (cur, col, type, def) => J(S.nextState(cur, col, type, def || null));
    assert.deepEqual(next(null, 'left', 'num'), { col: 'left', dir: 'desc' }, 'числа — сначала большие');
    assert.deepEqual(next({ col: 'left', dir: 'desc' }, 'left', 'num'), { col: 'left', dir: 'asc' });
    assert.equal(next({ col: 'left', dir: 'asc' }, 'left', 'num'), null, 'третий клик — исходный порядок');
    assert.deepEqual(next(null, 'name', 'text'), { col: 'name', dir: 'asc' }, 'текст — от А до Я');
    assert.deepEqual(next(null, 'day', 'date'), { col: 'day', dir: 'desc' }, 'даты — сначала новые');
    assert.deepEqual(next(null, 'seg', 'ord'), { col: 'seg', dir: 'asc' }, 'категории — по порядку');
    // Колонка исходного порядка таблицы: стрелка уже стоит, второй клик и есть исходный порядок.
    const def = { col: 'count', dir: 'desc' };
    assert.deepEqual(next(null, 'count', 'num', def), { col: 'count', dir: 'asc' });
    assert.equal(next({ col: 'count', dir: 'asc' }, 'count', 'num', def), null);
    assert.deepEqual(next(null, 'store', 'text', def), { col: 'store', dir: 'asc' });
    assert.equal(next({ col: 'store', dir: 'desc' }, 'count', 'num', def), null,
        'клик по колонке исходного порядка — сам исходный порядок');
});

test('сортировка: пустые внизу в обе стороны, равные — по исходному порядку, закреплённые — последними', () => {
    const S = loadGuests({}).sandbox.GSort;
    const items = [{ idx: 0, value: '5' }, { idx: 1, value: '' }, { idx: 2, value: '7' },
                   { idx: 3, value: '5' }, { idx: 4, pin: true, value: '100' }, { idx: 5, value: null }];
    const idx = (list) => J(list.map((x) => x.idx));
    assert.deepEqual(idx(S.order(items, 'num', 'desc')), [2, 0, 3, 1, 5, 4]);
    assert.deepEqual(idx(S.order(items, 'num', 'asc')), [0, 3, 2, 1, 5, 4]);
    const names = ['Яблоко', 'apple', 'банан', 'Арбуз', 'Ёж', 'арбуз'];
    const text = S.order(names.map((n, i) => ({ idx: i, value: n })), 'text', 'asc');
    assert.deepEqual(J(text.map((x) => names[x.idx])), ['Арбуз', 'арбуз', 'банан', 'Ёж', 'Яблоко', 'apple'],
        'алфавит: без регистра, «ё» как «е», кириллица перед латиницей');
    const days = ['2026-08-03', '2026-08-10', '2026-07-27'];
    assert.deepEqual(idx(S.order(days.map((d, i) => ({ idx: i, value: d })), 'date', 'desc')), [1, 0, 2]);
    const rows = [{ n: 'Б', x: 2 }, { n: 'А', x: null }, { n: 'В', x: 2 }, { n: 'Г', x: 9 }];
    const cols = { x: { type: 'num', value: (r) => r.x } };
    const ns = (list) => J(list.map((r) => r.n));
    assert.deepEqual(ns(S.sortList(rows, { col: 'x', dir: 'desc' }, cols)), ['Г', 'Б', 'В', 'А']);
    assert.deepEqual(ns(S.sortList(rows, { col: 'x', dir: 'asc' }, cols)), ['Б', 'В', 'Г', 'А']);
    assert.deepEqual(ns(S.sortList(rows, { col: 'нет', dir: 'asc' }, cols)), ['Б', 'А', 'В', 'Г'],
        'колонки нет в таблице — исходный порядок');
    assert.deepEqual(ns(S.sortList(rows, null, cols)), ['Б', 'А', 'В', 'Г']);
});

test('сортировка: заголовок — кнопка со стрелкой, значение ячейки — data-v', () => {
    const S = loadGuests({}).sandbox.GSort;
    assert.equal(S.th('Ушли', 'num', { col: 'left' }),
        '<th class="num" data-sort="num" data-sort-col="left" aria-sort="none"><button type="button" ' +
        'class="gsort" title="Сортировать: сначала большие"><span class="gsort-ico" aria-hidden="true">↕</span>' +
        '<span class="gsort-label">Ушли</span></button></th>', 'у чисел стрелка — перед подписью');
    assert.ok(S.th('Бар', 'text').includes('<span class="gsort-label">Бар</span><span class="gsort-ico"'),
        'у текста стрелка — после подписи');
    assert.ok(S.th('<b>', 'text').includes('<span class="gsort-label">&lt;b&gt;</span>'), 'подпись не экранирована');
    assert.ok(S.th('Было → стало', 'num', { hints: { desc: 'сильнее упали', asc: 'меньше упали' } })
        .includes('data-sort-hints="сильнее упали|меньше упали"'), 'нет своих подписей направлений');
    assert.equal(S.v(null), ' data-v=""');
    assert.equal(S.v(0), ' data-v="0"');
    assert.equal(S.v('a"b'), ' data-v="a&quot;b"');
});

test('сортировка: RFM — весь отфильтрованный список, потом первые 50', () => {
    const guests = Array.from({ length: 60 }, (_, i) => ({
        guest_id: 'g' + i, name: 'Гость ' + (99 - i), phone: '7900' + i, card_number: 'c' + i,
        last_visit: '2026-08-01', recency_days: 12, frequency: 10, orders: 10, avg_check: 300,
        monetary: 60000 - i * 100, r: 'R4', f: 'F3', segment: 'LOYAL' }));
    const answer = { meta: metaOf(), data: {
        asof: '2026-08-13', window_start: '2025-08-14', window_days: 365, total_guests: 60,
        venue: null, venue_name: null, venues: [], r_thresholds: [7, 14, 30, 60],
        f_thresholds: [260, 104, 52, 12],
        segments: [{ segment: 'LOYAL', count: 60, share_pct: 100, revenue: 3000000 }], guests } };
    const plain = loadGuests({ views: ['static/js/guests/views-rfm.js'], respond: () => answer });
    plain.sandbox.Guests.activateTab('rfm');
    const sorted = loadGuests({ views: ['static/js/guests/views-rfm.js'], respond: () => answer });
    sorted.sandbox.GSort.set('rfmGuests', { col: 'name', dir: 'asc' });
    sorted.sandbox.Guests.activateTab('rfm');
    return later(() => {
        const firstName = (html) => (/<tr><td>([^<]*)<\/td>/.exec(html) || [])[1];
        assert.equal(firstName(plain.byId.rfmTbody.innerHTML), 'Гость 99', 'исходно — по выручке');
        assert.equal(firstName(sorted.byId.rfmTbody.innerHTML), 'Гость 40',
            'отсортированы только первые 50, а не весь список');
        assert.equal((sorted.byId.rfmTbody.innerHTML.match(/<tr>/g) || []).length, 50);
        assert.ok(plain.byId['pane-rfm'].innerHTML.includes('data-sort-id="rfmGuests" data-sort-mode="data" ' +
            'data-sort-default="monetary:desc"'), 'таблица гостей без сортировки');
    });
});

test('сортировка: гости акции — весь список до первых 100, «№» — место в порядке', () => {
    const guest = (card, name, visits, sum) => ({
        card_number: card, customer_name: name, visits, orders: visits, visit_dates: [],
        last_visit: '2026-07-01', first_visit: '2026-07-01', recency_days: 0, frequency_per_week: 1,
        avg_check: Math.round(sum / visits), sum_with_discount: sum, discount_sum: 10,
        stores: ['Лиговский'], dishes: [] });
    const guests = [guest('1', 'Анна', 1, 900), guest('2', 'Борис', 5, 500), guest('3', 'Вера', 3, 700)];
    const answer = Object.assign({}, PROMO_ANSWER, { discounts: { 'Часы': guests, '__all__': guests } });
    const { sandbox, byId } = loadGuests({
        views: ['static/js/guests/views-promo.js'], strip: makeStrip({ bar: 'ligovskiy' }), init: true,
        respond: () => answer,
    });
    sandbox.GSort.set('promoGuests', { col: 'visits', dir: 'desc' });
    sandbox.Guests.activateTab('promo');
    return promoAfter(() => {
        const rows = byId.promoGuestRows.innerHTML;
        assert.deepEqual([...rows.matchAll(/<td>(Анна|Борис|Вера)<\/td>/g)].map((m) => m[1]),
            ['Борис', 'Вера', 'Анна'], 'не по визитам');
        assert.ok(rows.startsWith('<tr><td class="num dim">1</td><td>Борис</td>'), '«№» не по месту');
        assert.ok(byId.promoGuestNote.innerHTML.includes('Гостей: <b>3</b>'));
        assert.ok(byId['pane-promo'].innerHTML.includes('data-sort-id="promoGuests" data-sort-mode="data" ' +
            'data-sort-default="revenue:desc"'), 'таблица гостей акции без сортировки');
    }, 'Акции, сортировка');
});

test('сортировка: «Товары» — весь список с сервера (limit=all), на экране 30, «#» по месту', () => {
    const items = Array.from({ length: 35 }, (_, i) => ({
        dish_name: 'Позиция ' + String(i + 1).padStart(2, '0'), amount: i + 1,
        revenue: 10000 - i * 100, guests: 5 }));
    const load = () => loadGuests({ views: ['static/js/guests/views-products.js'],
        respond: () => ({ meta: metaOf(), data: { mode: 'top', limit: null, items } }) });
    const plain = load();
    plain.sandbox.Guests.activateTab('products');
    const sorted = load();
    sorted.sandbox.GSort.set('prod-top', { col: 'amount', dir: 'desc' });
    sorted.sandbox.Guests.activateTab('products');
    return later(() => {
        const call = plain.fetchCalls.find((c) => String(c.url).startsWith('/api/guests/products?'));
        assert.deepEqual([query(call.url).get('mode'), query(call.url).get('limit')], ['top', 'all'],
            'страница не просит весь список');
        assert.ok(plain.byId.prodRows.innerHTML.startsWith('<tr><td class="dim">1</td><td>Позиция 01</td>'),
            'исходно — как отдал сервер');
        const rows = sorted.byId.prodRows.innerHTML;
        assert.equal((rows.match(/<tr>/g) || []).length, 30, 'на экране не 30 строк');
        assert.ok(rows.startsWith('<tr><td class="dim">1</td><td>Позиция 35</td>'),
            'по количеству — не весь список или «#» не по месту');
        const more = sorted.byId.prodMore.innerHTML;
        assert.ok(more.includes('Показаны первые 30 из 35 позиций') && more.includes('показать все 35'),
            'нет кнопки «показать все»');
        const html = plain.byId['pane-products'].innerHTML;
        assert.ok(html.includes('data-sort-id="prod-top" data-sort-mode="data" data-sort-default="revenue:desc"'));
        assert.ok(!html.includes('Сортировка по выручке.'), 'старая подпись о порядке — его видно по стрелке');
    });
});

test('сортировка: список гостей «Оттока» — порядок всей группы задаёт сервер, подпись и CSV в нём же', () => {
    const respond = (url) => {
        const q = query(url);
        const meta = Object.assign(metaOf(q.get('store')), { period_type: 'month', p_end: '2026-08-31' });
        if (String(url).startsWith('/api/guests/churn-guests?')) {
            return { meta, data: Object.assign(guestList(q.get('group'), q.get('bucket')),
                                               { sort: q.get('sort'), dir: q.get('dir') }) };
        }
        return { meta, data: churnData(churnRow()) };
    };
    const listCall = (calls) => calls.find((c) => String(c.url).startsWith('/api/guests/churn-guests?'));
    // Вся сеть, «Ушли» по последнему визиту, сначала старые.
    const net = loadGuests({ views: ['static/js/guests/views-churn.js'], strip: makeStrip(), init: true, respond });
    net.sandbox.GSort.set('churnList-left', { col: 'last_visit', dir: 'asc' });
    net.sandbox.Guests.activateTab('churn');
    // Бар выбран: «Любимой точки» в списке нет — её выбор не уходит, порядок «самые ценные».
    const bar = loadGuests({ views: ['static/js/guests/views-churn.js'], strip: makeStrip({ bar: 'ligovskiy' }),
                             init: true, respond });
    bar.sandbox.GSort.set('churnList-left', { col: 'favorite_store', dir: 'asc' });
    bar.sandbox.Guests.activateTab('churn');
    // «Стали ходить реже» по «было → стало»: ключ сервера visits_drop и свои подписи.
    const slow = loadGuests({ views: ['static/js/guests/views-churn.js'], strip: makeStrip({ bar: 'ligovskiy' }),
                              init: true, respond });
    slow.byId['pane-churn'].dataset.group = 'slowing';
    slow.sandbox.GSort.set('churnList-slowing', { col: 'visits_change', dir: 'desc' });
    slow.sandbox.Guests.activateTab('churn');
    return later(() => {
        const q = query(listCall(net.fetchCalls).url);
        assert.deepEqual([q.get('group'), q.get('sort'), q.get('dir'), q.get('limit')],
            ['left', 'last_visit', 'asc', '50'], 'выбор не ушёл на сервер');
        const html = net.byId['pane-churn'].innerHTML.replace(/[\u2009\u00a0]/g, ' ');
        assert.ok(html.includes('Порядок: «Последний визит», сначала старые — по всей группе; всего 4, ' +
            'все с телефонами — в CSV (в том же порядке).'), 'подпись не говорит порядок');
        assert.ok(html.includes('&group=left&dead_days=30&sort=last_visit&dir=asc&export=csv'),
            'CSV не в том же порядке');
        assert.ok(html.includes('data-sort-id="churnList-left" data-sort-mode="data" ' +
            'data-sort-default="damage_month:desc"'), 'список без сортировки или без исходного порядка');
        assert.ok(!/<th[^>]*data-sort[^>]*><button[^>]*><span class="gsort-label">Телефон/.test(html),
            'телефон сортируется');
        const qb = query(listCall(bar.fetchCalls).url);
        assert.deepEqual([qb.get('sort'), qb.get('dir')], [null, null], 'выбор скрытой колонки ушёл на сервер');
        assert.ok(bar.byId['pane-churn'].innerHTML.includes('Сверху — самые ценные: по ущербу в месяц'));
        const qs = query(listCall(slow.fetchCalls).url);
        assert.deepEqual([qs.get('group'), qs.get('sort'), qs.get('dir')], ['slowing', 'visits_drop', 'desc']);
        assert.ok(slow.byId['pane-churn'].innerHTML.includes('Порядок: «Визитов: было → стало», сначала ' +
            'сильнее упали — по всей группе'), 'нет своих подписей «было → стало»');
    });
});

// Итог печатаем после того, как отработают асинхронные проверки.
setTimeout(() => {
    console.log(`\n${passed} ok, ${failed} failed`);
    process.exit(failed ? 1 : 0);
}, 400);
