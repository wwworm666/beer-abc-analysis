/**
 * Тесты страницы «Маркетинг» (слияние /discounts в /guests, 2026-08-13):
 *
 *     node tests/test_marketing_render.mjs
 *
 * Браузера в проверке нет, поэтому ловим поломки, которые иначе видны только глазами:
 *   1. вкладка объявлена не во всех трёх местах (кнопка / пейн / подключение скрипта)
 *      — вкладка либо не появится, либо будет пустой навсегда;
 *   2. класс, который JS пишет в разметку, нигде не описан в CSS — элемент есть,
 *      но выглядит сломанным;
 *   3. ключ формулы, которого нет в GUEST_FORMULAS — helpIcon молча вернёт '',
 *      и требование проекта «расчёт виден пользователю» нарушится незаметно;
 *   4. следы удалённой страницы: старый шаблон, мёртвый эндпоинт, ссылки в меню.
 */

import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const read = (p) => fs.readFileSync(path.join(ROOT, p), 'utf8');
const exists = (p) => fs.existsSync(path.join(ROOT, p));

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

const html = read('templates/guests.html');
const css = read('static/guests/guests.css');
const nav = read('templates/shared/nav.html');
const formulas = read('static/js/guests/formulas.js');
const common = read('static/js/guests/common.js');
const promo = read('static/js/guests/views-promo.js');
const rfm = read('static/js/guests/views-rfm.js');
const charts = read('static/js/guests/charts.js');

// ---------------------------------------------------------------- вкладки
const TABS = ['summary', 'growth', 'churn', 'activity', 'cohorts', 'rfm', 'ltv',
              'promo', 'products', 'venues', 'never', 'guest'];

test('каждая вкладка объявлена кнопкой, пейном и подключённым скриптом', () => {
    for (const tab of TABS) {
        assert.ok(html.includes(`data-tab="${tab}"`), `нет кнопки вкладки ${tab}`);
        assert.ok(html.includes(`id="pane-${tab}"`), `нет пейна pane-${tab}`);
        const file = `static/js/guests/views-${tab}.js`;
        assert.ok(exists(file), `нет файла вида ${file}`);
        assert.ok(html.includes(`views-${tab}.js`), `вид ${tab} не подключён в шаблоне`);
    }
});

test('каждый вид регистрируется под тем же именем, что вкладка', () => {
    for (const tab of TABS) {
        const src = read(`static/js/guests/views-${tab}.js`);
        assert.ok(src.includes(`registerView('${tab}'`),
            `views-${tab}.js не регистрирует вид '${tab}'`);
    }
});

test('порядок подключения: formulas -> common -> charts -> виды', () => {
    const iF = html.indexOf('formulas.js');
    const iC = html.indexOf('js/guests/common.js');
    const iCh = html.indexOf('charts.js');
    const iFirstView = Math.min(...TABS.map((t) => {
        const i = html.indexOf(`views-${t}.js`);
        return i < 0 ? Number.MAX_SAFE_INTEGER : i;
    }));
    assert.ok(iF > 0 && iC > iF, 'common.js должен идти после formulas.js');
    assert.ok(iCh > iC, 'charts.js должен идти после common.js');
    assert.ok(iFirstView > iCh, 'виды должны подключаться после charts.js');
});

test('конфиг точек передаётся в страницу до скриптов раздела', () => {
    assert.ok(html.includes('window.GUESTS_CONFIG'), 'нет GUESTS_CONFIG');
    assert.ok(html.includes('bars | tojson') || html.includes('bars|tojson'),
        'bars не отдаются в шаблон');
    // Ключи витрины в конфиг намеренно НЕ кладутся: витринные отчёты получают
    // точки вместе с данными, а второй список в шаблоне разъезжался бы с первым.
    // Проверяем именно конфиг: слово venues есть и в имени вкладки «Точки».
    const cfg = html.slice(html.indexOf('window.GUESTS_CONFIG'),
                           html.indexOf('formulas.js'));
    assert.ok(!cfg.includes('venues'), 'ключи витрины снова дублируются в конфиге');
    assert.ok(html.indexOf('GUESTS_CONFIG') < html.indexOf('js/guests/common.js'),
        'GUESTS_CONFIG должен объявляться до common.js');
});

