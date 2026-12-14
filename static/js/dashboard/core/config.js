/**
 * Конфигурация дашборда
 * Константы, настройки, маппинги метрик
 */

/**
 * Группы метрик — по ТИПУ показателя: четыре группы по 4 карточки и группа
 * «Лояльность и KPI» с двумя. На баре с крепким алкоголем в группах «Выручка»,
 * «Структура» и «Наценка» по 5 карточек (см. ниже).
 *
 * Почему по типу, а не по направлению (розлив/фасовка/кухня): 16 базовых метрик
 * делятся на 4x4 без остатка, поэтому в сетке из 4 колонок каждая строка
 * заполнена целиком — при группировке по направлению группы были по 3 метрики и
 * справа оставалась пустая четверть ряда. Побочная выгода: один тип показателя
 * по всем направлениям стоит в одном ряду, и розлив/фасовка/кухня сравниваются
 * глазом.
 *
 * Группа лояльности (2026-09-04; с 2026-12-14 «Лояльность и KPI») — последняя. С 2026-09-05
 * в ней карточка
 * «Доля чеков с картой» (решение владельца): бывшие карточки «Чеки с картой»,
 * «Чеки без карты» и «Выручка по картам» стали её вкладками, а сами числа
 * по-прежнему отдаются API и живут в сравнении периодов и экспорте. Данные те же,
 * что блок «Выручка карты/без карт» в месячном отчёте, но из того же
 * единственного OLAP-запроса, что и остальные метрики.
 *
 * Крепкий алкоголь (2026-11-03) — НАПРАВЛЕНИЕ, как розлив, фасовка и кухня:
 * выручка, доля и наценка группы iiko «Крепкий алкоголь». С 2026-12-13 (решение
 * владельца: отдельный ряд внизу неудобен) его три карточки стоят в рядах своего
 * типа — «Выручка», «Структура», «Наценка» — последними, а не отдельной группой
 * под «Лояльностью» (так было с 2026-11-03). Направление есть не у всех баров —
 * с 09.10.2026 только на Лиговском, — поэтому карточки необязательные (поле
 * optional у метрики): видны, только если у какой-то из трёх за период есть план
 * или ненулевой факт (hasOptionalData в utils.js), и тогда все три. На барах без
 * крепкого ряды 4×4 не меняются; на Лиговском и «Всех барах» в сетке 5 колонок, и
 * пятая колонка — крепкий алкоголь: прежние карточки не сдвигаются ни на место
 * (analytics.js renderDesktop, cards.css).
 *
 * Карточка «KPI» (2026-12-14) — как бар выполняет KPI-цели месяца (те же цели, что в
 * «Расчёте ЗП» и на «Целях»); её число приходит своим запросом после остальных
 * карточек (analytics.js loadKpi). Сначала стояла отдельной последней группой «KPI»
 * из одной карточки; в тот же день (решение владельца: «в строчку лояльности, и
 * переименуй строку, чтобы подходило под обе карты») перешла в ряд лояльности
 * второй карточкой, а ряд назван «Лояльность и KPI». id группы прежний — loyalty.
 * В средний % плана KPI не входит и на телефоне заголовок группы не меняет
 * (analytics.js groupHeadSummary).
 *
 * Порядок массива = порядок на экране.
 * Одна группировка на оба экрана; на мобильном группа = строка-аккордеон.
 */
export const METRIC_GROUPS = [
    { id: 'revenue',    name: 'Выручка' },
    { id: 'operations', name: 'Чек и прибыль' },
    { id: 'structure',  name: 'Структура' },
    { id: 'markup',     name: 'Наценка' },
    { id: 'loyalty',    name: 'Лояльность и KPI' }
];

/**
 * Метрики, отвечающие на вопрос «как идёт период».
 * На мобильном рисуются крупно в блоке «Главное» и исключаются из аккордеонов,
 * чтобы не дублироваться. На десктопе живут в своих группах как обычные карточки.
 */
export const HEADLINE_METRIC_IDS = ['revenue', 'checks', 'averageCheck'];

