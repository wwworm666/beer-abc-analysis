/* Контроллер личной страницы /me.

   Две независимые загрузки, и это принципиально:
     - ЖИВОЕ (смены, часы, календарь) — через window.Schedule, теми же запросами
       и тем же рендером (renderMyShifts), что мобильный экран /schedule. Второй
       реализации нет: два независимых расчёта «смены 8/15» разъехались бы.
     - СНИМОК (показатели, KPI, деньги) — GET /api/me.
   Сбой одной загрузки не гасит другую: источники разные (shifts.db против
   ночного расчёта), и страница обязана оставаться полезной, когда iiko лежит.

   Оформление — по макету владельца; раскрытия формул сделаны нативными
   <details>, поэтому JS для них не нужен вовсе.

   Ширину экрана этот файл НЕ читает нигде — вся адаптивность в me.css.

   Месяц — из полосы «Бар и период» (window.KStrip, помесячный режим; с 2026-11-01): common.js
   ставит S.state.year/month (syncMonthFromStrip), снимок берётся за тот же месяц
   (/api/me?month=). Стрелка назад в полосе — прошлый, зарплатный месяц. Смена месяца
   перезагружает обе части; ответ за прежний месяц отбрасывается (номер запроса).

   Подключать ПОСЛЕ common.js, screens.js, fact_modal.js, snapshot.js. */
