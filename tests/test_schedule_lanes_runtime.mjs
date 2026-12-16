/**
 * Сетка графика «сотрудник × день» (/schedule): статусы смен различаются формой,
 * «Покрытие точек» — одна строка, где в клетке дня рисуются только дыры;
 * легенда рисует то же, что сетка.
 *
 *     node tests/test_schedule_lanes_runtime.mjs
 *
 * Настоящие common.js + screens.js исполняются в Node на подставном месяце;
 * разметка renderEditLanes и renderLegend проверяется по классам и стилям.
 *
 * Зачем (2026-12-12, жалоба владельца «плохо видно, не симметрично, статус смен
 * практически не различается»): «сегодня», «ждёт факт» и «конфликт» были тремя
 * тёплыми кольцами одной толщины, а покрытие — сеткой 2×2 из точек 6px, где пятая
 * точка (бар «Марата») висела одна внизу. Первая переделка — строка на каждую точку —
 * вышла «очень широким блоком, перебор»: теперь одна строка, дыра — капсула
 * размера смены в красной обводке с цветами точек, у которых нет дневной смены.
 *
 * 2026-12-13 («фиолетовый сливается с розовым ВО»): «Марата» — кофейный, в тёмной
 * теме — своя ступень из токена --sh-bar-marata; отработанная смена обведена полным
 * цветом точки: бледный тёмный цвет без обводки похож на яркий чужой.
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
    { id: 1, name: 'Варшавская', short_name: 'Вар', venue_key: 'varshavskaya' },
    { id: 2, name: 'Большой', short_name: 'ВО', venue_key: 'bolshoy' },
    { id: 3, name: 'Кременчугская', short_name: 'Крем', venue_key: 'kremenchugskaya' },
    { id: 4, name: 'Лиговский', short_name: 'Лиг', venue_key: 'ligovskiy' },
    { id: 7, name: 'Марата', short_name: 'Марата', venue_key: 'marata' }
];
// цвета точек (BAR_COLORS в screens.js)
const COL = { 'Вар': '#6f93a6', 'ВО': '#c08f9b', 'Крем': '#c3a55f', 'Лиг': '#7d9b6b', 'Марата': '#6b4e3d' };
const cols = (...names) => names.map((n) => COL[n]);
const A = 'Иванова Анна', P = 'Петров Пётр';

function shift(id, emp, name, day, loc, opts = {}) {
    return {
        id, employee_id: emp, employee_name: name, location_id: loc,
        date: '2026-12-' + day, start_time: opts.eve ? '18:00' : '12:00',
        role_name: opts.eve ? 'второй бармен' : 'бармен',
        fact_minutes: opts.fact === undefined ? null : opts.fact
    };
}

// tokens — CSS-токены темы, как их отдал бы getComputedStyle(document.body)
function boot(bar, tokens) {
    const sandbox = { console, Math, Number, String, Object, Array, JSON, Date, isNaN, Promise, parseInt, parseFloat };
    sandbox.window = sandbox;
    if (tokens) {
        sandbox.document = { body: {}, documentElement: {} };
        sandbox.getComputedStyle = () => ({ getPropertyValue: (name) => tokens[name] || '' });
    }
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
function lanes(bar, extraShifts) {
    const h = host();
    const S = boot(bar);
    if (extraShifts) S.state.shifts = S.state.shifts.concat(extraShifts);
    S.renderEditLanes(h, {});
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

// Метка дыры целиком: <span class="el-hcap"> + доли + </span>
const CAP_RE = /<span class="el-hcap">(?:<span style="[^"]*"><\/span>)*<\/span>/;
// доли капсулы: [{ color, dim, hatch }]
function segs(cap) {
    return [...cap.matchAll(/<span style="([^"]*)"><\/span>/g)].map((m) => ({
        color: (/(#[0-9a-f]{6})/.exec(m[1]) || [])[1],
        dim: /opacity:0\.35/.test(m[1]),
        hatch: /repeating-linear-gradient\(135deg,/.test(m[1])
    }));
}
// клетки подвала по дням: [{ cls, title, cap, segs }], cap/segs = null, если дыры нет
function covCells(html) {
    const foot = html.split('<div class="el-row el-foot">');
    assert.equal(foot.length, 2, 'подвал «Покрытие точек» — ровно одна строка');
    const cells = foot[1].split('<div class="el-cells">')[1].split('<div class="el-gauge-h">')[0];
    return cells.split('<div class="el-cov').slice(1).map((chunk) => {
        const cap = CAP_RE.exec(chunk);
        return {
            cls: /^([^"]*)"/.exec(chunk)[1],
            title: (/^[^>]*title="([^"]*)"/.exec(chunk) || [])[1] || '',
            cap: cap ? cap[0] : null,
            segs: cap ? segs(cap[0]) : null
        };
    });
}
const badge = (html) => {
    const m = /<span class="el-hole"[^>]*>(\d+)<\/span>/.exec(html);
    return m ? +m[1] : null;
};
const colorsOf = (cell) => cell.segs.map((s) => s.color);

const html = lanes('');
const B = blocks(html);
// подвал разбирается внутри тестов: сломанная разметка — провал теста, а не падение файла
let covMemo = null;
const cov = () => covMemo || (covMemo = covCells(html));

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
    assert.match(borderOf(B['4'].style), /^1px solid rgba\(0,0,0,/, 'предстоящая — волосяная рамка');
    assert.doesNotMatch(html, /box-shadow:0 0 0 2px/, 'колец-теней на сменах больше нет');
});

test('отработанная смена: заливка бледная, обводка — полный цвет точки', () => {
    assert.equal(borderOf(B['1'].style), '1.5px solid rgba(111,147,166,1)', 'обводка цветом Вар');
    assert.match(B['1'].style, /background:rgba\(111,147,166,0\.5\)/, 'заливка по-прежнему бледная');
    assert.match(borderOf(B['2'].style), /^2px dashed /, 'ждёт факт: рамка статуса важнее обводки');
    const dimmed = blocks(lanes('kremenchugskaya'));
    assert.equal(borderOf(dimmed['1'].style), '1.5px solid rgba(111,147,166,0.35)',
        'выбран другой бар — обводка приглушена вместе с заливкой');
});

test('цвет точки по теме: токен --sh-bar-<venue_key>, без токена — BAR_COLORS', () => {
    const marata = LOCATIONS[4];
    assert.equal(boot('').venueColor(marata, 4), COL['Марата'], 'нет DOM — цвет светлой темы');
    assert.equal(boot('', { '--sh-bar-marata': ' #905a33 ' }).venueColor(marata, 4), '#905a33', 'тёмная тема');
    assert.equal(boot('', { '--sh-bar-marata': 'rgb(1,2,3)' }).venueColor(marata, 4), COL['Марата'],
        'не #rrggbb — не берём: цвет разбирается в rgba()');
    const S = boot('', { '--sh-bar-marata': '#905a33' });
    assert.equal(S.venueColor(LOCATIONS[0], 0), COL['Вар'], 'у точки без токена цвет из BAR_COLORS');
    const h = host();
    S.renderEditLanes(h, {});
    assert.match(blocks(h.innerHTML)['6'].style, /rgba\(144,90,51,0\.9\)/, 'сетка рисует цветом темы');
});

test('яркость = время: прошедшее бледнее, сегодня и впереди — ярко', () => {
    assert.match(B['1'].style, /rgba\(111,147,166,0\.5\)/, 'отработана — бледная');
    assert.match(B['2'].style, /rgba\(111,147,166,0\.5\)/, 'ждёт факт — прошла, бледная');
    assert.match(B['3'].style, /rgba\(192,143,155,0\.9\)/, 'сегодня — ярко');
    assert.match(B['4'].style, /rgba\(195,165,95,0\.9\)/, 'предстоит — ярко');
});

// ---------------------------------------------------------------- покрытие
test('покрытие: одна строка, клетка на каждый день; ни сетки 2×2, ни строк на точку', () => {
    assert.equal(cov().length, 31, 'клетка на каждый день месяца');
    assert.match(cov()[11].cls, /\bis-today\b/, 'столбец «сегодня» проходит и через подвал');
    assert.doesNotMatch(html, /el-cgrid|el-cdot|el-cov-row|el-cv[ -"]/, 'старых меток покрытия нет');
});

test('покрытие: дыра — только сегодня и вперёд, в капсуле — цвета точек без дневной смены', () => {
    for (let d = 1; d <= 11; d++) assert.equal(cov()[d - 1].cap, null, d + '-е прошло — метки нет');
    assert.deepEqual(colorsOf(cov()[11]), cols('Вар', 'Крем', 'Лиг', 'Марата'),
        '12-е: ВО закрыта сменой, вечер Марата точку не закрывает');
    assert.equal(cov()[11].title, '12.12 · нет дневной смены: Вар, Крем, Лиг, Марата');
    assert.deepEqual(colorsOf(cov()[14]), cols('Вар', 'ВО', 'Лиг', 'Марата'), '15-е: Крем закрыта');
    assert.deepEqual(colorsOf(cov()[15]), cols('Вар', 'ВО', 'Крем', 'Марата'),
        '16-е: смена-конфликт точку всё равно закрывает');
    assert.deepEqual(colorsOf(cov()[16]), cols('Вар', 'ВО', 'Крем', 'Лиг', 'Марата'), '17-е: дыра у всех');
    assert.ok(cov().every((c) => !c.segs || c.segs.every((s) => s.hatch)),
        'доля — штриховка цветом точки: сплошная заливка в красной рамке читалась бы как конфликт');
});

test('покрытие: счёт в подписи строки = число дыр (точка × день) сегодня и вперёд', () => {
    const sum = cov().reduce((n, c) => n + (c.segs ? c.segs.length : 0), 0);
    assert.equal(sum, 4 + 4 + 4 + 17 * 5, '12-е, 15-е, 16-е — по 4, остальные 17 дней — по 5');
    assert.equal(badge(html), sum);
});

test('покрытие: у всех точек есть дневная смена — клетка пустая; дыр нет — нет и счёта', () => {
    const day20 = LOCATIONS.map((l, i) => shift(200 + i, 'e1', A, '20', l.id));
    const c = covCells(lanes('', day20));
    assert.equal(c[19].cap, null);
    assert.equal(c[19].title, '20.12 · у всех точек есть дневная смена');
    assert.equal(badge(lanes('', day20)), 97 - 5);

    const all = [];
    for (let d = 12; d <= 31; d++) LOCATIONS.forEach((l, i) => all.push(shift(1000 + d * 10 + i, 'e1', A, String(d), l.id)));
    const full = lanes('', all);
    assert.ok(covCells(full).every((x) => x.cap === null), 'ни одной капсулы');
    assert.equal(badge(full), null, 'счётчика «0» не рисуем');
});

test('покрытие: выбран бар — доли других точек приглушены, капсулы на своих местах', () => {
    const c = covCells(lanes('kremenchugskaya'));
    assert.deepEqual(c[11].segs.map((s) => s.dim), [true, false, true, true], '12-е: доля Крем — ярко');
    assert.ok(c[14].segs.every((s) => s.dim), '15-е: у Крем смена есть — вся капсула приглушена');
    assert.deepEqual(c.map((x) => x.segs && x.segs.length), cov().map((x) => x.segs && x.segs.length),
        'выбор бара не меняет, где и сколько дыр');
    assert.ok(cov().every((x) => !x.segs || x.segs.every((s) => !s.dim)), '«Все бары» — без приглушения');
});

// ---------------------------------------------------------------- легенда
test('легенда рисует статус тем же стилем, что клетка сетки', () => {
    const lg = legend();
    const sample = (label) => {
        const m = new RegExp('<span class="lg-sblk" style="([^"]*)"></span></span><span class="lg-t">' + label).exec(lg);
        assert.ok(m, 'нет образца «' + label + '»');
        return m[1];
    };
    assert.equal(borderOf(sample('отработана')), borderOf(B['1'].style), 'отработана: обводка как в сетке');
    assert.equal(borderOf(sample('ждёт факт')), borderOf(B['2'].style), 'ждёт факт: рамка как в сетке');
    assert.equal(borderOf(sample('конфликт')), borderOf(B['5'].style), 'конфликт: рамка как в сетке');
    assert.equal(borderOf(sample('предстоит')), borderOf(B['4'].style), 'предстоит: рамка как в сетке');
    assert.match(lg, /<span class="lg-cell is-today">/, 'сегодня — образец столбца');
    assert.doesNotMatch(lg, /box-shadow/, 'колец-теней в легенде нет');
});

test('легенда: четыре колонки, дыра — пунктом под точками, той же меткой, что подвал', () => {
    const lg = legend();
    assert.deepEqual([...lg.matchAll(/<div class="lg-h">([^<]*)<\/div>/g)].map((m) => m[1]),
        ['ТОЧКА — ЦВЕТ', 'СМЕНА — ВЫСОТА', 'СТАТУС СМЕНЫ', 'НАГРУЗКА']);
    const dotsCol = lg.split('<div class="lg-h">СМЕНА — ВЫСОТА</div>')[0];
    const gap = /<div class="lg-item lg-gap"><span class="lg-hcap">(.*?)<\/span><span class="lg-t">дыра /.exec(dotsCol);
    assert.ok(gap, 'пункт «дыра» — в колонке точек');
    // в подвале без дневной смены одна Вар (цвет образца легенды) — метка должна совпасть
    const onlyVar = LOCATIONS.filter((l) => l.id !== 1).map((l, i) => shift(300 + i, 'e1', A, '20', l.id));
    const cell20 = covCells(lanes('', onlyVar))[19];
    assert.deepEqual(colorsOf(cell20), cols('Вар'));
    assert.equal(gap[1], cell20.cap, 'образец легенды = метка подвала');
});

// ---------------------------------------------------------------- строки и клетки (2026-12-16)
// Владелец: «увольняем человека, убираю его со следующего месяца, а он пропадает за всё
// время». Снятый с графика остаётся строкой в месяцах, где у него есть смены. И вторая
// смена человека в тот же день больше не прячется под первой.
const O = 'Орлова Вера';
const rowOf = (h, name) => {
    const i = h.indexOf('<span class="el-nm">' + name + '</span>');
    if (i < 0) return null;
    const start = h.lastIndexOf('<div class="el-row', i);
    return h.slice(start, h.indexOf('<div class="el-gauge">', i) + 200);
};
// все плашки клетки с несколькими сменами: [{ id, style, title }]
function multiBlocks(cellHtml) {
    return [...cellHtml.matchAll(/<span class="el-blk" style="([^"]*)" data-shift-id="(\d+)" title="([^"]*)"><\/span>/g)]
        .map((m) => ({ style: m[1], id: m[2], title: m[3] }));
}
function cellHtml(h, emp, ds) {
    const i = h.indexOf('data-emp="' + emp + '" data-ds="' + ds + '"');
    assert.ok(i > 0, 'нет клетки ' + emp + ' ' + ds);
    const start = h.lastIndexOf('<div class="el-cell', i);
    return h.slice(start, h.indexOf('</div>', i) + 6);
}

test('снятый с графика: строка есть, пока в месяце есть его смены; приглушена, с пометкой «снят»', () => {
    const h = lanes('', [shift(50, 'e3', O, '05', 2, { fact: 600 }), shift(51, 'e3', O, '20', 3)]);
    const row = rowOf(h, O);
    assert.ok(row, 'строка снятого сотрудника на месте');
    assert.match(row, /^<div class="el-row is-hidden-emp">/);
    assert.match(row, /<span class="el-tag">снят<\/span>/);
    assert.match(row, /<div class="el-name" title="Снят с графика/);
    assert.ok(h.indexOf(row) > h.indexOf('<span class="el-nm">' + P + '</span>'), 'после активных');
    assert.ok(blocks(h)['50'] && blocks(h)['51'], 'его смены нарисованы');
    assert.match(row, /15\/<b[^>]*>2<\/b> см/, 'шкала считает его смены');
    assert.equal(rowOf(lanes(''), O), null, 'в месяце без его смен строки нет');
    assert.doesNotMatch(rowOf(h, A), /is-hidden-emp|el-tag/, 'активные — без пометки');
});

test('снятый с графика: строки — из gridRows, каждая со своими сменами', () => {
    const S = boot('');
    S.state.shifts = S.state.shifts.concat([shift(52, 'e3', O, '07', 1), shift(53, null, 'Без Привязки', '08', 1)]);
    const rows = S.gridRows();
    assert.deepEqual(rows.map((r) => r.emp.name), [A, P, 'Без Привязки', O], 'активные, затем снятые по алфавиту');
    assert.deepEqual(rows.map((r) => !!r.emp.hidden), [false, false, true, true]);
    // массивы из песочницы vm — другой realm: сравниваем копию ([...]), а не их самих
    assert.deepEqual([...rows[3].shifts].map((s) => s.id), [52]);
    assert.equal(rows.reduce((n, r) => n + r.shifts.length, 0), S.state.shifts.length,
        'каждая смена месяца — ровно в одной строке');
});

test('день и вечер в один день: обе смены в клетке столбиком, дневная сверху', () => {
    const h = lanes('', [shift(60, 'e1', A, '15', 4, { eve: true })]);
    const cell = cellHtml(h, 'e1', '2026-12-15');
    assert.match(cell, /class="el-cell[^"]*\bis-multi\b/);
    const b = multiBlocks(cell);
    assert.deepEqual(b.map((x) => x.id), ['4', '60'], 'дневная (Крем) первой, вечерняя (Лиг) под ней');
    assert.match(b[0].style, /^height:16px;/);
    assert.match(b[1].style, /^height:9px;/);
    assert.ok(b.every((x) => !/^2px solid /.test(borderOf(x.style))), 'день + вечер — не конфликт');
    assert.match(rowOf(h, A), /15\/<b[^>]*>5<\/b> см/, 'шкала считает обе смены дня');
});

test('две дневные в один день: обе плашки в красной рамке, в подсказке — почему', () => {
    const h = lanes('', [shift(61, 'e1', A, '15', 4)]);
    const b = multiBlocks(cellHtml(h, 'e1', '2026-12-15'));
    assert.equal(b.length, 2);
    assert.ok(b.every((x) => borderOf(x.style) === borderOf(B['5'].style)), 'рамка как у конфликта');
    assert.ok(b.every((x) => /две дневные смены в один день/.test(x.title)), b.map((x) => x.title).join(' | '));
});

test('клик по клетке: смены строки и выбранная плашка уходят странице', () => {
    const S = boot('');
    S.state.shifts = S.state.shifts.concat([shift(60, 'e1', A, '15', 4, { eve: true }), shift(70, 'e3', O, '15', 2)]);
    const handlers = {};
    const el = (emp, ds) => ({
        dataset: { emp, ds, day: ds.slice(8) },
        addEventListener: (type, fn) => { handlers[emp + ds] = fn; }
    });
    const h = { innerHTML: '', style: { setProperty() {}, removeProperty() {} },
                querySelectorAll: (sel) => (sel === '.el-cell[data-emp]'
                    ? [el('e1', '2026-12-15'), el('e3', '2026-12-15')] : []) };
    const calls = [];
    S.renderEditLanes(h, { onCell: (...args) => calls.push(args) });
    const blk = (id) => ({ target: { closest: () => ({ getAttribute: () => String(id) }) } });
    handlers['e12026-12-15'](blk(60));
    handlers['e12026-12-15']({ target: { closest: () => null } });
    handlers['e32026-12-15']({ target: { closest: () => null } });
    assert.deepEqual([...calls[0][3]].map((s) => s.id), [4, 60], 'все смены клетки, дневная первой');
    assert.equal(calls[0][4].id, 60, 'выбрана вечерняя плашка');
    assert.equal(calls[1][4], null, 'клик мимо плашек — без выбора');
    assert.equal(calls[2][0].name, O, 'клетка снятого сотрудника кликается');
    assert.equal(calls[2][0].hidden, true);
    assert.deepEqual([...calls[2][3]].map((s) => s.id), [70]);
});

test('«Мои смены»: снятый с графика видит месяц, где у него есть смены', () => {
    const S = boot('');
    S.state.shifts = S.state.shifts.concat([shift(80, 'e3', O, '20', 3)]);
    const h = host();
    S.renderMyShifts(h, { employeeIikoId: 'e3' });
    assert.doesNotMatch(h.innerHTML, /Аккаунт не привязан/);
    assert.match(h.innerHTML, /Орлова Вера/);
});

// ---------------------------------------------------------------- CSS
test('schedule.css: несколько смен в клетке — столбиком; пометка «снят» прячется на телефоне', () => {
    assert.match(css, /\.el-cell\.is-multi\s*\{[^}]*flex-direction:\s*column/);
    assert.match(css, /\.el-nm, \.el-tag \{ display: none; \}/);
});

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
});

test('schedule.css: цвет «Марата» по теме; светлый совпадает с BAR_COLORS', () => {
    const vals = [...css.matchAll(/--sh-bar-marata:\s*([^;]+);/g)].map((m) => m[1].trim());
    assert.equal(vals.length, 2, 'светлая и тёмная тема');
    assert.ok(vals.every((v) => /^#[0-9a-f]{6}$/i.test(v)), 'только #rrggbb: ' + vals.join(', '));
    assert.equal(vals[0], /marata:\s*'(#[0-9a-f]{6})'/.exec(screensSrc)[1], 'светлый токен = BAR_COLORS.marata');
    assert.notEqual(vals[1], vals[0], 'у тёмной темы своя ступень');
    assert.doesNotMatch(css + screensSrc, /#76599a/i, 'прежнего фиолетового нет');
});

test('schedule.css: капсула-дыра — одной ширины, в обводке цвета конфликта темы', () => {
    const cap = /\.el-hcap\s*\{([^}]*)\}/.exec(css);
    assert.ok(cap, 'нет правила .el-hcap');
    assert.match(cap[1], /width:\s*26px/, 'ширина смены при любом числе долей — строка ровная');
    assert.match(cap[1], /var\(--sh-ring-conflict\)/, 'обводка — токен темы');
    assert.match(css, /\.el-blk, \.el-dayoff-blk, \.el-hcap \{ width: 18px; \}/, 'на телефоне сужается вместе со сменой');
    assert.doesNotMatch(css, /\.el-cov-row|\.el-cv\b|\.el-cv-|\.el-cgrid|\.el-cdot/, 'стилей старого покрытия нет');
});

console.log(`\n${passed} passed, ${failed} failed`);
process.exit(failed === 0 ? 0 : 1);