// ---------------------------------------------------------------- переименование
test('страница называется «Маркетинг», старого пункта меню нет', () => {
    assert.ok(html.includes('Маркетинг'), 'заголовок страницы не переименован');
    assert.ok(!nav.includes('Анализ акций'), 'в меню остался пункт «Анализ акций»');
    assert.ok(!nav.includes('href="/discounts"'), 'в меню осталась ссылка на /discounts');
    assert.ok(nav.includes('Маркетинг'), 'в меню нет пункта «Маркетинг»');
});

test('старый шаблон ни на что не подключён, мёртвый RFM-эндпоинт вырезан', () => {
    // Проверяем ИНВАРИАНТ, а не отсутствие файла: пока шаблон никем не
    // рендерится и не подключается, он безвреден. Сам файл-сирота удаляется
    // отдельно (см. запись в CHANGELOG).
    for (const f of ['routes/pages.py', 'routes/guests.py', 'routes/__init__.py']) {
        assert.ok(!read(f).includes("'discounts.html'"),
            `${f} всё ещё ссылается на discounts.html`);
    }
    assert.ok(!nav.includes('discounts'), 'меню всё ещё ведёт на старую страницу');
    const analysis = read('routes/analysis.py');
    assert.ok(!analysis.includes('/api/rfm-analyze'),
        'дубль RFM-эндпоинта не удалён');
    assert.ok(!analysis.includes('def get_rfm_segment'),
        'клиентская модель сегментов не удалена');
    assert.ok(analysis.includes('/api/discount-analyze'),
        'эндпоинт акций должен остаться — им живёт вкладка «Акции»');
});

test('/discounts отдаёт редирект, а не шаблон', () => {
    const pages = read('routes/pages.py');
    assert.ok(pages.includes("redirect('/guests#promo'"), 'нет редиректа на вкладку акций');
    assert.ok(pages.includes("redirect('/guests#rfm'"), 'нет редиректа старого ?mode=rfm');
    assert.ok(!pages.includes("render_template('discounts.html'"),
        'страница всё ещё рендерит удалённый шаблон');
});

// ---------------------------------------------------------------- CSS-покрытие
// Классы, которые JS пишет в разметку, должны существовать в CSS раздела или в
// общих стилях дашборда. Опечатка в имени иначе видна только глазами.
const sharedCss = ['static/dashboard/styles/base.css',
                   'static/dashboard/styles/variables.css',
                   'static/dashboard/styles/sidebar.css',
                   'static/dashboard/styles/mobile.css']
    .filter(exists).map(read).join('\n');
const allCss = css + '\n' + sharedCss;

// Имена классов собираются из строк вида '<div class="a b">'. В JS значение
// атрибута часто склеивается из кусков ('class="sub-btn' + (cond ? ' active' : '')),
// поэтому берём только токены, похожие на имя класса, а обрывки выражений
// (кавычки, скобки, операторы) отбрасываем.
const CLASS_NAME = /^[a-z][a-z0-9_-]*$/i;
function classesUsedIn(src) {
    const found = new Set();
    const re = /class="([^"{}]+)"/g;
    let m;
    while ((m = re.exec(src)) !== null) {
        for (const cls of m[1].split(/\s+/)) {
            if (CLASS_NAME.test(cls)) found.add(cls);
        }
    }
    return found;
}

test('классы вкладки «Акции» описаны в CSS', () => {
    const missing = [...classesUsedIn(promo)].filter((c) => !allCss.includes('.' + c));
    assert.deepEqual(missing, [], `классы без стилей: ${missing.join(', ')}`);
});

test('классы вкладки RFM описаны в CSS', () => {
    const missing = [...classesUsedIn(rfm)].filter((c) => !allCss.includes('.' + c));
    assert.deepEqual(missing, [], `классы без стилей: ${missing.join(', ')}`);
});

test('классы вкладок «Отток» и LTV описаны в CSS', () => {
    const churn = read('static/js/guests/views-churn.js');
    const ltv = read('static/js/guests/views-ltv.js');
    const used = new Set([...classesUsedIn(churn), ...classesUsedIn(ltv)]);
    assert.ok(used.has('sub-label') && used.has('row-partial'), 'не найдены классы вкладки');
    const missing = [...used].filter((c) => !allCss.includes('.' + c));
    assert.deepEqual(missing, [], `классы без стилей: ${missing.join(', ')}`);
});

