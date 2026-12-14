/**
 * Тесты редизайна дашборда (2026-08-11): группировка метрик и покрытие стилями.
 *
 *     node tests/test_dashboard_render.mjs
 *
 * Браузера в проверке нет, поэтому ловим две самые вероятные поломки редизайна:
 *   1. метрика потерялась / попала не в ту группу (экран не покажет показатель);
 *   2. класс, который JS пишет в разметку, нигде не описан в CSS (элемент есть,
 *      но выглядит сломанным) — опечатка в имени класса иначе видна только глазами.
 */

import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { METRICS, METRIC_GROUPS, HEADLINE_METRIC_IDS } from '../static/js/dashboard/core/config.js';
import { getStatus, scorePercent, hasOptionalData, formatPercent, formatValue } from '../static/js/dashboard/core/utils.js';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');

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
        console.log(`      ${e.message}`);
    }
}

const read = (rel) => fs.readFileSync(path.join(ROOT, rel), 'utf8');

console.log('\n--- группировка метрик ---');

test('все 21 карточка на месте', () => {
    // 16 базовых + «Доля чеков с картой» (с 2026-09-05 четыре карточки лояльности
    // свёрнуты в одну; их числа остались в API, сравнении и экспорте) + три карточки
    // крепкого алкоголя (2026-11-03) + «KPI» (2026-12-14).
    assert.equal(METRICS.length, 21);
});

test('у каждой метрики есть существующая группа', () => {
    const known = new Set(METRIC_GROUPS.map(g => g.id));
    for (const m of METRICS) {
        assert.ok(m.group, `${m.id}: группа не указана`);
        assert.ok(known.has(m.group), `${m.id}: неизвестная группа "${m.group}"`);
    }
});

test('в каждой группе есть метрики', () => {
    for (const g of METRIC_GROUPS) {
        const n = METRICS.filter(m => m.group === g.id).length;
        assert.ok(n > 0, `группа ${g.id} пустая`);
    }
});

test('четыре группы по 4 метрики заполняют ряд целиком, «Лояльность и KPI» — две; с крепким алкоголем — 5/4/5/5/2', () => {
    assert.equal(METRIC_GROUPS.length, 5);
    const count = (list) => METRIC_GROUPS.map(g => list.filter(m => m.group === g.id).length);
    // Бар без крепкого алкоголя: необязательных карточек нет на экране.
    assert.deepEqual(count(METRICS.filter(m => !m.optional)), [4, 4, 4, 4, 2]);
    // Лиговский и «Все бары»: крепкий — пятый в рядах выручки, структуры и наценки (2026-12-13).
    assert.deepEqual(count(METRICS), [5, 4, 5, 5, 2]);
});

