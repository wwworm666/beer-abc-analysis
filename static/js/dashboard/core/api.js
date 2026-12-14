/**
 * API клиент для работы с backend
 * Все HTTP запросы к серверу
 */

import { API } from './config.js';

/**
 * Базовая функция для HTTP запросов
 */
export async function fetchAPI(url, options = {}) {
    const defaultOptions = {
        headers: {
            'Content-Type': 'application/json'
        }
    };

    const config = { ...defaultOptions, ...options };

    try {
        const response = await fetch(url, config);

        if (!response.ok) {
            const error = await response.json().catch(() => ({ error: 'Ошибка сервера' }));
            throw new Error(error.error || `HTTP ${response.status}`);
        }

        return await response.json();
    } catch (error) {
        console.error(`API Error [${url}]:`, error);
        throw error;
    }
}

/**
 * Получить список всех заведений
 */
export async function getVenues() {
    const data = await fetchAPI(API.VENUES);
    return data.venues;
}

/**
 * Получить информацию о конкретном заведении
 */
export async function getVenue(venueKey) {
    return await fetchAPI(API.VENUE(venueKey));
}

/**
 * Получить список недель
 */
export async function getWeeks() {
    return await fetchAPI(API.WEEKS);
}

/**
 * Получить план для заведения и периода (старый endpoint - для недельных планов)
 */
export async function getPlan(venueKey, periodKey) {
    try {
        return await fetchAPI(API.PLAN(venueKey, periodKey));
    } catch (error) {
        // Если план не найден (404), вернуть null вместо ошибки
        if (error.message.includes('404') ||
            error.message.includes('не найден') ||
            error.message.includes('not found') ||
            error.message.includes('Plan not found')) {
            return null;
        }
        throw error;
    }
}

/**
 * Рассчитать план для произвольного периода (новый endpoint)
 * Использует месячные планы и пропорционально делит их на выбранный период
 *
 * @param {string} venueKey - ключ заведения (таблица баров core/venues_config: bolshoy, ...) или пустая строка для "Общая"
 * @param {string} startDate - дата начала в формате YYYY-MM-DD
 * @param {string} endDate - дата конца в формате YYYY-MM-DD
 * @returns {Object|null} - рассчитанный план или null если нет данных
 */
export async function calculatePlan(venueKey, startDate, endDate) {
    try {
        console.log('[API] calculatePlan вызван:', { venueKey, startDate, endDate });
        return await fetchAPI(API.CALCULATE_PLAN(venueKey, startDate, endDate));
    } catch (error) {
        // Если план не найден (404), вернуть null вместо ошибки
        if (error.message.includes('404') ||
            error.message.includes('не найден') ||
            error.message.includes('not found') ||
            error.message.includes('No monthly plans')) {
            console.log('[API] Месячные планы не найдены для периода');
            return null;
        }
        throw error;
    }
}

/**
 * Сохранить план для заведения и периода
 */
export async function savePlan(venueKey, periodKey, planData) {
    return await fetchAPI(API.PLAN(venueKey, periodKey), {
        method: 'POST',
        body: JSON.stringify(planData)
    });
}

/**
 * Удалить план для заведения и периода
 */
export async function deletePlan(venueKey, periodKey) {
    return await fetchAPI(API.PLAN(venueKey, periodKey), {
        method: 'DELETE'
    });
}

/**
 * Получить подневную разбивку месячного плана (страница «Планы по дням»)
 */
export async function getDailyBreakdown(venueKey, year, month) {
    return await fetchAPI(API.DAILY_BREAKDOWN(venueKey, year, month));
}

/**
 * Задать override веса дня (праздник = N, закрытый день = 0).
 * Возвращает обновлённую подневную разбивку.
 */
export async function setDayWeight(venueKey, year, month, dateStr, weight) {
    return await fetchAPI(API.DAILY_BREAKDOWN(venueKey, year, month), {
        method: 'POST',
        body: JSON.stringify({ date: dateStr, weight })
    });
}

/**
 * Сбросить override веса дня к значению по умолчанию.
 * Возвращает обновлённую подневную разбивку.
 */
export async function resetDayWeight(venueKey, year, month, dateStr) {
    return await fetchAPI(API.DAILY_WEIGHT_RESET(venueKey, year, month, dateStr), {
        method: 'DELETE'
    });
}

/**
 * Получить фактические данные (аналитика)
 */
