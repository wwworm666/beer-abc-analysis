/**
 * Модуль аналитики
 * Загрузка и отображение данных план vs факт
 */

import { state } from '../core/state.js';
import { calculatePlan, getAnalytics, getEmployeeBreakdown, getCardDetails, getDashboardKpi } from '../core/api.js';
import { METRICS, METRIC_GROUPS, HEADLINE_METRIC_IDS } from '../core/config.js';
import { shiftPeriod } from '../core/period_model.js';
import {
    formatValue,
    formatMoney,
    formatNumber,
    formatPercent,
    calculatePercent,
    calculateDiff,
    getStatus,
    scorePercent,
    hasOptionalData
} from '../core/utils.js';

/**
 * Метрики, у которых карточка раскрывается (с 2026-09-04 — все карточки config.js).
 * Внутри — вкладки: «Сотрудники» и секции метрики с сервера (/api/dashboard-card-details).
 */
const EXPANDABLE_METRICS = [
    'revenue', 'checks', 'averageCheck', 'markupPercent',
    'draftShare', 'revenueDraft', 'markupDraft',
    'packagedShare', 'revenuePackaged', 'markupPackaged',
    'kitchenShare', 'revenueKitchen', 'markupKitchen',
    'profit', 'loyaltyWriteoffs', 'tapActivity',
    'cardChecksShare',
    'revenueStrong', 'strongShare', 'markupStrong',
    'kpi'
];

/**
 * Метрики с вкладкой «Сотрудники» — ключи строк /api/employee-metrics-breakdown.
 * У активности кранов сотрудников нет: её источник — краны, а не чеки.
 */
const EMPLOYEE_METRICS = [
    'revenue', 'checks', 'averageCheck',
    'draftShare', 'packagedShare', 'kitchenShare',
    'revenueDraft', 'revenuePackaged', 'revenueKitchen',
    'profit', 'markupPercent', 'markupDraft', 'markupPackaged', 'markupKitchen',
    'loyaltyWriteoffs',
    'cardChecksShare',
    'revenueStrong', 'strongShare', 'markupStrong'
];

/**
 * Метрики, которые складываются по сотрудникам: у них в разбивке есть строка
 * «Остальные (N)» и «Итого» = сумме строк = карточке. Остальные раскрываемые
 * метрики — отношения (средний чек, наценки, доли): их складывать нельзя, и
 * «Итого» у них — итог периода с карточки, а не среднее строк.
 */
const ADDITIVE_METRICS = [
    'revenue', 'checks', 'revenueDraft', 'revenuePackaged', 'revenueKitchen',
    'profit', 'loyaltyWriteoffs', 'revenueStrong'
];

/**
 * Вкладка, которая открывается первой. По умолчанию — «Сотрудники»; у доли
 * розлива — литры (просьба владельца: «топ сортов по проливам в литрах»), у
 * кранов — сами краны, у «Скидок» — виды скидок (владелец 2026-12-14: «внутри
 * разбивка: баллы, названия скидок»).
 */
const DEFAULT_TAB = {
    draftShare: 'draft_liters', tapActivity: 'taps', loyaltyWriteoffs: 'discount_types',
    kpi: 'kpi_metrics'
};

/**
 * Подписи карточки «KPI», когда процента нет (status ответа /api/dashboard-kpi).
 * Полный текст причины — в title подписи (message с сервера).
 */
const KPI_STATE_TEXT = {
    loading: 'KPI считается',
    no_targets: 'Цели не заданы',
    no_shifts: 'Нет закрытых смен',
    too_long: 'Период длиннее 3 мес.',
    error: 'Нет данных iiko'
};

/**
 * Светофор KPI (тот же, что core/dashboard_kpi.kpi_status): 100% и выше — цель
 * выполнена (зелёный), выше нуля — между минимумом и целью (жёлтый), 0% — на
 * минимуме и ниже (красный). Не getStatus: у плана жёлтый — только 90–99%.
 */
function kpiStatus(percent) {
    if (percent === null || percent === undefined) return 'neutral';
    if (percent >= 100) return 'success';
    if (percent > 0) return 'warning';
    return 'danger';
}

/** «3 показателя», «1 показатель», «5 показателей». */
function pluralKpi(n) {
    const last = n % 10;
    if (n % 100 > 10 && n % 100 < 20) return 'показателей';
    if (last === 1) return 'показатель';
    if (last >= 2 && last <= 4) return 'показателя';
    return 'показателей';
}

/** Формула вкладки «Сотрудники» — в свёрнутом «Как считается», как у серверных секций. */
const EMPLOYEE_FORMULA = 'Строки чеков разложены по полю «Авторизовал» (кто пробил чек); '
    + 'у складываемых метрик сумма строк равна карточке, у отношений «Итого» — итог периода';

/** Сколько сотрудников показывать строками; остальные сворачиваются в одну строку. */
const BREAKDOWN_TOP = 5;