test('колонок на странице — по самой длинной группе: 4 без крепкого, 5 с ним (cards.css знает обе)', () => {
    const longest = (list) => Math.max(...METRIC_GROUPS.map(g => list.filter(m => m.group === g.id).length));
    assert.equal(longest(METRICS.filter(m => !m.optional)), 4);
    assert.equal(longest(METRICS), 5);
    const js = read('static/js/dashboard/modules/analytics.js');
    assert.ok(js.includes('root.dataset.cols = String(Math.max(4, ...sizes));'),
        'renderDesktop не ставит число колонок по самой длинной группе');
    const css = read('static/dashboard/styles/cards.css');
    assert.ok(/\.mv-desktop\[data-cols="5"\] \.metrics-grid-row \{\s*grid-template-columns: repeat\(5, minmax\(0, 1fr\)\);/.test(css),
        'в cards.css нет сетки из 5 колонок для data-cols="5"');
});

test('итог группы идёт первым', () => {
    // «Выручка» открывает группу выручки, «% наценки» — группу наценки:
    // сначала общий показатель, потом разбивка по направлениям.
    const first = (id) => METRICS.filter(m => m.group === id)[0].id;
    assert.equal(first('revenue'), 'revenue');
    assert.equal(first('markup'), 'markupPercent');
});

test('группа выручки и наценки покрывают все три направления', () => {
    for (const g of ['revenue', 'markup']) {
        const ids = METRICS.filter(m => m.group === g).map(m => m.id).join(' ');
        for (const dir of ['Draft', 'Packaged', 'Kitchen']) {
            assert.ok(ids.includes(dir), `${g}: нет ${dir}`);
        }
    }
});

test('«Главное» — выручка, чеки, средний чек и все они существуют', () => {
    assert.deepEqual(HEADLINE_METRIC_IDS, ['revenue', 'checks', 'averageCheck']);
    for (const id of HEADLINE_METRIC_IDS) {
        assert.ok(METRICS.some(m => m.id === id), `нет метрики ${id}`);
    }
});

test('id метрик уникальны', () => {
    const ids = METRICS.map(m => m.id);
    assert.equal(new Set(ids).size, ids.length);
});

test('planKey и actualKey каждой метрики совпадают с id; у «KPI» их нет', () => {
    // План и факт приходят с API под тем же ключом, что id метрики
    // (frontend_mapping в routes/dashboard.py). Исключение — карточка со своим
    // запросом (separate: «KPI», /api/dashboard-kpi): в ответах плана и факта её нет.
    for (const m of METRICS) {
        if (m.separate) {
            assert.equal(m.planKey, null, `${m.id}: у отдельной карточки нет planKey`);
            assert.equal(m.actualKey, null, `${m.id}: у отдельной карточки нет actualKey`);
            continue;
        }
        assert.equal(m.planKey, m.id, `${m.id}: planKey`);
        assert.equal(m.actualKey, m.id, `${m.id}: actualKey`);
    }
    assert.deepEqual(METRICS.filter(m => m.separate).map(m => m.id), ['kpi'], 'отдельная карточка — только «KPI»');
});

console.log('\n--- лояльность (2026-09-04) ---');

/** Карточки группы «Лояльность»: с 2026-09-05 одна — «Доля чеков с картой». */
const LOYALTY_IDS = ['cardChecksShare'];
/** Бывшие карточки лояльности — теперь вкладки внутри «Доли чеков с картой». */
const FOLDED_LOYALTY_IDS = ['cardChecks', 'nocardChecks', 'cardRevenue'];

test('группа лояльности — последняя, «Лояльность и KPI»: «Доля чеков с картой», за ней «KPI»', () => {
    // С 2026-11-03 по 2026-12-13 за ней стояла отдельная группа «Крепкий алкоголь»; теперь
    // его карточки — в рядах выручки, структуры и наценки. «KPI» (2026-12-14) сначала был
    // своей группой под лояльностью, в тот же день перешёл в её ряд (решение владельца).
    const loyalty = METRIC_GROUPS[METRIC_GROUPS.length - 1];
    assert.equal(loyalty.id, 'loyalty');
    assert.equal(loyalty.name, 'Лояльность и KPI');
    assert.ok(!loyalty.optional, 'лояльность показывается всегда');
    const ids = METRICS.filter(m => m.group === 'loyalty').map(m => m.id);
    assert.deepEqual(ids, [...LOYALTY_IDS, 'kpi']);
    // Карточка дописана в конец прежнего массива — прежние 16 не сдвинуты.
    assert.deepEqual(METRICS.slice(16, 17).map(m => m.id), LOYALTY_IDS);
    for (const id of FOLDED_LOYALTY_IDS) {
        assert.ok(!METRICS.some(m => m.id === id), `${id}: карточка должна быть свёрнута во вкладку`);
    }
    const m = METRICS.find(x => x.id === 'cardChecksShare');
    assert.equal(m.planKey, 'cardChecksShare', 'план карточки — cardChecksShare');
    assert.ok(m.hint.includes('70%'), 'подсказка не говорит про план по умолчанию 70%');
});

test('у метрик лояльности есть подсказка-формула; у остальных она не обязательна', () => {
    for (const m of METRICS) {
        if (LOYALTY_IDS.includes(m.id)) {
            assert.equal(typeof m.hint, 'string', `${m.id}: hint не строка`);
            assert.ok(m.hint.trim().length > 0, `${m.id}: пустая подсказка`);
        } else if ('hint' in m) {
            // Поле необязательное, но если задано — только непустая строка.
            assert.ok(typeof m.hint === 'string' && m.hint.trim().length > 0, `${m.id}: hint задан, но пуст`);
        }
    }
});

test('метрики лояльности не попадают в «Главное»', () => {
    for (const id of LOYALTY_IDS) {
        assert.ok(!HEADLINE_METRIC_IDS.includes(id), `${id} в HEADLINE_METRIC_IDS`);
    }
});

test('analytics.js показывает hint как title названия метрики на десктопе и мобильном', () => {
    const js = read('static/js/dashboard/modules/analytics.js');
    assert.ok(/metric\.hint/.test(js), 'analytics.js не читает metric.hint');
    assert.ok(js.includes('title="${metric.hint'), 'hint не попадает в атрибут title');
    const count = (needle) => js.split(needle).length - 1;
    // Десктоп: обе ветки createMetricCard (с планом и без) и карточка «KPI» (createKpiCard).
    assert.equal(count('class="metric-name"${hintAttr(metric)}'), 3, '.metric-name без подсказки');
    // Мобильный: hero и compact в «Главном», строка внутри раскрытой группы и строка «KPI».
    assert.equal(count('class="m-card-label"${hintAttr(metric)}'), 2, '.m-card-label без подсказки');
    assert.equal(count('class="m-row-name"${hintAttr(metric)}'), 2, '.m-row-name без подсказки');
});

test('comparison.js сравнивает метрики лояльности под ключами API', () => {
    const js = read('static/js/dashboard/modules/comparison.js');
    for (const [key, altKey] of [
        ['cardChecks', 'card_checks'], ['nocardChecks', 'nocard_checks'],
        ['cardChecksShare', 'card_checks_share'], ['cardRevenue', 'card_revenue']
    ]) {
        assert.ok(js.includes(`key: '${key}', altKey: '${altKey}'`), `нет ${key}/${altKey}`);
    }
});

console.log('\n--- крепкий алкоголь (2026-11-03) ---');

/** Карточки крепкого алкоголя в порядке массива. */
const STRONG_IDS = ['revenueStrong', 'strongShare', 'markupStrong'];

test('крепкий алкоголь — пятые карточки рядов выручки, структуры и наценки, необязательные', () => {
    // С 2026-12-13 отдельной группы нет (решение владельца: ряд внизу неудобен): крепкий —
    // направление, как розлив, фасовка и кухня, и стоит в ряду своего типа показателя.
    assert.ok(!METRIC_GROUPS.some(g => g.id === 'strong'), 'отдельная группа «Крепкий алкоголь» вернулась');
    assert.ok(!METRIC_GROUPS.some(g => g.optional), 'необязательными бывают карточки, а не группы');
    const groupOf = Object.fromEntries(STRONG_IDS.map(id => [id, METRICS.find(m => m.id === id).group]));
    assert.deepEqual(groupOf, { revenueStrong: 'revenue', strongShare: 'structure', markupStrong: 'markup' });
    // Последняя в своей группе — пятая колонка; прежние карточки ряда не сдвигаются.
    for (const id of STRONG_IDS) {
        const ids = METRICS.filter(m => m.group === groupOf[id]).map(m => m.id);
        assert.equal(ids.indexOf(id), 4, `${id}: не пятая в группе ${groupOf[id]} (${ids.join(', ')})`);
    }
    // Необязательные — ровно эти три, одним направлением: видны все вместе или ни одной.
    assert.deepEqual(METRICS.filter(m => m.optional).map(m => [m.id, m.optional]),
        STRONG_IDS.map(id => [id, 'strong']));
    // Дописаны за прежними 17 карточками (их места не сдвинулись); за ними — «KPI» (2026-12-14).
    assert.deepEqual(METRICS.slice(17, 20).map(m => m.id), STRONG_IDS);
    const formats = Object.fromEntries(METRICS.filter(m => m.optional === 'strong').map(m => [m.id, m.format]));
    assert.deepEqual(formats, { revenueStrong: 'money', strongShare: 'percent', markupStrong: 'percent' });
    for (const id of STRONG_IDS) {
        const m = METRICS.find(x => x.id === id);
        assert.ok(typeof m.hint === 'string' && m.hint.includes('репк'), `${id}: подсказка не про крепкий алкоголь`);
        assert.ok(!m.budget, `${id}: не бюджетная метрика`);
        assert.ok(!HEADLINE_METRIC_IDS.includes(id), `${id} не входит в «Главное»`);
    }
});

test('hasOptionalData: карточки направления видны при плане или ненулевом факте', () => {
    const stat = (hasPlan, actualValue) => ({ hasPlan, actualValue });
    // Бар без крепкого: плана нет, факт ноль (или пусто) — карточек нет.
    assert.equal(hasOptionalData([stat(false, 0), stat(false, 0), stat(false, 0)]), false);
    assert.equal(hasOptionalData([stat(false, null), stat(false, undefined)]), false);
    assert.equal(hasOptionalData([]), false);
    assert.equal(hasOptionalData(undefined), false);
    // Лиговский: продажи есть — видны, даже без плана.
    assert.equal(hasOptionalData([stat(false, 37988.76), stat(false, 3.4), stat(false, 0)]), true);
    // План есть, продаж ещё нет (первые дни месяца) — видны, чтобы был виден недобор.
    assert.equal(hasOptionalData([stat(true, 0), stat(false, 0), stat(false, 0)]), true);
    // Возвраты дают отрицательную выручку — это тоже данные.
    assert.equal(hasOptionalData([stat(false, -500)]), true);
});

test('analytics.js: скрытие карточек направления через visibleStats до отрисовки и средних', () => {
    const js = read('static/js/dashboard/modules/analytics.js');
    assert.ok(js.includes('hasOptionalData'), 'analytics.js не использует hasOptionalData');
    assert.ok(js.includes('const stats = this.visibleStats(this.buildStats(plan, actual, this.kpiData));'),
        'displayComparison рисует группы без фильтра видимости');
    assert.ok(/visibleStats\(stats\) \{/.test(js), 'нет метода visibleStats');
});

test('карточки крепкого раскрываются, у всех есть «Сотрудники», выручка складывается', () => {
    const js = read('static/js/dashboard/modules/analytics.js');
    const list = (name) => js.match(new RegExp(`const ${name} = \\[([^\\]]+)\\]`))[1]
        .match(/'([^']+)'/g).map(s => s.slice(1, -1));
    for (const id of STRONG_IDS) {
        assert.ok(list('EXPANDABLE_METRICS').includes(id), `${id} не раскрывается`);
        assert.ok(list('EMPLOYEE_METRICS').includes(id), `${id}: нет вкладки «Сотрудники»`);
    }
    const additive = list('ADDITIVE_METRICS');
    assert.ok(additive.includes('revenueStrong'), 'выручка крепкого складывается по сотрудникам');
    assert.ok(!additive.includes('strongShare') && !additive.includes('markupStrong'), 'доля и наценка не складываются');
});

test('comparison.js: крепкий алкоголь под ключами API, строки без данных скрыты', () => {
    const js = read('static/js/dashboard/modules/comparison.js');
    for (const [key, altKey] of [['revenueStrong', 'strong_revenue'], ['strongShare', 'strong_share'],
                                 ['markupStrong', 'strong_markup']]) {
        assert.ok(new RegExp(`key: '${key}', altKey: '${altKey}'[^\\n]*optional: true`).test(js), `нет ${key}/${altKey} с optional`);
    }
    // Карточки и таблица — только видимые метрики; топ изменений и так пропускает 0 и 0.
    assert.equal(js.split('const metrics = this.visibleMetrics();').length - 1, 2, 'карточки или таблица без visibleMetrics');
});

console.log('\n--- покрытие стилями ---');

const CSS = [
    'static/dashboard/styles/base.css',
    'static/dashboard/styles/cards.css',
    'static/dashboard/styles/mobile.css',
    'static/dashboard/styles/tabs.css',
    'static/dashboard/styles/comparison.css',
    'static/dashboard/styles/animations.css',
    'static/dashboard/styles/sidebar.css',
    'static/dashboard/styles/charts.css'
].map(read).join('\n');

/** Классы, которые JS/шаблон ставит на элементы редизайна. */
const REDESIGN_CLASSES = [
    // шапка фильтров: одна полоса «заведение | период | экспорт»
    'filter-bar', 'fb-native-select', 'fb-item', 'fb-venue', 'fb-strong', 'fb-hint',
    'fb-icon', 'fb-caret', 'fb-divider', 'fb-spacer',
    'fb-period', 'fb-arrow',
    'fb-export', 'fb-ghost', 'fb-export-mobile',
    // выпадающие списки / нижний лист
    'fb-backdrop', 'fb-menu', 'fb-grab', 'fb-menu-label', 'fb-menu-item',
    'fb-menu-name', 'fb-menu-hint', 'fb-menu-icon', 'fb-menu-sep', 'fb-menu-muted',
    // десктопные группы и карточка
    'mv-desktop', 'metric-group', 'mg-separator', 'mg-title', 'mg-line',
    'metrics-grid-row', 'metric-card', 'metric-name', 'metric-value',
    'mc-head', 'mc-caret', 'metric-breakdown-panel', 'breakdown-metric',
    // легенда шкал — одна на страницу, в строке вкладок
    'tabs-legend', 'tl-item', 'tl-swatch', 'tl-swatch-prev', 'tabs-divider',
    'tabs-spacer', 'completion-label', 'completion-value',
    'mc-bars', 'mc-bar-row', 'mc-bar-row-prev', 'mc-track',
    'mc-fill', 'mc-fill-prev', 'mc-pct', 'mc-pct-prev', 'mc-footer',
    'mc-delta', 'mc-plan', 'mc-plan-value', 'mc-noplan',
    // мобильный экран
    'mv-mobile', 'm-section-label', 'm-summary', 'm-summary-top', 'm-summary-label',
    'm-summary-dates', 'm-summary-value', 'm-summary-pct', 'm-summary-word',
    'm-legend', 'm-legend-item', 'm-dot', 'm-track', 'm-fill',
    'm-hero', 'm-hero-row', 'm-hero-value', 'm-duo', 'm-compact', 'm-compact-value',
    'm-card-top', 'm-card-label', 'm-card-foot', 'm-pct', 'm-plan', 'm-prev', 'm-delta',
    'm-group', 'm-group-head', 'm-group-name', 'm-group-count', 'm-group-pct',
    'm-group-body', 'm-row', 'm-row-top', 'm-row-name', 'm-row-value',
    // нижняя таб-панель
    'bottom-tabs', 'bt-item'
];

test('каждый класс редизайна описан в CSS', () => {
    const missing = REDESIGN_CLASSES.filter(cls => !CSS.includes(`.${cls}`));
    assert.deepEqual(missing, [], `нет правил для: ${missing.join(', ')}`);
});

console.log('\n--- разбивка карточки по сотрудникам (2026-09-04) ---');

test('классы разбивки по сотрудникам описаны в CSS', () => {
    const classes = [
        'metric-breakdown', 'breakdown-header', 'breakdown-close', 'breakdown-list',
        'breakdown-item', 'breakdown-rank', 'breakdown-name', 'breakdown-value',
        'breakdown-empty', 'breakdown-rest', 'breakdown-total', 'breakdown-sub'
    ];
    const missing = classes.filter(cls => !CSS.includes(`.${cls}`));
    assert.deepEqual(missing, [], `нет правил для: ${missing.join(', ')}`);
});

test('список раскрываемых метрик один — EXPANDABLE_METRICS, без дубля в обработчике клика', () => {
    const js = read('static/js/dashboard/modules/analytics.js');
    assert.ok(!js.includes('const expandableMetrics'), 'в handleCardClick остался свой список');
    assert.ok(js.includes('if (!EXPANDABLE_METRICS.includes(metric.id)) return;'), 'клик не сверяется с EXPANDABLE_METRICS');
});

test('разбивка рисует «Остальные», «Итого» и число чеков у отношений', () => {
    const js = read('static/js/dashboard/modules/analytics.js');
    assert.ok(js.includes('breakdown-rest'), 'нет строки «Остальные»');
    assert.ok(js.includes('breakdown-total'), 'нет строки «Итого»');
    assert.ok(js.includes('breakdown-sub'), 'нет числа чеков у отношений');
    // Складываемые метрики — подмножество раскрываемых; отношения в них не входят.
    const additive = js.match(/const ADDITIVE_METRICS = \[([^\]]+)\]/)[1].match(/'([^']+)'/g).map(s => s.slice(1, -1));
    const expandable = js.match(/const EXPANDABLE_METRICS = \[([^\]]+)\]/)[1].match(/'([^']+)'/g).map(s => s.slice(1, -1));
    for (const id of additive) assert.ok(expandable.includes(id), `${id} не раскрывается`);
    for (const id of ['averageCheck', 'draftShare', 'markupPercent']) assert.ok(!additive.includes(id), `${id} нельзя складывать`);
});

