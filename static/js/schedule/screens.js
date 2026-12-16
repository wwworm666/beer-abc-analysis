/* Экраны графика «kultura.os» — новая визуальная ДНК:
     цвет = точка (бар), высота блока = смена (день/вечер), яркость = время
     (прошедшая бледнее и обведена цветом точки), форма рамки = статус (пунктир —
     ждёт факт, красная — конфликт), сегодня — выделенный столбец дня.
   Три рендера на window.Schedule, всё из уже загруженного state (без новых
   запросов): renderLanes (полосы по людям), renderTodayBoard (сегодня вживую),
   renderMyShifts (мобильный «мои смены»). Источник идеи — Claude Design
   «График смен — идеи». Назначение смен и ввод факта живут в edit.js/view.js. */
(function () {
    'use strict';
    var S = window.Schedule;
    if (!S) return;

    // ---------- ДНК: цвета точек, роль, статус ----------

    // Цвет точки по venue_key; запасной — по порядку колонки. Здесь цвета светлой
    // темы. Где светлый цвет тонет на тёмном фоне, у тёмной темы своя ступень —
    // токен --sh-bar-<venue_key> в schedule.css (сейчас только у «Марата»).
    // «Марата» — кофейный (решение владельца 2026-12-13). Фиолетовый сливался с
    // розовым ВО, бирюзовый — с Варш. Свободных оттенков нет: голубой — Варш,
    // розовый — ВО, жёлтый — Крем, зелёный — Лиг, оранжевый и красный — статусы.
    // Поэтому пятая точка отличается светлотой: она темнее остальных.
    var BAR_COLORS = {
        varshavskaya: '#6f93a6', bolshoy: '#c08f9b',
        kremenchugskaya: '#c3a55f', ligovskiy: '#7d9b6b',
        marata: '#6b4e3d'
    };
    var FALLBACK = ['#6f93a6', '#c08f9b', '#c3a55f', '#7d9b6b', '#6b4e3d'];
    var ACCENT = '#c0673a', AMBER = '#c98a32', RED = '#c0492f';
    var NORM_SHIFTS = 15, NORM_HOURS = 113; // месячная норма: смен / часов
    // Норма — фоллбэк. Актуальные значения приходят с бэка
    // (core/schedule_plans.py: SHIFT_NORM/HOURS_NORM) через opts.norms там, где
    // страница их получает; хардкод остаётся только чтобы /schedule работал
    // без нового запроса.

    // Цвета статусов и прозрачности заливки — из CSS-токенов (schedule.css:
    // --sh-ring-*, --sh-hairline, --sh-fill-*), а не из хардкода в JS: инлайновый
    // стиль не переопределяется темой, и в тёмной теме кольца теряли контраст,
    // а тусклая заливка «ждёт факт» исчезала совсем. Читаем один раз за рендер:
    // getComputedStyle на каждый блок календаря — это десятки reflow.
    function themeTokens() {
        var t = { today: ACCENT, nofact: AMBER, conflict: RED,
                  hairline: 'rgba(0,0,0,.08)', fillAhead: 0.9, fillPast: 0.5, bars: {} };
        try {
            var cs = getComputedStyle(document.body);
            var pick = function (name, fallback) {
                var v = (cs.getPropertyValue(name) || '').trim();
                return v || fallback;
            };
            t.today = pick('--sh-ring-today', t.today);
            t.nofact = pick('--sh-ring-nofact', t.nofact);
            t.conflict = pick('--sh-ring-conflict', t.conflict);
            t.hairline = pick('--sh-hairline', t.hairline);
            t.fillAhead = parseFloat(pick('--sh-fill-ahead', t.fillAhead)) || t.fillAhead;
            t.fillPast = parseFloat(pick('--sh-fill-past', t.fillPast)) || t.fillPast;
            // Цвет точки в этой теме: --sh-bar-<venue_key>. Нет токена — BAR_COLORS.
            // Только #rrggbb: цвет разбирается в rgba() для заливки и рамки.
            Object.keys(BAR_COLORS).forEach(function (k) {
                var v = pick('--sh-bar-' + k, '');
                if (/^#[0-9a-f]{6}$/i.test(v)) t.bars[k] = v;
            });
        } catch (e) { /* нет DOM/темы — работаем на фоллбэках */ }
        return t;
    }
    var TH = themeTokens();
    // Переключение темы происходит без перезагрузки (dashboardSetTheme в
    // shared/nav.html меняет data-theme), поэтому токены надо перечитывать.
    if (typeof MutationObserver !== 'undefined') {
        new MutationObserver(function () { TH = themeTokens(); })
            .observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
    }

    function locColor(loc, idx) {
        var k = loc && loc.venue_key;
        return (k && (TH.bars[k] || BAR_COLORS[k])) || FALLBACK[(idx || 0) % FALLBACK.length];
    }
    function locIndex(id) {
        var L = S.state.locations;
        for (var i = 0; i < L.length; i++) if (L[i].id === id) return i;
        return -1;
    }
    function locById(id) {
        var L = S.state.locations;
        for (var i = 0; i < L.length; i++) if (L[i].id === id) return L[i];
        return null;
    }
    function colorById(id) {
        var i = locIndex(id);
        return i < 0 ? '#9a8f7f' : locColor(S.state.locations[i], i);
    }
    function rgba(hex, a) {
        var n = parseInt(hex.slice(1), 16);
        return 'rgba(' + ((n >> 16) & 255) + ',' + ((n >> 8) & 255) + ',' + (n & 255) + ',' + a + ')';
    }
    function pad2(n) { return n < 10 ? '0' + n : '' + n; }
    function esc(s) { return S.escapeHtml(s == null ? '' : String(s)); }

    // Вечер: роль «второй …» или старт >= 18:00 (как пресет кисти «Вечер» и .ics).
    // Единый порог во всём приложении, иначе сегментация день/вечер недетерминирована
    // (смена 16:00-17:59 не считается вечером).
    function isEvening(shift) {
        if (shift.role_name && /втор/i.test(shift.role_name)) return true;
        if (shift.start_time && shift.start_time >= '18:00') return true;
        return false;
    }
    // Статус смены: conflict > today > (прошлое: done|nofact) > soon.
    function shiftStatus(shift, today) {
        var ds = shift.date;
        if (S.getDayOffEmployees(ds).indexOf(shift.employee_name) !== -1) return 'conflict';
        if (ds === today) return 'today';
        if (ds < today) return shift.fact_minutes != null ? 'done' : 'nofact';
        return 'soon';
    }
    // Статус смены — ФОРМОЙ рамки, а не оттенком. Раньше «сегодня», «ждёт факт» и
    // «конфликт» были тремя тёплыми кольцами (терракот / янтарь / красный) одной
    // толщины и на экране не различались. Теперь: ждёт факт — янтарный пунктир,
    // конфликт (смена в день, когда просил выходной) — сплошная красная рамка; у
    // остальных статусов рамки нет ('' — вызывающий ставит свою волосяную). «Сегодня» —
    // не состояние смены, а день: его выделяет столбец (сетка) или рамка ячейки
    // (календарь), сама смена рисуется как предстоящая. Одна функция для сетки,
    // легенды и календаря — образец в легенде не разойдётся с клеткой.
    function statusBorder(st) {
        if (st === 'nofact') return '2px dashed ' + TH.nofact;
        if (st === 'conflict') return '2px solid ' + TH.conflict;
        return '';
    }
    // Волосяная рамка блока в сетке без статуса (и у образцов легенды).
    var EDGE = '1px solid rgba(0,0,0,.06)';
    // Прошедшая смена без статуса (отработана) обведена полным цветом точки.
    // Бледная заливка значит «прошла», обводка показывает, чья это точка. Без неё
    // бледный тёмный цвет похож на яркий чужой: бледный фиолетовый «Марата»
    // читался как яркий ВО (2026-12-13). У «ждёт факт» и конфликта рамка статуса
    // важнее. dimmed — выбран другой бар: обводка приглушается вместе с заливкой.
    function pastEdge(col, dimmed) {
        return '1.5px solid ' + rgba(col, dimmed ? DIM : 1);
    }
    // Яркость = время: сегодня и впереди — ярко, прошедшая смена — бледнее
    // (прозрачность заливки — токены темы --sh-fill-ahead / --sh-fill-past).
    function fillAlpha(ds, today) {
        return ds < today ? TH.fillPast : TH.fillAhead;
    }
    function blockStyle(col, op, eve, st) {
        return 'height:' + (eve ? '56%' : '100%') + ';background:' + rgba(col, op)
            + ';border:' + (statusBorder(st) || '1px solid ' + TH.hairline);
    }
    // Метка дыры в «Покрытии точек» (подвал сетки и легенда): капсула размера смены в
    // красной обводке, внутри — цвета точек без дневной смены равными долями. Размер
    // один при любом числе точек — строка ровная; рисуются только дыры, а не всё
    // покрытие, иначе сигнал тонет среди закрытых точек. dims[i] — доля приглушена
    // (выбран другой бар).
    function holeMark(cols, dims) {
        return '<span class="el-hcap">' + cols.map(function (c, i) {
            // штриховка цветом точки — «пустое место этой точки», как штриховка выходного;
            // сплошная заливка в красной рамке читалась бы как смена-конфликт
            return '<span style="background:repeating-linear-gradient(135deg,' + c + ' 0 2.5px,'
                + rgba(c, 0.22) + ' 2.5px 5px)' + (dims && dims[i] ? ';opacity:' + DIM : '') + '"></span>';
        }).join('') + '</span>';
    }

    function empKey(shiftOrEmp) {
        return shiftOrEmp.employee_id || shiftOrEmp.id || shiftOrEmp.employee_name;
    }
    // Смены сотрудника в загруженном месяце.
    function shiftsOf(emp) {
        var byId = emp.id;
        return S.state.shifts.filter(function (s) {
            return byId ? s.employee_id === byId : s.employee_name === emp.name;
        });
    }
    // Строки сетки месяца: [{ emp, shifts }]. Сначала активные сотрудники реестра,
    // за ними — все, у кого в загруженном месяце есть смены, но кого среди активных
    // нет (сняли галочку «Активен»: уволили, перевели). У таких emp.hidden = true.
    // Галочка значит «не показывать в новых месяцах», а не «стереть из истории»
    // (решение владельца 2026-12-16: «увольняем человека, убираю его со следующего
    // месяца, а он пропадает за всё время»). Раньше снятый пропадал из сетки во всех
    // месяцах вместе со сменами, а «Покрытие точек» эти смены считало: дыры нет, но и
    // человека не видно. Каждая строка несёт ровно свои смены — клик по клетке берёт их же.
    function gridRows() {
        var claimed = {};
        var rows = (S.state.employees || []).map(function (emp) {
            var mine = shiftsOf(emp);
            mine.forEach(function (s) { claimed[s.id] = true; });
            return { emp: emp, shifts: mine };
        });
        var extra = {}, keys = [];
        (S.state.shifts || []).forEach(function (s) {
            if (claimed[s.id]) return;
            var key = s.employee_id ? 'id:' + s.employee_id : 'nm:' + s.employee_name;
            if (!extra[key]) {
                extra[key] = { emp: { id: s.employee_id || null, name: s.employee_name, hidden: true },
                               shifts: [] };
                keys.push(key);
            }
            extra[key].shifts.push(s);
        });
        keys.sort(function (a, b) {
            return String(extra[a].emp.name).localeCompare(String(extra[b].emp.name), 'ru');
        });
        return rows.concat(keys.map(function (k) { return extra[k]; }));
    }
    // Смены одной клетки (человек × день) по порядку: дневные, потом вечерние; внутри
    // слота — по времени начала и id. Первая — та, что открывается кликом мимо плашек.
    function cellOrder(list) {
        return list.slice().sort(function (a, b) {
            var ea = isEvening(a) ? 1 : 0, eb = isEvening(b) ? 1 : 0;
            if (ea !== eb) return ea - eb;
            var ta = a.start_time || '', tb = b.start_time || '';
            if (ta !== tb) return ta < tb ? -1 : 1;
            return (a.id || 0) - (b.id || 0);
        });
    }
    function daysInMonth() { return new Date(S.state.year, S.state.month, 0).getDate(); }
    // Точка выбранного в полосе бара (ответ владельца Р9): график держит ВСЕ точки — это
    // планирование, — а выбранную выделяет, остальные приглушает. null — «Все бары».
    function focusLoc() { return S.focusLocationId ? S.focusLocationId() : null; }
    // Доля яркости заливки смен других точек, когда выбран бар. Рамка статуса (сегодня, ждёт
    // факт, конфликт) остаётся полной: приглушаем точку, а не предупреждение.
    var DIM = 0.35;
    function dows(dow) { return ['Вс', 'Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб'][dow]; }
    function isWeekend(dow) { return dow === 5 || dow === 6; } // пт/сб

    // ============================================================
    // ЭКРАН 1 — Полосы по людям
    // ============================================================
    function renderLanes(host) {
        if (!host) return;
        var today = S.todayStr();
        var dim = daysInMonth();
        var days = [];
        for (var d = 1; d <= dim; d++) {
            var dow = new Date(S.state.year, S.state.month - 1, d).getDay();
            var ds = S.dateStr(S.state.year, S.state.month, d);
            days.push({ d: d, dow: dow, ds: ds, today: ds === today, wknd: isWeekend(dow) });
        }

        // шапка дней
        var head = '<div class="ln-row ln-head">'
            + '<div class="ln-name">СОТРУДНИК</div><div class="ln-cells">'
            + days.map(function (x) {
                var cls = 'ln-dh' + (x.today ? ' is-today' : (x.wknd ? ' is-wknd' : ''));
                return '<div class="' + cls + '"><span class="ln-dow">' + dows(x.dow)
                    + '</span><span class="ln-dt">' + pad2(x.d) + '</span></div>';
            }).join('')
            + '</div><div class="ln-gauge-h">ПЛАН / ФАКТ</div></div>';

        var rows = S.state.employees.map(function (emp) {
            var mine = shiftsOf(emp);
            var byDate = {};
            mine.forEach(function (s) { if (!byDate[s.date]) byDate[s.date] = s; });

            var maxRun = 0, run = 0;
            var cells = days.map(function (x) {
                var s = byDate[x.ds];
                if (s) { run++; if (run > maxRun) maxRun = run; } else { run = 0; }
                var cCls = 'ln-c' + (x.today ? ' is-today' : '');
                if (!s) return '<div class="' + cCls + '"><span class="ln-empty"></span></div>';
                var st = shiftStatus(s, today);
                var col = colorById(s.location_id);
                var eve = isEvening(s);
                var op = fillAlpha(s.date, today);
                var style = blockStyle(col, op, eve, st);
                var loc = locById(s.location_id);
                var title = emp.name + ' · ' + (loc ? loc.short_name || loc.name : '')
                    + ' · ' + (eve ? 'вечер' : 'день')
                    + (s.start_time ? ' · с ' + s.start_time : '')
                    + (s.fact_minutes != null ? ' · факт ' + S.minutesToHhMm(s.fact_minutes) : '');
                return '<div class="' + cCls + '"><span class="ln-slot"><span class="ln-blk" data-shift-id="' + esc(s.id)
                    + '" title="' + esc(title) + '" style="' + style + '"></span></span></div>';
            }).join('');

            var month = mine.length;
            var factMin = 0;
            mine.forEach(function (s) { if (s.fact_minutes != null) factMin += s.fact_minutes; });
            var factH = Math.round(factMin / 60);
            var over = month > NORM_SHIFTS, streak = maxRun >= 6;
            var gColor = over ? TH.nofact : (streak ? TH.today : '#5e8c4a');
            var gPct = Math.min(100, Math.round(month / NORM_SHIFTS * 100));
            var flag = streak
                ? '<span class="ln-flag" title="' + maxRun + ' смен подряд — переработка">!</span>' : '';

            return '<div class="ln-row">'
                + '<div class="ln-name"><span class="ln-ini">' + esc(S.employeeLabel(emp.name))
                + '</span><span class="ln-nm">' + esc(S.employeeShortName(emp.name)) + '</span>' + flag + '</div>'
                + '<div class="ln-cells">' + cells + '</div>'
                + '<div class="ln-gauge"><span class="ln-bar"><span style="width:' + gPct
                + '%;background:' + gColor + '"></span></span>'
                + '<span class="ln-pf">'
                + '<span class="ln-pf-l">' + NORM_SHIFTS + '/<b style="color:' + gColor + '">' + month + '</b> см</span>'
                + '<span class="ln-pf-l">' + NORM_HOURS + '/<b>' + factH + '</b> ч</span>'
                + '</span></div>'
                + '</div>';
        }).join('');

        host.innerHTML = '<div class="ln-tbl">' + head + rows + '</div>';

        // клик по блоку — ввод факта (как по чипу в старой сетке)
        if (S._onScreenShiftClick) {
            host.querySelectorAll('.ln-blk').forEach(function (el) {
                el.addEventListener('click', function () {
                    var sh = S.state.shifts.filter(function (s) { return String(s.id) === el.dataset.shiftId; })[0];
                    if (sh) S._onScreenShiftClick(sh);
                });
            });
        }
    }

    // ============================================================
    // ЭКРАН 2 — Сегодня вживую
    // ============================================================
    function dayData(ds) {
        return (S.state.plans && S.state.plans.days && S.state.plans.days[ds]) || null;
    }
    function planPct(ds, locId) {
        var dd = dayData(ds); if (!dd || !dd.locations) return null;
        var c = dd.locations[locId]; if (!c || c.plan == null || !c.plan || c.fact == null) return null;
        return Math.round(c.fact / c.plan * 100);
    }
    function dayCell(ds, locId) {
        var dd = dayData(ds); if (!dd || !dd.locations) return null;
        return dd.locations[locId] || null;
    }

    // Выбранный день борда (по умолчанию сегодня). Стрелки ‹ › листают день в
    // пределах загруженного месяца — данные уже в state, без новых запросов.
    var boardDate = null;
    function clampBoardDate() {
        var today = S.todayStr();
        var prefix = S.state.year + '-' + pad2(S.state.month);
        var dim = daysInMonth();
        if (!boardDate || boardDate.indexOf(prefix) !== 0) {
            boardDate = today.indexOf(prefix) === 0 ? today : S.dateStr(S.state.year, S.state.month, 1);
        }
        var d = +boardDate.slice(8, 10);
        if (d < 1) boardDate = S.dateStr(S.state.year, S.state.month, 1);
        else if (d > dim) boardDate = S.dateStr(S.state.year, S.state.month, dim);
        return boardDate;
    }

    function renderTodayBoard(host) {
        if (!host) return;
        var today = S.todayStr();
        var ds = clampBoardDate();
        var p = ds.split('-');
        var dt = new Date(+p[0], +p[1] - 1, +p[2]);
        var prev = S.dateStr(dt.getFullYear(), dt.getMonth() + 1, dt.getDate() - 1);
        var dim = daysInMonth(), dnum = +p[2];
        var isToday = ds === today, isPast = ds < today;

        var tag = isToday ? '<span class="tb-tag">смены идут</span>'
            : '<span class="tb-tag tb-tag-mut">' + (isPast ? 'смены закрыты' : 'план') + '</span>';
        var head = '<div class="tb-head">'
            + '<button class="tb-nav' + (dnum <= 1 ? ' is-disabled' : '') + '" data-step="-1" title="День назад">‹</button>'
            + '<span class="tb-live' + (isToday ? '' : ' tb-live-off') + '"></span>'
            + '<span class="tb-date">' + dows(dt.getDay()) + ' · ' + p[2] + '.' + p[1] + '</span>'
            + '<button class="tb-nav' + (dnum >= dim ? ' is-disabled' : '') + '" data-step="1" title="День вперёд">›</button>'
            + tag + '<span class="tb-os" data-kultura-logo="wordmark">'
            + '<svg class="kultura-logo-svg" role="img" aria-label="kultura.os"></svg></span></div>';

        var focus = focusLoc();
        var cards = S.state.locations.map(function (loc, i) {
            var col = locColor(loc, i);
            var focusCls = focus == null ? '' : (loc.id === focus ? ' is-focus' : ' is-dim');
            var dayList = S.state.shifts.filter(function (s) {
                return s.date === ds && s.location_id === loc.id;
            });
            var dayS = dayList.filter(function (s) { return !isEvening(s); })[0];
            var eveS = dayList.filter(function (s) { return isEvening(s); })[0];
            // Имена бармена(ов) точки — в ОДНУ строку: дневной + вечерний через «/».
            // Цвет точки сохраняет смысл (день — зелёный, вечер — янтарный).
            function personChip(s, dot) {
                var t = s.start_time ? '<span class="tb-pt">' + esc(s.start_time) + '</span>' : '';
                return '<span class="tb-pdot" style="background:' + dot + '"></span>'
                    + '<span class="tb-pn">' + esc(S.employeeShortName(s.employee_name)) + '</span>' + t;
            }
            function peopleLine() {
                var chips = [];
                if (dayS) chips.push(personChip(dayS, '#5e8c4a'));
                if (eveS) chips.push(personChip(eveS, '#c98a32'));
                if (!chips.length) {
                    return '<div class="tb-person tb-empty"><span class="tb-pdot"'
                        + ' style="background:var(--text-tertiary)"></span><span class="tb-pn">—</span></div>';
                }
                return '<div class="tb-person tb-people">'
                    + chips.join('<span class="tb-psep">/</span>') + '</div>';
            }
            var pct = planPct(ds, loc.id);
            var yp = planPct(prev, loc.id);
            var w = pct == null ? 3 : Math.max(3, Math.min(100, pct));
            var prevLbl = isToday ? 'вчера' : (prev.slice(8, 10) + '.' + prev.slice(5, 7));
            // суммы в рублях план/факт за день (под процентом)
            var cell = dayCell(ds, loc.id);
            var moneyHtml = '';
            if (cell && (cell.fact != null || cell.plan != null)) {
                moneyHtml = '<div class="tb-money">факт <b>'
                    + (cell.fact != null ? S.formatMoney(cell.fact) : '—') + '</b> / план '
                    + (cell.plan != null ? S.formatMoney(cell.plan) : '—') + ' ₽</div>';
            }
            return '<div class="tb-card' + focusCls + '">'
                + '<div class="tb-bar"><span class="tb-sq" style="background:' + col + '"></span>'
                + '<span class="tb-bn">' + esc(loc.short_name || loc.name) + '</span></div>'
                + peopleLine()
                + '<div class="tb-prog"><span style="width:' + w + '%"></span></div>'
                + '<div class="tb-foot"><span>факт <b>' + (pct == null ? '—' : pct + '%') + '</b>'
                + (isToday ? ' идёт' : '') + '</span>'
                + '<span class="tb-y">' + prevLbl + ' ' + (yp == null ? '—' : yp + '%') + '</span></div>'
                + moneyHtml
                + '</div>';
        }).join('');

        host.innerHTML = '<div class="tb-card-wrap">' + head
            + '<div class="tb-grid">' + cards + '</div></div>';
        // Логотип в шапке борда — тот же «kultura.os», что в шапке сайта (static/logo.js, docs/brand.md).
        if (window.KulturaLogo) window.KulturaLogo.init();

        // листание дня — перерисовать борд на месте (без запросов)
        host.querySelectorAll('.tb-nav').forEach(function (el) {
            el.addEventListener('click', function () {
                if (el.classList.contains('is-disabled')) return;
                var nd = +boardDate.slice(8, 10) + (+el.dataset.step);
                if (nd < 1 || nd > dim) return;
                boardDate = S.dateStr(S.state.year, S.state.month, nd);
                renderTodayBoard(host);
            });
        });
    }

    // ============================================================
    // ЭКРАН 3 — Мобильный «мои смены»
    // ============================================================
    // Личный экран бармена: месяц-календарь (Пн→Вс) с блоком-сменой в каждом
    // дне (цвет = точка, высота = день/вечер, рамка = статус), сводка
    // смены/часы/без факта, мини-легенда и карточка выбранного дня с действием
    // (ввести факт / отметить конец смены / править факт). Источник идеи —
    // Claude Design «График смен — идеи» (мобильный экран).
    var DOW_HDR = ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс'];

    // Блок-смена внутри ячейки календаря (px, не %): высота — день/вечер,
    // ширина — день/вечер, форма рамки — статус (пунктир — ждёт факт, красная —
    // конфликт), яркость — время.
    function calBarStyle(col, st, eve, flat, past) {
        // flat — вид личной страницы /me: плотная плашка цвета точки без рамки
        // (макет владельца). Здесь только цвет и размер. Остальное делает CSS
        // страницы по классам ячейки (calendarHtml): прошедшая смена (.is-past)
        // бледнее, как на /schedule, а статус (.st-nofact / .st-conflict) —
        // кольцо ячейки. Прозрачность в CSS, а не инлайном: у тёмной темы своя.
        if (flat) {
            return 'width:100%;height:' + (eve ? '9px' : '17px')
                + ';border-radius:5px;background:' + col;
        }
        // Яркость = время, как в сетке: прошедшая смена (отработана, ждёт факт,
        // прошедший конфликт) бледнее, сегодня и впереди — ярко. Статус — формой
        // рамки (statusBorder): ждёт факт — пунктир, конфликт — красная. Сегодня
        // рамкой плашки не отмечается: день уже обведён рамкой ячейки (.is-today).
        // Отработанная смена, как в сетке, обведена полным цветом точки (pastEdge).
        // В тёмной теме прозрачности поднимаются множителем: 45% цвета на тёмном
        // фоне почти не видно (тёмная тема узнаётся по токену --sh-fill-ahead = 1).
        var k = TH.fillAhead > 0.95 ? 1.6 : 1;
        var a = function (v) { return Math.min(1, v * k); };
        var bg = rgba(col, a(past ? 0.45 : 0.9));
        var bd = statusBorder(st) || (past ? pastEdge(col) : '1px solid ' + TH.hairline);
        return 'width:' + (eve ? '58%' : '100%') + ';height:' + (eve ? '9px' : '17px')
            + ';background:' + bg + ';border:' + bd;
    }

    function renderMyShifts(host, opts) {
        if (!host) return;
        opts = opts || {};
        var today = S.todayStr();
        var year = S.state.year, month = S.state.month;
        // найти сотрудника: по iiko_id (привязка аккаунта) или по имени. Ищем среди
        // строк сетки (gridRows): снятый с графика человек видит свои смены в тех
        // месяцах, где они есть, — как и в сетке.
        var emp = null;
        var people = gridRows().map(function (r) { return r.emp; });
        if (opts.employeeIikoId) {
            emp = people.filter(function (e) { return e.id === opts.employeeIikoId; })[0];
        }
        if (!emp && opts.employeeName) {
            emp = people.filter(function (e) { return e.name === opts.employeeName; })[0];
        }
        if (!emp) {
            host.innerHTML = '<div class="ms-note">Аккаунт не привязан к сотруднику — личный график недоступен.</div>';
            return;
        }
        var mine = shiftsOf(emp);
        var byDate = {};
        mine.forEach(function (s) { if (!byDate[s.date]) byDate[s.date] = s; });
        var locName = function (id) { var l = locById(id); return l ? (l.short_name || l.name) : ''; };
        function offReqOn(ds) { return S.getDayOffEmployees(ds).indexOf(emp.name) !== -1; }

        var dim = daysInMonth();
        var monthPrefix = year + '-' + pad2(month);
        var todayInMonth = today.indexOf(monthPrefix) === 0;

        // сводка месяца
        var monthCount = mine.length;
        var factMin = 0;
        mine.forEach(function (s) { if (s.fact_minutes != null) factMin += s.fact_minutes; });
        var factH = Math.round(factMin / 60);
        var noFact = mine.filter(function (s) { return s.date < today && s.fact_minutes == null; }).length;

        // точки сотрудника (для подзаголовка и мини-легенды)
        var venueIdx = [];
        mine.forEach(function (s) { var i = locIndex(s.location_id); if (i >= 0 && venueIdx.indexOf(i) === -1) venueIdx.push(i); });
        venueIdx.sort(function (a, b) { return a - b; });

        // выбранный день по умолчанию: сегодня (если месяц текущий), иначе первый
        // день без факта, иначе первая смена, иначе 1.
        var selN;
        if (todayInMonth) selN = +today.slice(8, 10);
        else {
            var firstNoFact = mine.filter(function (s) { return s.date < today && s.fact_minutes == null; })
                .sort(function (a, b) { return a.date < b.date ? -1 : 1; })[0];
            var firstShift = mine.slice().sort(function (a, b) { return a.date < b.date ? -1 : 1; })[0];
            selN = firstNoFact ? +firstNoFact.date.slice(8, 10)
                : (firstShift ? +firstShift.date.slice(8, 10) : 1);
        }

        // ---- статические части (шапка, сводка, легенда, действия) ----
        var venues = venueIdx.map(function (i) { return S.state.locations[i].short_name || S.state.locations[i].name; });
        var sub = esc(emp.name) + (venues.length ? ' · ' + esc(venues.join(' · ')) : '');
        // Шапка блока. По умолчанию — аватар с именем («мои смены» внутри
        // /schedule). opts.monthTitle — вид личной страницы: имя и точки уже
        // стоят в шапке страницы, поэтому здесь только месяц и счётчик смен.
        var headHtml;
        if (opts.monthTitle) {
            headHtml = '<div class="ms-month"><span class="ms-month-n">'
                + esc(S.MONTH_NAMES[month - 1] + ' ' + year) + '</span>'
                + '<span class="ms-month-sp"></span>'
                + '<span class="ms-month-c">' + monthCount + ' '
                + (monthCount === 1 ? 'смена' : (monthCount > 1 && monthCount < 5 ? 'смены' : 'смен'))
                + '</span></div>';
        } else {
            headHtml = '<div class="ms-top"><div class="ms-av">' + esc(S.employeeLabel(emp.name)) + '</div>'
                + '<div class="ms-tt"><div class="ms-t">Мои смены</div><div class="ms-sub">' + sub + '</div></div></div>';
        }

        // Нормы месяца: с бэка (core/schedule_plans.py) через opts.norms, иначе
        // фоллбэк-константы — чтобы одно и то же число не жило в двух местах.
        var normShifts = (opts.norms && opts.norms.shift_norm) || NORM_SHIFTS;
        var normHours = (opts.norms && opts.norms.hours_norm) || NORM_HOURS;
        var overShifts = monthCount > normShifts;
        var chipsHtml = '<div class="ms-chips">'
            + '<div class="ms-chip"><div class="ms-ck">смены</div><div class="ms-cv"' + (overShifts ? ' style="color:' + TH.nofact + '"' : '') + '>'
            + monthCount + '<span class="ms-cn2">/' + normShifts + '</span></div></div>'
            + '<div class="ms-chip"><div class="ms-ck">часы</div><div class="ms-cv">'
            + factH + '<span class="ms-cn2">/' + normHours + '</span></div></div>'
            + '<div class="ms-chip' + (noFact ? ' ms-chip-warn' : '') + '"><div class="ms-ck">без факта</div>'
            + '<div class="ms-cv"' + (noFact ? ' style="color:' + TH.nofact + '"' : '') + '>' + noFact + '</div></div>'
            + '</div>';

        // мини-легенда: точки сотрудника + смысл высоты/колец
        var legVenues = venueIdx.map(function (i) {
            var loc = S.state.locations[i];
            return '<span class="ms-lgi"><span class="ms-lgsq" style="background:' + locColor(loc, i)
                + '"></span>' + esc(loc.short_name || loc.name) + '</span>';
        }).join('');
        // Цвет колец — классами, не инлайном: у /me свои цвета колец (me.css),
        // и легенда обязана совпадать с тем, что нарисовано в ячейках.
        // Конфликт — только если он в месяце есть: редкий пункт не должен
        // постоянно занимать строку. «Ждёт факт» на /me (flat) — кольцо ячейки
        // (me.css), на /schedule — пунктирная рамка плашки (statusBorder).
        var hasConflict = mine.some(function (s) { return shiftStatus(s, today) === 'conflict'; });
        var legendHtml = '<div class="ms-leg">' + legVenues
            + '<span class="ms-lgi">высота — день/вечер</span>'
            + '<span class="ms-lgi">бледная — прошла</span>'
            + '<span class="ms-lgi ms-lg-today">кольцо — сегодня</span>'
            + '<span class="ms-lgi ms-lg-nofact">' + (opts.flatBars ? 'кольцо' : 'пунктир') + ' — ждёт факт</span>'
            + (hasConflict ? '<span class="ms-lgi ms-lg-conflict">' + (opts.flatBars ? 'кольцо' : 'рамка')
                + ' — конфликт с выходным</span>' : '')
            + '<span class="ms-lgi"><span class="ms-lgoff"></span>выходной по заявке</span>'
            + '</div>';

        // Действия: «Запросить/Отменить выходной» на выбранный день + .ics.
        // Текст и data-off зависят от выбранного дня (строится в paint).
        function actsHtml(sel) {
            var ds = S.dateStr(year, month, sel);
            var off = offReqOn(ds);
            return '<div class="ms-acts"><div class="ms-act ms-act-out" data-ds="' + ds
                + '" data-off="' + (off ? '1' : '') + '">'
                + (off ? 'Отменить выходной' : 'Запросить выходной') + '</div>'
                + (opts.icsHref ? '<a class="ms-act ms-act-ics" href="' + esc(opts.icsHref) + '">.ics</a>' : '')
                + '</div>';
        }

        // ---- календарь (зависит от выбранного дня) ----
        function calendarHtml(sel) {
            var firstDow = new Date(year, month - 1, 1).getDay();
            var lead = (firstDow + 6) % 7; // понедельник = 0
            var cells = DOW_HDR.map(function (d, i) {
                return '<div class="ms-wd' + (i >= 5 ? ' is-wknd' : '') + '">' + d + '</div>';
            }).join('');
            for (var b = 0; b < lead; b++) cells += '<div class="ms-cell ms-blank"></div>';
            for (var n = 1; n <= dim; n++) {
                var ds = S.dateStr(year, month, n);
                var dow = new Date(year, month - 1, n).getDay();
                var wknd = isWeekend(dow);
                var isToday = ds === today;
                var isSel = n === sel;
                var s = byDate[ds];
                var off = !s && offReqOn(ds);
                var st = s ? shiftStatus(s, today) : '';
                // st-<статус> и is-past — для CSS личной страницы (кольцо ячейки
                // и бледность прошедшей плашки). На /schedule статус рисует сама
                // плашка, правил для этих классов там нет.
                var cls = 'ms-cell' + (isToday ? ' is-today' : '') + (isSel ? ' is-sel' : '')
                    + (st ? ' st-' + st : '') + (s && ds < today ? ' is-past' : '');
                var numCls = 'ms-cnum' + (isToday ? ' is-today' : (wknd ? ' is-wknd' : ''));
                var inner;
                if (s) {
                    var col = colorById(s.location_id), eve = isEvening(s);
                    inner = '<span class="ms-cbar" style="'
                        + calBarStyle(col, st, eve, opts.flatBars, ds < today) + '"></span>';
                } else if (off) {
                    inner = '<span class="ms-coff"></span>';
                } else {
                    inner = '';
                }
                cells += '<div class="' + cls + '" data-n="' + n + '">'
                    + '<span class="' + numCls + '">' + n + '</span>'
                    + '<span class="ms-cwrap">' + inner + '</span></div>';
            }
            return '<div class="ms-cal">' + cells + '</div>';
        }

        // ---- карточка выбранного дня ----
        // Подписи статусов; цвета пилюль — в CSS (.ms-pill.is-*), чтобы тёмная
        // тема их видела. Раньше пары HEX подставлялись инлайном из JS.
        var PILL = {
            done: 'отработана',
            nofact: 'ждёт факт',
            soon: 'предстоит',
            today: 'идёт сейчас',
            conflict: 'конфликт'
        };
        function detailHtml(sel) {
            var ds = S.dateStr(year, month, sel);
            var dow = new Date(year, month - 1, sel).getDay();
            var s = byDate[ds];
            var dateLbl = dows(dow) + ' · ' + pad2(sel) + '.' + pad2(month);
            // На личной странице выбранный день по умолчанию — сегодня, и
            // заголовок «ВЫБРАННЫЙ ДЕНЬ» там читается канцелярски.
            var lbl = ds === today ? 'МОЯ СМЕНА СЕГОДНЯ' : 'ВЫБРАННЫЙ ДЕНЬ';
            var out = '<div class="ms-lbl">' + lbl + '</div>';
            if (s) {
                var st = shiftStatus(s, today), eve = isEvening(s), col = colorById(s.location_id);
                var pillText = PILL[st] || '';
                var role = eve ? 'вечер · второй бармен' : 'день · бармен';
                var hours = st === 'done' ? 'факт ' + S.minutesToHhMm(s.fact_minutes)
                    : (st === 'nofact' ? 'часы не введены' : '');
                // Касса сдаётся дневным барменом. Пометка «не сдана» — для дневной
                // смены без наличных на конец (сегодня или в прошлом, не в будущем).
                var cashMissing = !isEvening(s) && s.cash_end_kop == null && st !== 'soon';
                var cashWarn = cashMissing ? '<div class="ms-cashwarn">Касса не сдана</div>' : '';
                // кнопка действия
                var btn = '';
                if (st === 'nofact') btn = '<div class="ms-dbtn ms-dbtn-warn" data-act="fact" data-shift-id="' + esc(s.id) + '">Закрыть смену — часы и касса</div>';
                else if (st === 'today') btn = '<div class="ms-dbtn ms-dbtn-dark" data-act="fact" data-shift-id="' + esc(s.id) + '">Отметить конец смены</div>';
                else if (st === 'done') btn = '<div class="ms-dbtn" data-act="fact" data-shift-id="' + esc(s.id) + '">Факт ' + S.minutesToHhMm(s.fact_minutes) + ' · править</div>';
                return out + '<div class="ms-card' + (st === 'today' ? ' ms-today' : '') + '">'
                    + '<div class="ms-drow"><span class="ms-dd">' + esc(dateLbl) + '</span>'
                    + '<span class="ms-pill is-' + st + '">' + esc(pillText) + '</span></div>'
                    + '<div class="ms-dwho"><span class="ms-dsq" style="background:' + col + '"></span>'
                    + '<span class="ms-dpt">' + esc(locName(s.location_id)) + '</span>'
                    + '<span class="ms-drole">' + role + '</span></div>'
                    + '<div class="ms-dmeta">' + (s.start_time ? '<span>старт ' + esc(s.start_time) + '</span>' : '')
                    + (hours ? '<span class="ms-dh">' + esc(hours) + '</span>' : '') + '</div>'
                    + cashWarn + btn + '</div>';
            }
            // выходной / не назначено
            var off = offReqOn(ds);
            return out + '<div class="ms-card">'
                + '<div class="ms-drow"><span class="ms-dd">' + esc(dateLbl) + '</span>'
                + '<span class="ms-pill is-off">' + (off ? 'выходной по заявке' : 'выходной') + '</span></div>'
                + '<div class="ms-doff">' + (off
                    ? 'Вы подали заявку на выходной — смена не назначена.'
                    : 'Смена не назначена. Можно подать пожелание выйти в этот день.') + '</div></div>';
        }

        // ---- сборка + перерисовка по выбранному дню ----
        function paint() {
            // opts.dayFirst — карточка дня и действия ПЕРЕД сводкой месяца.
            // На /me бармен приходит с одним вопросом («во сколько начинаю» или
            // «чем закрываю»), и главная кнопка обязана быть в первом экране без
            // скролла: календарь занимает 5-6 строк по 44px. На /schedule флага
            // нет, порядок там прежний.
            // opts.chips === false — сводку месяца рисует страница (плитки
            // СМЕНЫ/ЧАСЫ/БЕЗ ФАКТА в макете /me), чтобы числа не дублировались.
            var chips = opts.chips === false ? '' : chipsHtml;
            host.innerHTML = opts.dayFirst
                ? headHtml + detailHtml(selN) + actsHtml(selN) + chips
                    + calendarHtml(selN) + legendHtml
                : headHtml + chips + calendarHtml(selN) + legendHtml
                    + detailHtml(selN) + actsHtml(selN);
            // выбор дня; если в этот день есть смена — сразу открыть окно
            // закрытия смены (часы + касса), не только через кнопку в карточке.
            host.querySelectorAll('.ms-cell[data-n]').forEach(function (el) {
                el.addEventListener('click', function () {
                    selN = +el.dataset.n;
                    paint();
                    var sh = byDate[S.dateStr(year, month, selN)];
                    if (sh && S._onScreenShiftClick) S._onScreenShiftClick(sh);
                });
            });
            // запрос/снятие выходного на выбранный день
            if (opts.onDayOffToggle) {
                host.querySelectorAll('.ms-act-out[data-ds]').forEach(function (el) {
                    el.addEventListener('click', function () {
                        opts.onDayOffToggle(emp.name, el.dataset.ds, el.dataset.off === '1');
                    });
                });
            }
            // кнопка действия в карточке дня — ввод/правка факта
            if (S._onScreenShiftClick) {
                host.querySelectorAll('.ms-dbtn[data-act="fact"]').forEach(function (el) {
                    el.addEventListener('click', function () {
                        var sh = S.state.shifts.filter(function (s) { return String(s.id) === el.dataset.shiftId; })[0];
                        if (sh) S._onScreenShiftClick(sh);
                    });
                });
            }
        }
        paint();

        // Сводка наружу: страница строит из неё свои плитки и подпись в шапке.
        // Второй раз считать те же числа нельзя — разъедутся.
        return {
            employee: emp, name: emp.name, label: S.employeeLabel(emp.name),
            shifts: monthCount, hours: factH, noFact: noFact,
            shiftNorm: normShifts, hoursNorm: normHours,
            venues: venueIdx.map(function (i) {
                var l = S.state.locations[i];
                return { name: l.short_name || l.name, color: locColor(l, i) };
            })
        };
    }

    // ============================================================
    // ЛЕГЕНДА — как читать график
    // ============================================================
    function renderLegend(host) {
        if (!host) return;
        var NEU = '#9a8f7f', SAMPLE = '#6f93a6';

        // ТОЧКА — ЦВЕТ (из реальных локаций) + дыра в «Покрытии точек» — это про точки
        var dots = S.state.locations.map(function (loc, i) {
            return '<div class="lg-item"><span class="lg-sq" style="background:' + locColor(loc, i)
                + '"></span><span class="lg-t">' + esc(loc.short_name || loc.name) + '</span></div>';
        }).join('');

        // СМЕНА — ВЫСОТА БЛОКА
        function slot(h) {
            return '<span class="lg-slot"><span class="lg-blk" style="height:' + h
                + ';background:' + NEU + '"></span></span>';
        }
        var height = '<div class="lg-item">' + slot('100%')
            + '<span class="lg-t">день <span class="lg-x">· бармен, открытие</span></span></div>'
            + '<div class="lg-item">' + slot('56%')
            + '<span class="lg-t">вечер <span class="lg-x">· 2-й бармен, с 18:00</span></span></div>';

        function item(sample, l, x) {
            return '<div class="lg-item">' + sample + '<span class="lg-t">' + l
                + (x ? ' <span class="lg-x">· ' + x + '</span>' : '') + '</span></div>';
        }
        // СТАТУС СМЕНЫ — образец рисуется тем же, что клетка сетки (statusBorder,
        // fillAlpha, EDGE, pastEdge, столбец .is-today): легенда не покажет не то,
        // что на экране.
        function cell(alpha, st, today, past) {
            return '<span class="lg-cell' + (today ? ' is-today' : '') + '"><span class="lg-sblk" style="background:'
                + rgba(SAMPLE, alpha) + ';border:' + (statusBorder(st) || (past ? pastEdge(SAMPLE) : EDGE))
                + '"></span></span>';
        }
        var sts = item(cell(TH.fillAhead, ''), 'предстоит', 'ярко')
            + item(cell(TH.fillPast, '', false, true), 'отработана', 'бледнее, обводка цветом точки')
            + item(cell(TH.fillPast, 'nofact'), 'ждёт факт', 'прошла без часов')
            + item(cell(TH.fillAhead, 'conflict'), 'конфликт', 'просил выходной или стоит на двух точках')
            + item(cell(TH.fillAhead, '', true), 'сегодня', 'столбец дня выделен');

        // Дыра в «Покрытии точек» — метка подвала сетки (holeMark), пунктом под точками
        dots += '<div class="lg-item lg-gap">' + '<span class="lg-hcap">' + holeMark([SAMPLE]) + '</span>'
            + '<span class="lg-t">дыра <span class="lg-x">· точка этого цвета без дневной смены</span></span></div>';

        // НАГРУЗКА
        var load = '<div class="lg-item"><span class="lg-gauge"><span style="width:100%;background:#5e8c4a"></span></span>'
            + '<span class="lg-t">план <b>' + NORM_SHIFTS + '</b> смен · ' + NORM_HOURS + ' ч</span></div>'
            + '<div class="lg-item"><span class="lg-flag">!</span>'
            + '<span class="lg-t">переработка <span class="lg-x">· 6 смен подряд</span></span></div>'
            + '<div class="lg-item"><span class="lg-off"></span>'
            + '<span class="lg-t">обязательный выходной <span class="lg-x">· серый, кистью «Выходной»</span></span></div>'
            + '<div class="lg-item"><span class="lg-cell"><span class="lg-blank"></span></span>'
            + '<span class="lg-t">пусто <span class="lg-x">· не назначен</span></span></div>';

        host.innerHTML = '<div class="lg-card">'
            + '<div class="lg-col"><div class="lg-h">ТОЧКА — ЦВЕТ</div>' + dots + '</div>'
            + '<div class="lg-col"><div class="lg-h">СМЕНА — ВЫСОТА</div>' + height + '</div>'
            + '<div class="lg-col"><div class="lg-h">СТАТУС СМЕНЫ</div>' + sts + '</div>'
            + '<div class="lg-col"><div class="lg-h">НАГРУЗКА</div>' + load + '</div>'
            + '</div>';
    }

    // ============================================================
    // РЕДАКТОР — Полосы по людям (сотрудник × день), кисть/ластик
    // ============================================================
    // Та же ДНК, что в просмотре (цвет = точка, высота = день/вечер), но клетка
    // редактируема: страница (edit.js) держит «кисть» (точка + день/вечер) и
    // ластик и решает в onCell, что делать с кликом. Строка справа — гейдж
    // 15/{смен} · 113/{факт ч}; снизу — «Покрытие точек»: одна строка, дыра — капсула
    // в красной обводке с цветами точек без смены. Источник идеи — Claude Design
    // «Редактор графика».
    function renderEditLanes(host, opts) {
        if (!host) return;
        opts = opts || {};
        var today = S.todayStr();
        var year = S.state.year, month = S.state.month, dim = daysInMonth();
        var locs = S.state.locations;
        var focus = focusLoc();

        var days = [];
        for (var d = 1; d <= dim; d++) {
            var dow = new Date(year, month - 1, d).getDay();
            days.push({ d: d, dow: dow, ds: S.dateStr(year, month, d) });
        }
        function dayCls(x) { return x.ds === today ? ' is-today' : (isWeekend(x.dow) ? ' is-wknd' : ''); }

        // шапка дней
        var head = '<div class="el-row el-head"><div class="el-name">СОТРУДНИК</div><div class="el-cells">'
            + days.map(function (x) {
                return '<div class="el-dh' + dayCls(x) + '" data-ds="' + x.ds + '" title="План / факт дня">'
                    + '<span class="el-dow">' + dows(x.dow) + '</span><span class="el-dt">' + pad2(x.d) + '</span></div>';
            }).join('')
            + '</div><div class="el-gauge-h">ПЛАН/ФАКТ</div></div>';

        // Строки — gridRows(): активные сотрудники и все, у кого есть смены в этом
        // месяце (снятые с графика — после активных, приглушённые). rowByKey — для клика.
        var rowByKey = {};
        var rows = gridRows().map(function (row) {
            var emp = row.emp, key = String(emp.id || emp.name);
            rowByKey[key] = row;
            var dataEmp = esc(key);
            var byDate = {};
            row.shifts.forEach(function (s) { (byDate[s.date] = byDate[s.date] || []).push(s); });
            // Шкала справа считает все смены месяца и все введённые часы — как «Мои
            // смены» (renderMyShifts). Серия «подряд» — дни, в которые есть хоть одна смена.
            var factMin = 0;
            row.shifts.forEach(function (s) { if (s.fact_minutes != null) factMin += s.fact_minutes; });
            var maxRun = 0, run = 0;
            var cells = days.map(function (x) {
                var list = cellOrder(byDate[x.ds] || []);
                var off = S.getDayOffEmployees(x.ds).indexOf(emp.name) !== -1;
                if (list.length) { run++; if (run > maxRun) maxRun = run; } else { run = 0; }
                if (!list.length) {
                    // обязательный выходной — серый блок (явная пометка, не пусто)
                    return '<div class="el-cell' + dayCls(x) + '" data-emp="' + dataEmp + '" data-ds="' + x.ds
                        + '" data-day="' + x.d + '">'
                        + (off ? '<span class="el-dayoff-blk" title="обязательный выходной"></span>' : '') + '</div>';
                }
                // В клетке — ВСЕ смены дня, столбиком: дневная, под ней вечерняя. Раньше
                // рисовалась одна (дневная в приоритете), и вторая смена человека в тот же
                // день пропадала из вида, хотя «Покрытие точек» её считало.
                // Две смены одного слота (две дневные или две вечерние) — человек на двух
                // точках сразу: обе плашки в красной рамке конфликта.
                var perSlot = { day: 0, evening: 0 };
                list.forEach(function (s) { perSlot[isEvening(s) ? 'evening' : 'day']++; });
                var past = x.ds < today, multi = list.length > 1, tight = list.length > 2;
                var tips = [];
                var blks = list.map(function (s) {
                    var col = colorById(s.location_id), eve = isEvening(s);
                    var dimmed = focus != null && s.location_id !== focus;
                    var twice = perSlot[eve ? 'evening' : 'day'] > 1;
                    // ждёт факт: прошедшая смена без введённого факта часов (как в легенде)
                    var nofact = past && s.fact_minutes == null;
                    // Статус — формой рамки (statusBorder): конфликт (выходной или две смены
                    // одного слота) — красная, ждёт факт — пунктир. Сегодня у смены рамки
                    // нет: день выделен столбцом. Отработанная (прошла, факт есть) — обводка
                    // полным цветом точки (pastEdge).
                    var bd = statusBorder(off || twice ? 'conflict' : (nofact ? 'nofact' : ''))
                        || (past ? pastEdge(col, dimmed) : EDGE);
                    var loc = locById(s.location_id);
                    var tip = (loc ? (loc.short_name || loc.name) : '') + ' · ' + (eve ? 'вечер' : 'день')
                        + (s.start_time ? ' · ' + s.start_time : '')
                        + (nofact ? ' · ждёт факт' : '') + (off ? ' · конфликт с выходным' : '')
                        + (twice ? ' · ' + (eve ? 'две вечерние' : 'две дневные') + ' смены в один день' : '');
                    tips.push(tip);
                    // Высота = слот: день 16px, вечер 9px; три и больше смен — ниже, чтобы
                    // уместиться в клетку. Яркость = время (fillAlpha), как у легенды.
                    var h = eve ? (tight ? 7 : 9) : (tight ? 11 : 16);
                    return '<span class="el-blk" style="height:' + h + 'px'
                        + ';background:' + rgba(col, fillAlpha(x.ds, today) * (dimmed ? DIM : 1))
                        + ';border:' + bd + '"'
                        + (multi ? ' data-shift-id="' + esc(s.id) + '" title="' + esc(tip) + '"' : '')
                        + '></span>';
                }).join('');
                var allDim = focus != null && list.every(function (s) { return s.location_id !== focus; });
                return '<div class="el-cell' + dayCls(x) + (allDim ? ' is-dim' : (focus != null ? ' is-focus' : ''))
                    + (multi ? ' is-multi' : '')
                    + '" data-emp="' + dataEmp + '" data-ds="' + x.ds
                    + '" data-day="' + x.d + '" data-shift-id="' + esc(list[0].id) + '" title="'
                    + esc(tips.join('\n')) + '">' + blks + '</div>';
            }).join('');

            var shifts = row.shifts.length;
            var hours = Math.round(factMin / 60);
            var sColor = shifts > NORM_SHIFTS ? TH.nofact : (shifts < 10 ? '#a89e90' : '#5e8c4a');
            var flag = maxRun >= 6 ? '<span class="el-flag" title="' + maxRun + ' смен подряд">!</span>' : '';
            // Снятый с графика (emp.hidden) — строка приглушена и подписана «снят»: он
            // здесь только потому, что в этом месяце у него есть смены.
            var hiddenTip = 'Снят с графика (блок «Сотрудники», галочка «Активен»). Строка видна, '
                + 'потому что в этом месяце у него есть смены; в месяцах без смен её нет.';
            return '<div class="el-row' + (emp.hidden ? ' is-hidden-emp' : '') + '">'
                + '<div class="el-name"' + (emp.hidden ? ' title="' + esc(hiddenTip) + '"' : '') + '>'
                + '<span class="el-ini">' + esc(S.employeeLabel(emp.name))
                + '</span><span class="el-nm">' + esc(S.employeeShortName(emp.name)) + '</span>'
                + (emp.hidden ? '<span class="el-tag">снят</span>' : '') + flag + '</div>'
                + '<div class="el-cells">' + cells + '</div>'
                + '<div class="el-gauge"><span class="el-g1">' + NORM_SHIFTS + '/<b style="color:' + sColor + '">' + shifts + '</b> см</span>'
                + '<span class="el-g2">' + NORM_HOURS + '/<b>' + hours + '</b> ч</span></div></div>';
        }).join('');

        // Подвал «Покрытие точек» — одна строка. В клетке дня (сегодня и вперёд) —
        // капсула-дыра (holeMark), если у каких-то точек нет дневной смены; все точки
        // закрыты или день прошёл (прошлое не исправить) — клетка пустая. Раньше на день
        // рисовались все точки сеткой 2×2 из точек 6px: пятая висела одна внизу, а дыра
        // терялась среди закрытых точек. Строка на каждую точку (первая переделка
        // 2026-12-12) оказалась перебором: пять строк цветных полос ради одного сигнала.
        function hasDayShift(ds, locId) {
            return S.state.shifts.some(function (s) {
                return s.date === ds && s.location_id === locId && !isEvening(s);
            });
        }
        var holeCount = 0;
        var cov = days.map(function (x) {
            var cls = 'el-cov' + dayCls(x);
            if (x.ds < today) return '<div class="' + cls + '"></div>';
            var dd = pad2(x.d) + '.' + pad2(month);
            var miss = [];
            locs.forEach(function (loc, i) {
                if (!hasDayShift(x.ds, loc.id)) miss.push({ loc: loc, col: locColor(loc, i) });
            });
            if (!miss.length) {
                return '<div class="' + cls + '" title="' + esc(dd + ' · у всех точек есть дневная смена') + '"></div>';
            }
            holeCount += miss.length;
            var tip = dd + ' · нет дневной смены: '
                + miss.map(function (m) { return m.loc.short_name || m.loc.name; }).join(', ');
            return '<div class="' + cls + '" title="' + esc(tip) + '">'
                + holeMark(miss.map(function (m) { return m.col; }),
                    miss.map(function (m) { return focus != null && m.loc.id !== focus; }))
                + '</div>';
        }).join('');
        var footer = '<div class="el-row el-foot"><div class="el-name">Покрытие точек'
            + (holeCount ? '<span class="el-hole" title="Дыр сегодня и вперёд: точка без дневной смены">'
                + holeCount + '</span>' : '') + '</div>'
            + '<div class="el-cells">' + cov + '</div><div class="el-gauge-h"></div></div>';

        var minW = 178 + dim * 38 + 104;
        host.innerHTML = '<div class="el-wrap"><div class="el-tbl" style="min-width:' + minW + 'px">'
            + head + rows + footer + '</div></div>';

        // подсветка наведения цветом кисти
        if (opts.brushColor) host.style.setProperty('--el-hover', rgba(opts.brushColor, 0.13));
        else host.style.removeProperty('--el-hover');

        // клик по номеру дня — денежная панель план/факт
        if (opts.onDayHeaderClick) {
            host.querySelectorAll('.el-dh[data-ds]').forEach(function (el) {
                el.addEventListener('click', function () { opts.onDayHeaderClick(el.dataset.ds); });
            });
        }
        // клик по клетке — кисть/ластик (логика на странице)
        if (opts.onCell) {
            host.querySelectorAll('.el-cell[data-emp]').forEach(function (el) {
                el.addEventListener('click', function (ev) {
                    var row = rowByKey[el.dataset.emp];
                    if (!row) return;
                    var ds = el.dataset.ds, day = +el.dataset.day;
                    var existing = cellOrder(row.shifts.filter(function (s) { return s.date === ds; }));
                    // Клик по одной из плашек клетки с несколькими сменами — именно эта
                    // смена (picked): её откроет просмотр и снимет ластик.
                    var hit = ev && ev.target && ev.target.closest
                        ? ev.target.closest('.el-blk[data-shift-id]') : null;
                    var picked = hit ? existing.filter(function (s) {
                        return String(s.id) === hit.getAttribute('data-shift-id');
                    })[0] || null : null;
                    // Передаём ВСЕ смены клетки: страница сама выберет слот (день/вечер)
                    // под кисть, иначе перекраска вечером удаляла бы дневную смену.
                    opts.onCell(row.emp, day, ds, existing, picked);
                });
            });
        }
    }

    // экспорт
    S.renderLanes = renderLanes;
    S.renderTodayBoard = renderTodayBoard;
    S.renderMyShifts = renderMyShifts;
    S.renderLegend = renderLegend;
    S.renderEditLanes = renderEditLanes;
    S.gridRows = gridRows;
    // помощники для редактора (та же ДНК)
    S.isEvening = isEvening;
    S.venueColor = locColor;
    S.colorById = colorById;
    // страница задаёт обработчик клика по смене (ввод факта)
    S.setScreenShiftClick = function (fn) { S._onScreenShiftClick = fn; };
})();