test('классы вкладки «Рост базы» (регистрации по шагам) описаны в CSS', () => {
    const used = classesUsedIn(read('static/js/guests/views-growth.js'));
    assert.ok(used.has('regs-chips') && used.has('regs-swatch') && used.has('regs-table'),
        'не найдены классы карточки «Регистрации по шагам»');
    // Класс переключателя склеен с ' active' — сборщик выше его не видит.
    assert.ok(allCss.includes('.regs-chip {') && allCss.includes('.regs-chip.active'),
        'нет стилей переключателя слоя');
    const missing = [...used].filter((c) => !allCss.includes('.' + c));
    assert.deepEqual(missing, [], `классы без стилей: ${missing.join(', ')}`);
});

test('«Отток»: порог по умолчанию и выбор — те же, что в коде, без localStorage', () => {
    const churn = read('static/js/guests/views-churn.js');
    const py = read('core/guest_analytics.py');
    assert.ok(py.includes('CHURN_DEAD_DAYS_CHOICES = (30, 60, 90, 180)'), 'пороги в коде сменились');
    assert.ok(py.includes('CHURN_DEAD_DAYS_DEFAULT = 30'), 'порог по умолчанию в коде сменился');
    assert.ok(churn.includes('var CHOICES = [30, 60, 90, 180];'), 'пороги вкладки разошлись с кодом');
    assert.ok(churn.includes('var DEFAULT_DAYS = 30;'), 'порог по умолчанию разошёлся с кодом');
    // Запомненный порог 90 читался бы на следующий день как привычные 30.
    assert.ok(!churn.includes('localStorage'), 'порог не должен запоминаться между визитами');
});

test('единый словарь раздела: одно слово — один смысл (2026-10-29)', () => {
    const views = TABS.map((t) => read(`static/js/guests/views-${t}.js`)).join('\n');
    // Статусы «Активности» — по-русски, как «живые / ушли» на «Оттоке».
    for (const en of ["'Active'", "'Sleeping'", "'At Risk'", "'Lost'", 'Active (до', 'Lost (180']) {
        assert.ok(!views.includes(en), `английский статус в видах: ${en}`);
    }
    // «Потеряны» — больше 180 дней (ACTIVITY_SEGMENTS: lost от 181): подпись «180+» читалась как «от 180».
    assert.ok(!views.includes('Потеряны (180+)'), 'граница «Потерянных» — 181 день, а не 180');
    const activity = read('static/js/guests/views-activity.js');
    for (const ru of ['Активные', 'Засыпают', 'Под угрозой', 'Потеряны']) {
        assert.ok(activity.includes(ru), `нет статуса «${ru}»`);
    }
    assert.ok(activity.includes("s.segment !== 'active'"),
        'рост «Засыпают», «Под угрозой», «Потеряны» должен быть красным, а не зелёным');
    // RFM: «Уходящие» и «Под риском» путались с «Ушли» оттока и «Под угрозой».
    const rfm = read('static/js/guests/views-rfm.js');
    assert.ok(!/AT_RISK: 'Под риском'|CHURNED: 'Уходящие'/.test(rfm), 'старые названия RFM');
    assert.ok(rfm.includes("RARE_LOST: 'Редкие, пропали'") && rfm.includes("'rfm_seg_rare_lost'"),
        'нет сегмента «Редкие, пропали»');
    assert.ok(formulas.includes('rfm_seg_rare_lost:'), 'нет формулы сегмента «Редкие, пропали»');
    // Одно число — одно название.
    assert.ok(!views.includes("'База гостей'") && !views.includes("'Первые заказы"),
        '«База гостей» / «Первые заказы» вместо «Размер базы» / «Новые гости»');
    assert.ok(!/label: 'Вернулись'|>Вернулись</.test(views), '«Вернулись» без «после паузы» на «Оттоке»');
    assert.ok(!views.includes('от частоты'), 'в LTV «от частоты» вместо «от чеков на гостя»');
    // Время обновления витрины — по Москве.
    assert.ok(!formulas.includes('ночью в 05:10') && formulas.includes('08:10 МСК'),
        'время обновления витрины в «Как считается»');
    // «Отток» по статье (2026-10-30): названия новых блоков — как в «Словаре раздела»
    // docs/guests.md, у каждого — своя формула в «Как считается».
    const churnView = read('static/js/guests/views-churn.js');
    for (const term of ['Ущерб от оттока', 'Ущерб в месяц', 'Стали ходить реже',
                        'Возвратов позже порога']) {
        assert.ok(churnView.includes(term), `нет «${term}» на «Оттоке»`);
    }
    for (const key of ['churn_damage:', 'churn_slowing:', 'churn_threshold:']) {
        assert.ok(formulas.includes(key), `нет формулы ${key}`);
    }
});