test('мобильные карточки и строки раскрываются тем же обработчиком, что десктопные', () => {
    const js = read('static/js/dashboard/modules/analytics.js');
    // Десктопная карточка + m-hero + m-compact + m-row; у «KPI» — своя карточка и своя строка.
    assert.equal(js.split('this.attachCardBehaviour(').length - 1, 6, 'не все элементы получают обработчик клика');
    for (const label of ['m-card-label', 'm-row-name']) {
        assert.ok(js.includes(`${label}"${'$'}{hintAttr(metric)}>${'$'}{metric.name.toUpperCase()}${'$'}{mobileCaret(metric)}`),
            `${label}: нет каретки раскрытия`);
    }
    for (const cls of ['m-caret', 'm-compact.expanded', 'm-row .metric-breakdown']) {
        assert.ok(CSS.includes(`.${cls}`), `нет правил для .${cls}`);
    }
});

console.log('\n--- панель деталей под рядом и заметный шеврон (2026-09-05) ---');

test('раскрытие карточки в сетке — панель после ряда, а не внутри ячейки', () => {
    const js = read('static/js/dashboard/modules/analytics.js');
    assert.ok(js.includes('panelHost(card)'), 'нет выбора места для панели');
    assert.ok(js.includes("parent.classList.contains('metrics-grid-row') || parent.classList.contains('m-duo')"),
        'панель под рядом должна работать для десктопного ряда и мобильной пары');
    assert.ok(js.includes("this.rowEndCard(card, host).insertAdjacentElement('afterend', breakdown)"), 'панель не вставляется после последней карточки ряда');
    assert.ok(js.includes('el.offsetTop === card.offsetTop'), 'ряд карточки не определяется по offsetTop');
    assert.ok(/\.metric-breakdown-panel \{[^}]*grid-column: 1 \/ -1/.test(CSS), 'панель не на всю ширину сетки');
    assert.ok(js.includes("host ? 'metric-breakdown metric-breakdown-panel' : 'metric-breakdown'"), 'нет класса панели');
    assert.ok(js.includes('breakdown-metric'), 'в шапке панели нет названия метрики');
    // Разметка раскрытия больше не ищется внутри карточки — только через breakdownOf.
    assert.ok(!js.includes("card.querySelector('.breakdown-"), 'осталась выборка раскрытия внутри карточки');
    assert.ok(!js.includes("card.querySelectorAll('.breakdown-"), 'осталась выборка вкладок внутри карточки');
    assert.ok(!js.includes("card.querySelector('.metric-breakdown')"), 'закрытие ищет раскрытие внутри карточки');
    assert.ok(js.includes('return this.expandedCard === card ? this.breakdownEl : null;'), 'нет breakdownOf');
    // Сброс ссылки на панель вместе с раскрытой карточкой при перерисовке.
    assert.equal(js.split('this.breakdownEl = null;').length - 1, 3, 'breakdownEl не сбрасывается везде, где expandedCard');
});