export async function getAnalytics(venueKey, dateFrom, dateTo) {
    console.log('[API] getAnalytics вызван с параметрами:', { venueKey, dateFrom, dateTo });

    return await fetchAPI(API.ANALYTICS, {
        method: 'POST',
        body: JSON.stringify({
            bar: venueKey || '',  // ИСПРАВЛЕНО: бэкенд ожидает 'bar', не 'venue_key'
            date_from: dateFrom,
            date_to: dateTo
        })
    });
}

/**
 * Сравнить два периода
 */
export async function comparePeriods(venueKey, period1Key, period2Key) {
    // Сервер ждёт period1_key / period2_key ('YYYY-MM-DD_YYYY-MM-DD', routes/dashboard.py).
    return await fetchAPI(API.COMPARISON_PERIODS, {
        method: 'POST',
        body: JSON.stringify({
            venue_key: venueKey,
            period1_key: period1Key,
            period2_key: period2Key
        })
    });
}

/**
 * Сравнить все заведения за период
 */
export async function compareVenues(periodKey) {
    return await fetchAPI(API.COMPARISON_VENUES, {
        method: 'POST',
        body: JSON.stringify({
            period_key: periodKey
        })
    });
}

/**
 * Получить тренды для метрики
 */
export async function getTrends(venueKey, metric, weeksCount = 12) {
    return await fetchAPI(API.TRENDS(venueKey, metric, weeksCount));
}

/**
 * Экспортировать данные в Excel
 */
export async function exportToExcel(venueKey, periodKey, data) {
    return await fetchAPI(API.EXPORT_EXCEL, {
        method: 'POST',
        body: JSON.stringify({
            venue_key: venueKey,
            period_key: periodKey,
            data
        })
    });
}

/**
 * Экспортировать данные в PDF
 */
export async function exportToPDF(venueKey, periodKey, data) {
    return await fetchAPI(API.EXPORT_PDF, {
        method: 'POST',
        body: JSON.stringify({
            venue_key: venueKey,
            period_key: periodKey,
            data
        })
    });
}

/**
 * Получить комментарий для периода
 */
export async function getComment(venueKey, periodKey) {
    try {
        return await fetchAPI(API.COMMENTS(venueKey, periodKey));
    } catch (error) {
        return null;
    }
}

/**
 * Сохранить комментарий для периода
 */
export async function saveComment(venueKey, periodKey, comment) {
    return await fetchAPI(API.COMMENTS(venueKey, periodKey), {
        method: 'POST',
        body: JSON.stringify({ comment })
    });
}

/**
 * Получить разбивку метрик по сотрудникам
 * Используется для раскрытия карточек на дашборде
 */
export async function getEmployeeBreakdown(venueKey, dateFrom, dateTo) {
    return await fetchAPI(API.EMPLOYEE_BREAKDOWN, {
        method: 'POST',
        body: JSON.stringify({
            venue_key: venueKey || 'all',
            date_from: dateFrom,
            date_to: dateTo
        })
    });
}

/**
 * Карточка «KPI»: выполнение KPI-целей баром за период (routes/dashboard.py,
 * /api/dashboard-kpi). Ответ: {status, percent, kpi_count, message, months, bars, ...}.
 */
export async function getDashboardKpi(venueKey, dateFrom, dateTo) {
    return await fetchAPI(API.DASHBOARD_KPI, {
        method: 'POST',
        body: JSON.stringify({
            bar: venueKey || '',
            date_from: dateFrom,
            date_to: dateTo
        })
    });
}

/**
 * Детали одной карточки дашборда: секции-вкладки внутри раскрытия.
 * Без sectionId — все секции метрики из кэша дашборда; с sectionId — одна
 * ленивая секция (draft_liters, taps, discount_types, вкладки KPI) из своего источника.
 */
export async function getCardDetails(venueKey, dateFrom, dateTo, metricId, sectionId = null) {
    const body = {
        venue_key: venueKey || 'all',
        date_from: dateFrom,
        date_to: dateTo,
        metric: metricId
    };
    if (sectionId) body.section = sectionId;
    return await fetchAPI(API.CARD_DETAILS, {
        method: 'POST',
        body: JSON.stringify(body)
    });
}

// Экспортируем объект api со всеми функциями для удобного импорта
export const api = {
    getVenues,
    getVenue,
    getWeeks,
    getPlan,
    calculatePlan,
    savePlan,
    deletePlan,
    getAnalytics,
    comparePeriods,
    compareVenues,
    getTrends,
    exportToExcel,
    exportToPDF,
    getComment,
    saveComment,
    getEmployeeBreakdown,
    getDashboardKpi
};