test('«Рост базы» без динамики: два разных «Ушедших» на странице недопустимы', () => {
    const growth = read('static/js/guests/views-growth.js');
    assert.ok(!growth.includes('base-dynamics') && !growth.includes('dynChart'),
        'динамика базы осталась на вкладке «Рост базы»');
    assert.ok(!formulas.includes('base_dynamics:'), 'формула старой динамики осталась');
    assert.ok(html.includes('data-tab="churn">Отток<'), 'нет кнопки «Отток»');
    assert.ok(html.includes('data-tab="growth">Рост базы<'), 'вкладка роста не переименована');
});

test('страница на общей полосе «Бар и период»: своих кнопок периода и бара нет (2026-11-01)', () => {
    assert.ok(html.includes("kultura_strip(mode='report', step='month', live=False"),
        'страница не объявляет общую полосу (шаг — месяц, витрина с ночной загрузкой)');
    assert.ok(html.indexOf('kultura_strip(') < html.indexOf("include 'shared/nav.html'"),
        'полоса объявлена после общего меню — меню её не нарисует');
    for (const gone of ['guests-controls', 'period-types', 'ptype-btn', 'data-ptype="quarter"',
                        'periodPrev', 'periodNext', 'barPick', 'coverageBanner']) {
        assert.ok(!html.includes(gone), 'в шаблоне осталось старое управление: ' + gone);
    }
    const actions = html.slice(html.indexOf('{% set strip_actions %}'), html.indexOf('{% endset %}'));
    assert.ok(actions.includes('id="syncBtn"'), 'кнопка синка — не в полосе (strip_actions)');
    assert.ok(common.includes('window.KStrip') && common.includes("q.set('date_from'"),
        'вкладки берут период не из полосы');
    assert.ok(!common.includes("q.set('period_type'") && !common.includes('shiftPeriod'),
        'в скрипте страницы остался свой период');
    for (const gone of ['.guests-controls', '.own-period', '.ptype-btn', '.bar-pick', '.churn-dyn']) {
        assert.ok(!css.includes(gone), 'в CSS осталось старое управление: ' + gone);
    }
    assert.ok(!promo.includes('ownPeriod'), '«Акции» снова со своим периодом');
});