test('шеврон раскрытия — SVG в кружке на десктопе и телефоне, старой стрелки нет', () => {
    const js = read('static/js/dashboard/modules/analytics.js');
    assert.ok(js.includes('class="mc-caret" aria-hidden="true">${CHEVRON_SVG}</span>'), 'десктопная каретка не шеврон');
    assert.ok(js.includes('class="m-caret" aria-hidden="true">${CHEVRON_SVG}</span>'), 'мобильная каретка не шеврон');
    assert.ok(!js.includes('&#9662;'), 'осталась старая стрелка');
    for (const rule of ['.mc-caret .chevron', '.m-caret .chevron', '.metric-card.expandable:hover .mc-caret',
                        '.metric-card.expandable:hover', '.metric-card.expanded::before', '.metric-card.expanded .mc-caret']) {
        assert.ok(CSS.includes(rule), `нет правила ${rule}`);
    }
});

test('панель под рядом: сетка неподвижна — пара на телефоне больше не растягивает карточку', () => {
    const js = read('static/js/dashboard/modules/analytics.js');
    assert.ok(!/\.m-compact\.expanded[^{]*\{[^}]*grid-column/.test(CSS), 'раскрытая карточка пары снова на всю ширину');
    // Плитка панели не шире панели: на телефоне минимум 360px переполнял пару.
    assert.ok(CSS.includes('minmax(min(360px, 100%), 1fr)'), 'минимум плитки панели жёстче ширины панели');
    // Тёмная тема не должна гасить акцентную рамку раскрытой/наведённой карточки.
    assert.ok(CSS.includes('[data-theme="dark"] .metric-card.expanded'), 'в тёмной теме нет рамки у раскрытой карточки');
    assert.ok(!/\[data-theme="dark"\] \.metric-card \{/.test(CSS), 'осталось правило тёмной темы, перебивающее состояния карточки');
    // Спиннер загрузки — на шевроне, а не псевдоэлементом в потоке (менял высоту карточки).
    assert.ok(!CSS.includes('.metric-card.loading::after'), 'спиннер загрузки снова в потоке карточки');
    assert.ok(CSS.includes('.metric-card.loading .mc-caret'), 'спиннер загрузки не на шевроне');
    assert.ok(/\.metrics-grid-row \{[^}]*align-items: stretch/.test(CSS), 'карточки ряда не одной высоты');
    assert.ok(!read('static/dashboard/styles/variables.css').includes('--caret-color'), 'мёртвый токен --caret-color');
    assert.ok(js.includes('<button type="button" class="breakdown-close" aria-label="Закрыть">'), 'крестик закрытия не кнопка');
    assert.ok(CSS.includes('.metric-breakdown-panel .breakdown-list'), 'нет плитки строк в панели');
    assert.ok(/\.metric-breakdown-panel \.breakdown-total[^{]*\{[^}]*grid-column: 1 \/ -1/.test(CSS), '«Итого» в панели не на всю ширину');
    assert.ok(CSS.includes('.metric-breakdown-panel {'), 'нет стиля панели');
});

test('ответ по сотрудникам принимается только для текущего бара и периода', () => {
    const js = read('static/js/dashboard/modules/analytics.js');
    assert.ok(js.includes('employeeDataKey()'), 'нет ключа «бар + период» у данных сотрудников');
    assert.ok(js.includes('this.employeeDataKey() !== requestKey'), 'нет проверки устаревшего ответа');
});

console.log('\n--- детали внутри карточки (2026-09-04) ---');

test('классы деталей карточки описаны в CSS', () => {
    const classes = [
        'breakdown-tabs', 'breakdown-tab', 'breakdown-heading', 'breakdown-formula',
        'breakdown-formula-text', 'breakdown-note', 'breakdown-link', 'breakdown-loading'
    ];
    const missing = classes.filter(cls => !CSS.includes(`.${cls}`));
    assert.deepEqual(missing, [], `нет правил для: ${missing.join(', ')}`);
    assert.ok(CSS.includes('.breakdown-tab.active'), 'нет стиля активной вкладки');
});

test('раскрываются все 21 карточка; «Сотрудники» — у всех, кроме кранов и «KPI»', () => {
    const js = read('static/js/dashboard/modules/analytics.js');
    const list = (name) => js.match(new RegExp(`const ${name} = \\[([^\\]]+)\\]`))[1]
        .match(/'([^']+)'/g).map(s => s.slice(1, -1));
    const expandable = list('EXPANDABLE_METRICS');
    assert.deepEqual([...expandable].sort(), METRICS.map(m => m.id).sort());
    const employee = list('EMPLOYEE_METRICS');
    assert.ok(!employee.includes('tapActivity'), 'у кранов нет сотрудников');
    // У «KPI» сотрудники — серверная вкладка kpi_employees (личный KPI, как в «Расчёте ЗП»),
    // а не строки /api/employee-metrics-breakdown.
    assert.ok(!employee.includes('kpi'), 'KPI сотрудников — серверная вкладка, не разбивка по чекам');
    for (const id of employee) assert.ok(expandable.includes(id), `${id} не раскрывается`);
    for (const id of LOYALTY_IDS) assert.ok(employee.includes(id), `${id}: нет вкладки «Сотрудники»`);
    const additive = list('ADDITIVE_METRICS');
    assert.ok(!additive.includes('cardChecksShare'), 'доля чеков с картой не складывается');
    // Свёрнутые карточки лояльности ушли из всех списков analytics.js.
    for (const id of FOLDED_LOYALTY_IDS) {
        for (const name of ['EXPANDABLE_METRICS', 'EMPLOYEE_METRICS', 'ADDITIVE_METRICS']) {
            assert.ok(!list(name).includes(id), `${id} остался в ${name}`);
        }
    }
});

test('клик по вкладке не схлопывает карточку, краны раскрываются вместо перехода', () => {
    const js = read('static/js/dashboard/modules/analytics.js');
    const idx = js.indexOf('this.switchTab(card, metric, btn.dataset.section)');
    assert.ok(idx > 0, 'нет обработчика вкладки');
    assert.ok(js.slice(idx - 200, idx).includes('e.stopPropagation()'), 'клик по вкладке всплывает на карточку');
    assert.ok(js.includes("breakdown.addEventListener('click', (e) => e.stopPropagation())"), 'клики внутри раскрытия всплывают');
    assert.ok(!js.includes('window.location.href'), 'карточка кранов всё ещё уводит на /taps');
    const tabs = js.match(/const DEFAULT_TAB = \{([^}]+)\}/);
    assert.ok(tabs, 'нет DEFAULT_TAB');
    const defaults = Object.fromEntries([...tabs[1].matchAll(/(\w+): '([^']+)'/g)].map(m => [m[1], m[2]]));
    assert.deepEqual(defaults, {
        draftShare: 'draft_liters', tapActivity: 'taps', loyaltyWriteoffs: 'discount_types', kpi: 'kpi_metrics'
    }, 'у розлива первой должна быть вкладка «Литры», у «Скидок» — «Виды скидок», у «KPI» — «Показатели»');
});

test('детали принимаются только для текущего бара, периода и раскрытой карточки', () => {
    const js = read('static/js/dashboard/modules/analytics.js');
    assert.ok(js.includes('async loadCardDetails(card, metric)'), 'нет загрузки деталей');
    assert.ok(js.includes('if (this.expandedCard !== card) return;'), 'детали рисуются в чужую карточку');
    // Сброс вместе с сотрудниками при смене бара/периода (конструктор + resetEmployeeData).
    assert.equal(js.split('this.cardDetails = {};').length - 1, 2, 'детали не сбрасываются при смене периода');
    assert.ok(js.includes('breakdown-formula'), 'формула секции не показывается текстом');
    // Формула свёрнута в «Как считается» (CLAUDE.md, решение владельца 2026-09-27) и
    // пишется во внутренний блок, а не в сам <details> — иначе textContent снесёт <summary>.
    assert.ok(js.includes('<details class="breakdown-formula hidden">'), 'формула вкладки не свёрнута');
    assert.ok(js.includes('<summary>Как считается</summary>'), 'у свёрнутой формулы нет подписи «Как считается»');
    assert.ok(js.includes('els.formulaText.textContent = text'), 'формула пишется мимо .breakdown-formula-text');
    assert.ok(!js.includes('formulaEl.textContent'), 'текст формулы затирает <summary>');
    // Один запрос на метрику и на ленивую секцию: повторное раскрытие ждёт тот же промис.
    assert.ok(js.includes('this._detailsInflight[metric.id] = promise'), 'детали без дедупликации запросов');
    assert.ok(js.includes('await this._detailsInflight[metric.id]'), 'повторное раскрытие не ждёт идущий запрос');
    assert.ok(js.includes('async fetchLazySection(metric, section)'), 'нет отдельного запроса ленивой секции');
    assert.ok(js.includes('await this._lazyInflight[section.id]'), 'вторая карточка не ждёт запрос ленивой секции');
    // Ошибки не запоминаются как данные.
    assert.ok(!js.includes("this.lazySections[section.id] = { ...section, lazy: false, rows: [], error"), 'ошибка ленивой секции кэшируется');
    assert.ok(js.includes('Детали карточки не загрузились'), 'ошибка деталей невидима под списком сотрудников');
    // Перерисовка сетки забывает раскрытую карточку; клик по отсоединённому узлу не раскрывает его.
    assert.ok(js.includes('if (!card.isConnected) return;'), 'раскрытие отсоединённого узла');
});

test('мобильный перенос названий стоит после базовых правил и не перекрыт ими', () => {
    const cards = read('static/dashboard/styles/cards.css').replace(/\r\n/g, '\n');
    const base = cards.indexOf('\n.breakdown-name {');
    const mobile = cards.indexOf('@media (max-width: 768px) {\n    .breakdown-name {');
    assert.ok(base > 0 && mobile > 0, 'нет правил .breakdown-name');
    assert.ok(mobile > base, 'медиа-правило переноса стоит выше базового и проигрывает ему');
    assert.ok(!/\.breakdown-tab\.active \{[^}]*\bwhite\b/.test(cards), 'цвет активной вкладки не через токен');
    const vars = read('static/dashboard/styles/variables.css');
    assert.equal([...vars.matchAll(/--text-on-accent:/g)].length, 2, 'токен --text-on-accent нужен обеим темам');
});

test('api.js и config.js знают эндпоинты разбивки и деталей', () => {
    const api = read('static/js/dashboard/core/api.js');
    const cfg = read('static/js/dashboard/core/config.js');
    assert.ok(cfg.includes("CARD_DETAILS: '/api/dashboard-card-details'"), 'нет API.CARD_DETAILS');
    assert.ok(cfg.includes("EMPLOYEE_BREAKDOWN: '/api/employee-metrics-breakdown'"), 'нет API.EMPLOYEE_BREAKDOWN');
    assert.ok(api.includes('fetchAPI(API.CARD_DETAILS'), 'getCardDetails не через config');
    assert.ok(api.includes('fetchAPI(API.EMPLOYEE_BREAKDOWN'), 'getEmployeeBreakdown не через config');
    assert.ok(!api.includes("'/api/employee-metrics-breakdown'"), 'URL разбивки захардкожен строкой');
    const utils = read('static/js/dashboard/core/utils.js');
    assert.ok(utils.includes("case 'liters'"), 'formatValue не знает литров');
    assert.ok(utils.includes('export function formatLiters'), 'нет formatLiters');
});

test('анимация раскрытия не ограничивает высоту списка', () => {
    const cards = read('static/dashboard/styles/cards.css');
    assert.ok(!/@keyframes slideDown[\s\S]{0,300}max-height/.test(cards), 'slideDown снова с max-height');
});

test('статусные модификаторы покрыты для процентов и точек', () => {
    for (const base of ['mc-pct', 'm-pct', 'm-dot', 'm-group-pct']) {
        for (const st of ['success', 'warning', 'danger']) {
            assert.ok(CSS.includes(`.${base}.${st}`), `нет .${base}.${st}`);
        }
    }
});

test('в CSS редизайна нет HEX-цветов мимо переменных', () => {
    // docs/design-system.md: цвета только через var(--name).
    // Проверяем файл переменных как исключение и остальные — на голые #RRGGBB.
    const cards = read('static/dashboard/styles/cards.css');
    const hex = [...cards.matchAll(/#[0-9a-fA-F]{3,8}\b/g)].map(m => m[0]);
    assert.deepEqual(hex, [], `HEX в cards.css: ${hex.join(', ')}`);
});

test('шкала предыдущего периода имеет свой токен в обеих темах', () => {
    const vars = read('static/dashboard/styles/variables.css');
    const decls = [...vars.matchAll(/--bar-prev:/g)];
    assert.equal(decls.length, 2, 'ожидались объявления для светлой и тёмной темы');
});

test('мобильный каркас лежит в base.css, а не в mobile.css', () => {
    // Управление страницей (шапка фильтров, нижняя таб-панель) обязано ехать
    // вместе с разметкой. Пока эти правила жили в отдельном mobile.css,
    // недоехавший файл отдавал телефону десктопную полосу: одна строка 56px,
    // из которой контролы вылетают за край на ~140px и наезжают друг на друга.
    const base = read('static/dashboard/styles/base.css');
    const mobile = read('static/dashboard/styles/mobile.css');
    for (const sel of ['.fb-export-mobile', '.bottom-tabs', '.bt-item', '.fb-menu']) {
        assert.ok(base.includes(sel), `${sel} пропал из base.css`);
        assert.ok(!mobile.includes(sel), `${sel} снова уехал в mobile.css`);
    }
    const bar = base.match(/\.filter-bar\s*\{[^}]*\}/);
    assert.ok(bar, 'нет правила .filter-bar');
    assert.ok(/min-height/.test(bar[0]), '.filter-bar снова с жёсткой height');
    assert.ok(/flex-wrap:\s*wrap/.test(bar[0]), '.filter-bar без flex-wrap: полоса не свернётся');
});

console.log('\n--- бюджетные метрики (2026-09-05) ---');

test('scorePercent/getStatus: у бюджетной метрики план — потолок', () => {
    // Обычная метрика — как есть; бюджетная — зеркало 200 − p, не ниже нуля.
    assert.equal(scorePercent(103), 103);
    assert.equal(scorePercent(103, true), 97);
    assert.equal(scorePercent(95, true), 105);
    assert.equal(scorePercent(250, true), 0);
    assert.equal(getStatus(103), 'success');
    assert.equal(getStatus(95, true), 'success');
    assert.equal(getStatus(100, true), 'success');
    assert.equal(getStatus(103, true), 'warning');
    assert.equal(getStatus(110, true), 'warning');
    assert.equal(getStatus(111, true), 'danger');
    // Python-зеркало формулы (HTML-экспорт) — та же арифметика и тот же список.
    const py = read('core/plans_manager.py');
    assert.ok(py.includes('return max(0.0, 200.0 - percent)'), 'plan_score в Python отличается');
    assert.ok(py.includes("BUDGET_METRICS = frozenset({'loyaltyWriteoffs'})"), 'BUDGET_METRICS не совпадает с config.js');
});

test('config.js: бюджетная метрика — только «Скидки», подсказка объясняет пороги', () => {
    assert.deepEqual(METRICS.filter(m => m.budget === true).map(m => m.id), ['loyaltyWriteoffs']);
    const m = METRICS.find(m => m.id === 'loyaltyWriteoffs');
    assert.ok(m.hint.includes('бюджет'), 'подсказка не объясняет светофор бюджета');
});

test('карточка «Скидки» (до 2026-12-14 «Списания баллов»): имя везде одно, виды скидок внутри', () => {
    // id и ключ плана прежние — на них записаны планы, выгрузки и инструменты агентов.
    const m = METRICS.find(m => m.id === 'loyaltyWriteoffs');
    assert.equal(m.name, 'Скидки');
    assert.equal(m.planKey, 'loyaltyWriteoffs');
    assert.ok(m.hint.includes('Виды скидок'), 'подсказка не говорит, где разбивка по видам');
    assert.ok(/баллы[^.]*акции/.test(m.hint), 'подсказка не объясняет, что внутри не только баллы');
    assert.ok(/key: 'loyaltyWriteoffs'[^\n]*label: 'Скидки'/.test(read('static/js/dashboard/modules/comparison.js')),
        'сравнение периодов называет карточку по-старому');
    assert.ok(read('static/js/dashboard/modules/plans.js').includes("loyaltyWriteoffs: 'Скидки'"),
        'форма планов называет карточку по-старому');
    assert.ok(read('templates/dashboard/plans_tab.html').includes('<label>Скидки (₽)'), 'поле плана по-старому');
    assert.ok(read('templates/dashboard/monthly_tab.html').includes('<h3>Скидки</h3>'), 'месячный отчёт по-старому');
    // Старого имени в экранах и выгрузках дашборда не осталось (история — только в комментариях «до …»).
    const files = [
        'static/js/dashboard/core/config.js', 'static/js/dashboard/modules/analytics.js',
        'static/js/dashboard/modules/comparison.js', 'static/js/dashboard/modules/plans.js',
        'templates/dashboard/plans_tab.html', 'templates/dashboard/monthly_tab.html',
        'core/export_manager.py', 'core/comparison_calculator.py', 'core/dashboard_analysis.py',
        'routes/dashboard.py', 'core/dashboard_details.py',
    ];
    for (const rel of files) {
        const lines = read(rel).split('\n').filter(l => /списани[еяй] баллов|списано баллов/i.test(l) && !l.includes('до 2026-12-14'));
        assert.deepEqual(lines, [], `${rel}: старое имя карточки`);
    }
});

test('analytics.js: средние и «выполнено» по score, отклонение по good, подпись «бюджет»', () => {
    const js = read('static/js/dashboard/modules/analytics.js');
    assert.ok(js.includes('scorePercent(percent, budget)'), 'buildStats не считает score');
    assert.ok(js.includes('good: budget ? diff <= 0 : diff >= 0'), 'нет знака good');
    // Три средних (шапка, мобильная сводка, группа) — по score, не по percent.
    assert.equal((js.match(/sum \+ s\.score, 0\) \/ withPlan\.length/g) || []).length, 3, 'среднее не по score');
    assert.ok(!js.includes('sum + s.percent, 0)'), 'осталось среднее по percent');
    assert.ok(js.includes('s.score >= 100'), '«выполнено» не по score');
    assert.ok(js.includes("mc-delta ${good ? 'positive' : 'negative'}"), 'цвет отклонения не по good');
    assert.ok(!js.includes("diff >= 0 ? 'positive'"), 'цвет отклонения по знаку diff');
    assert.ok(js.includes('function planWord('), 'нет planWord');
    assert.ok(!js.includes('план ${this.formatPlanShort'), 'подпись «план» зашита в разметку');
});

test('comparison.js: рост скидок красится как ухудшение', () => {
    const js = read('static/js/dashboard/modules/comparison.js');
    assert.ok(/key: 'loyaltyWriteoffs'[^\n]*budget: true/.test(js), 'скидки без budget: true');
    assert.ok(js.includes('change.budget ? !grew : grew'), 'топ изменений не зеркалит бюджет');
    assert.ok(js.includes('metric.budget ? diff < 0 : diff > 0'), 'таблица не зеркалит бюджет');
});

console.log('\n--- разметка ---');

test('нижняя таб-панель повторяет вкладки и содержит «Ещё»', () => {
    const html = read('templates/dashboard/base.html');
    const bottom = [...html.matchAll(/class="bt-item[^"]*"[^>]*data-tab="([^"]+)"/g)].map(m => m[1]);
    assert.deepEqual(bottom, ['tab-analytics', 'tab-comparison', 'tab-revenue', 'tab-plans']);
    assert.ok(html.includes('id="bt-more"'), 'нет кнопки «Ещё»');
});

test('полоса «Бар и период» — общая для сайта, старой шапки дашборда нет', () => {
    const html = read('templates/dashboard/base.html');
    // Дашборд объявляет полосу до общего меню (core/scope.build_strip), справа — выгрузка.
    assert.ok(/kultura_strip\(mode='report', step='week'/.test(html), 'нет объявления полосы');
    assert.ok(html.indexOf('kultura_strip(') < html.indexOf("include 'shared/nav.html'"), 'полоса объявлена после меню');
    assert.ok(html.includes('{% set strip_actions %}'), 'выгрузка не в полосе');
    for (const id of ['btn-export-excel', 'btn-export-pdf', 'export-trigger', 'export-menu']) {
        assert.ok(html.includes(`id="${id}"`), `нет элемента #${id}`);
    }
    // Старая шапка ушла в общую полосу: своего списка заведений и точки монтирования периода нет.
    for (const gone of ['id="filter-bar"', 'id="venue-trigger"', 'id="venue-selector"', 'id="cg-period"',
                        'id="venue-menu"', 'data-granularity', 'flexi-range-picker', 'period-menu']) {
        assert.ok(!html.includes(gone), `в разметке осталось «${gone}»`);
    }
    const nav = read('templates/shared/nav.html');
    assert.ok(nav.includes("{% if strip %}{% include 'shared/scope_strip.html' %}{% endif %}"), 'меню не рисует полосу');
    assert.ok(nav.includes('/static/js/shared/period/scope.js'), 'общий выбор не на всех страницах');
    const strip = read('templates/shared/scope_strip.html');
    for (const needle of ['id="kultura-strip"', 'id="ks-bar-trigger"', 'id="ks-bar-menu"', 'id="ks-period"',
                          'id="ks-note"', 'Бар и период — общие для всех страниц',
                          '/static/js/shared/period/period_core.js', '/static/js/shared/period/period_picker.js',
                          '/static/js/shared/period/scope_strip.js', 'window.KULTURA_STRIP']) {
        assert.ok(strip.includes(needle), `в полосе нет «${needle}»`);
    }
    // До запуска скрипта видно то же название, что нарисует элемент.
    assert.ok(strip.includes('<span class="kp-title">{{ strip.title }}</span>'), 'название не рисует сервер');
});

test('стандарт периодов: даты с сервера, без своей копии элемента и CDN-календаря', () => {
    const page = read('templates/dashboard.html');
    assert.ok(page.includes('/static/shared/period.css'), 'нет стилей элемента');
    // Скрипты элемента подключает общая полоса — своя копия дала бы второй экземпляр.
    for (const gone of ['window.DASHBOARD_PERIOD', 'KPeriod.configure(window.DASHBOARD_PERIOD)',
                        '/static/js/shared/period/period_picker.js']) {
        assert.ok(!page.includes(gone), `шаблон снова подключает «${gone}»`);
    }
    assert.ok(!/flatpickr/i.test(page), 'календарь с CDN вернулся');
    // Экспорт подключает только main.js: второй адрес модуля давал двойную выгрузку.
    assert.ok(!page.includes('modules/export.js'), 'export.js снова грузится из шаблона');
    const state = read('static/js/dashboard/core/state.js');
    assert.ok(state.includes('window.KStrip.get().period') && state.includes('fromStrip'),
        'состояние не берёт бар и период из полосы');
    const controls = read('static/js/dashboard/modules/period_controls.js');
    assert.ok(controls.includes('this.strip.onChange') && !controls.includes('KPeriodPicker.mount'),
        'дашборд снова со своим элементом периода');
    assert.ok(controls.includes("'tab-plans': ['month', 'year']") && controls.includes('beforeSnap'),
        '«Планы» снова меняют период насовсем');
    assert.ok(controls.includes('K.monthOf(period)') && controls.includes('showPeriod'),
        '«Планы» не показывают месяц выбранного периода (ответ Р3) или меняют общий выбор');
    assert.ok(!/quarter/.test(controls), 'кварталы вернулись');
    const cmp = read('static/js/dashboard/modules/comparison.js');
    assert.ok(cmp.includes('state.currentPeriod') && !cmp.includes('comparison-period-1'),
        '«Сравнение» снова со своими списками недель');
});

test('легенда шкал стоит один раз — в строке вкладок', () => {
    const html = read('templates/dashboard/base.html');
    const js = read('static/js/dashboard/modules/analytics.js');
    assert.ok(html.includes('id="tabs-legend"'), 'нет легенды в строке вкладок');
    // Заголовок группы — только название и линия (макет 7a).
    assert.ok(!js.includes('mg-legend'), 'легенда осталась в заголовке группы');
    assert.ok(js.includes('tabs-legend'), 'JS не показывает легенду в строке вкладок');
});

test('в разметке дашборда нет эмодзи', () => {
    // .claude/CLAUDE.md: эмодзи запрещены в коде и интерфейсе.
    const files = [
        'templates/dashboard/base.html',
        'templates/dashboard.html',
        'static/js/dashboard/core/config.js',
        'static/js/dashboard/modules/analytics.js',
        'static/js/dashboard/modules/comparison.js',
        'static/js/dashboard/modules/period_controls.js',
        'static/js/dashboard/core/period_model.js',
        'static/js/shared/period/period_core.js',
        'static/js/shared/period/period_picker.js',
        'static/js/shared/period/scope.js',
        'static/js/shared/period/scope_strip.js',
        'templates/shared/scope_strip.html',
        'static/shared/period.css',
        'templates/dashboard/comparison_tab.html'
    ];
    const emoji = /[\u{1F300}-\u{1FAFF}\u{2705}\u{274C}\u{26A0}\u{2B50}\u{1F4C5}]/u;
    for (const f of files) {
        const hit = read(f).match(emoji);
        assert.equal(hit, null, `${f}: найдено ${hit && hit[0]}`);
    }
});

console.log('\n--- карточка «KPI» (2026-12-14) ---');

const ANALYTICS_JS = read('static/js/dashboard/modules/analytics.js');

/**
 * Исходник функции или метода analytics.js по началу сигнатуры: тест исполняет
 * настоящий код модуля, а не копию. Конец — закрывающая скобка на отступе сигнатуры.
 */
function sourceOf(signature) {
    const start = ANALYTICS_JS.indexOf(signature);
    assert.ok(start >= 0, `в analytics.js нет «${signature}»`);
    const indent = ANALYTICS_JS.slice(ANALYTICS_JS.lastIndexOf('\n', start) + 1, start);
    const end = ANALYTICS_JS.indexOf(`\n${indent}}\n`, start);
    assert.ok(end > start, `не найден конец «${signature}»`);
    return ANALYTICS_JS.slice(start, end + indent.length + 2);
}

/** Функция (или метод класса) модуля как значение; зависимости передаются по имени. */
function load(signature, deps = {}) {
    const isFn = signature.startsWith('function ');
    const name = signature.match(/^(?:function )?(\w+)\(/)[1];
    const src = isFn ? sourceOf(signature) : `function ${sourceOf(signature)}`;
    return new Function(...Object.keys(deps), `${src}\nreturn ${name};`)(...Object.values(deps));
}

const kpiStatus = load('function kpiStatus(percent) {');
const pluralKpi = load('function pluralKpi(n) {');
const escapeHtml = load('function escapeHtml(text) {');
const buildKpiStat = load('buildKpiStat(metric, kpi) {', { kpiStatus });
const renderMeter = load('renderMeter(meter) {', { escapeHtml });
const renderSectionRow = load('renderSectionRow(row, rank, fmt, extraClass) {',
    { formatPercent, formatValue, escapeHtml });
const KPI_METRIC = METRICS.find(m => m.id === 'kpi');

test('«KPI» — вторая карточка последнего ряда «Лояльность и KPI»: процент, своя загрузка, видна всегда', () => {
    // Решение владельца 2026-12-14: «в строчку лояльности, и переименуй строку, чтобы подходило
    // под обе карты» — отдельной группы «KPI» из одной карточки больше нет.
    const last = METRIC_GROUPS[METRIC_GROUPS.length - 1];
    assert.deepEqual([last.id, last.name], ['loyalty', 'Лояльность и KPI']);
    assert.ok(!METRIC_GROUPS.some(g => g.id === 'kpi'), 'отдельная группа «KPI» вернулась');
    assert.equal(KPI_METRIC.group, 'loyalty');
    assert.deepEqual(METRICS.filter(m => m.group === 'loyalty').map(m => m.id), ['cardChecksShare', 'kpi']);
    assert.equal(METRICS[METRICS.length - 1].id, 'kpi', 'карточка дописана в конец массива');
    assert.equal(KPI_METRIC.format, 'percent');
    assert.equal(KPI_METRIC.separate, true, 'KPI приходит своим запросом, не из плана и факта');
    assert.ok(!KPI_METRIC.optional, 'карточка KPI видна на любом баре');
    assert.ok(!KPI_METRIC.budget, 'KPI — не бюджет');
    assert.ok(!HEADLINE_METRIC_IDS.includes('kpi'), 'KPI не входит в «Главное»');
    // Подсказка — та же формула, что вкладка «Показатели» и «Расчёт ЗП».
    for (const part of ['(факт − минимум) / (цель − минимум) × 100', 'от 0 до 200', 'среднее', 'закрытой кассовой сменой']) {
        assert.ok(KPI_METRIC.hint.includes(part), `подсказка без «${part}»`);
    }
});

test('api.js и config.js знают /api/dashboard-kpi; бар «все» уходит пустой строкой', () => {
    const cfg = read('static/js/dashboard/core/config.js');
    const api = read('static/js/dashboard/core/api.js');
    assert.ok(cfg.includes("DASHBOARD_KPI: '/api/dashboard-kpi'"), 'нет API.DASHBOARD_KPI');
    assert.ok(api.includes('fetchAPI(API.DASHBOARD_KPI'), 'getDashboardKpi не через config');
    assert.ok(api.includes("bar: venueKey || ''"), 'бар не передаётся в запрос KPI');
});

test('светофор KPI: 100% и выше — зелёный, выше нуля — жёлтый, 0% — красный, нет числа — серый', () => {
    // Те же пороги, что core/dashboard_kpi.kpi_status (tests/test_dashboard_kpi.py).
    const table = [[250, 'success'], [100, 'success'], [99.9, 'warning'], [50, 'warning'], [0.1, 'warning'],
                   [0, 'danger'], [null, 'neutral'], [undefined, 'neutral']];
    for (const [percent, status] of table) assert.equal(kpiStatus(percent), status, `${percent}%`);
});

test('подпись «N показателей» склоняется по числу', () => {
    const table = [[1, 'показатель'], [2, 'показателя'], [4, 'показателя'], [5, 'показателей'],
                   [11, 'показателей'], [12, 'показателей'], [21, 'показатель'], [22, 'показателя']];
    for (const [n, word] of table) assert.equal(pluralKpi(n), word, String(n));
});

test('показатель карточки из ответа KPI: «план» 100%, процент — сам KPI', () => {
    // Ответ ещё идёт — серая карточка «KPI считается»; запрос упал — «Нет данных iiko».
    const pending = buildKpiStat(KPI_METRIC, undefined);
    assert.deepEqual([pending.kpiState, pending.hasPlan, pending.status, pending.actualValue],
        ['loading', false, 'neutral', null]);
    assert.equal(buildKpiStat(KPI_METRIC, null).kpiState, 'error');
    const ok = buildKpiStat(KPI_METRIC, { status: 'ok', percent: 87.5, kpi_count: 3 });
    assert.deepEqual([ok.kpiState, ok.hasPlan, ok.planValue, ok.actualValue, ok.percent, ok.score, ok.status, ok.good],
        ['ok', true, 100, 87.5, 87.5, 87.5, 'warning', false]);
    assert.equal(buildKpiStat(KPI_METRIC, { status: 'ok', percent: 125 }).status, 'success');
    assert.equal(buildKpiStat(KPI_METRIC, { status: 'ok', percent: 0 }).status, 'danger');
    // Бар без целей: процента нет, причина — в подписи; не «0%» и не красный.
    const none = buildKpiStat(KPI_METRIC, { status: 'no_targets', percent: null, message: 'Цели KPI не заданы' });
    assert.deepEqual([none.kpiState, none.hasPlan, none.status, none.actualValue], ['no_targets', false, 'neutral', null]);
});

test('у каждого статуса ответа KPI есть подпись на карточке', () => {
    const block = ANALYTICS_JS.match(/const KPI_STATE_TEXT = \{([^}]+)\}/);
    assert.ok(block, 'нет KPI_STATE_TEXT');
    const keys = [...block[1].matchAll(/(\w+): '/g)].map(m => m[1]);
    const py = read('core/dashboard_kpi.py');
    const serverStatuses = [...py.matchAll(/^STATUS_\w+ = '(\w+)'/gm)].map(m => m[1]).filter(s => s !== 'ok');
    assert.ok(serverStatuses.length >= 3, 'не нашёл статусы в core/dashboard_kpi.py');
    for (const status of [...serverStatuses, 'loading', 'error']) {
        assert.ok(keys.includes(status), `нет подписи для статуса ${status}`);
    }
});

test('KPI не входит в средний процент плана и в счётчики «в плане / отстают»', () => {
    // Десктопная полоса итога (displayComparison) и мобильная сводка (renderMobileSummary).
    assert.equal(ANALYTICS_JS.split('stats.filter(s => s.hasPlan && !s.metric.separate)').length - 1, 2,
        'средний процент плана считает KPI');
});

const groupHeadSummary = load('groupHeadSummary(groupStats) {', { kpiStatus, getStatus });
const CARD_SHARE = METRICS.find(m => m.id === 'cardChecksShare');

test('заголовок мобильной группы «Лояльность и KPI» — про план, KPI его не меняет', () => {
    const share = (score) => ({ metric: CARD_SHARE, hasPlan: true, score });
    const kpi = (percent) => buildKpiStat(KPI_METRIC, { status: 'ok', percent, kpi_count: 3 });
    // Доля чеков с картой 65% плана — красный по порогу плана, KPI 92,7% в заголовок не входит.
    assert.deepEqual(groupHeadSummary([share(65), kpi(92.7)]), { text: '65%', status: 'danger' });
    // Тот же заголовок, пока KPI считается и когда он загружен (applyKpi пересчитывает его).
    assert.deepEqual(groupHeadSummary([share(95), buildKpiStat(KPI_METRIC, undefined)]),
        groupHeadSummary([share(95), kpi(187.4)]));
    assert.deepEqual(groupHeadSummary([share(95), kpi(187.4)]), { text: '95%', status: 'warning' });
    // У доли нет плана — прочерк: процент KPI не подставляется вместо плана.
    assert.deepEqual(groupHeadSummary([{ metric: CARD_SHARE, hasPlan: false, score: 0 }, kpi(120)]),
        { text: '—', status: 'neutral' });
    // Группа только из карточек со своим числом — их процент их светофором (не порог 90%).
    assert.deepEqual(groupHeadSummary([kpi(92.7)]), { text: '93%', status: 'warning' });
    assert.deepEqual(groupHeadSummary([buildKpiStat(KPI_METRIC, null)]), { text: '—', status: 'neutral' });
    // Отрисовка группы и догрузка KPI берут заголовок из одного места.
    assert.ok(ANALYTICS_JS.includes('const summary = this.groupHeadSummary(groupStats);'),
        'renderMobileGroup считает заголовок сам');
    assert.ok(ANALYTICS_JS.includes('const head = this.groupHeadSummary(this.currentStats.filter(s =>'),
        'applyKpi не пересчитывает заголовок группы');
    assert.ok(!ANALYTICS_JS.includes('groupPct.textContent = stat.hasPlan'),
        'applyKpi снова пишет процент KPI в заголовок группы');
});

test('KPI грузится после остальных карточек и принимается только для текущего бара и периода', () => {
    const show = ANALYTICS_JS.indexOf('this.loadPreviousPeriod(seq, isStale);');
    const kpi = ANALYTICS_JS.indexOf('this.loadKpi(seq, isStale);');
    assert.ok(show > 0 && kpi > show, 'KPI должен запрашиваться после отрисовки карточек');
    assert.ok(!ANALYTICS_JS.includes('await this.loadKpi('), 'отрисовка ждёт KPI');
    assert.ok(ANALYTICS_JS.includes('if (isStale() || this.employeeDataKey() !== requestKey) return;'),
        'устаревший ответ KPI рисуется в чужой период');
    // Сброс при смене бара/периода: конструктор + resetEmployeeData.
    assert.equal(ANALYTICS_JS.split('this.kpiData = undefined;').length - 1, 2, 'KPI прошлого периода остаётся');
    // Карточка перерисовывается на месте: раскрытие (вкладки) не теряется.
    assert.ok(ANALYTICS_JS.includes('if (card) this.fillKpiCard(card, stat);'), 'карточка KPI не дорисовывается');
    assert.ok(ANALYTICS_JS.includes('if (row) this.fillKpiMobileRow(row, stat);'), 'строка KPI на телефоне не дорисовывается');
});

test('строка вкладки KPI: шкала 0–200% с меткой цели и цветом светофора; нет значения — прочерк', () => {
    const ctx = { renderMeter };
    const html = renderSectionRow.call(ctx, {
        name: 'Доля розлива', value: 75, sub: 'факт 64% · цель 65% · мин 61%',
        meter: { value: 75, max: 200, mark: 100, status: 'warning' }
    }, 1, 'percent', '');
    assert.ok(html.includes('breakdown-meter-fill warning" style="width:37.5%"'), 'заливка не 75 из 200');
    assert.ok(html.includes('breakdown-meter-mark" style="left:50%"'), 'метка цели не на 100%');
    assert.ok(html.includes('breakdown-value is-warning">75.0%'), 'значение не окрашено светофором');
    assert.ok(html.includes('факт 64% · цель 65% · мин 61%'), 'нет подписи факт / цель / минимум');
    // Шкала не вылезает за край: выше потолка — полная, ниже нуля — пустая.
    assert.ok(renderMeter({ value: 260, max: 200, mark: 100, status: 'success' }).includes('width:100%'));
    assert.ok(renderMeter({ value: -5, max: 200, mark: 100, status: 'danger' }).includes('width:0%'));
    // Бар без целей: прочерк, а не «0%» (formatPercent(null) дал бы «0%»).
    const empty = renderSectionRow.call(ctx, { name: 'Марата', value: null, sub: 'цели не заданы' }, 2, 'percent', '');
    assert.ok(empty.includes('<span class="breakdown-value is-empty">—</span>'), 'пустое значение не серый прочерк');
    assert.ok(!empty.includes('0%'), 'пустое значение показано как 0%');
    assert.ok(!empty.includes('breakdown-meter'), 'шкала у строки без значения');
});

test('классы карточки и вкладок KPI описаны в CSS', () => {
    const classes = ['mc-kpi-pending', 'mc-kpi-count', 'breakdown-meter', 'breakdown-meter-fill',
                     'breakdown-meter-mark', 'breakdown-meter-fill.success', 'breakdown-meter-fill.warning',
                     'breakdown-meter-fill.danger', 'breakdown-value.is-success', 'breakdown-value.is-warning',
                     'breakdown-value.is-danger', 'breakdown-value.is-empty', 'metric-card-kpi .mc-noplan'];
    const missing = classes.filter(cls => !CSS.includes(`.${cls}`));
    assert.deepEqual(missing, [], `нет правил для: ${missing.join(', ')}`);
});

console.log(`\n${passed} passed, ${failed} failed\n`);
process.exit(failed === 0 ? 0 : 1);