(function () {
    'use strict';
    var S = window.Schedule;
    if (!S) return;

    var EMP_IIKO = (document.body.dataset.empIiko || '').trim();
    var strip = window.KStrip || null;
    var me = null;            // последний ответ /api/me
    var summary = null;       // сводка месяца из renderMyShifts
    // Номера последних запросов: ответ за прежний месяц (сменили в полосе, пока он шёл) не
    // рисуется поверх нового.
    var liveSeq = 0;
    var snapSeq = 0;
    // Подзаголовок общего заголовка — имя человека (сервер); роль и точки дописывает fillHeader.
    var headerSub = document.querySelector('.header-bar-sub');
    var headerName = headerSub ? headerSub.textContent : '';

    function monthKey() {
        return S.state.year + '-' + (S.state.month < 10 ? '0' : '') + S.state.month;
    }

    // ==================== Живая часть ====================

    function renderLive() {
        var host = document.getElementById('myShifts');
        summary = S.renderMyShifts(host, {
            employeeIikoId: EMP_IIKO || null,
            icsHref: EMP_IIKO ? '/schedule/cal.ics' : null,
            onDayOffToggle: onDayOffToggle,
            // Карточка дня и действия — ПЕРЕД календарём: главная кнопка должна
            // быть в первом экране без скролла.
            dayFirst: true,
            // Оформление макета: строка месяца вместо аватара (аватар в шапке),
            // сводка месяца отдельными плитками, плоские плашки смен.
            monthTitle: true,
            chips: false,
            flatBars: true,
            norms: me && me.norms ? me.norms : null
        });
        var Snap = (window.Me || {}).snapshot;
        if (Snap && summary) {
            Snap.renderMonthTiles(document.getElementById('meMonthTiles'), summary,
                                  me && me.norms);
        }
        fillHeader();
        setLiveStamp();
    }

    // Подзаголовок общего заголовка: имя, роль и точки, где человек работает в месяце.
    // У непривязанного аккаунта роли нет — писать ему «бармен» значит спорить
    // с текстом на этой же странице, где сказано «скорее всего, вы не бармен».
    function fillHeader() {
        if (!headerSub) return;
        var venues = (summary && summary.venues) || [];
        var unlinked = me && me.identity && me.identity.status === 'not_linked';
        var role = unlinked
            ? ''
            : (venues.length
                ? 'бармен · ' + venues.map(function (v) { return v.name; }).join(' · ')
                : 'бармен');
        headerSub.textContent = [headerName, role].filter(Boolean).join(' · ');
    }

    function setLiveStamp() {
        var el = document.getElementById('meLiveTs');
        if (!el) return;
        // Непривязанному аккаунту показывать нечего, и «обновлено 02:25» над
        // единственным сообщением означало бы, что что-то обновилось.
        if (me && me.identity && me.identity.status === 'not_linked') {
            el.textContent = '';
            return;
        }
        var d = new Date();
        var p = function (n) { return n < 10 ? '0' + n : '' + n; };
        el.textContent = 'обновлено ' + p(d.getHours()) + ':' + p(d.getMinutes());
    }

    function reloadLive() {
        var seq = ++liveSeq;
        return S.fetchMonthData(S.state.year, S.state.month)
            .then(function (data) {
                if (seq !== liveSeq) return;
                S.state.shifts = data.shifts;
                S.state.dayOffs = data.dayOffs;
                renderLive();
            })
            .catch(function (err) {
                if (seq !== liveSeq) return;
                showBlockError('meNotice', 'Не удалось загрузить график смен.', reloadLive, err);
            });
    }

    // Заявка на выходной: смену не трогаем, конфликт разруливает владелец.
    function onDayOffToggle(empName, ds, isOff) {
        var req = isOff ? findDayOffRequest(empName, ds) : null;
        var call = isOff
            ? (req ? S.api('/api/schedule/dayoff/' + req.id, { method: 'DELETE' }) : null)
            : S.api('/api/schedule/dayoff', {
                method: 'POST',
                body: { employee_name: empName, date_from: ds, date_to: ds }
            });
        if (!call) return;
        call.then(function () { S.showToast(isOff ? 'Выходной отменён' : 'Выходной запрошен'); })
            .catch(function (err) { S.showToast('Ошибка: ' + err.message, true); })
            .then(function () { return reloadLive(); });
    }

    function findDayOffRequest(empName, ds) {
        var list = S.state.dayOffs || [];
        for (var i = 0; i < list.length; i++) {
            var r = list[i];
            if (r.employee_name === empName && r.date_from <= ds && ds <= r.date_to) return r;
        }
        return null;
    }

    // ==================== Снимок ====================

    function loadSnapshot() {
        var seq = ++snapSeq;
        return S.api('/api/me?month=' + monthKey())
            .then(function (data) {
                if (seq !== snapSeq) return;
                me = data;
                renderSnapshot();
                renderLive();      // нормы приходят вместе со снимком
            })
            .catch(function (err) {
                if (seq !== snapSeq) return;
                showBlockError('meSnapNotice', 'Не удалось загрузить личные показатели.',
                               loadSnapshot, err);
            });
    }

    function renderSnapshot() {
        var col = document.getElementById('meSnapCol');
        var notice = document.getElementById('meSnapNotice');
        var ts = document.getElementById('meSnapTs');
        var btn = document.getElementById('meRefresh');
        notice.innerHTML = '';
        ['meMoney', 'meKpi', 'meMetrics'].forEach(function (id) {
            document.getElementById(id).innerHTML = '';
        });
        renderPersonalNotice();
        renderFoot();

        var ident = me.identity || {};
        // Аккаунт не привязан к сотруднику: смен у него нет по определению, и
        // renderMyShifts напишет об этом второй раз своими словами. Прячем всю
        // секцию — на странице должно остаться одно объяснение, а не два.
        var sched = document.getElementById('meSched');
        if (sched) sched.hidden = ident.status === 'not_linked';
        fillHeader();
        var snap = me.snapshot || {};
        var Snap = (window.Me || {}).snapshot;

        // Аккаунт не привязан либо привязка спорная: снимочную колонку прячем
        // целиком. Нулевые деньги у непривязанного читались бы как «мне ничего
        // не начислили».
        if (ident.status === 'not_linked' || ident.status === 'unknown_employee'
                || ident.status === 'ambiguous_link') {
            col.hidden = true;
            return;
        }
        col.hidden = false;

        // Месяц, который ночной расчёт уже не пересчитывает (стрелкой назад дальше прошлого),
        // — «снимка нет», а не «ещё не собран»: он и не соберётся (routes/me.py).
        var frozen = me.refresh && me.refresh.month_buildable === false;
        ts.textContent = snap.refreshed_at
            ? 'данные на ' + (Snap ? Snap.fmtStamp(snap.refreshed_at) : '')
            : 'за ' + (me.month_label || me.month) + (frozen ? ' снимка нет' : ' ещё не собран');
        if (me.refresh && me.refresh.last_error) {
            var warning = document.createElement('div');
            warning.className = 'me-empty is-warn';
            warning.setAttribute('role', 'status');
            warning.textContent = me.refresh.last_error;
            notice.appendChild(warning);
        }
        renderRefreshBtn(btn, me.refresh || {});

        if (snap.status !== 'ok' || !me.money) {
            var empty = document.createElement('div');
            empty.className = 'me-empty';
            empty.textContent = ident.message || 'Показатели за этот месяц пока не посчитаны.';
            notice.appendChild(empty);
            return;
        }
        if (!Snap) return;
        Snap.renderMoney(document.getElementById('meMoney'), me);
        Snap.renderKpi(document.getElementById('meKpi'), me);
        Snap.renderMetrics(document.getElementById('meMetrics'), me);
    }

    // ==================== Кнопка «Обновить» ====================
    // Пять состояний одной кнопки. Причина отказа проговаривается словами, а не
    // серым цветом: «нельзя» без объяснения читается как поломка.

    var pollTimer = null;

    function renderRefreshBtn(btn, info) {
        if (!btn) return;
        btn.hidden = false;
        btn.className = 'me-refresh';
        btn.disabled = false;
        if (!info.can_refresh) { btn.hidden = true; return; }
        if (info.running) {
            setBusy(btn, 'считается…');
            startPolling();
        } else if (info.cooldown_left_sec > 0) {
            btn.classList.add('is-cool');
            btn.disabled = true;
            btn.textContent = 'обновить можно через '
                + Math.ceil(info.cooldown_left_sec / 60) + ' мин';
            btn.title = 'Пересчёт общий для всех и запускается раз в '
                + (info.cooldown_min || 30) + ' минут';
        } else if (info.last_error) {
            btn.classList.add('is-error');
            btn.textContent = 'не обновилось, повторить';
            btn.title = String(info.last_error);
        } else {
            btn.textContent = 'обновить';
            btn.title = 'Пересчитать показатели, KPI и деньги. Занимает 1-2 минуты';
        }
    }

    function setBusy(btn, text) {
        btn.className = 'me-refresh is-busy';
        btn.disabled = true;
        btn.innerHTML = '<span class="me-spin"></span>' + esc(text);
    }

    function onRefreshClick() {
        var btn = document.getElementById('meRefresh');
        setBusy(btn, 'обновляю…');
        // Штампы не меняем, но приглушаем: числа под ними уже неактуальны, а
        // новых ещё нет. Время в штампе меняется только при успешном пересчёте.
        document.querySelectorAll('.me-stamp').forEach(function (el) {
            el.style.opacity = '.55';
        });
        S.api('/api/me/refresh', { method: 'POST' })
            .then(function () { startPolling(); })
            .catch(function (err) {
                if (/уже идёт|раз в/.test(err.message || '')) {
                    S.showToast(err.message);
                    startPolling();
                    return;
                }
                btn.className = 'me-refresh is-error';
                btn.disabled = false;
                btn.textContent = 'не обновилось, повторить';
                S.showToast('Не обновилось: ' + err.message, true);
            });
    }

    function startPolling() {
        if (pollTimer) return;
        pollTimer = setInterval(function () {
            S.api('/api/me/refresh-status')
                .then(function (st) {
                    var p = st.progress || {};
                    var btn = document.getElementById('meRefresh');
                    if (p.running) {
                        setBusy(btn, p.current_month ? 'считаю ' + p.current_month + '…' : 'обновляю…');
                        return;
                    }
                    stopPolling();
                    loadSnapshot();
                })
                .catch(function () { stopPolling(); });
        }, 3000);
    }

    function stopPolling() {
        if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
    }

    // ==================== Сообщения и подвал ====================

    // Предупреждения резолвера: расщеплённые часы, спорная привязка и т.п.
    function renderPersonalNotice() {
        var host = document.getElementById('meNotice');
        var ident = (me && me.identity) || {};
        var html = '';
        if (ident.status && ident.status !== 'ok' && ident.message) {
            // «Не привязан» — чаще всего НЕ поломка: у владельца, управляющего,
            // бухгалтера привязки нет и не должно быть. Даём им прямой выход на
            // дашборд, чтобы страница не была тупиком; текст самого отказа
            // живёт на сервере (core/me_identity.py).
            var out = ident.status === 'not_linked'
                ? '<a class="me-link" href="/dashboard">Открыть дашборд'
                    + '<span class="arr">&rarr;</span></a>'
                : '';
            html += '<div class="me-empty">' + esc(ident.message) + '</div>' + out;
        }
        (ident.issues || []).forEach(function (i) {
            html += i.severity === 'error'
                ? '<div class="me-error">' + esc(i.message) + '</div>'
                : '<div class="me-empty is-warn">' + esc(i.message) + '</div>';
        });
        host.innerHTML = html;
    }

    // Подвал объясняет, чем живое отличается от снимка и что входит в суммы.
    // Непривязанному аккаунту нечего объяснять: ни живого, ни снимка на
    // странице нет — три строки оговорок про отсутствующие цифры только
    // сбивают с толку.
    function renderFoot() {
        var el = document.getElementById('meFoot');
        var notes = (me && me.notes) || {};
        var unlinked = me && me.identity && me.identity.status === 'not_linked';
        var parts = unlinked ? [] : [notes.live_vs_snapshot, notes.accrued_to_date, notes.excel]
            .filter(Boolean).map(esc);
        el.innerHTML = parts.length ? '<p>' + parts.join('<br>') + '</p>' : '';
    }

    function esc(s) { return S.escapeHtml(s == null ? '' : String(s)); }

    // Ошибка показывается НА МЕСТЕ блока, а не тостом: тост живёт 2,5 секунды,
    // и бармен на телефоне его не поймает.
    function showBlockError(hostId, text, retry, err) {
        var host = document.getElementById(hostId);
        if (!host) return;
        console.error('[ME]', text, err);
        host.innerHTML = '<div class="me-error">' + esc(text)
            + ' <button type="button" class="me-refresh" data-retry>повторить</button></div>';
        var btn = host.querySelector('[data-retry]');
        if (btn) btn.addEventListener('click', function () { host.innerHTML = ''; retry(); });
    }

    // ==================== Старт ====================

    document.addEventListener('DOMContentLoaded', function () {
        S.factModal.init({ onSaved: reloadLive });

        // БЕЗ этой строки главная кнопка страницы мертва. Кнопки карточки дня
        // («Отметить конец смены», «Закрыть смену — часы и касса», «Факт …
        // править») и клик по дню календаря живут в screens.js и все стоят под
        // `if (S._onScreenShiftClick)` — обработчик ставится только здесь.
        // factModal.init() его НЕ ставит: он привязывает саму модалку (поля,
        // сабмит, закрытие), а не то, что её открывает. На /schedule такая
        // строка есть (view.js), на /me её забыли при постройке страницы.
        S.setScreenShiftClick(function (shift) { S.factModal.open(shift); });

        var refreshBtn = document.getElementById('meRefresh');
        if (refreshBtn) refreshBtn.addEventListener('click', onRefreshClick);

        S.showLoading(true);
        S.loadDictionaries()
            .then(function () { return reloadLive(); })
            .catch(function (err) {
                showBlockError('meNotice', 'Не удалось загрузить график смен.', reloadLive, err);
            })
            .then(function () { S.showLoading(false); });

        // Месяц в полосе — общий выбор сайта: другой месяц — смены и снимок за него.
        if (strip) {
            strip.onChange(function (e) {
                if (e.type !== 'period' || !S.syncMonthFromStrip()) return;
                document.getElementById('meNotice').innerHTML = '';
                reloadLive();
                loadSnapshot();
            });
        }

        // Независимо от живой части: сбой одной не гасит другую.
        loadSnapshot();

        // Вернулся в таб — тихо перечитываем живое (часы вводит бармен в конце
        // смены, а смену мог закрыть кто-то другой).
        document.addEventListener('visibilitychange', function () {
            if (!document.hidden) reloadLive();
        });
    });
})();
