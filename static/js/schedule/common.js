/* Общий модуль единой страницы графика смен (/schedule):
   API-клиент, состояние месяца, рендер сетки, форматтеры.
   Скрипты screens.js (рендеры экранов) и view.js (контроллер) — после него. */

(function () {
    'use strict';

    var MONTH_NAMES = [
        'Январь', 'Февраль', 'Март', 'Апрель', 'Май', 'Июнь',
        'Июль', 'Август', 'Сентябрь', 'Октябрь', 'Ноябрь', 'Декабрь'
    ];
    var DAY_NAMES = ['Вс', 'Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб'];

    var state = {
        // Месяц страницы — из полосы «Бар и период» (syncMonthFromStrip ниже, сразу после
        // объявления функций): не часы устройства.
        year: 0,
        month: 0, // 1..12
        locations: [],
        roles: [],
        employees: [],
        shifts: [],
        dayOffs: [],
        plans: null, // {days: {...}, plan_formula}
        plansLoading: false
    };

    // ==================== API ====================

    function api(url, options) {
        options = options || {};
        if (options.body && typeof options.body !== 'string') {
            options.body = JSON.stringify(options.body);
            options.headers = Object.assign(
                { 'Content-Type': 'application/json' }, options.headers || {});
        }
        return fetch(url, options).then(function (res) {
            if (!res.ok) {
                return res.json().catch(function () { return {}; }).then(function (data) {
                    throw new Error(data.error || ('HTTP ' + res.status));
                });
            }
            return res.json();
        });
    }

    // ==================== Форматтеры ====================

    function pad2(n) { return String(n).padStart(2, '0'); }

    function dateStr(year, month, day) {
        return year + '-' + pad2(month) + '-' + pad2(day);
    }

    /* «Сегодня» в графике — РАБОЧИЙ день бара, а не календарный.

       Бар закрывается в 03:00-04:00. В 00:50 бармен ещё на смене, которая
       началась вчера, — а календарное «сегодня» уже переключилось, и страница
       показывала ему следующую смену как текущую, требовала закрыть ещё не
       законченную и отмечала кассу несданной. Рубеж суток — 06:00 МСК: бар
       закрыт, касса пересчитана, до открытия далеко.

       Считаем от МОСКОВСКОГО времени, а не от часов устройства: сервер живёт по
       Москве (core/msk_time.business_today, тот же рубеж), и разъехавшиеся
       «сегодня» на клиенте и сервере дали бы вопрос приёмки на экране, который
       сервер отказывается принять.

       Приём: сдвигаем метку на (3 - рубеж) часов и читаем UTC-поля. Локальные
       геттеры тут нельзя — они заново применят часовой пояс устройства. */
    var DAY_ROLLOVER_HOUR = 6;   // = msk_time.DAY_ROLLOVER_HOUR

    function todayStr() {
        var t = new Date(Date.now() + (3 - DAY_ROLLOVER_HOUR) * 3600000);
        return dateStr(t.getUTCFullYear(), t.getUTCMonth() + 1, t.getUTCDate());
    }

    /* Календарная дата по Москве — там, где нужен реальный день, а не рабочий
       (штамп «обновлено в», выбор месяца по умолчанию). */
    function calendarTodayStr() {
        var t = new Date(Date.now() + 3 * 3600000);
        return dateStr(t.getUTCFullYear(), t.getUTCMonth() + 1, t.getUTCDate());
    }

    function formatDateHuman(ds) {
        var p = ds.split('-');
        return p[2] + '.' + p[1] + '.' + p[0];
    }

    function formatMoney(num) {
        return new Intl.NumberFormat('ru-RU').format(Math.round(num));
    }

    /* Экранирование для вставки внешних строк (имена из iiko) в HTML */
    function escapeHtml(text) {
        return String(text == null ? '' : text)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    /* Минуты -> 'Ч:ММ' (например 630 -> '10:30') */
    function minutesToHhMm(minutes) {
        var h = Math.floor(minutes / 60);
        var m = minutes % 60;
        return h + ':' + pad2(m);
    }

    /* 'Ч:ММ' или 'Ч' или 'Ч,5' -> минуты; null если не распознано */
    function parseHoursInput(text) {
        text = (text || '').trim().replace(',', '.');
        if (!text) return null;
        var m = text.match(/^(\d{1,2}):([0-5]\d)$/);
        if (m) return parseInt(m[1], 10) * 60 + parseInt(m[2], 10);
        var f = text.match(/^(\d{1,2})(\.\d+)?$/);
        if (f) return Math.round(parseFloat(text) * 60);
        return null;
    }

    /* Касса (v7): деньги в копейках в данных, в рублях в полях ввода/показе. */

    /* Копейки -> строка рублей для value input ('' если null): 1534025 -> '15340.25' */
    function kopToRubInput(kop) {
        if (kop == null) return '';
        return String(kop % 100 === 0 ? kop / 100 : (kop / 100).toFixed(2));
    }

    /* Копейки -> человекочитаемые рубли для показа: 1534025 -> '15 340,25' */
    function kopToRubDisplay(kop) {
        if (kop == null) return '—';
        var rub = kop / 100;
        return new Intl.NumberFormat('ru-RU',
            { minimumFractionDigits: kop % 100 === 0 ? 0 : 2,
              maximumFractionDigits: 2 }).format(rub);
    }

    /* Строка рублей из поля -> рубли (число) или null; NaN/пусто -> null.
       Принимает '15340', '15 340', '350,50', '350.50'. */
    function parseRubInput(text) {
        text = (text || '').trim().replace(/\s/g, '').replace(',', '.');
        if (!text) return null;
        if (!/^\d+(\.\d+)?$/.test(text)) return NaN;
        return parseFloat(text);
    }

    /* Короткая подпись сотрудника: short_label из реестра, иначе инициалы
       («Романов Юрий» -> «РЮ»), как в гугл-таблице владельца. */
    function employeeLabel(name) {
        var emp = state.employees.find(function (e) { return e.name === name; });
        if (emp && emp.short_label) return emp.short_label;
        var words = name.split(/\s+/).filter(Boolean);
        if (words.length >= 2) return (words[0][0] + words[1][0]).toUpperCase();
        return name.slice(0, 2).toUpperCase();
    }

    function employeeShortName(name) {
        return name.split(/\s+/).slice(0, 2).join(' ');
    }

    /* Сотрудник реестра по стабильному id из iiko (v6). null, если не найден. */
    function getEmployeeById(id) {
        if (!id) return null;
        return state.employees.find(function (e) { return e.id === id; }) || null;
    }

    /* Каноническое имя смены: из реестра по employee_id (актуальное после
       переименования в iiko), иначе снимок employee_name. */
    function shiftDisplayName(shift) {
        var emp = getEmployeeById(shift.employee_id);
        return (emp && emp.name) || shift.employee_name;
    }

    /* Короткая метка смены: short_label из реестра по id, иначе инициалы имени. */
    function shiftLabel(shift) {
        var emp = getEmployeeById(shift.employee_id);
        if (emp && emp.short_label) return emp.short_label;
        return employeeLabel(shiftDisplayName(shift));
    }

    /* Журнал: 'YYYY-MM-DDTHH:MM:SS+03:00' -> 'DD.MM HH:MM'. Сервер отдаёт ts уже по
       Москве (core/shifts_manager.audit_ts_msk, в том числе у старых записей, сделанных
       по UTC), поэтому здесь время берётся как есть, без пересчёта по часам устройства. */
    function formatAuditTs(ts) {
        if (!ts) return '';
        var m = String(ts).match(/^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})/);
        return m ? (m[3] + '.' + m[2] + ' ' + m[4] + ':' + m[5]) : ts;
    }

    // ==================== Загрузка данных месяца ====================

    function loadDictionaries() {
        return Promise.all([
            api('/api/schedule/locations'),
            api('/api/schedule/roles'),
            api('/api/schedule/employees')
        ]).then(function (res) {
            state.locations = res[0];
            state.roles = res[1];
            state.employees = res[2];
        });
    }

    /* Смены и заявки на выходные месяца — без записи в state: страница кладёт их сама,
       когда ответ ещё актуален (быстрая смена месяца в полосе не должна дорисовать прошлый
       месяц поверх нового). opts.signal — отмена запроса браузера. */
    function fetchMonthData(year, month, opts) {
        var o = opts && opts.signal ? { signal: opts.signal } : undefined;
        var first = dateStr(year, month, 1);
        var lastDay = new Date(year, month, 0).getDate();
        var last = dateStr(year, month, lastDay);
        return Promise.all([
            api('/api/schedule/' + year + '/' + month, o),
            api('/api/schedule/dayoff?date_from=' + first + '&date_to=' + last, o)
        ]).then(function (res) {
            return { year: year, month: month, shifts: res[0], dayOffs: res[1] };
        });
    }

    function loadMonthData() {
        return fetchMonthData(state.year, state.month).then(function (data) {
            state.shifts = data.shifts;
            state.dayOffs = data.dayOffs;
        });
    }

    // ==================== Полоса «Бар и период» ====================

    /* Месяц страницы — показанный в полосе «Бар и период» (window.KStrip; помесячный режим:
       у недели — месяц её четверга, у длинного периода — последний месяц, как
       core/periods.month_of). Без полосы — месяц РАБОЧЕГО дня бара (todayStr: в ночь на 1-е
       до 06:00 — ещё прошлый месяц), а не календарная дата устройства. */
    function stripMonth() {
        var strip = window.KStrip;
        var p = strip && strip.get ? strip.get().period : null;
        if (p && p.start) {
            var K = window.KPeriod;
            if (p.granularity !== 'month' && K && K.monthOf) p = K.monthOf(p);
            return { year: Number(p.start.slice(0, 4)), month: Number(p.start.slice(5, 7)) };
        }
        var t = todayStr();
        return { year: Number(t.slice(0, 4)), month: Number(t.slice(5, 7)) };
    }

    /* Поставить месяц state из полосы. true — месяц сменился (надо перезагрузить). */
    function syncMonthFromStrip() {
        var m = stripMonth();
        var changed = m.year !== state.year || m.month !== state.month;
        state.year = m.year;
        state.month = m.month;
        return changed;
    }

    /* Точка графика выбранного в полосе бара: locations.venue_key = ключ бара сайта
       (bolshoy…). «Все бары» или полосы нет — null. График показывает ВСЕ точки
       (планирование) и выделяет эту (ответ владельца Р9). */
    function focusLocationId() {
        var strip = window.KStrip;
        var bar = strip && strip.get ? strip.get().bar : '';
        if (!bar) return null;
        for (var i = 0; i < state.locations.length; i++) {
            if (state.locations[i].venue_key === bar) return state.locations[i].id;
        }
        return null;
    }

    function getDayOffEmployees(ds) {
        return state.dayOffs
            .filter(function (r) { return ds >= r.date_from && ds <= r.date_to; })
            .map(function (r) { return r.employee_name; });
    }

    // ==================== Рендер сетки ====================

    /* Построить сетку месяца.
       opts: {
         gridEl, onChipClick(shift), onCellClick(dateStr, locationId, cellShifts),
         onDateClick(dateStr), showPlans (план дня под датой, только редактор),
         markHoles (подсветка будущих незакрытых ячеек)
       } */
    function renderGrid(opts) {
        var grid = opts.gridEl;
        var locations = state.locations;
        var daysInMonth = new Date(state.year, state.month, 0).getDate();
        var today = todayStr();

        grid.style.gridTemplateColumns = '92px repeat(' + locations.length + ', 1fr)';
        grid.innerHTML = '';

        var header = document.createElement('div');
        header.className = 'schedule-header';
        var dateHead = document.createElement('div');
        dateHead.textContent = 'Дата';
        header.appendChild(dateHead);
        locations.forEach(function (loc) {
            var h = document.createElement('div');
            h.textContent = loc.short_name || loc.name;
            h.title = loc.name;
            header.appendChild(h);
        });
        grid.appendChild(header);

        /* let, не var: ds/cellShifts захватываются обработчиками кликов —
           с var все ячейки получили бы последнюю дату месяца */
        for (let day = 1; day <= daysInMonth; day++) {
            const ds = dateStr(state.year, state.month, day);
            const dow = new Date(state.year, state.month - 1, day).getDay();
            const isWeekend = dow === 5 || dow === 6; // пт/сб — дни повышенного веса
            const isToday = ds === today;
            const dayOffEmps = getDayOffEmployees(ds);
            const isMonday = dow === 1;
            const isSunday = dow === 0;
            const frameCls = (isMonday ? ' wk-top' : '') + (isSunday ? ' wk-bottom' : '');

            // Рамка недели Пн→Вс: перед каждым понедельником (кроме первого дня
            // месяца) — пустая строка-«канавка» во всю ширину, разделяющая недели.
            if (isMonday && day > 1) {
                var weekGap = document.createElement('div');
                weekGap.className = 'weekgap';
                grid.appendChild(weekGap);
            }

            var dateCell = document.createElement('div');
            dateCell.className = 'schedule-cell date-cell'
                + (isWeekend ? ' weekend-col' : '')
                + (isToday ? ' today' : '')
                + frameCls;
            dateCell.dataset.date = ds;
            var planLine = '';
            if (opts.showPlans && state.plans && state.plans.days[ds]
                && state.plans.days[ds].plan_total !== null) {
                planLine = '<span class="day-plan">'
                    + formatMoney(state.plans.days[ds].plan_total) + '</span>';
            }
            dateCell.innerHTML =
                '<span class="day-name">' + DAY_NAMES[dow] + '</span>' +
                '<span class="day-number">' + pad2(day) + '.' + pad2(state.month) + '</span>' +
                planLine;
            if (opts.onDateClick) {
                dateCell.style.cursor = 'pointer';
                dateCell.addEventListener('click', opts.onDateClick.bind(null, ds));
            }
            grid.appendChild(dateCell);

            locations.forEach(function (loc) {
                var cell = document.createElement('div');
                var cellShifts = state.shifts.filter(function (s) {
                    return s.date === ds && s.location_id === loc.id;
                });

                var classes = 'schedule-cell shift-cell';
                if (isWeekend) classes += ' weekend-col';
                if (isToday) classes += ' today';
                /* Дыра — только будущее (включая сегодня): прошедшие пустые дни нейтральны */
                if (opts.markHoles && cellShifts.length === 0 && ds >= today) {
                    classes += ' hole';
                }
                classes += frameCls;
                cell.className = classes;
                cell.dataset.date = ds;
                cell.dataset.locationId = loc.id;

                var conflictNames = [];
                if (cellShifts.length) {
                    cell.appendChild(buildCellChip(cellShifts, dayOffEmps, opts.onChipClick,
                        { isPast: ds < today, isToday: isToday }));
                }
                cellShifts.forEach(function (shift) {
                    if (dayOffEmps.indexOf(shift.employee_name) !== -1) {
                        conflictNames.push(employeeLabel(shift.employee_name));
                    }
                });

                if (conflictNames.length) {
                    var note = document.createElement('span');
                    note.className = 'conflict-note';
                    note.textContent = 'вых';
                    note.title = 'Просили выходной: ' + conflictNames.join(', ');
                    cell.appendChild(note);
                }

                if (opts.onCellClick) {
                    cell.addEventListener('click', function (e) {
                        // Клик по конкретному бармену обрабатывает он сам (своя смена);
                        // клик по свободному месту карточки/ячейки — рисуем смену.
                        if (e.target.closest('.chip-person')) return;
                        opts.onCellClick(ds, loc.id, cellShifts);
                    });
                }

                grid.appendChild(cell);
            });
        }
    }

    /* Одна карточка-чип на ячейку: все смены в строку через «/». Роль каждого
       бармена — цветная точка (день/вечер), имя кликабельно (своя смена). Двойная
       смена больше не растягивается в два «этажа» — компактно и спокойно. */
    function buildCellChip(shifts, dayOffEmps, onChipClick, dayCtx) {
        var chip = document.createElement('div');
        // Одна смена — имя целиком + мета (заполняет ячейку). Двойная — имена
        // покороче (имя) без меты, чтобы влезть в одну строку через «/». Полное
        // имя/время/факт всегда есть в подсказке.
        var multi = shifts.length > 1;
        var isToday = !!(dayCtx && dayCtx.isToday);
        var isPast = !!(dayCtx && dayCtx.isPast);

        // Состояние ячейки → класс на чип: отработанное прошлое приглушаем
        // (st-done), прошлую смену без факта помечаем (st-nofact), сегодня —
        // st-today. Предстоящее — без класса (полный цвет).
        var stClass = '';
        if (isToday) {
            stClass = ' st-today';
        } else if (isPast) {
            var allFact = shifts.every(function (s) {
                return s.fact_minutes != null && s.fact_minutes !== undefined;
            });
            stClass = allFact ? ' st-done' : ' st-nofact';
        }
        chip.className = 'shift-chip' + stClass;

        shifts.forEach(function (shift, i) {
            if (i > 0) {
                var sep = document.createElement('span');
                sep.className = 'chip-sep';
                sep.textContent = '/';
                chip.appendChild(sep);
            }

            var person = document.createElement('span');
            var isConflict = dayOffEmps.indexOf(shift.employee_name) !== -1;
            person.className = 'chip-person' + (isConflict ? ' conflict' : '');
            person.style.setProperty('--role-color', shift.role_color || 'var(--accent)');
            person.dataset.shiftId = shift.id;

            var nameFull = shiftDisplayName(shift);
            var short = employeeShortName(nameFull);               // «Фамилия Имя»
            var label = multi ? (short.split(/\s+/)[1] || short.split(/\s+/)[0]) : short;
            // Мета только у одиночной смены и зависит от состояния: факт есть →
            // отработанные часы; сегодня без факта → «идёт»; прошлое без факта →
            // «факт?» (флаг, надо дозакрыть); будущее → плановое начало «с HH:MM».
            var hasFact = shift.fact_minutes != null && shift.fact_minutes !== undefined;
            var metaTxt = '';
            if (!multi) {
                if (hasFact) {
                    metaTxt = minutesToHhMm(shift.fact_minutes);
                } else if (isToday) {
                    metaTxt = 'идёт';
                } else if (isPast) {
                    metaTxt = 'факт?';
                } else {
                    metaTxt = shift.start_time ? 'с ' + shift.start_time : '';
                }
            }
            person.title = nameFull + ' — ' + shift.role_name
                + (shift.start_time ? ', с ' + shift.start_time : ', день')
                + (shift.fact_minutes != null
                    ? ', факт ' + minutesToHhMm(shift.fact_minutes) : '');
            person.innerHTML = '<span class="chip-dot"></span>'
                + '<span class="chip-name">' + escapeHtml(label) + '</span>'
                + (metaTxt ? '<span class="chip-meta">' + escapeHtml(metaTxt) + '</span>' : '');

            if (onChipClick) {
                person.addEventListener('click', function (e) {
                    e.stopPropagation();
                    onChipClick(shift);
                });
            }
            chip.appendChild(person);
        });
        return chip;
    }

    // ==================== Виджеты (общие для редактора и просмотра) ====================
    // Нагрузка и Пожелания (read-only) — общий рендер для всех. Нагрузка — GET
    // /api/schedule/widgets: рублей в нём нет просто по составу данных, а не по правам.
    // Денежная «План/Факт по дням» (renderPlanFact) свёрнута под кнопку, но видна
    // ВСЕМ залогиненным — права равные, финансовые данные открыты (не «только владельцу»).

    /* Нагрузка по сотрудникам: смены/норма (цвет по выполнению), часы факта,
       макс. серия подряд (флаг 5+), смены без факта. tbody — элемент <tbody>. */
    function renderLoad(tbody, rows, norm) {
        norm = norm || 15;
        if (!tbody) return;
        if (!rows || !rows.length) {
            tbody.innerHTML = '<tr><td colspan="5" class="missing-fact">Смен в этом месяце нет</td></tr>';
            return;
        }
        tbody.innerHTML = rows.map(function (r) {
            var n = r.shifts_count;
            var shiftColor = n >= norm ? 'var(--success)'
                : (n < norm * 0.6 ? 'var(--warning)' : 'var(--text-primary)');
            var shiftsCell = '<strong style="color:' + shiftColor + '">' + n + '</strong>'
                + '<span style="color:var(--text-tertiary)"> / ' + norm + '</span>';
            var hours = r.fact_minutes > 0 ? minutesToHhMm(r.fact_minutes) : '0:00';
            var streak = r.max_streak || 0;
            var streakCell = streak >= 5
                ? '<span style="color:var(--danger);font-weight:600" title="'
                  + streak + ' смен подряд — переработка, стоит дать отдых">' + streak + '</span>'
                : '<span style="color:var(--text-tertiary)">' + (streak || '') + '</span>';
            var missing = r.missing_fact > 0
                ? '<span class="missing-fact">' + r.missing_fact + '</span>' : '';
            return '<tr>'
                + '<td title="' + escapeHtml(r.employee_name) + '">'
                + escapeHtml(employeeLabel(r.employee_name))
                + ' <span style="color:var(--text-tertiary)">'
                + escapeHtml(employeeShortName(r.employee_name)) + '</span></td>'
                + '<td>' + shiftsCell + '</td>'
                + '<td>' + hours + '</td>'
                + '<td>' + streakCell + '</td>'
                + '<td>' + missing + '</td>'
                + '</tr>';
        }).join('');
    }

    /* Пожелания (read-only, для страницы просмотра). wishes — [{employee_name, text}]. */
    function renderWishesReadonly(el, wishes) {
        if (!el) return;
        var nonEmpty = (wishes || []).filter(function (w) { return (w.text || '').trim(); });
        if (!nonEmpty.length) {
            el.innerHTML = '<div class="cov-empty">Пожеланий нет</div>';
            return;
        }
        el.innerHTML = nonEmpty.map(function (w) {
            return '<div class="wish-card wish-ro">'
                + '<div class="emp-name">' + escapeHtml(employeeLabel(w.employee_name))
                + ' ' + escapeHtml(employeeShortName(w.employee_name)) + '</div>'
                + '<div class="wish-text">' + escapeHtml(w.text).replace(/\n/g, '<br>') + '</div>'
                + '</div>';
        }).join('');
    }

    // ==================== Виджет «План / Факт по дням» (деньги) ====================
    // План выручки дня (веса дней), факт (живой iiko OLAP), % выполнения и кто стоял
    // на смене; клик по дню — разбивка по барам. Читает state.plans (GET /plans) +
    // state.shifts. Общий для редактора и просмотра (host передаётся снаружи).

    /* % выполнения. Цветом выделяем ТОЛЬКО перевыполнение (>=100 — зелёный пилюлей);
       недобор — нейтральное число без заливки (владелец: подсвечивать только
       перевыполнение). Нет факта — тире. */
    function pfPctBadge(pct) {
        if (pct == null) return '<span class="pf-dim">&mdash;</span>';
        return pct >= 100
            ? '<span class="pf-badge pf-over">' + pct + '%</span>'
            : '<span class="pf-pct-n">' + pct + '%</span>';
    }

    /* Аббревиатура денег для плотной таблицы: 134400 -> «134к», 2.89М -> «2.9М».
       Точные рубли — в title ячейки. */
    function formatK(n) {
        if (n == null) return '&mdash;';
        n = Math.round(n);
        if (Math.abs(n) >= 1000000) return (Math.round(n / 100000) / 10) + 'М';
        if (Math.abs(n) >= 1000) return Math.round(n / 1000) + 'к';
        return String(n);
    }

    /* Часы смены для ячейки точки: только если проставлен факт → «10:30». Нет
       факта → пусто (никаких «идёт»/«факт?»/«с HH:MM» — решение владельца). */
    function pfCellHours(shift) {
        return shift.fact_minutes != null ? minutesToHhMm(shift.fact_minutes) : '';
    }

    /* Бармен в ячейке точки — компактно, в одну строку рядом с суммами: сокращение
       (short_label из реестра, напр. «РЮ») + часы смены, если факт проставлен. Без
       ярких цветов — нейтральные тона дизайн-системы. Полное имя, роль (день/вечер)
       и время — в title (hover). */
    function pfCellPerson(shift) {
        var abbr = shiftLabel(shift);
        var hrs = pfCellHours(shift);
        var eve = !!(window.Schedule && window.Schedule.isEvening
            ? window.Schedule.isEvening(shift)
            : ((shift.role_name && /втор/i.test(shift.role_name))
                || (shift.start_time && shift.start_time >= '18:00')));
        var title = shiftDisplayName(shift) + ' — ' + (eve ? 'вечер' : 'день')
            + (shift.start_time ? ', с ' + shift.start_time : '')
            + (shift.fact_minutes != null ? ', факт ' + minutesToHhMm(shift.fact_minutes) : '');
        return '<span class="pf-pp" title="' + escapeHtml(title) + '">'
            + '<span class="pf-pp-nm">' + escapeHtml(abbr) + '</span>'
            + (hrs ? '<span class="pf-pp-h">' + escapeHtml(hrs) + '</span>' : '')
            + '</span>';
    }

    /* Таблица «План / Факт по дням»: ОДНА таблица — колонки по всем точкам, плюс
       «Итого» (день) и %. В ячейке точки: факт над планом И бармены, кто работал
       (короткое имя + часы/статус смены) — сразу, без разворота. host — контейнер;
       данные из state.plans/shifts. Месячную сводку пишем в .pf-summary заголовка
       карточки (видна, когда таблица свёрнута). */
    function renderPlanFact(host) {
        if (!host) return;
        var card = host.closest && host.closest('.section-card');
        var sumEl = card && card.querySelector('.pf-summary');
        if (sumEl) sumEl.textContent = '';
        var days = state.plans && state.plans.days;
        if (!days) {
            host.innerHTML = '<div class="pf-empty">' +
                (state.plansLoading ? 'Загружаю план/факт…' : 'Нет данных по плану') + '</div>';
            return;
        }

        var locs = state.locations;
        var daysInMonth = new Date(state.year, state.month, 0).getDate();
        var isEve = (window.Schedule && window.Schedule.isEvening) || function (s) {
            return !!((s.role_name && /втор/i.test(s.role_name))
                || (s.start_time && s.start_time >= '18:00'));
        };
        var shiftsByDay = {};
        state.shifts.forEach(function (s) { (shiftsByDay[s.date] = shiftsByDay[s.date] || []).push(s); });
        var focus = focusLocationId();   // выбранный в полосе бар — его колонка выделена (Р9)

        // Ячейка точки в ОДНУ строку: слева факт «/» план, сразу за ними — бармены
        // (сокращение + часы, если факт есть). Числа и бармен сгруппированы слева,
        // поэтому бармен вплотную к СВОИМ суммам, а не к соседней точке. Цветом
        // выделяем ТОЛЬКО перевыполнение (факт >= план) — зелёным (--success); недобор
        // нейтральный (решение владельца). peopleHtml — для строки «Итого» не передаётся.
        function ttCell(plan, fact, name, isTotal, peopleHtml, locId) {
            var pct = (plan != null && plan > 0 && fact != null) ? Math.round(fact / plan * 100) : null;
            var over = pct != null && pct >= 100;
            var title = name + ': факт ' + (fact != null ? formatMoney(fact) : '—')
                + ' / план ' + (plan != null ? formatMoney(plan) : '—') + (pct != null ? ' (' + pct + '%)' : '');
            return '<td class="pf-tt' + (isTotal ? ' pf-tt-total' : '')
                + (focus != null && locId === focus ? ' pf-focus' : '') + '" title="' + escapeHtml(title) + '">'
                + '<span class="pf-nums"><span class="pf-tt-f' + (over ? ' pf-over' : '') + '">' + formatK(fact) + '</span>'
                + '<span class="pf-tt-p">/' + formatK(plan) + '</span></span>'
                + (peopleHtml || '')
                + '</td>';
        }

        var body = [];
        var sumPlan = 0, sumFact = 0, planOfFactDays = 0, anyPlan = false, anyFact = false;
        var ttSum = {};
        locs.forEach(function (L) { ttSum[L.id] = { p: 0, f: 0, hasP: false, hasF: false }; });

        for (var day = 1; day <= daysInMonth; day++) {
            var ds = dateStr(state.year, state.month, day);
            var d = days[ds] || {};
            var dl = d.locations || {};
            var dayShifts = shiftsByDay[ds] || [];
            var pt = (d.plan_total != null) ? d.plan_total : null;
            var ft = (d.fact_total != null) ? d.fact_total : null;
            if (pt == null && ft == null && !dayShifts.length) continue;

            if (pt != null) { sumPlan += pt; anyPlan = true; }
            if (ft != null) { sumFact += ft; anyFact = true; }
            if (pt != null && ft != null) planOfFactDays += pt;

            var dow = new Date(state.year, state.month - 1, day).getDay();
            var weekend = (dow === 5 || dow === 6);
            var dayPct = (pt != null && pt > 0 && ft != null) ? Math.round(ft / pt * 100) : null;

            var ttTds = locs.map(function (L) {
                var c = dl[L.id] || {};
                var p = (c.plan != null) ? c.plan : null;
                var f = (c.fact != null) ? c.fact : null;
                if (p != null) { ttSum[L.id].p += p; ttSum[L.id].hasP = true; }
                if (f != null) { ttSum[L.id].f += f; ttSum[L.id].hasF = true; }
                // Бармены этой точки за день (день раньше вечера) — сразу за суммами.
                var pplHtml = dayShifts.filter(function (s) { return s.location_id === L.id; })
                    .sort(function (a, b) { return (isEve(a) ? 1 : 0) - (isEve(b) ? 1 : 0); })
                    .map(function (s) { return pfCellPerson(s); }).join('');
                return ttCell(p, f, L.short_name || L.name, false, pplHtml, L.id);
            }).join('');

            body.push(
                '<tr class="pf-day" data-date="' + ds + '">'
                + '<td class="pf-date"><span class="pf-dow' + (weekend ? ' pf-we' : '') + '">'
                    + DAY_NAMES[dow] + '</span> ' + pad2(day) + '.' + pad2(state.month) + '</td>'
                + ttTds
                + ttCell(pt, ft, 'Итого день', true)
                + '<td class="pf-pct">' + pfPctBadge(dayPct) + '</td>'
                + '</tr>'
            );
        }

        // Итоговый % — факт к плану только дней с фактом (как completion на дашборде)
        var totalPct = (planOfFactDays > 0 && anyFact) ? Math.round(sumFact / planOfFactDays * 100) : null;
        if (sumEl) {
            sumEl.textContent = body.length
                ? (anyFact ? formatMoney(sumFact) : '—') + ' / ' + (anyPlan ? formatMoney(sumPlan) : '—')
                  + (totalPct != null ? ' · ' + totalPct + '%' : '')
                : '';
        }

        if (!body.length) {
            host.innerHTML = '<div class="pf-empty">В этом месяце нет ни планов, ни смен</div>';
            return;
        }

        var headTt = locs.map(function (L) {
            return '<th class="pf-tt' + (focus != null && L.id === focus ? ' pf-focus' : '')
                + '" title="' + escapeHtml(L.name) + '">'
                + escapeHtml(L.short_name || L.name) + '</th>';
        }).join('');
        var totalTt = locs.map(function (L) {
            var t = ttSum[L.id];
            return ttCell(t.hasP ? t.p : null, t.hasF ? t.f : null, L.short_name || L.name, true, '', L.id);
        }).join('');
        var totalRow = '<tr class="pf-total"><td>Итого</td>' + totalTt
            + ttCell(anyPlan ? sumPlan : null, anyFact ? sumFact : null, 'Итого месяц', true)
            + '<td class="pf-pct">' + pfPctBadge(totalPct) + '</td></tr>';

        host.innerHTML =
            '<table class="pf-table"><thead><tr>'
            + '<th>Дата</th>' + headTt + '<th class="pf-tt">Итого</th><th class="pf-pct">%</th>'
            + '</tr></thead><tbody>' + body.join('') + totalRow + '</tbody></table>';
    }

    /* Мини-виджет «Выполнение плана»: матрица точки × 3 дня (позавчера/вчера/сегодня).
       Ячейка — % выполнения за день по точке (факт/план), цвет по уровню; строка «Все»
       снизу — агрегат. Берёт state.plans отображаемого месяца (даты вне него — «—»).
       Сегодня — последняя колонка (факт неполный, день не закрыт; см. подпись). */
    function renderRecentCompletion(host) {
        if (!host) return;
        var days = state.plans && state.plans.days;
        if (!days) { host.innerHTML = '<div class="cov-empty">Нет данных</div>'; return; }
        var now = new Date();
        var cols = [2, 1, 0].map(function (off) {
            var dt = new Date(now.getFullYear(), now.getMonth(), now.getDate() - off);
            return {
                off: off,
                d: days[dateStr(dt.getFullYear(), dt.getMonth() + 1, dt.getDate())],
                label: pad2(dt.getDate()) + '.' + pad2(dt.getMonth() + 1)
            };
        });

        // Ячейка %: цвет по уровню, «—» если плана/факта нет
        function cell(plan, fact, today) {
            var pct = (plan != null && plan > 0 && fact != null) ? Math.round(fact / plan * 100) : null;
            if (pct == null) return '<td class="rc-c pf-dim">&mdash;</td>';
            var lvl = pct >= 100 ? 'good' : (pct >= 85 ? 'mid' : 'low');
            return '<td class="rc-c rc-' + lvl + (today ? ' rc-today' : '') + '">' + pct + '%</td>';
        }

        var head = '<tr><th></th>' + cols.map(function (c) {
            return '<th class="rc-h' + (c.off === 0 ? ' rc-today' : '') + '">' + c.label + '</th>';
        }).join('') + '</tr>';

        var rows = state.locations.map(function (L) {
            var tds = cols.map(function (c) {
                var loc = (c.d && c.d.locations && c.d.locations[L.id]) || {};
                return cell(loc.plan != null ? loc.plan : null,
                            loc.fact != null ? loc.fact : null, c.off === 0);
            }).join('');
            return '<tr><td class="rc-name" title="' + escapeHtml(L.name) + '">'
                + escapeHtml(L.short_name || L.name) + '</td>' + tds + '</tr>';
        }).join('');

        var totalTds = cols.map(function (c) {
            return cell((c.d && c.d.plan_total != null) ? c.d.plan_total : null,
                        (c.d && c.d.fact_total != null) ? c.d.fact_total : null, c.off === 0);
        }).join('');

        host.innerHTML =
            '<table class="rc-table"><thead>' + head + '</thead><tbody>'
            + rows
            + '<tr class="rc-all"><td class="rc-name">Все</td>' + totalTds + '</tr>'
            + '</tbody></table>'
            + '<div class="rc-cap">позавчера &middot; вчера &middot; сегодня (сегодня &mdash; идёт)</div>';
    }

    // ==================== UI-мелочи ====================

    // ms — сколько держать сообщение (по умолчанию 2,5 с); длинным предупреждениям
    // нужно больше, иначе их не успеть прочитать.
    function showToast(msg, isError, ms) {
        var toast = document.getElementById('toast');
        if (!toast) return;
        toast.textContent = msg;
        toast.classList.toggle('error', !!isError);
        toast.classList.add('show');
        clearTimeout(toast._timer);
        toast._timer = setTimeout(function () { toast.classList.remove('show'); }, ms || 2500);
    }

    /* text — что грузится («Загружаю график на ноябрь 2026…»), если у страницы есть место
       под подпись (.loading-text); без него остаётся подпись разметки. */
    function showLoading(show, text) {
        var el = document.getElementById('loading');
        if (!el) return;
        el.style.display = show ? 'flex' : 'none';
        var label = el.querySelector('.loading-text');
        if (label && text) label.textContent = text;
    }

    syncMonthFromStrip();

    window.Schedule = {
        state: state,
        api: api,
        MONTH_NAMES: MONTH_NAMES,
        DAY_NAMES: DAY_NAMES,
        dateStr: dateStr,
        todayStr: todayStr,
        calendarTodayStr: calendarTodayStr,
        DAY_ROLLOVER_HOUR: DAY_ROLLOVER_HOUR,
        formatDateHuman: formatDateHuman,
        formatMoney: formatMoney,
        minutesToHhMm: minutesToHhMm,
        parseHoursInput: parseHoursInput,
        kopToRubInput: kopToRubInput,
        kopToRubDisplay: kopToRubDisplay,
        parseRubInput: parseRubInput,
        employeeLabel: employeeLabel,
        employeeShortName: employeeShortName,
        getEmployeeById: getEmployeeById,
        shiftDisplayName: shiftDisplayName,
        shiftLabel: shiftLabel,
        renderLoad: renderLoad,
        renderPlanFact: renderPlanFact,
        renderRecentCompletion: renderRecentCompletion,
        renderWishesReadonly: renderWishesReadonly,
        formatAuditTs: formatAuditTs,
        escapeHtml: escapeHtml,
        loadDictionaries: loadDictionaries,
        loadMonthData: loadMonthData,
        fetchMonthData: fetchMonthData,
        stripMonth: stripMonth,
        syncMonthFromStrip: syncMonthFromStrip,
        focusLocationId: focusLocationId,
        getDayOffEmployees: getDayOffEmployees,
        renderGrid: renderGrid,
        showToast: showToast,
        showLoading: showLoading
    };
})();