// Конфигурация карточек (21 карточка, из них 3 необязательные — крепкий алкоголь;
// данных в API больше — см. comparison.js).
// separate — карточка со своей загрузкой и своим светофором (KPI): её числа нет в
//         ответе /api/dashboard-analytics, плана в форме «Планы» нет, и в средний
//         % выполнения плана и счётчики «отстают / близко / в плане» она не входит.
// group — к какой группе относится метрика (см. METRIC_GROUPS).
// optional — id необязательного направления ('strong' — крепкий алкоголь): карточки
//         направления видны, только если у какой-то из них за период есть план или
//         ненулевой факт (utils.js hasOptionalData), — все вместе или ни одной.
// hint  — необязательная подсказка-формула простым языком; экран показывает её
//         в title названия метрики (принцип «формула видна пользователю»).
// budget — план метрики является потолком, а не целью (меньше лучше): светофор,
//          цвет отклонения и средние считаются от зеркального процента
//          200 − p (utils.js scorePercent), подпись «бюджет» вместо «план».
//          Зеркало: core/plans_manager.py BUDGET_METRICS (HTML-экспорт).
export const METRICS = [
    {
        id: 'revenue',
        name: 'Выручка',
        group: 'revenue',
        planKey: 'revenue',
        actualKey: 'revenue',  // ИСПРАВЛЕНО: было total_revenue
        unit: '₽',
        format: 'money'
    },
    {
        id: 'checks',
        name: 'Чеки',
        group: 'operations',
        planKey: 'checks',
        actualKey: 'checks',  // ИСПРАВЛЕНО: было total_checks
        unit: 'шт',
        format: 'number'
    },
    {
        id: 'averageCheck',
        name: 'Средний чек',
        group: 'operations',
        planKey: 'averageCheck',
        actualKey: 'averageCheck',  // ИСПРАВЛЕНО: было avg_check
        unit: '₽',
        format: 'money'
    },
    {
        // Итог группы идёт первым — как «Выручка» в группе выручки.
        id: 'markupPercent',
        name: '% наценки',
        group: 'markup',
        planKey: 'markupPercent',
        actualKey: 'markupPercent',  // ИСПРАВЛЕНО: было avg_markup
        unit: '%',
        format: 'percent'
    },
    {
        id: 'draftShare',
        name: 'Доля розлива',
        group: 'structure',
        planKey: 'draftShare',
        actualKey: 'draftShare',  // ИСПРАВЛЕНО: было draft_share
        unit: '%',
        format: 'percent'
    },
    {
        id: 'revenueDraft',
        name: 'Выручка розлив',
        group: 'revenue',
        planKey: 'revenueDraft',
        actualKey: 'revenueDraft',  // ИСПРАВЛЕНО: было draft_revenue
        unit: '₽',
        format: 'money'
    },
    {
        id: 'markupDraft',
        name: 'Наценка розлив',
        group: 'markup',
        planKey: 'markupDraft',
        actualKey: 'markupDraft',  // ИСПРАВЛЕНО: было draft_markup
        unit: '%',
        format: 'percent'
    },
    {
        id: 'packagedShare',
        name: 'Доля фасовки',
        group: 'structure',
        planKey: 'packagedShare',
        actualKey: 'packagedShare',  // ИСПРАВЛЕНО: было bottles_share
        unit: '%',
        format: 'percent'
    },
    {
        id: 'revenuePackaged',
        name: 'Выручка фасовка',
        group: 'revenue',
        planKey: 'revenuePackaged',
        actualKey: 'revenuePackaged',  // ИСПРАВЛЕНО: было bottles_revenue
        unit: '₽',
        format: 'money'
    },
    {
        id: 'markupPackaged',
        name: 'Наценка фасовка',
        group: 'markup',
        planKey: 'markupPackaged',
        actualKey: 'markupPackaged',  // ИСПРАВЛЕНО: было bottles_markup
        unit: '%',
        format: 'percent'
    },
    {
        id: 'kitchenShare',
        name: 'Доля кухни',
        group: 'structure',
        planKey: 'kitchenShare',
        actualKey: 'kitchenShare',  // ИСПРАВЛЕНО: было kitchen_share
        unit: '%',
        format: 'percent'
    },
    {
        id: 'revenueKitchen',
        name: 'Выручка кухня',
        group: 'revenue',
        planKey: 'revenueKitchen',
        actualKey: 'revenueKitchen',  // ИСПРАВЛЕНО: было kitchen_revenue
        unit: '₽',
        format: 'money'
    },
    {
        id: 'markupKitchen',
        name: 'Наценка кухня',
        group: 'markup',
        planKey: 'markupKitchen',
        actualKey: 'markupKitchen',  // ИСПРАВЛЕНО: было kitchen_markup
        unit: '%',
        format: 'percent'
    },
    {
        id: 'profit',
        name: 'Прибыль',
        group: 'operations',
        planKey: 'profit',
        actualKey: 'profit',  // ИСПРАВЛЕНО: было total_margin
        unit: '₽',
        format: 'money'
    },
    {
        // «Скидки» (до 2026-12-14 «Списания баллов»): число всегда было суммой всех
        // скидок чека, а не только баллов — владелец попросил так и назвать, а
        // разбивку по видам (баллы, акции, скидки сотрудникам) держать внутри
        // карточки, вкладкой «Виды скидок». id и ключ плана прежние: на них
        // записаны планы, выгрузки и инструменты ИИ-агентов.
        id: 'loyaltyWriteoffs',
        name: 'Скидки',
        group: 'operations',
        planKey: 'loyaltyWriteoffs',
        actualKey: 'loyaltyWriteoffs',  // ИСПРАВЛЕНО: было loyalty_points_written_off
        unit: '₽',
        format: 'money',
        // План скидок — бюджет (5% выручки в форме планов): перерасход — минус
        // для бизнеса, поэтому выше бюджета красный, ниже — зелёный.
        budget: true,
        hint: 'Сумма DiscountSum по строкам чеков: все скидки чека — баллы лояльности, акции, '
            + 'скидки сотрудникам; по видам — вкладка «Виды скидок» внутри карточки. '
            + 'План — бюджет: до 100% зелёный, 100–110% жёлтый, выше 110% красный'
    },
    {
        id: 'tapActivity',
        name: 'Активность кранов',
        group: 'structure',
        planKey: 'tapActivity',
        actualKey: 'tapActivity',
        unit: '%',
        format: 'percent',
        hint: 'Активность = сумма активных кран-дней / (кранов × дней) × 100; кран активен в день, если последнее событие до конца дня — подключение или замена кеги'
    },
    {
        // Лояльность: чек «с картой», если хотя бы у одной его строки в OLAP
        // непустое Delivery.CustomerCardNumber. Единственная карточка группы
        // (с 2026-09-05): чеки с картой / без карты и выручка по картам — её
        // вкладки. План как у всех, по умолчанию 70% (PlansManager.PLAN_DEFAULTS),
        // меняется на вкладке «Планы».
        id: 'cardChecksShare',
        name: 'Доля чеков с картой',
        group: 'loyalty',
        planKey: 'cardChecksShare',
        actualKey: 'cardChecksShare',
        unit: '%',
        format: 'percent',
        hint: 'Доля чеков с картой = чеки с картой / все чеки × 100; чек с картой — непустой номер карты лояльности '
            + 'хотя бы в одной строке. План по умолчанию 70%, правится на вкладке «Планы». '
            + 'Чеки с картой / без карты и выручка по картам — во вкладках карточки'
    },
    {
        // Крепкий алкоголь (2026-11-03): строки группы iiko «Крепкий алкоголь» (DishGroup.TopParent) —
        // порции виски, рома, водки, мескаля, портвейна и вина. Дописаны в конец массива: места
        // прежних 17 карточек не сдвинулись, а в своих группах эти три карточки — последние
        // (пятая колонка). План — поля формы «Планы» (по умолчанию не задан).
        id: 'revenueStrong',
        name: 'Выручка крепкий алкоголь',
        group: 'revenue',
        optional: 'strong',
        planKey: 'revenueStrong',
        actualKey: 'revenueStrong',
        unit: '₽',
        format: 'money',
        hint: 'Сумма со скидкой (DishDiscountSumInt) по строкам группы iiko «Крепкий алкоголь»: виски, ром, водка, '
            + 'мескаль, портвейн и вино порциями. План = выручка плана × доля крепкого / 100'
    },
    {
        id: 'strongShare',
        name: 'Доля крепкого алкоголя',
        group: 'structure',
        optional: 'strong',
        planKey: 'strongShare',
        actualKey: 'strongShare',
        unit: '%',
        format: 'percent',
        hint: 'Доля = выручка крепкого алкоголя / вся выручка × 100'
    },
    {
        id: 'markupStrong',
        name: 'Наценка крепкий алкоголь',
        group: 'markup',
        optional: 'strong',
        planKey: 'markupStrong',
        actualKey: 'markupStrong',
        unit: '%',
        format: 'percent',
        hint: 'Наценка = (Σ выручка − Σ себестоимость) / Σ себестоимость × 100 по строкам крепкого алкоголя, '
            + 'как строка «Итого» в iiko'
    },
    {
        // KPI (2026-12-14, решение владельца): выполнение KPI-целей месяца баром за период.
        // Цели — те же, что в «Расчёте ЗП» и на «Целях»; факты — бара за дни с закрытой
        // кассовой сменой (core/dashboard_kpi.py). «План» карточки — 100% (все KPI на
        // цели); шкала до 200%, как множитель премии. Стоит второй в ряду «Лояльность и
        // KPI», после «Доли чеков с картой».
        id: 'kpi',
        name: 'KPI',
        group: 'loyalty',
        planKey: null,
        actualKey: null,
        unit: '%',
        format: 'percent',
        separate: true,
        hint: 'Выполнение KPI-целей месяца: % показателя = (факт − минимум) / (цель − минимум) × 100, '
            + 'от 0 до 200; KPI = среднее % показателей. 100% — все показатели на цели. '
            + 'Факты бара — по дням с закрытой кассовой сменой; разбивка — внутри карточки'
    }
];