// ---------------------------------------------------------------- формулы
test('все ключи формул, на которые ссылаются виды, существуют', () => {
    const keys = new Set();
    // Все виды страницы плюс common.js (правило бара venue_scope подставляет он).
    const sources = TABS.map((tab) => read(`static/js/guests/views-${tab}.js`)).concat([common]);
    for (const src of sources) {
        for (const re of [/helpIcon\('([a-z0-9_]+)'\)/g,
                          /metricCard\('([a-z0-9_]+)'/g]) {
            let m;
            while ((m = re.exec(src)) !== null) keys.add(m[1]);
        }
        // Без закрывающей скобки: у howBlock бывает второй аргумент (meta ответа).
        const hb = /howBlock\(\[([^\]]+)\]/g;
        let m;
        while ((m = hb.exec(src)) !== null) {
            for (const raw of m[1].split(',')) {
                const k = raw.trim().replace(/^['"]|['"]$/g, '');
                if (/^[a-z0-9_]+$/.test(k)) keys.add(k);
            }
        }
    }
    assert.ok(keys.size > 20, `ключей подозрительно мало: ${keys.size}`);
    for (const k of ['venue_scope', 'venue_guests']) keys.add(k);
    const missing = [...keys].filter((k) => !new RegExp(`^\\s{4}${k}:`, 'm').test(formulas));
    assert.deepEqual(missing, [], `нет в GUEST_FORMULAS: ${missing.join(', ')}`);
});

// ---------------------------------------------------------------- бар (2026-09-29)
test('бар — из полосы; счётчики раздела «Гости» пересчитываются при его смене', () => {
    const hubJs = read('static/js/guest_hub/common.js');
    assert.ok(html.includes('/static/js/guest_hub/common.js'), 'нет модуля раздела (счётчики полосы)');
    assert.ok(hubJs.includes('root.KStrip.onChange') && hubJs.includes("e.type === 'bar'"),
        'счётчики «требует внимания» не слушают смену бара в полосе');
    assert.ok(common.includes('s.onChange(') && common.includes('readStrip()'),
        'вкладки не слушают полосу');
});

test('классы подписи охвата описаны в CSS', () => {
    const hub = read('static/guest_hub/hub.css');
    const used = new Set();
    for (const src of [html, common, ...TABS.map((t) => read(`static/js/guests/views-${t}.js`))]) {
        for (const m of src.matchAll(/(?<![\w-])((?:scope-note|gh-menu)[a-z0-9-]*)(?![\w-])/g)) {
            used.add(m[1]);
        }
    }
    assert.ok(used.has('scope-note'), 'не найдены классы подписи охвата: ' + [...used].join(', '));
    const missing = [...used].filter((c) => !css.includes('.' + c) && !hub.includes('.' + c));
    assert.deepEqual(missing, [], `классы без стилей: ${missing.join(', ')}`);
});

test('отчёты витрины передают meta в howBlock — правило бара в «Как считается»', () => {
    // Виды, которые считаются по бару «только его чеки». «Точки» (своё правило
    // venue_guests), «Не купившие» и «Гость» (по всей сети) — отдельно.
    for (const tab of ['summary', 'growth', 'churn', 'activity', 'cohorts', 'rfm', 'ltv',
                       'products']) {
        const src = read(`static/js/guests/views-${tab}.js`);
        const calls = [];
        let at = src.indexOf('howBlock(');
        while (at >= 0) {
            let depth = 0;
            let end = at + 'howBlock'.length;
            for (; end < src.length; end++) {
                if (src[end] === '(') depth++;
                else if (src[end] === ')' && --depth === 0) break;
            }
            calls.push(src.slice(at, end + 1));
            at = src.indexOf('howBlock(', end);
        }
        assert.ok(calls.length > 0, `${tab}: нет блока «Как считается»`);
        const bare = calls.filter((c) => !/meta\)$/.test(c.replace(/\s+/g, '')));
        assert.deepEqual(bare, [], `${tab}: howBlock без meta — правило бара не покажется`);
    }
    assert.ok(common.includes("['venue_scope'].concat(keys)"), 'howBlock не добавляет правило бара');
});

test('формулы не ссылаются на удалённую страницу', () => {
    assert.ok(!formulas.includes('Анализ акций'),
        'текст формулы ссылается на страницу, которой больше нет');
});

// ---------------------------------------------------------------- графики
test('scatter добавлен в обёртку графиков и используется RFM', () => {
    assert.ok(charts.includes('function scatter('), 'нет функции scatter');
    assert.ok(/return \{[^}]*scatter: scatter/s.test(charts), 'scatter не экспортирован');
    assert.ok(rfm.includes('GCharts.scatter('), 'RFM не использует scatter');
});

test('id канвасов уникальны по всей странице', () => {
    const ids = [];
    for (const tab of TABS) {
        const src = read(`static/js/guests/views-${tab}.js`);
        const re = /<canvas id="([^"]+)"/g;
        let m;
        while ((m = re.exec(src)) !== null) ids.push(m[1]);
    }
    const dup = ids.filter((v, i) => ids.indexOf(v) !== i);
    assert.deepEqual(dup, [], `дублирующиеся id канвасов: ${dup.join(', ')}`);
});

