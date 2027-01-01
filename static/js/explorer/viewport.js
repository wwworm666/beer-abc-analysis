/* Большая сводная. Данные и итоговые строки остаются в памяти, DOM содержит
   окно строк и целых групп столбцов с запасом. Отступы сохраняют всю прокрутку. */
(function () {
    'use strict';
    var active = new WeakMap();
    function dispose(target) {
        var old = active.get(target);
        if (old) { old.dispose(); active.delete(target); }
    }

    function mount(target, view, rows, result, paint) {
        var n = view.columns.length, count = view.measures.length;
        var width = (n + 1) * count;
        if (rows.length <= 800 && width <= 64 && width * rows.length <= 12000) return false;
        // Ширины фиксированы при вертикальной прокрутке. Не даём содержимому
        // соседнего экрана сдвигать уже прочитанные числа.
        var sizes = view.measures.map(function (index) {
            var name = result.fields.measures[index].name;
            var total = (result.tree.t || [])[index];
            var digits = Math.abs(Number(total)) >= 1e9 ? 172 : 116;
            return Math.max(digits, Math.min(196, 24 + name.length * 7));
        });
        var step = sizes.reduce(function (a, b) { return a + b; }, 0);
        var group = sizes.map(function (w) { return '<col style="width:' + w + 'px">'; }).join('');
        var bounds, frame, rowHeight;
        function pad(px) { return px ? '<col style="width:' + px + 'px">' : ''; }

        function draw(force) {
            frame = 0;
            var h = parseFloat(getComputedStyle(target).getPropertyValue('--ex-h')) || 28;
            var x = Math.floor(target.scrollLeft / step);
            var y = Math.floor(target.scrollTop / h);
            var nx = Math.ceil(target.clientWidth / step) + 1;
            var ny = Math.ceil(target.clientHeight / h) + 1;
            if (bounds && !force && h === rowHeight && x >= bounds.left && y >= bounds.top &&
                    (x + nx <= bounds.right || bounds.right === n) &&
                    (y + ny <= bounds.bottom || bounds.bottom === rows.length)) return;
            rowHeight = h;
            var buffer = Math.max(2, Math.ceil(8 / count));
            var left = Math.min(Math.max(0, x - buffer), Math.max(0, n - nx - buffer));
            var top = Math.min(Math.max(0, y - 12), Math.max(0, rows.length - ny - 12));
            var right = Math.min(n, left + nx + 2 * buffer);
            var bottom = Math.min(rows.length, top + ny + 24);
            var slice = Object.assign({}, view, {
                columns: view.columns.slice(left, right),
                before: left * step, after: (n - right) * step,
                top: top * h, bottom: (rows.length - bottom) * h,
                first: top, last: bottom, width: (n + 1) * step,
                span: 1 + (right - left + 1) * count + Number(left > 0) + Number(right < n)
            });
            slice.colgroup = '<colgroup><col style="width:var(--ex-rw)">' + pad(slice.before) +
                group.repeat(right - left) + pad(slice.after) + group + '</colgroup>';
            var onlyRows = bounds && left === bounds.left && right === bounds.right;
            bounds = { top: top, bottom: bottom, left: left, right: right };
            paint(slice, onlyRows);
        }
        function schedule() { if (!frame) frame = requestAnimationFrame(function () { draw(false); }); }
        var resize = new ResizeObserver(schedule);
        resize.observe(target);
        target.addEventListener('scroll', schedule, { passive: true });
        active.set(target, {
            dispose: function () {
                resize.disconnect();
                target.removeEventListener('scroll', schedule);
                if (frame) cancelAnimationFrame(frame);
            },
            column: function (id) {
                var index = id === -1 ? n : view.columns.indexOf(id);
                if (index >= 0) { target.scrollLeft = index * step; draw(false); }
            },
            row: function (index) {
                target.scrollTop = Math.max(0, (index - 1) * rowHeight - target.clientHeight / 3);
                draw(false);
            },
            resize: function () { draw(true); }
        });
        draw(true);
        return true;
    }

    window.ExplorerViewport = { mount: mount, dispose: dispose, get: function (target) { return active.get(target); } };
})();
