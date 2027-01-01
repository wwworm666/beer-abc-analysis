/* Поиск в уже загруженном списке. Подписи и схемы отчётов в историю не пишем. */
(function () {
    'use strict';
    function create(modal, user) {
        var key = user == null ? null : 'explorer.library.v1.' + user;
        var mode = 'all', rows = [];
        var search = modal.querySelector('[data-find-report]');
        var count = modal.querySelector('[data-found-reports]');
        var pane = modal.querySelector('[data-pane]');
        var prefs = { pinned: [], recent: [] };
        if (key) {
            try {
                var saved = JSON.parse(localStorage.getItem(key));
                if (saved && Array.isArray(saved.pinned) && Array.isArray(saved.recent)) prefs = saved;
            } catch { /* Отсутствие localStorage не мешает поиску. */ }
        }
        function remember() {
            if (key) {
                try { localStorage.setItem(key, JSON.stringify(prefs)); } catch { /* Только это окно. */ }
            }
        }
        function normalize(text) { return text.toLowerCase().replace(/ё/g, 'е').trim(); }
        function draw() {
            var words = normalize(search.value).split(/\s+/);
            var visible = 0;
            rows.forEach(function (item) {
                var pinned = prefs.pinned.indexOf(item.id);
                var recent = prefs.recent.indexOf(item.id);
                var hidden = (mode === 'pinned' && pinned < 0) || (mode === 'recent' && recent < 0) ||
                    !words.every(function (word) { return item.search.indexOf(word) >= 0; });
                item.row.hidden = hidden;
                item.row.style.order = mode === 'recent' ? recent : (pinned >= 0 ? 0 : 1);
                item.star.setAttribute('aria-pressed', String(pinned >= 0));
                var label = pinned >= 0 ? 'Открепить' : 'Закрепить';
                item.star.title = label;
                item.star.setAttribute('aria-label', label + ' «' + item.name + '»');
                if (!hidden) visible++;
            });
            count.textContent = !rows.length ? '' : visible ? visible + ' из ' + rows.length :
                search.value.trim() ? 'Нет совпадений' : mode === 'recent' ? 'Пока нет недавних' : 'Нет закреплённых';
            modal.querySelectorAll('[data-list-mode]').forEach(function (button) {
                button.setAttribute('aria-pressed', String(mode === button.dataset.listMode));
            });
        }
        function load(tab, items) {
            rows = Array.from(pane.querySelectorAll('.ex-saved-row,.ex-preset')).map(function (row, index) {
                var item = items[index];
                var star = document.createElement('button');
                star.className = 'ex-star';
                star.type = 'button';
                star.innerHTML = '<svg width="17" height="17" viewBox="0 0 20 20" fill="none" stroke="currentColor" ' +
                    'stroke-linejoin="round" stroke-width="1.5" aria-hidden="true"><path d="m10 2 2.5 5.2 5.6.8-4 4 1 5.7L10 15l-5.1 2.7 1-5.7-4-4 5.6-.8Z"/></svg>';
                var id = tab + ':' + item.id;
                star.disabled = !item.id;
                star.addEventListener('click', function () {
                    if (prefs.pinned.indexOf(id) < 0) prefs.pinned.push(id);
                    else prefs.pinned = prefs.pinned.filter(function (value) { return value !== id; });
                    remember();
                    draw();
                });
                row.prepend(star);
                return { row: row, id: id, star: star, name: item.name, search: normalize(row.textContent) };
            });
            draw();
        }
        function opened(tab, item, promise) {
            promise.then(function (success) {
                if (!success || !item.id) return;
                var id = tab + ':' + item.id;
                prefs.recent = [id].concat(prefs.recent.filter(function (value) { return value !== id; })).slice(0, 20);
                remember();
            });
        }
        search.addEventListener('input', function () { pane.scrollTop = 0; draw(); });
        modal.querySelectorAll('[data-list-mode]').forEach(function (button) {
            button.addEventListener('click', function () {
                mode = button.dataset.listMode;
                pane.scrollTop = 0;
                draw();
            });
        });
        search.focus({ preventScroll: true });
        return { load: load, opened: opened };
    }
    window.ExplorerLibrary = { create: create };
})();