// ---------------------------------------------------------------- баги, которые не переносим
test('в перенесённом коде нет захардкоженных 180 дней', () => {
    assert.ok(!/\/\s*180\b/.test(promo),
        'вернулся хардкод 180 дней вместо фактической длины диапазона');
    // Частоту и давность считает сервер по фактической длине диапазона;
    // клиентского пересчёта (источника прежнего бага) быть не должно.
    assert.ok(!/frequency_per_week\s*[:=]\s*[^,\n]*\/(?![*/])/.test(promo),
        'частота снова считается на клиенте');
});

test('сводка «Все акции» берётся с сервера, а не складывается на клиенте', () => {
    // Тип скидки — измерение позиции чека: один чек лежит в множествах двух
    // акций, поэтому складывать orders_count/orders по акциям нельзя.
    assert.ok(promo.includes("'__all__'"), 'нет служебного ведра сводки');
    assert.ok(!/orders_count\s*\+=/.test(promo), 'чеки точек снова складываются');
    assert.ok(!/\.orders\s*\+=/.test(promo), 'чеки гостя снова складываются');
    const analysis = read('routes/analysis.py');
    assert.ok(analysis.includes("ALL_BUCKET = '__all__'"),
        'сервер не объявляет сводное ведро');
    assert.ok(/for bucket in \(discount_name, ALL_BUCKET\)/.test(analysis),
        'сервер не наполняет сводное ведро');
});

test('псевдогость «Без карты» исключён из гостевых метрик', () => {
    assert.ok(promo.includes("NO_CARD = 'Без карты'"), 'нет константы');
    assert.ok(promo.includes('splitNoCard'), 'нет отделения продаж без карты');
});

test('«Акции»: период и точка — из полосы, своих полей нет', () => {
    assert.ok(promo.includes('G.state.period.start') && promo.includes('iiko_name'),
        'период или имя точки iiko берутся не из полосы');
    for (const gone of ['promoFrom', 'promoTo', 'promoBar', 'type="date"']) {
        assert.ok(!promo.includes(gone), 'у «Акций» снова своё поле: ' + gone);
    }
});

test('«Акции»: устаревший ответ iiko отбрасывается, выбор акции заблокирован на время запроса', () => {
    assert.ok(promo.includes('var gen = 0'), 'нет поколения запроса');
    assert.ok(promo.includes('my !== gen'), 'устаревший ответ не отбрасывается');
    assert.ok(promo.includes("busy ? ' disabled' : ''"), 'выбор акции не блокируется');
});

