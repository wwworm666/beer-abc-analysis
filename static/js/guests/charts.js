/* Обёртки Chart.js для раздела «Гости»: цвета из переменных дизайн-системы,
   автоматическое уничтожение старых графиков при перерисовке вкладки. */

window.GCharts = (function () {
    'use strict';

    var registry = {}; // canvasId -> Chart

    function cssVar(name, fallback) {
        var v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
        return v || fallback;
    }
    function palette() {
        return {
            accent: cssVar('--accent', '#D97757'),
            success: cssVar('--success', '#059669'),
            warning: cssVar('--warning', '#D97706'),
            danger: cssVar('--danger', '#DC2626'),
            text: cssVar('--text-secondary', '#666666'),
            grid: cssVar('--border-color', '#E8E6E3'),
            surface: cssVar('--bg-secondary', '#FFFFFF')
        };
    }
    function baseOptions() {
        var p = palette();
        return {
            responsive: true,
            maintainAspectRatio: false,
            plugins: {
                legend: { labels: { color: p.text, font: { family: 'IBM Plex Mono' }, boxWidth: 12 } },
                tooltip: { titleFont: { family: 'IBM Plex Mono' }, bodyFont: { family: 'IBM Plex Mono' } }
            },
            scales: {
                x: { ticks: { color: p.text, font: { family: 'IBM Plex Mono', size: 10 } },
                     grid: { color: 'transparent' } },
                y: { ticks: { color: p.text, font: { family: 'IBM Plex Mono', size: 10 } },
                     grid: { color: p.grid } }
            }
        };
    }
    function make(canvasId, config) {
        if (registry[canvasId]) { registry[canvasId].destroy(); delete registry[canvasId]; }
        var el = document.getElementById(canvasId);
        if (!el) return null;
        var chart = new Chart(el.getContext('2d'), config);
        registry[canvasId] = chart;
        return chart;
    }

    // compactX — подписи периодов без наклона, лишние пропускаются: на узком графике и в
    // длинном ряду («всё время») наклонные подписи съедают треть высоты.
    function compactTicks(opts, extraOpts) {
        if (!extraOpts.compactX) return;
        opts.scales.x.ticks.maxRotation = 0;
        opts.scales.x.ticks.autoSkipPadding = 12;
        delete extraOpts.compactX;
    }
    function bar(canvasId, labels, datasets, extraOpts) {
        var opts = baseOptions();
        extraOpts = extraOpts || {};
        if (extraOpts.stacked) {
            opts.scales.x.stacked = true;
            opts.scales.y.stacked = true;
            delete extraOpts.stacked;
        }
        // noLegend — легенду заменяют свои переключатели над графиком (бары «Роста базы»).
        if (extraOpts.noLegend) {
            opts.plugins.legend.display = false;
            delete extraOpts.noLegend;
        }
        // stackTotal — подсказка по всему столбику (все слои разом) и строка «Итого» под ними:
        // у столбика из нескольких баров сумму иначе пришлось бы складывать в уме.
        if (extraOpts.stackTotal) {
            opts.interaction = { mode: 'index', intersect: false };
            opts.plugins.tooltip.callbacks = {
                footer: function (items) {
                    var sum = 0, any = false;
                    items.forEach(function (it) {
                        if (it.raw !== null && it.raw !== undefined) { sum += it.raw; any = true; }
                    });
                    return any ? 'Итого: ' + String(sum).replace(/\B(?=(\d{3})+(?!\d))/g, ' ') : '';
                }
            };
            delete extraOpts.stackTotal;
        }
        // integerY — счётная величина (гости): деления оси только целые, без «0,5 гостя».
        if (extraOpts.integerY) {
            opts.scales.y.ticks.precision = 0;
            delete extraOpts.integerY;
        }
        // segmentGaps — 2px цвета карточки над каждым слоем столбика: границы слоёв видны и там,
        // где цвета соседей близки (зелёный «Лиговского» и жёлтый «Кременчугской» при дальтонизме).
        if (extraOpts.segmentGaps) {
            var surface = palette().surface;
            datasets.forEach(function (ds) {
                ds.borderColor = surface;
                ds.borderWidth = { top: 2, right: 0, bottom: 0, left: 0 };
                ds.borderSkipped = 'start';
            });
            delete extraOpts.segmentGaps;
        }
        compactTicks(opts, extraOpts);
        Object.assign(opts, extraOpts);
        return make(canvasId, { type: 'bar', data: { labels: labels, datasets: datasets }, options: opts });
    }

    // Сигнатурные цвета баров — те же, что на дашборде (static/js/dashboard/modules/
    // monthly_report.js, решение владельца 2026-12-13 о «Марата»): бар узнаётся по цвету на всём
    // сайте. Новый бар без цвета ловит tests/test_bar_table.py.
    var BAR_COLORS = {
        bolshoy: '#D957A8',          // розовый
        ligovskiy: '#7BD957',        // зелёный
        kremenchugskaya: '#D9B857',  // жёлтый
        varshavskaya: '#57B8D9',     // синий
        marata: '#8B5A3C'            // кофейный
    };
    // Слои не-баров: склады вне таблицы баров (закрытые бары, «Без бара») — одним слоем
    // фиолетового, не купившие («бар неизвестен») — серым. Проверено валидатором палитры
    // (скилл dataviz, OKLab): рядом с кофейным «Марата» и друг с другом разница ΔE >= 15 и
    // обычным зрением, и при дальтонизме. Прежние серые склады сливались с серым «не купили».
    var OTHER_STORES_COLOR = '#7C6BD0';
    var UNKNOWN_BAR_COLOR = '#9CA3AF';
    // Цвет бара из таблицы сайта или null (склад вне таблицы).
    function barColor(key) {
        return BAR_COLORS[key] || null;
    }
    function hbar(canvasId, labels, datasets, extraOpts) {
        var opts = baseOptions();
        opts.indexAxis = 'y';
        opts.scales = {
            x: { ticks: { color: palette().text, font: { family: 'IBM Plex Mono', size: 10 } },
                 grid: { color: palette().grid } },
            y: { ticks: { color: palette().text, font: { family: 'IBM Plex Mono', size: 10 } },
                 grid: { color: 'transparent' } }
        };
        Object.assign(opts, extraOpts || {});
        return make(canvasId, { type: 'bar', data: { labels: labels, datasets: datasets }, options: opts });
    }
    function line(canvasId, labels, datasets, extraOpts) {
        var opts = baseOptions();
        extraOpts = extraOpts || {};
        // beginAtZero — ось Y от нуля: у долей и денег масштаб «от минимума» раздувает
        // колебания (отток 35-45% выглядел бы обвалом и взлётом).
        if (extraOpts.beginAtZero) {
            opts.scales.y.beginAtZero = true;
            delete extraOpts.beginAtZero;
        }
        // yMax — общий верх оси у малых графиков рядом (бары на одном экране): с разными
        // осями одинаковая высота линии значила бы разные проценты.
        if (extraOpts.yMax !== undefined) {
            opts.scales.y.max = extraOpts.yMax;
            delete extraOpts.yMax;
        }
        // noLegend — у группы малых графиков легенда одна, над ними.
        if (extraOpts.noLegend) {
            opts.plugins.legend.display = false;
            delete extraOpts.noLegend;
        }
        compactTicks(opts, extraOpts);
        Object.assign(opts, extraOpts);
        return make(canvasId, { type: 'line', data: { labels: labels, datasets: datasets }, options: opts });
    }
    // Точечная диаграмма. Нужна RFM: X — частота визитов, Y — давность,
    // радиус точки — средний чек. datasets — массив {label, data:[{x,y,r}],
    // backgroundColor}. axes — {xTitle, yTitle} для подписей осей: без них
    // «частота против давности» читается как случайное облако.
    function scatter(canvasId, datasets, axes) {
        var p = palette();
        var a = axes || {};
        var font = { family: 'IBM Plex Mono', size: 10 };
        var opts = {
            responsive: true,
            maintainAspectRatio: false,
            plugins: {
                legend: { labels: { color: p.text, font: { family: 'IBM Plex Mono' }, boxWidth: 12 } },
                tooltip: {
                    titleFont: { family: 'IBM Plex Mono' },
                    bodyFont: { family: 'IBM Plex Mono' },
                    callbacks: a.tooltip ? { label: a.tooltip } : {}
                }
            },
            scales: {
                x: {
                    title: { display: !!a.xTitle, text: a.xTitle || '', color: p.text, font: font },
                    ticks: { color: p.text, font: font }, grid: { color: p.grid },
                    beginAtZero: true
                },
                y: {
                    title: { display: !!a.yTitle, text: a.yTitle || '', color: p.text, font: font },
                    ticks: { color: p.text, font: font }, grid: { color: p.grid },
                    beginAtZero: true
                }
            }
        };
        return make(canvasId, { type: 'bubble', data: { datasets: datasets }, options: opts });
    }

    function doughnut(canvasId, labels, values, colors) {
        var p = palette();
        var opts = {
            responsive: true, maintainAspectRatio: false, cutout: '62%',
            plugins: { legend: { position: 'right',
                labels: { color: p.text, font: { family: 'IBM Plex Mono', size: 11 }, boxWidth: 12 } } }
        };
        return make(canvasId, {
            type: 'doughnut',
            data: { labels: labels, datasets: [{ data: values, backgroundColor: colors, borderWidth: 0 }] },
            options: opts
        });
    }

    return { palette: palette, bar: bar, hbar: hbar, line: line,
             doughnut: doughnut, scatter: scatter, barColor: barColor,
             OTHER_STORES_COLOR: OTHER_STORES_COLOR, UNKNOWN_BAR_COLOR: UNKNOWN_BAR_COLOR };
})();
