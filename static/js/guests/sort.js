/* Сортировка таблиц страницы «Маркетинг» (решение владельца 2026-12-23: «на странице маркетинг
   везде нужно добавить возможность сортировки, на любой вкладке»). Правила и список таблиц —
   docs/guests.md, раздел «Сортировка таблиц».

   Клик по заголовку колонки: первый — по типу колонки (числа — сначала большие, даты и
   периоды — сначала новые, названия — от А до Я, категории — по порядку), второй — обратно,
   третий — исходный порядок таблицы. Колонка, которая задаёт исходный порядок
   (data-sort-default), стрелку показывает сразу; у неё второй клик и есть исходный порядок.
   Пустые значения («—») всегда внизу, строки «Итого» и закреплённые — тоже. Равные значения
   стоят в исходном порядке таблицы: одна и та же таблица при том же выборе выглядит одинаково,
   что бы ни нажимали до этого. Выбор живёт, пока открыта страница (смена вкладки, периода и бара
   его не сбрасывает), у каждой таблицы свой.

   Разметка (виды пишут её строкой, как и раньше):
     <table class="gtable" data-sort-id="churnBars" data-sort-default="left:desc">
       <thead><tr> GSort.th('Ушли', 'num', {col: 'left'}) … </tr></thead>
       <tbody><tr><td class="num" data-v="12">12</td> … </tr>
              <tr data-sort-pin> — особая строка («Не купили — бар неизвестен»): внизу
              <tr class="row-total"> — «Итого», «Вся сеть»: внизу, последней
   Значение ячейки — data-v (GSort.v): число, дата ISO, место в порядке; пустое — внизу. Без
   data-v у текстовой колонки берётся текст ячейки. Строка с меньшим числом ячеек, чем у
   заголовка (подпись «Нет данных» через colspan), стоит на месте.

   Два режима:
   - обычный: все строки уже в таблице — модуль сам переставляет <tr> (сразу после вставки
     таблицы на страницу: MutationObserver, виды ничего не вызывают);
   - data-sort-mode="data": на экране первые строки длинного списка — вид сортирует свои данные
     до обрезки (GSort.sortList) или просит сервер, а модуль рисует заголовки и сообщает о клике
     (GSort.bind). Иначе сортировались бы только видимые строки, и порядок был бы неверным.

   Без ES-модулей, как остальные скрипты страницы; от Guests не зависит. */

