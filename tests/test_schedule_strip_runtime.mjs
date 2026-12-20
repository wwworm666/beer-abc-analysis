/**
 * График на полосе «Бар и период»: месяц — из полосы, без полосы — месяц рабочего дня бара.
 * Бар в полосе графика не выбирается (решение владельца 2026-12-20, вместо прежнего Р9 «все
 * точки, выбранная выделена»): бар, выбранный на других страницах, график не читает.
 *
 *     node tests/test_schedule_strip_runtime.mjs
 *
 * Настоящие period_core.js, common.js и screens.js исполняются в Node; полоса (window.KStrip) —
 * подставная, её период и бар меняет тест.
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
        console.log(`      ${e && e.stack}`);
    }
}

// ---------------------------------------------------------------- стенд

const LOCATIONS = [
    { id: 1, name: 'Варшавская', short_name: 'Вар', venue_key: 'varshavskaya' },
    { id: 2, name: 'Большой', short_name: 'ВО', venue_key: 'bolshoy' },
    { id: 3, name: 'Кременчугская', short_name: 'Крем', venue_key: 'kremenchugskaya' },
    { id: 4, name: 'Лиговский', short_name: 'Лиг', venue_key: 'ligovskiy' }
];

// nowMs — «часы устройства» для запасного пути без полосы.
function boot({ strip, nowMs } = {}) {
    const RealDate = Date;
    class FakeDate extends RealDate {
        constructor(...args) { super(...(args.length ? args : [nowMs === undefined ? RealDate.now() : nowMs])); }
        static now() { return nowMs === undefined ? RealDate.now() : nowMs; }
    }
    const sandbox = { console, Math, Number, String, Object, Array, JSON, Date: FakeDate, isNaN, Promise, parseInt, parseFloat };
    sandbox.window = sandbox;
    vm.createContext(sandbox);
    new vm.Script(read('static/js/shared/period/period_core.js'), { filename: 'period_core.js' }).runInContext(sandbox);
    if (strip) sandbox.KStrip = strip;
    for (const f of ['static/js/schedule/common.js', 'static/js/schedule/screens.js']) {
        new vm.Script(read(f), { filename: f }).runInContext(sandbox);
    }
    const S = sandbox.Schedule;
    S.state.locations = LOCATIONS;
    return { S, sandbox };
}

function fakeStrip(period, bar) {
    const st = { period, bar: bar || '' };
    return { get: () => ({ period: st.period, bar: st.bar }), _st: st };
}

const month = (start, end) => ({ granularity: 'month', start, end, key: start + '_' + end });
const week = (start, end) => ({ granularity: 'week', start, end, key: start + '_' + end });

function host() {
    return { innerHTML: '', querySelectorAll: () => [], style: { setProperty() {}, removeProperty() {} } };
}

// ---------------------------------------------------------------- месяц

test('месяц графика — показанный в полосе', () => {
    const { S } = boot({ strip: fakeStrip(month('2026-12-01', '2026-12-31')) });
    assert.equal(S.state.year, 2026);
    assert.equal(S.state.month, 12, 'будущий месяц — график планируют вперёд');
});

test('неделя в полосе — месяц её четверга (Р3)', () => {
    const { S } = boot({ strip: fakeStrip(week('2026-10-26', '2026-11-01')) });
    assert.equal(`${S.state.year}-${S.state.month}`, '2026-10');
});

test('без полосы — месяц рабочего дня: 1-е число до 06:00 МСК — ещё прошлый месяц', () => {
    // 01.11.2026 02:00 МСК = 31.10.2026 23:00 UTC
    const { S } = boot({ nowMs: Date.UTC(2026, 9, 31, 23, 0) });
    assert.equal(`${S.state.year}-${S.state.month}`, '2026-10');
    // 01.11.2026 07:00 МСК — уже ноябрь
    const later = boot({ nowMs: Date.UTC(2026, 10, 1, 4, 0) }).S;
    assert.equal(`${later.state.year}-${later.state.month}`, '2026-11');
});

test('смена месяца в полосе — syncMonthFromStrip сообщает, что надо перезагрузить', () => {
    const strip = fakeStrip(month('2026-10-01', '2026-10-31'));
    const { S } = boot({ strip });
    assert.equal(S.syncMonthFromStrip(), false, 'тот же месяц — без перезагрузки');
    strip._st.period = month('2026-09-01', '2026-09-30');
    assert.equal(S.syncMonthFromStrip(), true);
    assert.equal(`${S.state.year}-${S.state.month}`, '2026-9');
});

// ---------------------------------------------------------------- бар (2026-12-20)

function withShifts(S) {
    S.todayStr = () => '2026-10-15';
    S.state.year = 2026;
    S.state.month = 10;
    S.state.employees = [{ id: 'e1', name: 'Иван Петров' }];
    S.state.dayOffs = [];
    S.state.shifts = [
        { id: 1, date: '2026-10-20', location_id: 1, employee_id: 'e1', employee_name: 'Иван Петров', role_name: 'бармен', fact_minutes: null },
        { id: 2, date: '2026-10-21', location_id: 4, employee_id: 'e1', employee_name: 'Иван Петров', role_name: 'бармен', fact_minutes: null }
    ];
    S.state.plans = { days: { '2026-10-20': { plan_total: 100, fact_total: 90,
        locations: { 1: { plan: 50, fact: 40 }, 2: { plan: 50, fact: 50 } } } } };
}

// Сетка, «Что сейчас» и «План / Факт» при баре в полосе (выбран на другой странице).
function screensWith(bar) {
    const { S } = boot({ strip: fakeStrip(month('2026-10-01', '2026-10-31'), bar) });
    withShifts(S);
    const lanes = host(), board = host(), pf = host();
    S.renderEditLanes(lanes, {});
    S.renderTodayBoard(board);
    S.renderPlanFact(pf);
    return { S, lanes: lanes.innerHTML, board: board.innerHTML, pf: pf.innerHTML };
}

test('бар из полосы графику не нужен: помощника выделения точки нет', () => {
    const { S } = screensWith('ligovskiy');
    assert.equal(S.focusLocationId, undefined, 'S.focusLocationId убран вместе с выделением');
});

test('бар, выбранный на другой странице, ничего не меняет: всё как при «Все бары»', () => {
    const all = screensWith('');
    for (const bar of ['ligovskiy', 'varshavskaya', 'bolshoy']) {
        const one = screensWith(bar);
        assert.equal(one.lanes, all.lanes, 'сетка — ' + bar);
        assert.equal(one.board, all.board, '«Что сейчас» — ' + bar);
        assert.equal(one.pf, all.pf, '«План / Факт» — ' + bar);
    }
});

test('все точки одинаково яркие: ни выделения, ни приглушения', () => {
    const { lanes, board, pf } = screensWith('ligovskiy');
    assert.doesNotMatch(lanes + board + pf, /is-dim|is-focus|pf-focus/);
    // Обе смены впереди: заливка 0,9 у обеих точек (раньше Вар при выбранном Лиговском — 0,315).
    assert.match(lanes, /rgba\(111,147,166,0\.9\)/, 'Вар: полная яркость');
    assert.match(lanes, /rgba\(125,155,107,0\.9\)/, 'Лиг: полная яркость');
    assert.match(pf, /<th class="pf-tt" title="Большой">/);
});

console.log(`\n${passed} passed, ${failed} failed`);
if (failed) process.exit(1);
