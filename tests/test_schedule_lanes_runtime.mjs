/**
 * Сетка графика «сотрудник × день» (/schedule): статусы смен различаются формой,
 * «Покрытие точек» — строка на каждую точку, легенда рисует то же, что сетка.
 *
 *     node tests/test_schedule_lanes_runtime.mjs
 *
 * Настоящие common.js + screens.js исполняются в Node на подставном месяце;
 * разметка renderEditLanes и renderLegend проверяется по классам и стилям.
 *
 * Зачем (2026-12-12, жалоба владельца «плохо видно, не симметрично, статус смен
 * практически не различается»): «сегодня», «ждёт факт» и «конфликт» были тремя
 * тёплыми кольцами одной толщины, а покрытие — сеткой 2×2 из точек 6px, где пятая
 * точка (бар «Марата») висела одна внизу. Тест держит новую раскладку.
 */

import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const read = (p) => fs.readFileSync(path.join(ROOT, p), 'utf8');
const css = read('static/schedule/schedule.css');
const screensSrc = read('static/js/schedule/screens.js');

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

// ---------------------------------------------------------------- стенд
const TODAY = '2026-12-12';
const LOCATIONS = [
    { id: 1, name: 'Варшавская', short_name: 'Вар', venue_key: 'varshavskaya' },   // #6f93a6
    { id: 2, name: 'Большой', short_name: 'ВО', venue_key: 'bolshoy' },             // #c08f9b
    { id: 3, name: 'Кременчугская', short_name: 'Крем', venue_key: 'kremenchugskaya' },
    { id: 4, name: 'Лиговский', short_name: 'Лиг', venue_key: 'ligovskiy' },
    { id: 7, name: 'Марата', short_name: 'Марата', venue_key: 'marata' }
];
const A = 'Иванова Анна', P = 'Петров Пётр';

function shift(id, emp, name, day, loc, opts = {}) {
    return {
        id, employee_id: emp, employee_name: name, location_id: loc,
        date: '2026-12-' + day, start_time: opts.eve ? '18:00' : '12:00',
        role_name: opts.eve ? 'второй бармен' : 'бармен',
        fact_minutes: opts.fact === undefined ? null : opts.fact
    };
}

function boot(bar) {
    const sandbox = { console, Math, Number, String, Object, Array, JSON, Date, isNaN, Promise, parseInt, parseFloat };
    sandbox.window = sandbox;
    vm.createContext(sandbox);
    for (const f of ['static/js/schedule/common.js', 'static/js/schedule/screens.js']) {
        new vm.Script(read(f), { filename: f }).runInContext(sandbox);
    }
    sandbox.KStrip = { get: () => ({ bar: bar || '' }) };
    const S = sandbox.Schedule;
    S.todayStr = () => TODAY;
    S.state.year = 2026;
    S.state.month = 12;
    S.state.locations = LOCATIONS;
    S.state.employees = [{ id: 'e1', name: A }, { id: 'e2', name: P }];
    S.state.shifts = [
        shift(1, 'e1', A, '09', 1, { fact: 600 }),   // прошла, факт есть   -> отработана
        shift(2, 'e1', A, '10', 1),                  // прошла без факта    -> ждёт факт
        shift(3, 'e1', A, '12', 2),                  // сегодня
        shift(4, 'e1', A, '15', 3),                  // впереди             -> предстоит
        shift(5, 'e2', P, '16', 4),                  // в день заявки       -> конфликт
        shift(6, 'e2', P, '12', 7, { eve: true })    // вечер Марата: точку не покрывает
    ];
    S.state.dayOffs = [{ employee_name: P, date_from: '2026-12-16', date_to: '2026-12-16' }];
    return S;
}

function host() {
    return { innerHTML: '', querySelectorAll: () => [], style: { setProperty() {}, removeProperty() {} } };
}
function lanes(bar) {
    const h = host();
    boot(bar).renderEditLanes(h, {});
    return h.innerHTML;
}
function legend() {
    const h = host();
    boot('').renderLegend(h);
    return h.innerHTML;
}