test('«Акции» считаются сразу (ответ Р5), но не дольше года; запрос — один, в load()', () => {
    const calls = (promo.match(/G\.post\('\/api\/discount-analyze'/g) || []).length;
    assert.equal(calls, 1, 'вызов discount-analyze должен быть ровно один (в load)');
    // Ни одного другого обращения к iiko: список акций приходит вместе с отчётом.
    assert.ok(!promo.includes('discount-names'),
        'вернулся отдельный запрос за списком акций — он лезет в iiko при открытии');
    assert.ok(promo.includes('var PROMO_AUTO_MAX_DAYS = 366'), 'нет потолка автоматического запроса');
    const entry = promo.slice(promo.lastIndexOf('--------- вход'));
    assert.ok(entry.includes('days(start) > PROMO_AUTO_MAX_DAYS') && entry.includes('load(start)'),
        'точка входа не считает сразу или не проверяет длину периода');
    assert.ok(entry.includes('sameScope(S.params, start)'), 'возврат на вкладку снова идёт в iiko');
});

// ---------------------------------------------------------------- сортировка таблиц (2026-12-23)
// static/js/guests/sort.js; правила и список таблиц — docs/guests.md, «Сортировка таблиц».
const sortJs = read('static/js/guests/sort.js');
const views = Object.fromEntries(TABS.map((t) => [t, read(`static/js/guests/views-${t}.js`)]));

test('сортировка: 25 таблиц размечены, матрица и срезы гостя — без неё', () => {
    const IDS = {
        summary: ['sumRegsByStore'], growth: ['growthRegs'],
        churn: ['churnBalance', 'churnLeavers', 'churnBars'], activity: ['actStatus', 'actFreqYtd'],
        cohorts: ['cohLifecycle', 'cohRetention', 'cohRevenue'], rfm: ['rfmGuests'],
        ltv: ['ltvSeries', 'ltvVenues'], promo: ['promoStores', 'promoGuests', 'promoDishes'],
        products: ['prodPairs'], venues: ['venuesDist'], never: ['neverFalsePositives'],
        guest: ['guestDishes', 'guestReceipts'],
    };
    let count = 0;
    for (const [tab, ids] of Object.entries(IDS)) {
        for (const id of ids) {
            assert.ok(views[tab].includes('data-sort-id="' + id + '"'), `нет сортировки: ${tab} / ${id}`);
            count++;
        }
    }
    // Три таблицы «Товаров» (top, first, repeat) и список гостей «Оттока» — id с режимом и группой.
    assert.ok(views.products.includes("var id = 'prod-' + mode;") &&
              views.products.includes("DEFAULT_COL = { top: 'revenue', first: 'guests', repeat: 'revenue' }"));
    assert.ok(views.churn.includes("return 'churnList-' + "));
    assert.equal(count + 3 + 1, 25);
    assert.equal((views.venues.match(/data-sort-id=/g) || []).length, 1, 'матрица миграций сортируется');
    assert.equal((views.guest.match(/data-sort-id=/g) || []).length, 2, '«Показатели по срезам» сортируются');
    // Длинные списки — режим data: сортирует вид или сервер, а не видимые строки.
    for (const [tab, id] of [['rfm', 'rfmGuests'], ['promo', 'promoGuests'], ['products', "' + id +"],
                             ['churn', "' + listId(list.group) +"]]) {
        const at = views[tab].indexOf('data-sort-id="' + id);
        assert.ok(at >= 0 && views[tab].slice(at, at + 160).includes('data-sort-mode="data"'),
            tab + ': длинный список — не режим data');
    }
});

test('сортировка: sort.js подключён после common.js и до видов, стили кнопок есть', () => {
    const at = (s) => html.indexOf(s);
    assert.ok(at('guests/sort.js') > at('guests/common.js') && at('guests/sort.js') < at('guests/charts.js') &&
              at('guests/sort.js') < at('views-summary.js'), 'sort.js не на своём месте');
    for (const rule of ['.gtable th .gsort', '.gtable th.num .gsort-ico', '.gsort.is-on', '.gtable.is-busy',
                        '.gmore']) {
        assert.ok(css.includes(rule), 'нет стиля ' + rule);
    }
    assert.ok(sortJs.includes("new Intl.Collator('ru', { numeric: true, sensitivity: 'base' })"),
        'алфавит не русский');
    assert.ok(!/[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}]/u.test(sortJs), 'эмодзи в sort.js');
});

test('сортировка: порядок сегментов RFM и колонки списка «Оттока» — те же, что на сервере', () => {
    const py = read('core/guest_analytics.py');
    const segPy = /RFM_SEGMENTS = \(([^)]*)\)/.exec(py)[1].match(/'(\w+)'/g).map((x) => x.slice(1, -1));
    const segJs = /var SEG_ORDER = \[([^\]]*)\]/.exec(views.rfm)[1].match(/'(\w+)'/g).map((x) => x.slice(1, -1));
    assert.deepEqual(segJs, segPy, 'порядок сегментов RFM разошёлся с core/guest_analytics.RFM_SEGMENTS');
    const dictPy = /CHURN_GUEST_SORTS = \{([^}]*)\}/.exec(py)[1];
    const sortsPy = Object.fromEntries([...dictPy.matchAll(/'(\w+)': '(\w+)'/g)].map((m) => [m[1], m[2]]));
    const block = /var LIST_SORT = \{([\s\S]*?)\n    \};/.exec(views.churn)[1];
    const sortsJs = [...block.matchAll(/(\w+): \['(\w+)', '(\w+)'/g)];
    assert.ok(sortsJs.length >= 12, 'не разобраны колонки LIST_SORT');
    for (const [, col, type, key] of sortsJs) {
        assert.equal(sortsPy[key], type, `колонка ${col}: ключ ${key} или тип ${type} не как на сервере`);
    }
});

console.log(`\n${passed} ok, ${failed} failed`);
process.exit(failed ? 1 : 0);