/** Имя сотрудника приходит из iiko — экранируем перед вставкой в разметку. */
function escapeHtml(text) {
    return String(text).replace(/[&<>"']/g, (ch) => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    }[ch]));
}

/**
 * Каретка раскрытия для мобильных карточек и строк — внутри подписи метрики,
 * чтобы не ломать раскладку «подпись слева, точка статуса справа». Пустая
 * строка у метрик без разбивки.
 */
function mobileCaret(metric) {
    return EXPANDABLE_METRICS.includes(metric.id)
        ? `<span class="m-caret" aria-hidden="true">${CHEVRON_SVG}</span>` : '';
}

/** Шеврон для строк-аккордеонов и заголовков групп. */
const CHEVRON_SVG = '<svg class="chevron" width="12" height="12" viewBox="0 0 24 24" fill="none"'
    + ' stroke="currentColor" stroke-width="2.5" stroke-linecap="round">'
    + '<polyline points="6 9 12 15 18 9"/></svg>';

/** Ширина шкалы: план перевыполнен — шкала всё равно полная. */
function barWidth(percent) {
    return Math.max(0, Math.min(percent, 100));
}

/**
 * Слово «план»/«бюджет» для подписей карточки: у бюджетной метрики (config.js
 * `budget: true`) план — потолок. gen = родительный падеж («97% плана»).
 */
function planWord(metric, gen = false) {
    if (metric.budget) return gen ? 'бюджета' : 'бюджет';
    return gen ? 'плана' : 'план';
}

/**
 * Атрибут title с подсказкой-формулой метрики (config.js, поле hint):
 * ' title="..."' или пустая строка, если подсказки нет. Двойные кавычки
 * экранируются, чтобы текст не разорвал атрибут.
 */
function hintAttr(metric) {
    if (typeof metric.hint !== 'string' || metric.hint === '') return '';
    return ` title="${metric.hint.replace(/"/g, '&quot;')}"`;
}

class Analytics {
    constructor() {
        this.metricsGrid = document.getElementById('metrics-grid');
        // this.statsBar = document.getElementById('stats-bar'); // Удалено: stats-bar заменён на completion-badge
        this.noPlanState = document.getElementById('no-plan-state');
        this.loadingState = document.getElementById('loading-state');

        this.initialized = false;
        this.employeeData = null;  // Кэш данных по сотрудникам (текущий бар + период)
        this.employeeTotal = null; // Итог периода из того же ответа — числа карточки
        this.kpiData = undefined;  // Ответ /api/dashboard-kpi: undefined — грузится, null — ошибка
        this.cardDetails = {};     // {metricId: секции метрики} для текущего бара + периода
        this.lazySections = {};    // {sectionId: секция} — литры, краны, виды скидок: грузятся по клику на вкладку
        this._lazyInflight = {};   // {sectionId: промис} — ленивые секции, за которыми уже пошёл запрос
        this._detailsInflight = {}; // {metricId: промис} — секции метрики, за которыми уже пошёл запрос
        this.activeTab = {};       // {metricId: id вкладки} — выбор живёт на время сессии
        this.expandedCard = null;  // Текущая раскрытая карточка
        this.breakdownEl = null;   // Её раскрытие: панель под рядом или блок внутри карточки
        this.isProcessing = false; // Флаг для предотвращения множественных кликов
        this._inflightKey = null;     // Ключ выполняющегося запроса (дедупликация)
        this._inflightPromise = null; // Промис выполняющегося запроса
        this._requestSeq = 0;         // Счётчик запросов (отсечение устаревших ответов)
    }

    /**
     * Инициализация модуля
     */
    init() {
        if (this.initialized) return;

        this.setupEventListeners();
        this.initialized = true;

        // Начальную загрузку инициирует main.js loadInitialData() строго после
        // analytics.init(). Здесь НЕ вызываем loadAnalytics() повторно — иначе на
        // старте уходит два идентичных /api/dashboard-analytics, которые попадают
        // на оба воркера gunicorn одновременно и оба берут один и тот же OLAP
        // (стампед, блокировка всего пула на ~17с). См. docs/lessons.md.
    }

    /**
     * Настроить обработчики событий
     */
    setupEventListeners() {
        // Подписка на изменения состояния
        state.subscribe((event, data) => {
            if (event === 'venueChanged' || event === 'periodChanged') {
                this.loadAnalytics();
            }
        });
    }

    /**
     * Загрузить данные аналитики
     */
    async loadAnalytics() {
        if (!state.currentVenue || !state.currentPeriod) {
            console.log('[Analytics] Пропуск загрузки - нет venue или period');
            return;
        }

        // Дедупликация запросов: если идентичный запрос (бар+период) уже выполняется,
        // переиспользуем его промис, а не шлём ещё один. Защищает от двойного триггера
        // на старте и от подписки venueChanged/periodChanged, срабатывающей одновременно.
        const inflightKey = `${state.currentVenue}|${state.currentPeriod.start}|${state.currentPeriod.end}`;
        if (this._inflightKey === inflightKey && this._inflightPromise) {
            console.log('[Analytics] Запрос уже выполняется, переиспользую промис:', inflightKey);
            return this._inflightPromise;
        }

        this._inflightKey = inflightKey;
        this._inflightPromise = this._loadAnalyticsImpl();
        try {
            return await this._inflightPromise;
        } finally {
            if (this._inflightKey === inflightKey) {
                this._inflightKey = null;
                this._inflightPromise = null;
            }
        }
    }

    async _loadAnalyticsImpl() {
        this.resetEmployeeData();  // Сбрасываем кэш сотрудников при смене бара/периода
        console.log('[Analytics] loadAnalytics вызван. state.currentPeriod:', state.currentPeriod);

        // Номер запроса: ответ более раннего запроса, пришедший позже, игнорируется.
        // Без этого листание стрелками рисует на экране период, который уже не выбран
        // (быстрый ответ из кэша обгоняет медленный холодный OLAP).
        const seq = ++this._requestSeq;
        const isStale = () => seq !== this._requestSeq;

        this.showLoading();

        try {
            // Используем новый endpoint для расчёта плана на произвольный период
            // Он берёт месячные планы и пропорционально делит на выбранный период
            const startDate = state.currentPeriod.start;
            const endDate = state.currentPeriod.end;

            console.log('[Analytics] Загрузка данных для периода:', startDate, '-', endDate);

            // Загружаем план и факт параллельно, но обрабатываем ошибки отдельно
            const [planResult, actualResult] = await Promise.allSettled([
                calculatePlan(state.currentVenue, startDate, endDate),
                getAnalytics(
                    state.currentVenue,
                    startDate,
                    endDate
                )
            ]);

            // Пока ждали ответ, пользователь пролистал дальше — рисовать нельзя.
            if (isStale()) {
                console.log('[Analytics] Ответ устарел, период уже другой — пропускаем');
                return;
            }

            // Извлекаем план (может быть null если не найден)
            const plan = planResult.status === 'fulfilled' ? planResult.value : null;

            // Проверяем что факт загрузился успешно
            if (actualResult.status === 'rejected') {
                throw new Error('Не удалось загрузить фактические данные: ' + actualResult.reason);
            }

            const actual = actualResult.value;

            // DEBUG: Логируем полученные данные
            console.log('[Analytics] План загружен:', plan);
            console.log('[Analytics] Факт загружен:', actual);

            state.setPlan(plan);
            state.setActual(actual);

            // Отображаем данные
            // Всегда показываем факт, план опционален
            this.displayComparison(plan, actual);

            // Отправляем событие для модуля метрик выручки
            document.dispatchEvent(new CustomEvent('dashboard:dataLoaded', {
                detail: {
                    bar: state.currentVenue,
                    dateFrom: state.currentPeriod.start,
                    dateTo: state.currentPeriod.end
                }
            }));

            // Предыдущий период — вторым запросом, НЕ дожидаясь его: вторые шкалы
            // («ПР. ПЕРИОД») дорисуются в уже показанные карточки.
            this.loadPreviousPeriod(seq, isStale);

            // KPI — своим запросом (смены и цели), тоже не дожидаясь: карточка «KPI»
            // показывает «KPI считается», остальные карточки его не ждут.
            this.loadKpi(seq, isStale);

        } catch (error) {
            console.error('Ошибка загрузки аналитики:', error);
            // Ошибку устаревшего запроса пользователю не показываем: он уже смотрит
            // другой период, и всплывающая ошибка относилась бы не к нему.
            if (!isStale()) {
                state.addMessage('error', 'Не удалось загрузить данные аналитики');
                this.hideLoading();
            }
        }
    }

    /**
     * Свести план и факт в плоский список показателей для отрисовки.
     * Один расчёт на оба экрана (десктоп и мобильный), чтобы цифры не разъезжались.
     */
    buildStats(plan, actual, kpi = undefined) {
        return METRICS.map(metric => {
            // KPI — своя загрузка и свой светофор (buildKpiStat)
            if (metric.separate) return this.buildKpiStat(metric, kpi);
            let planValue = plan ? plan[metric.planKey] : null;
            const actualValue = actual ? actual[metric.actualKey] : null;

            // Для активности кранов план всегда 100% (если не задан вручную)
            if (metric.id === 'tapActivity' && !planValue) {
                planValue = 100;
            }

            const hasPlan = planValue !== null && planValue !== undefined && planValue !== 0;
            const percent = hasPlan ? calculatePercent(actualValue, planValue) : 0;
            const diff = hasPlan ? calculateDiff(actualValue, planValue) : 0;
            // Бюджетная метрика: план — потолок. score — процент «в сторону
            // хорошего» для светофора и средних, good — знак отклонения
            // «хорошо/плохо» (перерасход бюджета — плохо, недобор плана — плохо).
            const budget = metric.budget === true;

            return {
                metric,
                planValue: hasPlan ? planValue : null,
                actualValue,
                percent,
                score: hasPlan ? scorePercent(percent, budget) : 0,
                diff,
                good: budget ? diff <= 0 : diff >= 0,
                hasPlan,
                budget,
                status: hasPlan ? getStatus(percent, budget) : 'neutral'
            };
        });
    }

    /**
     * Показатель карточки «KPI» из ответа /api/dashboard-kpi. «План» — 100% (все KPI на
     * цели), процент шкалы = сам KPI; светофор — kpiStatus. kpi: undefined — ответ ещё
     * идёт, null — запрос упал, иначе ответ (status ok | no_targets | no_shifts | too_long).
     */
    buildKpiStat(metric, kpi) {
        const ok = !!kpi && kpi.status === 'ok' && typeof kpi.percent === 'number';
        const percent = ok ? kpi.percent : 0;
        let state = 'loading';
        if (kpi === null) state = 'error';
        else if (kpi) state = kpi.status;
        return {
            metric,
            kpi: kpi || null,
            kpiState: state,
            planValue: ok ? 100 : null,
            actualValue: ok ? percent : null,
            percent,
            score: percent,
            diff: ok ? percent - 100 : 0,
            good: ok ? percent >= 100 : true,
            hasPlan: ok,
            budget: false,
            status: ok ? kpiStatus(percent) : 'neutral'
        };
    }

    /**
     * Показатели без скрытых карточек: карточки необязательного направления (config.js,
     * поле optional — крепкий алкоголь) остаются, только если у какой-то из них есть
     * план или ненулевой факт (utils.js hasOptionalData), — все вместе или ни одной.
     * У скрытых карточек плана нет, поэтому средний процент и счётчики «в плане /
     * отстают» от скрытия не меняются.
     */
    visibleStats(stats) {
        const optional = new Set(stats.map(s => s.metric.optional).filter(Boolean));
        const hidden = new Set([...optional]
            .filter(id => !hasOptionalData(stats.filter(s => s.metric.optional === id))));
        return stats.filter(s => !(s.metric.optional && hidden.has(s.metric.optional)));
    }

    /**
     * Отобразить сравнение план vs факт.
     * Рисует обе версии разметки; какую показать, решает CSS по ширине экрана
     * (.mv-desktop / .mv-mobile) — так же, как сделано на странице графика смен.
     */
    displayComparison(plan, actual) {
        this.hideLoading();
        this.hideNoPlan();
        this.showMetricsGrid();

        // Карточки необязательного направления без плана и факта (крепкий алкоголь на
        // баре, где его нет) не рисуются ни на десктопе, ни на телефоне — см. visibleStats.
        const stats = this.visibleStats(this.buildStats(plan, actual, this.kpiData));
        this.currentStats = stats;

        this.metricsGrid.innerHTML = '';
        // Старые карточки удалены из DOM: раскрытой карточки больше нет.
        this.expandedCard = null;
        this.breakdownEl = null;
        this.metricsGrid.appendChild(this.renderDesktop(stats));
        this.metricsGrid.appendChild(this.renderMobile(stats));

        // Среднее и «выполнено» — по score, чтобы перерасход бюджета скидок
        // не поднимал общий процент. KPI (separate) — не план выручки: в среднее не входит.
        const withPlan = stats.filter(s => s.hasPlan && !s.metric.separate);
        const avgPercent = withPlan.length
            ? withPlan.reduce((sum, s) => sum + s.score, 0) / withPlan.length
            : 0;
        this.updateStats(stats.length, withPlan.filter(s => s.score >= 100).length, avgPercent);
    }

    // ============================================================
    // ДЕСКТОП: группы + карточки с двумя шкалами
    // ============================================================

    /**
     * Десктоп: метрики разбиты на группы, у каждой — разделитель с названием.
     * Плашек-заголовков и точек-индикаторов больше нет: статус несёт цветной
     * процент выполнения (макет 3b).
     */
    renderDesktop(stats) {
        const root = document.createElement('div');
        root.className = 'mv-desktop';
        // Колонок — по самой длинной группе страницы, одно число на все ряды: 4, а на
        // баре с крепким алкоголем 5 (его карточки — пятые в рядах «Выручка»,
        // «Структура», «Наценка»). Карточки страницы одной ширины, колонка читается
        // сверху вниз, у коротких рядов («Чек и прибыль», «Лояльность и KPI») пустые ячейки
        // справа. Сетку строит cards.css по data-cols; он знает 4 и 5 колонок.
        const sizes = METRIC_GROUPS.map(g => stats.filter(s => s.metric.group === g.id).length);
        root.dataset.cols = String(Math.max(4, ...sizes));

        METRIC_GROUPS.forEach(group => {
            const groupStats = stats.filter(s => s.metric.group === group.id);
            if (groupStats.length === 0) return;

            const section = document.createElement('section');
            section.className = 'metric-group';
            // Заголовок группы — только название и линия (макет 7a).
            // Легенда шкал стоит один раз на страницу, в строке вкладок.
            section.innerHTML = `
                <div class="mg-separator">
                    <span class="mg-title">${group.name.toUpperCase()}</span>
                    <span class="mg-line"></span>
                </div>
            `;

            const grid = document.createElement('div');
            grid.className = 'metrics-grid-row';
            groupStats.forEach(s => grid.appendChild(
                s.metric.separate ? this.createKpiCard(s) : this.createMetricCard(s)));

            section.appendChild(grid);
            root.appendChild(section);
        });

        return root;
    }

    /**
     * Карточка метрики: название, значение, шкала «СЕЙЧАС» и шкала «ПР. ПЕРИОД»
     * одной длины (сравнение читается без чисел), внизу отклонение и план.
     *
     * Шкала предыдущего периода добавляется позже, когда догрузятся его данные
     * (см. applyPreviousPeriod) — сначала показываем текущий период, не дожидаясь
     * второго OLAP-запроса.
     */
    createMetricCard(stat) {
        const { metric, planValue, actualValue, percent, diff, good, status, hasPlan } = stat;

        const card = document.createElement('div');
        card.className = 'metric-card';
        card.setAttribute('data-metric-id', metric.id);

        const formattedActual = formatValue(actualValue, metric.format);
        // Каретка раскрытия — в строке заголовка, справа (макет 7a). Раньше она
        // висела абсолютом и налезала на подвал карточки. С 2026-09-05 это
        // шеврон в кружке: маленькую стрелку в углу владелец не замечал.
        const caret = EXPANDABLE_METRICS.includes(metric.id)
            ? `<span class="mc-caret" aria-hidden="true">${CHEVRON_SVG}</span>` : '';

        if (!hasPlan) {
            card.innerHTML = `
                <div class="mc-head">
                    <span class="metric-name"${hintAttr(metric)}>${metric.name.toUpperCase()}</span>
                    ${caret}
                </div>
                <div class="metric-value">${formattedActual}</div>
                <div class="mc-footer">
                    <span class="mc-noplan">План не задан</span>
                </div>
            `;
        } else {
            const formattedDiff = formatValue(Math.abs(diff), metric.format);
            // Процент выполнения окрашен по статусу плана, отклонение — по смыслу
            // знака (макет 7a): у обычной метрики плюс зелёный, минус красный;
            // у бюджетной наоборот — перерасход красный, экономия зелёная.
            const barTitle = metric.budget
                ? 'Использование бюджета за выбранный период'
                : 'Выполнение плана за выбранный период';
            card.innerHTML = `
                <div class="mc-head">
                    <span class="metric-name"${hintAttr(metric)}>${metric.name.toUpperCase()}</span>
                    ${caret}
                </div>
                <div class="metric-value">${formattedActual}</div>
                <div class="mc-bars">
                    <div class="mc-bar-row" title="${barTitle}">
                        <span class="mc-track"><span class="mc-fill" style="width:${barWidth(percent)}%"></span></span>
                        <span class="mc-pct ${status}">${percent.toFixed(0)}%</span>
                    </div>
                </div>
                <div class="mc-footer">
                    <span class="mc-delta ${good ? 'positive' : 'negative'}">${diff >= 0 ? '+' : '−'}${formattedDiff}</span>
                    <span class="mc-plan">${planWord(metric)} <span class="mc-plan-value">${this.formatPlanShort(planValue, metric.format)}</span></span>
                </div>
            `;
        }

        this.attachCardBehaviour(card, metric);
        return card;
    }

    /**
     * Карточка «KPI» (2026-12-14): процент выполнения KPI-целей месяца крупно, шкала
     * до 100% (дальше — полная, как у плана), подпись «N показателей · цель 100%».
     * Число приходит после остальных карточек (loadKpi): тело карточки
     * перерисовывается на месте (fillKpiCard), сама карточка и её раскрытие остаются.
     */
    createKpiCard(stat) {
        const { metric } = stat;
        const card = document.createElement('div');
        card.className = 'metric-card metric-card-kpi';
        card.setAttribute('data-metric-id', metric.id);
        card.innerHTML = `
            <div class="mc-head">
                <span class="metric-name"${hintAttr(metric)}>${metric.name.toUpperCase()}</span>
                <span class="mc-caret" aria-hidden="true">${CHEVRON_SVG}</span>
            </div>
            <div class="mc-kpi-body"></div>
        `;
        this.fillKpiCard(card, stat);
        this.attachCardBehaviour(card, metric);
        return card;
    }

    /** Подпись карточки KPI без процента и её полный текст для title. */
    kpiStateText(stat) {
        const short = KPI_STATE_TEXT[stat.kpiState] || 'KPI не посчитан';
        const full = (stat.kpi && stat.kpi.message) || short;
        return { short, full };
    }

    /** Тело карточки KPI: значение, шкала, подвал — или состояние без процента. */
    fillKpiCard(card, stat) {
        const body = card.querySelector('.mc-kpi-body');
        if (!body) return;
        if (!stat.hasPlan) {
            const { short, full } = this.kpiStateText(stat);
            body.innerHTML = `
                <div class="metric-value${stat.kpiState === 'loading' ? ' mc-kpi-pending' : ''}">—</div>
                <div class="mc-footer">
                    <span class="mc-noplan" title="${escapeHtml(full)}">${escapeHtml(short)}</span>
                </div>
            `;
            return;
        }
        const n = stat.kpi.kpi_count || 0;
        body.innerHTML = `
            <div class="metric-value">${formatPercent(stat.percent)}</div>
            <div class="mc-bars">
                <div class="mc-bar-row" title="Выполнение KPI-целей: 100% — все показатели на цели, потолок 200%">
                    <span class="mc-track"><span class="mc-fill" style="width:${barWidth(stat.percent)}%"></span></span>
                    <span class="mc-pct ${stat.status}">${stat.percent.toFixed(0)}%</span>
                </div>
            </div>
            <div class="mc-footer">
                <span class="mc-kpi-count">${n} ${pluralKpi(n)}</span>
                <span class="mc-plan">цель <span class="mc-plan-value">100%</span></span>
            </div>
        `;
    }

    /**
     * Догрузить KPI бара за период (/api/dashboard-kpi) и дорисовать карточку на месте.
     * Запрос идёт после остальных карточек и их не держит. Ответ принимается, только
     * если бар и период не сменились; ошибка — карточка «Нет данных iiko», без
     * всплывающего сообщения (остальной экран рабочий).
     */
    async loadKpi(seq, isStale) {
        const period = state.currentPeriod;
        if (!period || !METRICS.some(m => m.separate)) return;
        const requestKey = this.employeeDataKey();
        let data = null;
        try {
            data = await getDashboardKpi(state.currentVenue, period.start, period.end);
        } catch (error) {
            console.warn('[Analytics] KPI не загружен:', error);
            data = null;
        }
        if (isStale() || this.employeeDataKey() !== requestKey) return;
        this.kpiData = data;
        this.applyKpi(data);
    }

    /** Перерисовать карточку KPI (десктоп и строка на телефоне) и заголовок её группы. */
    applyKpi(data) {
        const metric = METRICS.find(m => m.separate);
        if (!metric || !this.metricsGrid) return;
        const stat = this.buildKpiStat(metric, data);
        if (Array.isArray(this.currentStats)) {
            const index = this.currentStats.findIndex(s => s.metric.id === metric.id);
            if (index >= 0) this.currentStats[index] = stat;
        }
        const card = this.metricsGrid.querySelector(`.mv-desktop [data-metric-id="${metric.id}"]`);
        if (card) this.fillKpiCard(card, stat);
        const row = this.metricsGrid.querySelector(`.mv-mobile [data-metric-id="${metric.id}"]`);
        if (row) this.fillKpiMobileRow(row, stat);
        // Заголовок мобильной группы пересчитывается из тех же строк, что при отрисовке:
        // в ряду «Лояльность и KPI» процент KPI его не меняет (groupHeadSummary).
        const groupPct = this.metricsGrid.querySelector(`.mv-mobile [data-group-id="${metric.group}"] .m-group-pct`);
        if (groupPct && Array.isArray(this.currentStats)) {
            const head = this.groupHeadSummary(this.currentStats.filter(s =>
                s.metric.group === metric.group && !HEADLINE_METRIC_IDS.includes(s.metric.id)));
            groupPct.className = `m-group-pct ${head.status}`;
            groupPct.textContent = head.text;
        }
    }

    /**
     * Клик по карточке раскрывает её. Общий для десктопной карточки и мобильных
     * элементов (m-hero, m-compact, m-row): до 2026-09-04 мобильные рисовались без
     * обработчика, и карточки на телефоне не раскрывались. Краны до 2026-09-04
     * уводили на /taps; теперь они раскрываются, как остальные, а переход на
     * страницу кранов — ссылка внутри секции «Краны».
     */
    attachCardBehaviour(card, metric) {
        if (EXPANDABLE_METRICS.includes(metric.id)) {
            card.classList.add('expandable');
            card.addEventListener('click', (e) => {
                e.stopPropagation();
                this.handleCardClick(card, metric);
            });
        }
    }

    // ============================================================
    // ПРЕДЫДУЩИЙ ПЕРИОД (вторая шкала)
    // ============================================================

    /**
     * Догрузить предыдущий период того же размера и дорисовать вторые шкалы.
     *
     * Отдельным запросом ПОСЛЕ отрисовки текущего периода: пользователь видит
     * цифры сразу, а сравнение доезжает через секунду. Если данных нет или запрос
     * упал — вторая шкала просто не появляется, экран остаётся рабочим.
     */
    async loadPreviousPeriod(seq, isStale) {
        const period = state.currentPeriod;
        if (!period) return;

        const prev = shiftPeriod(period, -1);

        try {
            const [planResult, actualResult] = await Promise.allSettled([
                calculatePlan(state.currentVenue, prev.start, prev.end),
                getAnalytics(state.currentVenue, prev.start, prev.end)
            ]);

            if (isStale()) return;
            if (actualResult.status !== 'fulfilled' || !actualResult.value) return;

            const prevStats = this.buildStats(
                planResult.status === 'fulfilled' ? planResult.value : null,
                actualResult.value
            );
            this.applyPreviousPeriod(prevStats, prev);
        } catch (error) {
            console.warn('[Analytics] Предыдущий период не загружен:', error);
        }
    }

    /** Дорисовать шкалу предыдущего периода в уже отрисованные карточки и строки. */
    applyPreviousPeriod(prevStats, prevPeriod) {
        const title = `Предыдущий период: ${prevPeriod.label}`;

        prevStats.forEach(prevStat => {
            if (!prevStat.hasPlan) return;

            const id = prevStat.metric.id;
            const pct = prevStat.percent;

            // Десктоп: вторая шкала внутри карточки
            const bars = this.metricsGrid.querySelector(`.mv-desktop [data-metric-id="${id}"] .mc-bars`);
            if (bars && !bars.querySelector('.mc-bar-row-prev')) {
                const row = document.createElement('div');
                row.className = 'mc-bar-row mc-bar-row-prev';
                row.title = title;
                row.innerHTML = `
                    <span class="mc-track"><span class="mc-fill mc-fill-prev" style="width:${barWidth(pct)}%"></span></span>
                    <span class="mc-pct mc-pct-prev">${pct.toFixed(0)}%</span>
                `;
                bars.appendChild(row);

                // Легенда — одна на страницу (в строке вкладок). Показываем её,
                // когда вторая шкала реально появилась: без серых шкал подпись
                // «было» вводила бы в заблуждение.
                document.getElementById('tabs-legend')?.classList.remove('hidden');
            }

            // Мобильный: маленькая приписка «было N%» в строке метрики
            const mobilePrev = this.metricsGrid.querySelector(`.mv-mobile [data-metric-id="${id}"] .m-prev`);
            if (mobilePrev) {
                mobilePrev.textContent = `было ${pct.toFixed(0)}%`;
                mobilePrev.title = title;
                mobilePrev.classList.remove('hidden');
            }
        });
    }

    // ============================================================
    // МОБИЛЬНЫЙ: сводка, главное, аккордеон по направлениям
    // ============================================================

    /**
     * Мобильный экран (макет 1a): сверху один ответ на вопрос «как идёт период»,
     * ниже три главные метрики крупно, остальные свёрнуты в группы (карточки необязательного направления — только при данных, visibleStats).
     */
    renderMobile(stats) {
        const root = document.createElement('div');
        root.className = 'mv-mobile';

        root.appendChild(this.renderMobileSummary(stats));

        // «Главное» — метрики из HEADLINE_METRIC_IDS в порядке этого списка.
        const headline = HEADLINE_METRIC_IDS
            .map(id => stats.find(s => s.metric.id === id))
            .filter(Boolean);

        if (headline.length) {
            root.appendChild(this.sectionLabel('Главное'));
            root.appendChild(this.renderMobileHero(headline[0]));
            if (headline.length > 1) {
                const duo = document.createElement('div');
                duo.className = 'm-duo';
                headline.slice(1).forEach(s => duo.appendChild(this.renderMobileCompact(s)));
                root.appendChild(duo);
            }
        }

        // Аккордеоны — те же группы, но БЕЗ метрик из «Главного», иначе они
        // показывались бы дважды на одном экране.
        const rest = stats.filter(s => !HEADLINE_METRIC_IDS.includes(s.metric.id));
        const hasGroups = METRIC_GROUPS.some(g => rest.some(s => s.metric.group === g.id));
        if (hasGroups) root.appendChild(this.sectionLabel('Показатели'));

        METRIC_GROUPS.forEach(group => {
            const groupStats = rest.filter(s => s.metric.group === group.id);
            if (groupStats.length) root.appendChild(this.renderMobileGroup(group, groupStats));
        });

        return root;
    }

    sectionLabel(text) {
        const el = document.createElement('span');
        el.className = 'm-section-label';
        el.textContent = text.toUpperCase();
        return el;
    }

    /** Слово периода для подписи сводки: «за неделю», «за месяц», ... */
    periodWord() {
        const g = state.currentPeriod?.granularity;
        if (g === 'day') return 'за день';
        if (g === 'week') return 'за неделю';
        if (g === 'month') return 'за месяц';
        if (g === 'year') return 'за год';
        return 'за период';
    }

    /**
     * Карточка «ВЫПОЛНЕНИЕ ПЛАНА»: средний процент по метрикам с планом плюс
     * раскладка светофора — сколько метрик отстаёт, сколько близко, сколько в плане.
     * Порог «близко» — 90% (config.js THRESHOLDS).
     */
    renderMobileSummary(stats) {
        const withPlan = stats.filter(s => s.hasPlan && !s.metric.separate);
        const avg = withPlan.length
            ? withPlan.reduce((sum, s) => sum + s.score, 0) / withPlan.length
            : 0;

        const counts = { danger: 0, warning: 0, success: 0 };
        withPlan.forEach(s => { counts[s.status] = (counts[s.status] || 0) + 1; });

        const period = state.currentPeriod;
        const dates = period ? `${this.shortDate(period.start)} — ${this.shortDate(period.end)}` : '';

        const el = document.createElement('div');
        el.className = 'm-summary';
        el.innerHTML = `
            <div class="m-summary-top">
                <span class="m-summary-label">Выполнение плана</span>
                <span class="m-summary-dates">${dates}</span>
            </div>
            <div class="m-summary-value">
                <span class="m-summary-pct">${avg.toFixed(1)}%</span>
                <span class="m-summary-word">${this.periodWord()}</span>
            </div>
            <div class="m-track"><span class="m-fill" style="width:${barWidth(avg)}%"></span></div>
            <div class="m-legend">
                <span class="m-legend-item"><span class="m-dot danger"></span>${counts.danger} отстают</span>
                <span class="m-legend-item"><span class="m-dot warning"></span>${counts.warning} близко</span>
                <span class="m-legend-item"><span class="m-dot success"></span>${counts.success} в плане</span>
            </div>
        `;
        return el;
    }

    /** 'YYYY-MM-DD' -> 'DD.MM' для компактных мобильных подписей. */
    shortDate(iso) {
        if (!iso) return '';
        const [, m, d] = iso.split('-');
        return `${d}.${m}`;
    }

    /** Крупная карточка главной метрики (выручка). */
    renderMobileHero(stat) {
        const { metric, planValue, actualValue, percent, diff, status, hasPlan } = stat;

        const el = document.createElement('div');
        el.className = 'm-hero';
        el.setAttribute('data-metric-id', metric.id);
        el.innerHTML = `
            <div class="m-card-top">
                <span class="m-card-label"${hintAttr(metric)}>${metric.name.toUpperCase()}${mobileCaret(metric)}</span>
                <span class="m-dot ${status}"></span>
            </div>
            <div class="m-hero-row">
                <span class="m-hero-value">${formatValue(actualValue, metric.format)}</span>
                ${hasPlan
                    ? `<span class="m-delta">${diff >= 0 ? '+' : '−'}${formatValue(Math.abs(diff), metric.format)}</span>`
                    : ''}
            </div>
            ${hasPlan ? `
                <div class="m-track"><span class="m-fill" style="width:${barWidth(percent)}%"></span></div>
                <div class="m-card-foot">
                    <span class="m-pct">${percent.toFixed(0)}% ${planWord(metric, true)}</span>
                    <span class="m-prev hidden"></span>
                    <span class="m-plan">${planWord(metric)} ${this.formatPlanShort(planValue, metric.format)}</span>
                </div>
            ` : '<div class="m-card-foot"><span class="m-plan">План не задан</span></div>'}
        `;
        this.attachCardBehaviour(el, metric);
        return el;
    }

    /** Компактная карточка главной метрики (чеки, средний чек) — в паре. */
    renderMobileCompact(stat) {
        const { metric, planValue, actualValue, percent, status, hasPlan } = stat;

        const el = document.createElement('div');
        el.className = 'm-compact';
        el.setAttribute('data-metric-id', metric.id);
        el.innerHTML = `
            <div class="m-card-top">
                <span class="m-card-label"${hintAttr(metric)}>${metric.name.toUpperCase()}${mobileCaret(metric)}</span>
                <span class="m-dot ${status}"></span>
            </div>
            <div class="m-compact-value">${formatValue(actualValue, metric.format)}</div>
            ${hasPlan ? `
                <div class="m-track"><span class="m-fill" style="width:${barWidth(percent)}%"></span></div>
                <div class="m-card-foot">
                    <span class="m-pct">${percent.toFixed(0)}%</span>
                    <span class="m-plan">из ${this.formatPlanShort(planValue, metric.format)}</span>
                </div>
            ` : '<div class="m-card-foot"><span class="m-plan">План не задан</span></div>'}
        `;
        this.attachCardBehaviour(el, metric);
        return el;
    }

    /**
     * Процент в заголовке мобильной группы: средний % плана её метрик и цвет по порогу
     * плана. Карточка со своим числом и светофором (separate, «KPI») в него не входит,
     * если в группе есть метрики с планом: с 2026-12-14 KPI стоит в ряду «Лояльность и
     * KPI» рядом с «Долей чеков с картой», и заголовок — про план, как у остальных групп.
     * Группа только из таких карточек показывает их процент их светофором (kpiStatus).
     * Нет ни одной метрики с числом — прочерк.
     */
    groupHeadSummary(groupStats) {
        const planned = groupStats.filter(s => !s.metric.separate);
        const own = planned.length === 0;
        const withPlan = (own ? groupStats : planned).filter(s => s.hasPlan);
        if (!withPlan.length) return { text: '—', status: 'neutral' };
        const avg = withPlan.reduce((sum, s) => sum + s.score, 0) / withPlan.length;
        return { text: `${avg.toFixed(0)}%`, status: own ? kpiStatus(avg) : getStatus(avg) };
    }

    /**
     * Свёрнутая группа: строка с названием, числом метрик и общим процентом.
     * Общий процент группы — среднее по метрикам группы, у которых есть план
     * (groupHeadSummary: KPI в него не входит).
     */
    renderMobileGroup(group, groupStats) {
        const summary = this.groupHeadSummary(groupStats);

        const el = document.createElement('div');
        el.className = 'm-group';
        el.setAttribute('data-group-id', group.id);

        const head = document.createElement('button');
        head.type = 'button';
        head.className = 'm-group-head';
        head.setAttribute('aria-expanded', 'false');
        head.innerHTML = `
            <span class="m-group-name">${group.name.toUpperCase()}</span>
            <span class="m-group-count">${groupStats.length} ${this.pluralMetrics(groupStats.length)}</span>
            <span class="m-group-pct ${summary.status}">${summary.text}</span>
            ${CHEVRON_SVG}
        `;

        const body = document.createElement('div');
        body.className = 'm-group-body hidden';
        groupStats.forEach(s => body.appendChild(this.renderMobileRow(s)));

        head.addEventListener('click', () => {
            const open = el.classList.toggle('open');
            body.classList.toggle('hidden', !open);
            head.setAttribute('aria-expanded', open ? 'true' : 'false');
        });

        el.appendChild(head);
        el.appendChild(body);
        return el;
    }

    /** Склонение слова «метрика» по числу. */
    pluralMetrics(n) {
        const last = n % 10;
        if (n % 100 > 10 && n % 100 < 20) return 'метрик';
        if (last === 1) return 'метрика';
        if (last >= 2 && last <= 4) return 'метрики';
        return 'метрик';
    }

    /** Строка метрики внутри раскрытой мобильной группы. */
    renderMobileRow(stat) {
        if (stat.metric.separate) return this.renderKpiMobileRow(stat);
        const { metric, planValue, actualValue, percent, status, hasPlan } = stat;

        const el = document.createElement('div');
        el.className = 'm-row';
        el.setAttribute('data-metric-id', metric.id);
        el.innerHTML = `
            <div class="m-row-top">
                <span class="m-row-name"${hintAttr(metric)}>${metric.name.toUpperCase()}${mobileCaret(metric)}</span>
                <span class="m-row-value">${formatValue(actualValue, metric.format)}</span>
            </div>
            ${hasPlan ? `
                <div class="m-track"><span class="m-fill" style="width:${barWidth(percent)}%"></span></div>
                <div class="m-card-foot">
                    <span class="m-pct ${status}">${percent.toFixed(0)}%</span>
                    <span class="m-prev hidden"></span>
                    <span class="m-plan">${planWord(metric)} ${this.formatPlanShort(planValue, metric.format)}</span>
                </div>
            ` : '<div class="m-card-foot"><span class="m-plan">План не задан</span></div>'}
        `;
        this.attachCardBehaviour(el, metric);
        return el;
    }

    /**
     * Строка KPI в мобильной группе «Лояльность и KPI»: значение справа, шкала и подпись ниже.
     * Тело перерисовывается на месте (fillKpiMobileRow), когда KPI догрузится:
     * раскрытие строки (вкладки) живёт внутри неё и не теряется.
     */
    renderKpiMobileRow(stat) {
        const { metric } = stat;
        const el = document.createElement('div');
        el.className = 'm-row m-row-kpi';
        el.setAttribute('data-metric-id', metric.id);
        el.innerHTML = `
            <div class="m-row-top">
                <span class="m-row-name"${hintAttr(metric)}>${metric.name.toUpperCase()}${mobileCaret(metric)}</span>
                <span class="m-row-value"></span>
            </div>
            <div class="m-kpi-body"></div>
        `;
        this.fillKpiMobileRow(el, stat);
        this.attachCardBehaviour(el, metric);
        return el;
    }

    fillKpiMobileRow(el, stat) {
        const value = el.querySelector('.m-row-value');
        const body = el.querySelector('.m-kpi-body');
        if (!value || !body) return;
        if (!stat.hasPlan) {
            const { short, full } = this.kpiStateText(stat);
            value.textContent = '—';
            body.innerHTML = `<div class="m-card-foot"><span class="m-plan" title="${escapeHtml(full)}">${escapeHtml(short)}</span></div>`;
            return;
        }
        const n = stat.kpi.kpi_count || 0;
        value.textContent = formatPercent(stat.percent);
        body.innerHTML = `
            <div class="m-track"><span class="m-fill" style="width:${barWidth(stat.percent)}%"></span></div>
            <div class="m-card-foot">
                <span class="m-pct ${stat.status}">${stat.percent.toFixed(0)}%</span>
                <span class="m-plan">${n} ${pluralKpi(n)} · цель 100%</span>
            </div>
        `;
    }

    /**
     * Форматировать план в сокращенном виде (252 077 → 252К)
     */
    formatPlanShort(value, format) {
        if (value === null || value === undefined) return '—';

        if (format === 'money') {
            return formatMoney(value);
        } else if (format === 'number') {
            return formatNumber(value);
        } else if (format === 'percent') {
            return value.toFixed(0) + '%';
        }

        return value.toString();
    }

    /**
     * Обновить статистику
     */
    updateStats(total, completed, avgPercent) {
        // Обновляем только процент выполнения в tabs-nav
        const completionElement = document.getElementById('stat-avg-completion');
        if (completionElement) {
            completionElement.textContent = avgPercent.toFixed(1) + '%';
        }

        // Показываем completion badge
        const completionBadge = document.getElementById('completion-badge');
        if (completionBadge) {
            completionBadge.style.display = 'flex';
        }
    }

    /**
     * Отобразить состояние "нет плана"
     */
    displayNoPlan() {
        this.hideLoading();
        this.hideMetricsGrid();
        this.noPlanState?.classList.remove('hidden');
    }

    /**
     * Показать загрузку
     */
    showLoading() {
        this.loadingState?.classList.remove('hidden');
        this.hideMetricsGrid();
        this.hideNoPlan();
    }

    /**
     * Скрыть загрузку
     */
    hideLoading() {
        this.loadingState?.classList.add('hidden');
    }

    /**
     * Показать сетку метрик
     */
    showMetricsGrid() {
        this.metricsGrid?.classList.remove('hidden');
    }

    /**
     * Скрыть сетку метрик
     */
    hideMetricsGrid() {
        this.metricsGrid?.classList.add('hidden');
    }

    /**
     * Скрыть состояние "нет плана"
     */
    hideNoPlan() {
        this.noPlanState?.classList.add('hidden');
    }

    /** Ключ «бар + период», под который загружены данные по сотрудникам. */
    employeeDataKey() {
        const period = state.currentPeriod || {};
        return `${state.currentVenue}|${period.start}|${period.end}`;
    }

    /**
     * Забыть данные раскрытия (сотрудники, секции метрик, ленивые секции):
     * следующий клик по карточке загрузит их заново. Вызывается при смене бара
     * или периода и при обновлении.
     */
    resetEmployeeData() {
        this.employeeData = null;
        this.employeeTotal = null;
        this.kpiData = undefined;
        this.cardDetails = {};
        this.lazySections = {};
        this._lazyInflight = {};
        this._detailsInflight = {};
    }

    /**
     * Загрузить данные по сотрудникам для раскрытия карточек.
     *
     * Ответ принимается, только если бар и период не изменились, пока он шёл:
     * без этой проверки быстрое листание стрелкой оставляло в кэше людей
     * прошлого периода, и они показывались под карточкой нового (карточки
     * рисуются из серверного кэша за доли секунды, разбивка идёт дольше).
     * При ошибке кэш остаётся пустым, чтобы следующий клик повторил запрос.
     */
    async loadEmployeeData() {
        if (!state.currentVenue || !state.currentPeriod) return;

        const requestKey = this.employeeDataKey();
        try {
            const data = await getEmployeeBreakdown(
                state.currentVenue,
                state.currentPeriod.start,
                state.currentPeriod.end
            );
            if (this.employeeDataKey() !== requestKey) {
                console.log('[Analytics] Ответ по сотрудникам устарел, период уже другой — пропускаем');
                return;
            }
            this.employeeData = data.employees || [];
            this.employeeTotal = data.total || null;
            console.log('[Analytics] Employee data loaded:', this.employeeData.length, 'employees');
        } catch (error) {
            console.error('[Analytics] Failed to load employee data:', error);
            if (this.employeeDataKey() === requestKey) {
                this.resetEmployeeData();
                state.addMessage('error', 'Не удалось загрузить разбивку по сотрудникам');
            }
        }
    }

    /**
     * Обработчик клика по карточке — раскрытие/закрытие
     */
    async handleCardClick(card, metric) {
        // Защита от множественных кликов
        if (this.isProcessing) return;

        if (!EXPANDABLE_METRICS.includes(metric.id)) return;

        // Если эта карточка уже раскрыта — закрываем
        if (this.expandedCard === card) {
            this.collapseCard(card);
            return;
        }

        // Устанавливаем флаг обработки
        this.isProcessing = true;

        try {
            // Закрываем предыдущую раскрытую карточку
            if (this.expandedCard) {
                this.collapseCard(this.expandedCard);
            }

            // Сотрудники грузятся один раз на бар + период; у кранов этой вкладки нет.
            if (EMPLOYEE_METRICS.includes(metric.id)) {
                if (!this.employeeData) {
                    card.classList.add('loading');
                    await this.loadEmployeeData();
                    card.classList.remove('loading');
                }

                // Ошибка загрузки или период сменился, пока ждали — раскрывать нечего.
                if (!this.employeeData) return;
            }

            // Пока ждали, сетка могла перерисоваться (листание туда-обратно):
            // раскрывать отсоединённый узел бессмысленно.
            if (!card.isConnected) return;

            // Раскрываем карточку; секции метрики догружаются в неё
            this.expandCard(card, metric);
        } finally {
            // Снимаем флаг после небольшой задержки
            setTimeout(() => {
                this.isProcessing = false;
            }, 300);
        }
    }

    /**
     * Куда класть раскрытие. Карточка в сетке (десктопный ряд группы, пара
     * «чеки / средний чек» на телефоне) раскрывается ПАНЕЛЬЮ ПОД РЯДОМ: сама
     * сетка не двигается, соседи не меняют размер (замечание владельца
     * 2026-09-05: раскрытие внутри ячейки сбивало ориентацию). Возвращает
     * сетку или null — тогда раскрытие пришивается к низу элемента (строка
     * аккордеона, карточка на всю ширину).
     */
    panelHost(card) {
        const parent = card.parentElement;
        if (!parent) return null;
        const inGrid = parent.classList.contains('metrics-grid-row') || parent.classList.contains('m-duo');
        return inGrid ? parent : null;
    }

    /**
     * Последняя карточка того же визуального ряда сетки, что и card. Панель
     * встаёт элементом сетки на всю ширину сразу после неё. На десктопе ряд —
     * это вся группа (с 2026-12-13 сетка группы — 4 колонки, на баре с крепким
     * алкоголем 5, на любой ширине, cards.css .metrics-grid-row), так что панель
     * встаёт под группой;
     * поиск по ряду оставлен для сетки, где карточки переносятся (до 2026-12-13
     * ряд из четырёх ложился в 2–3 колонки при ширине до 1100px).
     * Ряд определяется по offsetTop (transform при наведении его не меняет).
     */
    rowEndCard(card, host) {
        let last = card;
        for (const el of host.children) {
            if (el.classList.contains('metric-breakdown')) continue;
            if (el.offsetTop === card.offsetTop) last = el;
        }
        return last;
    }

    /**
     * Раскрыть карточку: вкладки «Сотрудники» и секции метрики.
     *
     * Сотрудники рисуются сразу из клиентского кэша (пустой список периода без
     * продаж даёт «Нет данных», клик не игнорируется), секции метрики
     * догружаются в уже раскрытую карточку (loadCardDetails). Клики внутри
     * раскрытия не всплывают на карточку: обработчик раскрытия висит на ней
     * самой, и вкладка или ссылка иначе схлопывали бы её.
     */
    expandCard(card, metric) {
        this.expandedCard = card;
        card.classList.add('expanded');

        const host = this.panelHost(card);
        const breakdown = document.createElement('div');
        breakdown.className = host ? 'metric-breakdown metric-breakdown-panel' : 'metric-breakdown';
        // Не data-metric-id: по нему ищут КАРТОЧКИ (applyPreviousPeriod и тесты),
        // и панель не должна попадать в эти выборки.
        breakdown.dataset.forMetric = metric.id;
        // В панели под рядом название метрики повторяется: панель стоит
        // отдельно от карточки, и без подписи не ясно, чьи это детали.
        const metricLabel = host
            ? `<span class="breakdown-metric">${escapeHtml(metric.name)}</span>` : '';
        breakdown.innerHTML = `
            <div class="breakdown-header">
                ${metricLabel}
                <span class="breakdown-heading">По сотрудникам</span>
                <button type="button" class="breakdown-close" aria-label="Закрыть">✕</button>
            </div>
            <div class="breakdown-tabs hidden" role="tablist"></div>
            <details class="breakdown-formula hidden">
                <summary>Как считается</summary>
                <div class="breakdown-formula-text"></div>
            </details>
            <div class="breakdown-list"></div>
            <div class="breakdown-note hidden"></div>
        `;
        breakdown.addEventListener('click', (e) => e.stopPropagation());
        breakdown.querySelector('.breakdown-close').addEventListener('click', (e) => {
            e.stopPropagation();
            this.collapseCard(card);
        });
        if (host) {
            this.rowEndCard(card, host).insertAdjacentElement('afterend', breakdown);
        } else {
            card.appendChild(breakdown);
        }
        this.breakdownEl = breakdown;

        this.renderTabs(card, metric);
        this.showTab(card, metric, this.currentTab(metric));
        this.loadCardDetails(card, metric);
    }

    /**
     * Закрыть раскрытую карточку: убрать её раскрытие (панель под рядом или
     * блок внутри). Чужую карточку не трогаем — у неё раскрытия нет.
     */
    collapseCard(card) {
        card.classList.remove('expanded');
        if (this.expandedCard === card) {
            if (this.breakdownEl) this.breakdownEl.remove();
            this.breakdownEl = null;
            this.expandedCard = null;
        }
    }

    /** Разметка раскрытия карточки card; null, если раскрыта другая карточка. */
    breakdownOf(card) {
        return this.expandedCard === card ? this.breakdownEl : null;
    }

    /** Заголовок, формула, список и заметка раскрытия карточки card (или null). */
    breakdownParts(card) {
        const panel = this.breakdownOf(card);
        if (!panel) return null;
        return {
            heading: panel.querySelector('.breakdown-heading'),
            formulaEl: panel.querySelector('.breakdown-formula'),
            formulaText: panel.querySelector('.breakdown-formula-text'),
            list: panel.querySelector('.breakdown-list'),
            noteEl: panel.querySelector('.breakdown-note'),
        };
    }

    /**
     * Отрисовать список сотрудников для метрики.
     *
     * Топ BREAKDOWN_TOP по значению метрики, затем:
     * - складываемые метрики: строка «Остальные (N)» = итог минус показанные и
     *   строка «Итого» = итог периода. Строки сходятся с «Итого» по построению,
     *   а «Итого» равно карточке — оно приходит с сервера из того же ответа iiko;
     * - отношения (средний чек, наценки, доли): у каждого сотрудника личное
     *   значение и число его чеков, внизу «Итого» периода с подсказкой, что это
     *   не среднее строк.
     * Ключи в данных сотрудника совпадают с id метрик (routes/employee.py, _breakdown_row).
     */
    renderEmployeeList(metric) {
        const key = metric.id;
        if (!EMPLOYEE_METRICS.includes(key)) return '<div class="breakdown-empty">Нет данных</div>';

        const employees = this.employeeData || [];
        const sorted = [...employees].sort((a, b) => (b[key] || 0) - (a[key] || 0));
        const top = sorted.slice(0, BREAKDOWN_TOP);
        if (top.length === 0) {
            return '<div class="breakdown-empty">Нет данных</div>';
        }

        const additive = ADDITIVE_METRICS.includes(key);
        const total = this.employeeTotal;

        const rows = top.map((emp, i) => {
            // У отношений рядом с именем — число чеков: видно, что высокая наценка
            // при одном чеке ничего не значит.
            const sub = additive
                ? ''
                : `<span class="breakdown-sub">${formatNumber(emp.checks || 0)} чек.</span>`;
            return `
                <div class="breakdown-item">
                    <span class="breakdown-rank">${i + 1}</span>
                    <span class="breakdown-name">${escapeHtml(emp.name)}${sub}</span>
                    <span class="breakdown-value">${formatValue(emp[key] || 0, metric.format)}</span>
                </div>
            `;
        });

        if (additive) {
            const shownSum = top.reduce((acc, emp) => acc + (emp[key] || 0), 0);
            const totalValue = total
                ? (total[key] || 0)
                : sorted.reduce((acc, emp) => acc + (emp[key] || 0), 0);
            // «Остальные» = итог минус показанные, а не сумма скрытых: так строки
            // сходятся с «Итого» и тогда, когда часть выручки ни к кому не привязана.
            const rest = totalValue - shownSum;
            const hidden = sorted.length - top.length;
            // Каждая строка округлена сервером до целого, поэтому без скрытых
            // сотрудников остаток в пределах «единица на строку» — это округление.
            const roundingDrift = top.length;
            if (hidden > 0 || Math.abs(rest) > roundingDrift) {
                const label = hidden > 0 ? `Остальные (${hidden})` : 'Без сотрудника';
                rows.push(`
                    <div class="breakdown-item breakdown-rest">
                        <span class="breakdown-rank">+</span>
                        <span class="breakdown-name">${label}</span>
                        <span class="breakdown-value">${formatValue(rest, metric.format)}</span>
                    </div>
                `);
            }
            rows.push(this.renderBreakdownTotal(totalValue, metric, 'Сумма строк выше. Равна значению карточки'));
        } else if (total) {
            rows.push(this.renderBreakdownTotal(total[key] || 0, metric,
                'Итог по всем чекам периода, как на карточке. Это не среднее строк выше: '
                + 'каждый сотрудник входит с весом своей выручки'));
        }

        return rows.join('');
    }

    /** Строка «Итого» разбивки; hint — подсказка в title, name — подпись строки. */
    renderBreakdownTotal(value, metric, hint, name = 'Итого') {
        return `
            <div class="breakdown-item breakdown-total" title="${escapeHtml(hint || '')}">
                <span class="breakdown-rank">=</span>
                <span class="breakdown-name">${escapeHtml(name)}</span>
                <span class="breakdown-value">${formatValue(value, metric.format)}</span>
            </div>
        `;
    }

    // ============================================================
    // ДЕТАЛИ КАРТОЧКИ: вкладки-секции (2026-09-04)
    // ============================================================

    /** Вкладки раскрытой карточки: «Сотрудники» (если есть) и секции метрики с сервера. */
    tabsFor(metric) {
        const tabs = [];
        if (EMPLOYEE_METRICS.includes(metric.id)) {
            tabs.push({ id: 'employees', title: 'Сотрудники' });
        }
        const sections = this.cardDetails[metric.id];
        if (Array.isArray(sections)) {
            sections.forEach(s => tabs.push({ id: s.id, title: s.title || s.id }));
        }
        return tabs;
    }

    /** Вкладка по умолчанию: из DEFAULT_TAB, если она уже есть, иначе первая. */
    defaultTab(metric) {
        const tabs = this.tabsFor(metric);
        const preferred = DEFAULT_TAB[metric.id];
        if (preferred && tabs.some(t => t.id === preferred)) return preferred;
        return tabs.length ? tabs[0].id : null;
    }

    /**
     * Выбранная вкладка метрики (живёт на сессию) или вкладка по умолчанию.
     * Пока секции не пришли, карточка с вкладкой по умолчанию (литры, краны)
     * показывает «Загрузка…» (null), а не сотрудников, которых тут же заменят.
     */
    currentTab(metric) {
        const chosen = this.activeTab[metric.id];
        if (chosen && this.tabsFor(metric).some(t => t.id === chosen)) return chosen;
        if (DEFAULT_TAB[metric.id] && this.cardDetails[metric.id] === undefined) return null;
        return this.defaultTab(metric);
    }

    /** Секция метрики по id из ответа /api/dashboard-card-details. */
    findSection(metric, sectionId) {
        const sections = this.cardDetails[metric.id];
        if (!Array.isArray(sections)) return null;
        return sections.find(s => s.id === sectionId) || null;
    }

    /**
     * Полоса вкладок. Клик по вкладке останавливает всплытие: обработчик
     * раскрытия висит на самой карточке, и иначе первый клик схлопнул бы её.
     * Полоса скрыта, пока вкладка одна.
     */
    renderTabs(card, metric) {
        const panel = this.breakdownOf(card);
        const tabsEl = panel && panel.querySelector('.breakdown-tabs');
        if (!tabsEl) return;
        const tabs = this.tabsFor(metric);
        const active = this.currentTab(metric);
        const scrollLeft = tabsEl.scrollLeft;
        tabsEl.innerHTML = tabs.map(t => `
            <button type="button" class="breakdown-tab${t.id === active ? ' active' : ''}"
                    role="tab" aria-selected="${t.id === active}"
                    data-section="${escapeHtml(t.id)}">${escapeHtml(t.title)}</button>
        `).join('');
        tabsEl.classList.toggle('hidden', tabs.length < 2);
        tabsEl.querySelectorAll('.breakdown-tab').forEach(btn => {
            btn.addEventListener('click', (e) => {
                e.stopPropagation();
                this.switchTab(card, metric, btn.dataset.section);
            });
        });
        tabsEl.scrollLeft = scrollLeft;
    }

    /** Переключить активный чип без пересборки полосы: прокрутка и фокус остаются. */
    markActiveTab(card, sectionId) {
        const panel = this.breakdownOf(card);
        if (!panel) return;
        panel.querySelectorAll('.breakdown-tab').forEach(btn => {
            const active = btn.dataset.section === sectionId;
            btn.classList.toggle('active', active);
            btn.setAttribute('aria-selected', active ? 'true' : 'false');
        });
    }

    switchTab(card, metric, sectionId) {
        this.activeTab[metric.id] = sectionId;
        this.markActiveTab(card, sectionId);
        this.showTab(card, metric, sectionId);
    }

    /**
     * Формула вкладки — в свёрнутом «Как считается» (решение владельца 2026-09-27:
     * пояснения расчётов свёрнуты по умолчанию). Текст целиком на странице, в один
     * клик и на телефоне, где title не показывается. Раскрытое остаётся раскрытым
     * при переходе по вкладкам: человек сам попросил пояснения.
     */
    setFormula(els, text) {
        els.formulaText.textContent = text || '';
        els.formulaEl.classList.toggle('hidden', !text);
    }

    /** Показать вкладку: заголовок, формула, список и заметка секции. */
    showTab(card, metric, sectionId) {
        const els = this.breakdownParts(card);
        if (!els) return;
        const { heading, list, noteEl } = els;
        const setFormula = (text) => this.setFormula(els, text);
        const setNote = (html) => {
            noteEl.innerHTML = html || '';
            noteEl.classList.toggle('hidden', !html);
        };

        if (sectionId === 'employees') {
            heading.textContent = 'По сотрудникам';
            setFormula(EMPLOYEE_FORMULA);
            list.innerHTML = this.renderEmployeeList(metric);
            // Секции метрики не загрузились — сказать об этом здесь, иначе
            // пользователь и не узнает, что вкладки «Дни/Бары/...» существуют.
            const details = this.cardDetails[metric.id];
            setNote(details && details.error
                ? 'Детали карточки не загрузились. Закройте и раскройте карточку заново'
                : '');
            return;
        }

        const section = sectionId ? this.findSection(metric, sectionId) : null;
        if (!section) {
            const details = this.cardDetails[metric.id];
            heading.textContent = 'Детали';
            setFormula('');
            list.innerHTML = details && details.error
                ? '<div class="breakdown-empty">Не удалось загрузить детали</div>'
                : '<div class="breakdown-loading">Загрузка…</div>';
            setNote('');
            return;
        }

        if (section.lazy) {
            const loaded = this.lazySections[section.id];
            if (loaded) {
                this.renderSectionInto(card, loaded);
                return;
            }
            heading.textContent = section.title;
            setFormula('');
            list.innerHTML = '<div class="breakdown-loading">Загрузка…</div>';
            setNote('');
            this.loadLazySection(card, metric, section);
            return;
        }

        this.renderSectionInto(card, section);
    }

    /** Заголовок, формула, строки и заметка секции — в разметку раскрытия. */
    renderSectionInto(card, section) {
        const els = this.breakdownParts(card);
        if (!els) return;
        const { heading, list, noteEl } = els;
        heading.textContent = section.heading || section.title || 'Детали';
        this.setFormula(els, section.formula);
        list.innerHTML = this.renderSection(section);
        const parts = [];
        if (section.note) parts.push(escapeHtml(section.note));
        if (section.link && section.link.href) {
            parts.push(`<a class="breakdown-link" href="${escapeHtml(section.link.href)}">`
                + `${escapeHtml(section.link.label || section.link.href)}</a>`);
        }
        noteEl.innerHTML = parts.join(' · ');
        noteEl.classList.toggle('hidden', parts.length === 0);
    }

    /**
     * Строки секции: та же разметка, что у сотрудников (ранг, имя, значение);
     * доля и подпись — в .breakdown-sub; затем «Остальные» и «Итого», которые
     * сервер посчитал из того же ответа, что и карточка.
     */
    renderSection(section) {
        if (section.error) return `<div class="breakdown-empty">${escapeHtml(section.error)}</div>`;
        const rows = section.rows || [];
        if (rows.length === 0) return '<div class="breakdown-empty">Нет данных</div>';
        const fmt = section.format || 'number';
        const out = rows.map((row, i) => this.renderSectionRow(row, i + 1, fmt, ''));
        if (section.rest) out.push(this.renderSectionRow(section.rest, '+', fmt, 'breakdown-rest'));
        if (section.total) {
            out.push(this.renderBreakdownTotal(section.total.value, { format: fmt },
                section.total.hint || '', section.total.name || 'Итого'));
        }
        return out.join('');
    }

    renderSectionRow(row, rank, fmt, extraClass) {
        const subParts = [];
        if (row.share !== undefined && row.share !== null) subParts.push(formatPercent(row.share));
        if (row.sub) subParts.push(row.sub);
        const sub = subParts.length
            ? `<span class="breakdown-sub">${escapeHtml(subParts.join(' · '))}</span>` : '';
        // Значения нет (бар без целей, KPI сотрудника не посчитан) — прочерк, а не «0%»
        const empty = row.value === null || row.value === undefined;
        const meter = row.meter ? this.renderMeter(row.meter) : '';
        // Прочерк серый: акцентный цвет значения читался бы как предупреждение
        let valueClass = row.meter ? ` is-${row.meter.status}` : '';
        if (empty) valueClass = ' is-empty';
        return `
            <div class="breakdown-item ${extraClass}">
                <span class="breakdown-rank">${rank}</span>
                <span class="breakdown-name">${escapeHtml(row.name)}${sub}${meter}</span>
                <span class="breakdown-value${valueClass}">${empty ? '—' : formatValue(row.value, fmt)}</span>
            </div>
        `;
    }

    /**
     * Шкала строки KPI (core/dashboard_kpi._meter): 0…max (200%), заливка по
     * светофору KPI, вертикальная метка — цель (100%).
     */
    renderMeter(meter) {
        const max = meter.max || 200;
        const width = Math.max(0, Math.min(meter.value, max)) / max * 100;
        const mark = meter.mark ? `<span class="breakdown-meter-mark" style="left:${meter.mark / max * 100}%"></span>` : '';
        return `<span class="breakdown-meter" title="Шкала до ${max}%, метка — цель ${meter.mark || 100}%">`
            + `<span class="breakdown-meter-fill ${escapeHtml(meter.status || '')}" style="width:${width}%"></span>`
            + `${mark}</span>`;
    }

    /**
     * Догрузить секции метрики в уже раскрытую карточку. Один запрос на метрику:
     * повторное раскрытие, пока ответ идёт, ждёт тот же промис (иначе щёлканье по
     * карточке на холодном кэше слало дубликаты на второй воркер — стампед из
     * lessons.md). Ответ принимается, только если бар и период не сменились, а
     * рисуется, только если раскрыта всё ещё эта карточка. Ошибка показывается
     * внутри карточки без глобального сообщения и не запоминается как данные —
     * следующее раскрытие повторит запрос.
     */
    async loadCardDetails(card, metric) {
        if (Array.isArray(this.cardDetails[metric.id])) return;
        if (!this._detailsInflight[metric.id]) {
            const requestKey = this.employeeDataKey();
            const promise = getCardDetails(
                state.currentVenue, state.currentPeriod.start, state.currentPeriod.end, metric.id
            ).then((data) => {
                if (this.employeeDataKey() === requestKey) this.cardDetails[metric.id] = data.sections || [];
            }).catch((error) => {
                console.error('[Analytics] Failed to load card details:', error);
                if (this.employeeDataKey() === requestKey) this.cardDetails[metric.id] = { error: true };
            }).finally(() => {
                // Снимаем только свой маркер: после смены периода тут может лежать новый запрос.
                if (this._detailsInflight[metric.id] === promise) delete this._detailsInflight[metric.id];
            });
            this._detailsInflight[metric.id] = promise;
        }
        await this._detailsInflight[metric.id];
        if (this.expandedCard !== card) return;
        this.renderTabs(card, metric);
        this.showTab(card, metric, this.currentTab(metric));
    }

    /**
     * Ленивая секция (литры как на /draft, краны): отдельный запрос по клику
     * на вкладку. Одна секция на несколько карточек — литры у карточек розлива
     * грузятся один раз, а каждая раскрытая карточка ждёт тот же промис и
     * рисует результат у себя. Ошибка не запоминается: следующее раскрытие или
     * клик по вкладке пробует снова.
     */
    async loadLazySection(card, metric, section) {
        if (!this._lazyInflight[section.id]) {
            const promise = this.fetchLazySection(metric, section).finally(() => {
                if (this._lazyInflight[section.id] === promise) delete this._lazyInflight[section.id];
            });
            this._lazyInflight[section.id] = promise;
        }
        const failed = await this._lazyInflight[section.id];
        if (this.expandedCard !== card || this.currentTab(metric) !== section.id) return;
        if (failed) {
            this.renderSectionInto(card, { ...section, lazy: false, rows: [], error: 'Не удалось загрузить' });
            return;
        }
        this.showTab(card, metric, section.id);
    }

    /** Сам запрос ленивой секции: результат в lazySections; возвращает true при ошибке. */
    async fetchLazySection(metric, section) {
        const requestKey = this.employeeDataKey();
        try {
            const data = await getCardDetails(
                state.currentVenue, state.currentPeriod.start, state.currentPeriod.end,
                metric.id, section.id
            );
            if (this.employeeDataKey() !== requestKey) return true;
            this.lazySections[section.id] = data.section || { ...section, lazy: false, rows: [] };
            return false;
        } catch (error) {
            console.error('[Analytics] Failed to load lazy section:', error);
            return true;
        }
    }

    /**
     * Обновить данные
     */
    refresh() {
        this.resetEmployeeData();
        this.loadAnalytics();
    }
}

// Экспортируем единственный экземпляр
export const analytics = new Analytics();