// { '<shift id>': { cls, style } }
function blocks(html) {
    const out = {};
    const re = /<div class="el-cell([^"]*)"[^>]*data-shift-id="(\d+)"[^>]*><span class="el-blk" style="([^"]*)"/g;
    let m;
    while ((m = re.exec(html))) out[m[2]] = { cls: m[1], style: m[3] };
    return out;
}
const borderOf = (style) => (/border:([^;]*)/.exec(style) || [])[1];

// [{ name, cls, cells, holes, gaps, ok, count }]
function covRows(html) {
    return html.split('<div class="el-row el-foot el-cov-row').slice(1).map((chunk) => {
        const row = chunk.split('<div class="el-row')[0];
        return {
            cls: /^([^"]*)"/.exec(row)[1],
            name: /<span class="el-cv-nm">([^<]*)<\/span>/.exec(row)[1],
            cells: (row.match(/<div class="el-cov[ "]/g) || []).length,
            holes: (row.match(/el-cv el-cv-hole/g) || []).length,
            gaps: (row.match(/el-cv el-cv-gap/g) || []).length,
            ok: (row.match(/<span class="el-cv" style="background:rgba/g) || []).length,
            count: /<div class="el-gauge el-cv-n">([^<]*)<\/div>/.exec(row)[1]
        };
    });
}

const html = lanes('');
const B = blocks(html);

// ---------------------------------------------------------------- статусы
test('статус — формой рамки: ждёт факт — пунктир, конфликт — сплошная красная', () => {
    assert.match(borderOf(B['2'].style), /^2px dashed /, 'ждёт факт');
    assert.match(borderOf(B['5'].style), /^2px solid /, 'конфликт');
    assert.notEqual(borderOf(B['2'].style).split(' ').pop(), borderOf(B['5'].style).split(' ').pop(),
        'у «ждёт факт» и конфликта разный цвет рамки');
});

test('сегодня — не рамка на смене, а выделенный столбец дня', () => {
    assert.match(borderOf(B['3'].style), /^1px solid /, 'у сегодняшней смены нет рамки статуса');
    assert.match(B['3'].cls, /\bis-today\b/, 'клетка сегодняшнего дня несёт is-today');
    for (const id of ['1', '4']) assert.match(borderOf(B[id].style), /^1px solid /, 'смена ' + id);
    assert.doesNotMatch(html, /box-shadow:0 0 0 2px/, 'колец-теней на сменах больше нет');
});

test('яркость = время: прошедшее бледнее, сегодня и впереди — ярко', () => {
    assert.match(B['1'].style, /rgba\(111,147,166,0\.5\)/, 'отработана — бледная');
    assert.match(B['2'].style, /rgba\(111,147,166,0\.5\)/, 'ждёт факт — прошла, бледная');
    assert.match(B['3'].style, /rgba\(192,143,155,0\.9\)/, 'сегодня — ярко');
    assert.match(B['4'].style, /rgba\(195,165,95,0\.9\)/, 'предстоит — ярко');
});

// ---------------------------------------------------------------- покрытие
test('покрытие: строка на каждую точку, в каждой — все дни месяца', () => {
    const rows = covRows(html);
    assert.deepEqual(rows.map((r) => r.name), LOCATIONS.map((l) => l.short_name));
    for (const r of rows) assert.equal(r.cells, 31, r.name + ': клетка на каждый день');
    assert.doesNotMatch(html, /el-cgrid|el-cdot/, 'сетки 2×2 из точек больше нет');
});

test('покрытие: дыра — только сегодня и вперёд, вечер точку не закрывает', () => {
    const rows = Object.fromEntries(covRows(html).map((r) => [r.name, r]));
    // дни 12..31 = 20; минус дни с дневной сменой точки
    assert.equal(rows['Вар'].holes, 20, 'Вар: смены только в прошлом');
    assert.equal(rows['Вар'].ok, 2, 'Вар: 9-е и 10-е закрыты');
    assert.equal(rows['Вар'].gaps, 9, 'Вар: прошедшие дни без смены — штрих, не дыра');
    assert.equal(rows['ВО'].holes, 19, 'ВО: сегодня закрыто');
    assert.equal(rows['Крем'].holes, 19);
    assert.equal(rows['Лиг'].holes, 19, 'смена-конфликт точку всё равно закрывает');
    assert.equal(rows['Марата'].holes, 20, 'вечер 12-го — не дневная смена');
    assert.equal(rows['Вар'].count, '20 дыр');
    assert.equal(rows['ВО'].count, '19 дыр');
    const total = +/<span class="el-hole"[^>]*>(\d+)<\/span>/.exec(html)[1];
    assert.equal(total, 20 + 19 + 19 + 19 + 20, 'общий счёт = сумма строк');
});

test('покрытие: выбран бар — его строка выделена, остальные приглушены', () => {
    const rows = covRows(lanes('kremenchugskaya'));
    assert.deepEqual(rows.map((r) => r.cls.trim()), ['is-dim', 'is-dim', 'is-focus', 'is-dim', 'is-dim']);
    assert.ok(covRows(html).every((r) => r.cls.trim() === ''), '«Все бары» — без выделения');
});

test('склонение счёта дыр', () => {
    const h = host();
    const S = boot('');
    // одна дыра у Крем: закрываем все дни, кроме 20-го
    const extra = [];
    for (let d = 12; d <= 31; d++) if (d !== 15 && d !== 20) extra.push(shift(100 + d, 'e1', A, String(d), 3));
    S.state.shifts = S.state.shifts.concat(extra);
    S.renderEditLanes(h, {});
    const krem = covRows(h.innerHTML).find((r) => r.name === 'Крем');
    assert.equal(krem.count, '1 дыра');
});

// ---------------------------------------------------------------- легенда
test('легенда рисует статус тем же стилем, что клетка сетки', () => {
    const lg = legend();
    const sample = (label) => {
        const m = new RegExp('<span class="lg-sblk" style="([^"]*)"></span></span><span class="lg-t">' + label).exec(lg);
        assert.ok(m, 'нет образца «' + label + '»');
        return m[1];
    };
    assert.equal(borderOf(sample('ждёт факт')), borderOf(B['2'].style), 'ждёт факт: рамка как в сетке');
    assert.equal(borderOf(sample('конфликт')), borderOf(B['5'].style), 'конфликт: рамка как в сетке');
    assert.equal(borderOf(sample('предстоит')), borderOf(B['4'].style), 'предстоит: рамка как в сетке');
    assert.match(lg, /<span class="lg-cell is-today">/, 'сегодня — образец столбца');
    assert.doesNotMatch(lg, /box-shadow/, 'колец-теней в легенде нет');
});

test('легенда объясняет покрытие теми же метками, что подвал', () => {
    const lg = legend();
    assert.match(lg, /ПОКРЫТИЕ ТОЧЕК/);
    assert.match(lg, /el-cv el-cv-hole/);
    assert.match(lg, /el-cv el-cv-gap/);
});

// ---------------------------------------------------------------- CSS
test('schedule.css: токены яркости и столбца «сегодня» в обеих темах', () => {
    for (const t of ['--sh-fill-ahead', '--sh-fill-past', '--sh-today-col', '--sh-today-edge']) {
        assert.equal((css.match(new RegExp(t + ':\\s*[^;]+;', 'g')) || []).length, 2, t + ': светлая и тёмная');
    }
    assert.doesNotMatch(css + screensSrc, /--sh-fill-(soon|done)/, 'старые токены с обратным смыслом убраны');
    const rule = /([^{}]*)\{\s*background:\s*var\(--sh-today-col\)/.exec(css);
    assert.ok(rule, 'нет общего правила столбца «сегодня»');
    for (const sel of ['.el-dh.is-today', '.el-cell.is-today', '.el-cov.is-today', '.lg-cell.is-today']) {
        assert.ok(rule[1].includes(sel), sel + ' — в общем правиле');
    }
    assert.match(css, /\.el-cv-hole\s*\{[^}]*var\(--sh-ring-conflict\)/, 'дыра — цветом конфликта темы');
});

console.log(`\n${passed} passed, ${failed} failed`);
process.exit(failed === 0 ? 0 : 1);