// Статусы выполнения плана
export const STATUS = {
    SUCCESS: 'success',  // >= 100%
    WARNING: 'warning',  // 90-99%
    DANGER: 'danger'     // < 90%
};

// Пороги для статусов
export const THRESHOLDS = {
    SUCCESS: 100,
    WARNING: 90
};

// localStorage ключи
export const STORAGE_KEYS = {
    // Один ключ темы на весь сайт — как в общем меню (shared/nav.html); прежний 'dashboard_theme'
    // читается для перехода (modules/theme.js).
    THEME: 'theme',
    LEGACY_THEME: 'dashboard_theme',
    SELECTED_VENUE: 'dashboard_selected_venue',
    SELECTED_PERIOD: 'dashboard_selected_period'
};

// API endpoints
export const API = {
    VENUES: '/api/venues',
    VENUE: (venueKey) => `/api/venues/${venueKey}`,
    WEEKS: '/api/weeks',
    PLAN: (venueKey, periodKey) => `/api/plans/${venueKey}/${periodKey}`,
    // Новый endpoint для расчёта плана на произвольный период
    CALCULATE_PLAN: (venueKey, startDate, endDate) => `/api/plans/calculate/${venueKey || 'total'}/${startDate}/${endDate}`,
    // Подневная разбивка месячного плана (страница «Планы по дням»)
    DAILY_BREAKDOWN: (venueKey, year, month) => `/api/plans/daily/${venueKey || 'all'}/${year}/${month}`,
    DAILY_WEIGHT_RESET: (venueKey, year, month, dateStr) => `/api/plans/daily/${venueKey || 'all'}/${year}/${month}/${dateStr}`,
    ANALYTICS: '/api/dashboard-analytics',  // ИСПРАВЛЕНО: было dashboard-analytics-multi
    // Раскрытие карточки: вкладка «Сотрудники» и секции метрики (2026-09-04)
    EMPLOYEE_BREAKDOWN: '/api/employee-metrics-breakdown',
    CARD_DETAILS: '/api/dashboard-card-details',
    // Карточка «KPI»: выполнение KPI-целей баром за период (2026-12-14)
    DASHBOARD_KPI: '/api/dashboard-kpi',
    COMPARISON_PERIODS: '/api/comparison/periods',
    COMPARISON_VENUES: '/api/comparison/venues',
    TRENDS: (venueKey, metric, weeks) => `/api/trends/${venueKey}/${metric}/${weeks}`,
    EXPORT_EXCEL: '/api/export/excel',
    EXPORT_PDF: '/api/export/pdf',
    COMMENTS: (venueKey, periodKey) => `/api/comments/${venueKey}/${periodKey}`
};