window.GSort = (function () {
    'use strict';

    // Первый клик по типу колонки и подписи направлений (подсказка кнопки).
    var FIRST = { num: 'desc', date: 'desc', text: 'asc', ord: 'asc' };
    var HINTS = {
        num: { desc: 'сначала большие', asc: 'сначала меньшие' },
        date: { desc: 'сначала новые', asc: 'сначала старые' },
        text: { asc: 'от А до Я', desc: 'от Я до А' },
        ord: { asc: 'по порядку', desc: 'в обратном порядке' }
    };
    var ICON = { asc: '↑', desc: '↓', off: '↕' };

    var states = {};   // id таблицы -> {col, dir} или null (исходный порядок)
    var collator = (typeof Intl !== 'undefined' && Intl.Collator)
        ? new Intl.Collator('ru', { numeric: true, sensitivity: 'base' }) : null;

    function esc(s) {
        return String(s === null || s === undefined ? '' : s)
            .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;');
    }
    function flip(dir) {
        return dir === 'asc' ? 'desc' : 'asc';
    }
    function firstDir(type) {
        return FIRST[type] || 'desc';
    }
    // 'col:dir' -> {col, dir}; пусто или неверно — null.
    function parseState(s) {
        var m = /^([^:]+):(asc|desc)$/.exec(String(s || ''));
        return m ? { col: m[1], dir: m[2] } : null;
    }

    // ---------------------------------------------------------------- разметка
    // Заголовок колонки: кнопка со стрелкой. opts: col — ключ колонки (по умолчанию — номер),
    // cls — свои классы th (у num класс num ставится сам), title — своя подсказка заголовка
    // (к ней добавится, как сортирует клик), hints — свои подписи направлений {desc, asc},
    // help — разметка после кнопки (знак «?» с формулой), html — подпись уже готовой разметкой.
    function th(label, type, opts) {
        var o = opts || {};
        var cls = (type === 'num' ? 'num' : '') + (o.cls ? (type === 'num' ? ' ' : '') + o.cls : '');
        var hints = o.hints ? o.hints.desc + '|' + o.hints.asc : '';
        // Стрелка — с внутренней стороны подписи: у чисел (колонка прижата вправо) — перед ней,
        // чтобы правый край подписи стоял над числами; у остальных — после. Без пробела между
        // ними: при переносе подписи стрелка остаётся рядом со словом.
        var text = '<span class="gsort-label">' + (o.html ? label : esc(label)) + '</span>';
        var ico = '<span class="gsort-ico" aria-hidden="true">' + ICON.off + '</span>';
        return '<th' + (cls ? ' class="' + cls + '"' : '') + ' data-sort="' + type + '"' +
            (o.col ? ' data-sort-col="' + esc(o.col) + '"' : '') +
            (hints ? ' data-sort-hints="' + esc(hints) + '"' : '') +
            (o.title ? ' data-sort-title="' + esc(o.title) + '"' : '') +
            ' aria-sort="none"><button type="button" class="gsort" title="' +
            esc((o.title ? o.title + ' · ' : '') + 'Сортировать: ' + hintOf(type, firstDir(type), hints)) +
            '">' + (type === 'num' ? ico + text : text + ico) + '</button>' +
            (o.help || '') + '</th>';
    }
    // Значение ячейки для сортировки: ' data-v="…"'; null и undefined — пустое (внизу).
    function v(x) {
        return ' data-v="' + (x === null || x === undefined ? '' : esc(x)) + '"';
    }

    function hintOf(type, dir, custom) {
        if (custom) {
            var parts = String(custom).split('|');
            return dir === 'desc' ? parts[0] : parts[1];
        }
        return (HINTS[type] || HINTS.num)[dir];
    }

    // ---------------------------------------------------------------- правила
    // Следующее состояние после клика по колонке col. cur — выбор (null — исходный порядок),
    // def — колонка исходного порядка таблицы ({col, dir} или null). Результат null — исходный.
    function nextState(cur, col, type, def) {
        var eff = cur || def;
        var first = firstDir(type);
        var res;
        if (!eff || eff.col !== col) res = { col: col, dir: first };
        else if (!cur) res = { col: col, dir: flip(eff.dir) };          // исходный -> обратно
        else if (def && def.col === col) res = null;                    // обратно -> исходный
        else if (cur.dir === first) res = { col: col, dir: flip(first) };
        else res = null;                                                // третий клик
        if (res && def && res.col === def.col && res.dir === def.dir) res = null;
        return res;
    }

    function isEmpty(x) {
        return x === null || x === undefined || x === '' || (typeof x === 'number' && isNaN(x));
    }
    function norm(x, type) {
        if (isEmpty(x)) return null;
        if (type === 'num' || type === 'ord') {
            var n = typeof x === 'number' ? x : parseFloat(x);
            return isNaN(n) ? null : n;
        }
        return String(x);
    }
    function compareValues(a, b, type) {
        if (type === 'num' || type === 'ord') return a - b;
        if (type === 'text') {
            return collator ? collator.compare(a, b) : (a < b ? -1 : (a > b ? 1 : 0));
        }
        return a < b ? -1 : (a > b ? 1 : 0);   // даты ISO: строкой
    }
    // Порядок строк: items — [{idx, pin, value}] (idx — место в исходном порядке, pin —
    // закреплена внизу). Пустые значения — после непустых в любом направлении, равные — по idx,
    // закреплённые — в самом низу в исходном порядке. Новый массив, items не меняется.
    function order(items, type, dir) {
        var sign = dir === 'asc' ? 1 : -1;
        var body = [], pinned = [];
        items.forEach(function (it) {
            var copy = { idx: it.idx, pin: it.pin, value: norm(it.value, type), ref: it.ref };
            (it.pin ? pinned : body).push(copy);
        });
        body.sort(function (a, b) {
            var ae = a.value === null, be = b.value === null;
            if (ae || be) return ae && be ? a.idx - b.idx : (ae ? 1 : -1);
            var d = compareValues(a.value, b.value, type);
            return d ? d * sign : a.idx - b.idx;
        });
        pinned.sort(function (a, b) { return a.idx - b.idx; });
        return body.concat(pinned);
    }
    // Список данных вида (режим data): cols — {ключ: {type, value(строка)}}; st — выбор
    // (null или колонка не из cols — исходный порядок). Новый массив.
    function sortList(list, st, cols) {
        var c = st && cols && cols[st.col];
        if (!c) return list.slice();
        var items = list.map(function (x, i) { return { idx: i, pin: false, value: c.value(x), ref: x }; });
        return order(items, c.type, st.dir).map(function (it) { return it.ref; });
    }

    // ---------------------------------------------------------------- состояние
    function get(id) {
        return states[id] || null;
    }
    function set(id, st) {
        states[id] = st || null;
    }
    function reset() {
        states = {};
    }

    // ---------------------------------------------------------------- DOM
    function headCells(table) {
        var head = table.tHead;
        if (!head || !head.rows.length) return [];
        return Array.prototype.slice.call(head.rows[head.rows.length - 1].cells);
    }
    function colOf(th, i) {
        return th.getAttribute('data-sort-col') || String(i);
    }
    function findCol(table, col) {
        var cells = headCells(table);
        for (var i = 0; i < cells.length; i++) {
            if (cells[i].hasAttribute('data-sort') && colOf(cells[i], i) === col) {
                return { index: i, type: cells[i].getAttribute('data-sort') };
            }
        }
        return null;
    }
    // Колонка исходного порядка — если такая колонка в таблице есть.
    function defaultOf(table) {
        var def = parseState(table.getAttribute('data-sort-default'));
        return def && findCol(table, def.col) ? def : null;
    }
    // Выбор таблицы, если его колонка в ней есть (слой выключен, у группы другие колонки —
    // исходный порядок; сам выбор не стирается).
    function current(table) {
        var st = get(table.getAttribute('data-sort-id'));
        return st && findCol(table, st.col) ? st : null;
    }

    function paint(table) {
        var st = current(table), def = defaultOf(table);
        var eff = st || def;
        headCells(table).forEach(function (cell, i) {
            if (!cell.hasAttribute('data-sort')) return;
            var col = colOf(cell, i), type = cell.getAttribute('data-sort');
            var hints = cell.getAttribute('data-sort-hints');
            var on = !!eff && eff.col === col;
            cell.setAttribute('aria-sort', on ? (eff.dir === 'asc' ? 'ascending' : 'descending') : 'none');
            var btn = cell.querySelector('button.gsort');
            if (!btn) return;
            btn.classList.toggle('is-on', on);
            var ico = btn.querySelector('.gsort-ico');
            if (ico) ico.textContent = on ? ICON[eff.dir] : ICON.off;
            var next = nextState(st, col, type, def);
            var base = cell.getAttribute('data-sort-title');
            btn.title = (base ? base + ' · ' : '') + (on
                ? 'Сейчас: ' + hintOf(type, eff.dir, hints) + '. Нажмите: ' +
                  (next ? hintOf(type, next.dir, hints) : 'исходный порядок')
                : 'Сортировать: ' + hintOf(type, firstDir(type), hints));
        });
    }

    function cellValue(tr, index, type) {
        var cell = tr.cells[index];
        if (!cell) return null;
        var raw = cell.getAttribute('data-v');
        if (raw === null) return type === 'text' ? (cell.textContent || '').trim() : null;
        return raw;
    }
    function applyDom(table) {
        var body = table.tBodies[0];
        if (!body) return;
        var st = current(table);
        var found = st ? findCol(table, st.col) : null;
        var width = headCells(table).length;
        var items = Array.prototype.map.call(body.rows, function (tr) {
            return {
                idx: +tr.getAttribute('data-sort-idx'),
                pin: tr.classList.contains('row-total') || tr.hasAttribute('data-sort-pin') ||
                     tr.cells.length < width,
                value: found ? cellValue(tr, found.index, found.type) : null,
                ref: tr
            };
        });
        var rows = found
            ? order(items, found.type, st.dir)
            : items.slice().sort(function (a, b) { return a.idx - b.idx; });
        rows.forEach(function (it) { body.appendChild(it.ref); });
    }

    // Клик по заголовкам: новый выбор, стрелки, потом onChange(выбор). Для обоих режимов.
    function bind(table, onChange) {
        if (!table || !table.tHead) return;
        paint(table);
        table.tHead.addEventListener('click', function (e) {
            var btn = e.target && e.target.closest ? e.target.closest('button.gsort') : null;
            if (!btn) return;
            var cell = btn.closest('th');
            var cells = headCells(table);
            var i = cells.indexOf(cell);
            if (i < 0 || !cell.hasAttribute('data-sort')) return;
            var id = table.getAttribute('data-sort-id');
            set(id, nextState(current(table), colOf(cell, i), cell.getAttribute('data-sort'),
                              defaultOf(table)));
            paint(table);
            if (onChange) onChange(get(id));
        });
    }

    // Таблица в обычном режиме: запомнить исходный порядок, применить выбор, слушать клики.
    function enhance(table) {
        if (!table || !table.getAttribute || table.getAttribute('data-sort-ready')) return;
        if (!table.getAttribute('data-sort-id')) return;
        table.setAttribute('data-sort-ready', '1');
        if (table.getAttribute('data-sort-mode') === 'data') return;   // вид сам: GSort.bind
        var body = table.tBodies[0];
        if (body) {
            Array.prototype.forEach.call(body.rows, function (tr, i) {
                tr.setAttribute('data-sort-idx', String(i));
            });
        }
        bind(table, function () { applyDom(table); });
        applyDom(table);
    }
    function enhanceAll(root) {
        if (!root || !root.querySelectorAll) return;
        if (root.matches && root.matches('table[data-sort-id]')) enhance(root);
        Array.prototype.forEach.call(root.querySelectorAll('table[data-sort-id]'), enhance);
    }
    // Таблицы появляются в пейнах при каждой отрисовке вида (innerHTML / outerHTML): наблюдатель
    // подключает каждую новую сам, виды ничего не вызывают. Перестановка строк подключённой
    // таблицы её не трогает (data-sort-ready).
    function watch(root) {
        if (!root || typeof MutationObserver === 'undefined') return;
        new MutationObserver(function (list) {
            list.forEach(function (m) {
                Array.prototype.forEach.call(m.addedNodes, function (n) {
                    if (n.nodeType === 1) enhanceAll(n);
                });
            });
        }).observe(root, { childList: true, subtree: true });
        enhanceAll(root);
    }
    if (typeof document !== 'undefined' && document.addEventListener) {
        document.addEventListener('DOMContentLoaded', function () {
            watch(document.querySelector('.tab-panes') || document.body);
        });
    }

    return {
        th: th, v: v,
        nextState: nextState, order: order, sortList: sortList, firstDir: firstDir,
        hint: hintOf, parseState: parseState,
        get: get, set: set, reset: reset,
        bind: bind, current: current, enhance: enhance, enhanceAll: enhanceAll
    };
})();
