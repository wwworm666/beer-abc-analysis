/**
 * Бары дашборда — таблица баров сайта (core/venues_config.SITE_BARS, одна на весь сайт).
 *
 * Страница получает таблицу из shared/nav.html как window.KULTURA_SCOPE.bars
 * (core/scope.bars_client: key, name, short, iiko_name, bar_id, short_staff, kpi_name,
 * taps, opened). Модули дашборда — ES-модули, они исполняются после разбора страницы,
 * когда window.KULTURA_SCOPE уже есть. Запасной список ниже — только для страницы без
 * nav.html; его сверяет с таблицей tests/test_bar_table.py.
 *
 * Новый бар добавляется строкой в core/venues_config.py; модули дашборда получают его сами,
 * здесь дописывается только запасной список (тест укажет, если забыли).
 */

const FALLBACK_BARS = [
    { key: 'bolshoy', name: 'Большой пр. В.О', short: 'ВО' },
    { key: 'ligovskiy', name: 'Лиговский', short: 'Лиг' },
    { key: 'kremenchugskaya', name: 'Кременчугская', short: 'Крем' },
    { key: 'varshavskaya', name: 'Варшавская', short: 'Вар' },
    { key: 'marata', name: 'Марата', short: 'Марата', opened: '2026-12-11' },
];

/** Бары в порядке таблицы: [{key, name, short, ...}]. */
export function siteBars() {
    const bars = typeof window !== 'undefined' && window.KULTURA_SCOPE && window.KULTURA_SCOPE.bars;
    return bars && bars.length ? bars : FALLBACK_BARS;
}

/**
 * Ключ -> имя бара; 'all' — подпись всей сети.
 * @param {string} allLabel подпись 'all' (планы пишут «Все заведения»)
 */
export function venueNames(allLabel = 'Все заведения') {
    const names = { all: allLabel };
    siteBars().forEach((b) => { names[b.key] = b.name; });
    return names;
}
