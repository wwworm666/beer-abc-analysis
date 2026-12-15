/* kultura.research — страница вопросов боту (/research, routes/research.py, kultura_bot/web.py).
 *
 * Свой минималистичный дизайн (решение владельца 2026-11-09, static/research.css): беседы — панелью, которая
 * выезжает слева по кнопке; пустая беседа — логотип, который набирается (static/logo.js, вид research), поле
 * и три сложных готовых вопроса с подсказками (нажатие задаёт вопрос сразу); в беседе поле прижато книзу.
 * В поле: скрепка (файлы: картинки, PDF, Excel, CSV, текст — ещё перетаскиванием на поле и вставкой картинки)
 * и молния быстрого режима слева (подсказка — при наведении, на телефоне — сообщением), глубина ответа справа —
 * «Ответ» или «Исследование», меню как выбор усилия у моделей. Файлы уходят вместе с вопросом (base64 в JSON),
 * их хранит сайт и показывает только тому, кто их приложил. Вопрос уходит в очередь сайта; отвечает сервер бота в Амстердаме тем же кодом,
 * что в Telegram. Пока беседа открыта и вкладка видима, страница раз в POLL_MS читает её снова:
 * вопрос из Telegram и готовый ответ появляются сами, черновик, прокрутка и фокус не сбрасываются.
 * Пока вопрос в работе, тот же опрос обновляет состояние: переливающаяся
 * строка, шкала и «что делаю сейчас» (строки хода работы сервера бота), а кнопка «Спросить» становится
 * «Остановить». Готов — ответ, свёрнутое «Как считается», графики (TgChart, как «Открыть интерактивно»),
 * отчёт (TgReport) и расход. Кнопок следующего шага («[[…]]» под ответом) нет — решение владельца.
 *
 * Тексты — только textContent; HTML вставляется лишь из полей *_html, которые собрал сервер
 * (kultura_bot/engine/formatting.to_html: всё экранировано, разметка своя — b, i, code, pre, a, blockquote).
 * Беседа в адресе — ?t=<id>.
 * Общий список: поиск, «Мои» и страницы по PAGE. Ответ каталога, который устарел из-за нового
 * ввода или фильтра, отбрасывается. У общей беседы уточнение уходит, пока другой вопрос ещё идёт;
 * удаление и остановка — по флагам. request_id один на попытку и её сетевой повтор. */
(function () {
  'use strict';

  const POLL_MS = 2000;
  const LIST_EVERY_MS = 15000;
  const PAGE = 60;                 // столько же, сколько THREADS_LIMIT у каталога
  const SEARCH_MS = 250;
  const root = document.getElementById('rsRoot');
  if (!root) return;
  const $ = id => document.getElementById(id);
  // Подписи моделей и уровней рассуждения у вопросов ленты (routes/research.py: _model_menu).
  const parse = text => { try { return JSON.parse(text || '{}'); } catch (_) { return {}; } };
  const MODEL_NAMES = parse(root.dataset.models), EFFORT_NAMES = parse(root.dataset.efforts);
  const els = {
    side: $('rsSide'), sideClose: $('rsSideClose'), sideToggle: $('rsSideToggle'), scrim: $('rsScrim'),
    threads: $('rsThreads'), threadsEmpty: $('rsThreadsEmpty'), threadsStatus: $('rsThreadsStatus'),
    more: $('rsMore'), search: $('rsSearch'), mine: $('rsMine'), newBtn: $('rsNew'), newTop: $('rsNewTop'),
    main: $('rsMain'), title: $('rsTitle'), headActions: $('rsHeadActions'), del: $('rsDelete'),
    feed: $('rsFeed'), form: $('rsForm'), engine: $('rsEngine'), input: $('rsInput'),
    effortBtn: $('rsEffortBtn'), effortMenu: $('rsEffortMenu'), effortLabel: $('rsEffortLabel'),
    fast: $('rsFast'), fastTip: $('rsFastTip'), send: $('rsSend'), error: $('rsError'), info: $('rsInfo'), infoOpen: $('rsInfoOpen'),
    infoClose: $('rsInfoClose'), toast: $('rsToast'), suggest: $('rsSuggest'),
    files: $('rsFiles'), attach: $('rsAttach'), fileInput: $('rsFileInput'),
    logo: document.querySelector('#rsStart [data-kultura-logo]'),
  };
  const state = {
    threads: [], current: null, questions: [], mode: 'answer', sending: false, pollTimer: 0, listAt: 0, files: [],
    mounted: [], fonts: null, query: '', mine: false, listToken: 0, listAbort: null, hasMore: false,
    listLoading: false, listError: '', tailIds: new Set(), paged: false, archiveShared: false, shared: false, canDelete: null,
    threadGen: 0, localAsks: new Set(), polling: false,
  };

  /* ---------------- запросы ---------------- */

  function request(method, url, body, signal) {
    const opts = { method, cache: 'no-store', credentials: 'same-origin', headers: { Accept: 'application/json' } };
    if (signal) opts.signal = signal;
    if (body !== undefined) {
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(body);
    }
    return fetch(url, opts).then(async resp => {
      const data = await resp.json().catch(() => ({}));
      if (resp.status === 401) window.location.href = '/login?next=' + encodeURIComponent(location.pathname + location.search);
      if (!resp.ok) {
        const err = new Error((data && data.error) || ('Ошибка сервера ' + resp.status));
        err.status = resp.status;
        throw err;
      }
      return data;
    });
  }
  function isAbort(err) { return !!(err && err.name === 'AbortError'); }
  // Повтор — тот же body, значит тот же request_id. 401 и обычный отказ не повторяем.
  function postQuestion(body) {
    const retryable = err => !!(err && (err.name === 'TypeError' || (typeof err.status === 'number' && err.status >= 500)));
    return API.ask(body).catch(err => (retryable(err) ? API.ask(body) : Promise.reject(err)));
  }
  const API = {
    threads: (offset, limit, signal) => request('GET', catalogUrl(offset, limit), undefined, signal),
    thread: id => request('GET', '/api/research/threads/' + encodeURIComponent(id)),
    remove: id => request('DELETE', '/api/research/threads/' + encodeURIComponent(id)),
    ask: body => request('POST', '/api/research/ask', body),
    question: id => request('GET', '/api/research/questions/' + encodeURIComponent(id)),
    stop: id => request('POST', '/api/research/questions/' + encodeURIComponent(id) + '/stop', {}),
  };
  function catalogKey() { return state.query.trim() + '\n' + (state.mine ? '1' : '0'); }
  function catalogUrl(offset, limit) {
    const params = new URLSearchParams();
    params.set('offset', String(offset));
    params.set('limit', String(limit));
    const q = state.query.trim();
    if (q) params.set('q', q);
    if (state.mine) params.set('mine', '1');
    return '/api/research/threads?' + params.toString();
  }
  function newRequestId() {
    if (window.crypto && typeof window.crypto.randomUUID === 'function') return window.crypto.randomUUID();
    const bytes = new Uint8Array(16);
    if (window.crypto && window.crypto.getRandomValues) window.crypto.getRandomValues(bytes);
    else for (let i = 0; i < bytes.length; i++) bytes[i] = Math.floor(Math.random() * 256);
    bytes[6] = (bytes[6] & 15) | 64;
    bytes[8] = (bytes[8] & 63) | 128;
    const hex = Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('');
    return hex.slice(0, 8) + '-' + hex.slice(8, 12) + '-' + hex.slice(12, 16) + '-' + hex.slice(16, 20) + '-' + hex.slice(20);
  }
  function dedupeThreads(rows) {
    const seen = new Set();
    const out = [];
    for (const row of rows) {
      if (!row || seen.has(row.id)) continue;
      seen.add(row.id);
      out.push(row);
    }
    return out;
  }
  // Старые серверы не присылали shared. На общем сервере уточнения доступны также автору беседы.
  function applyThreadFlags(thread) {
    const hasDelete = !!(thread && Object.prototype.hasOwnProperty.call(thread, 'can_delete'));
    state.canDelete = hasDelete ? !!thread.can_delete : null;
    const shared = state.archiveShared || !!(thread && (thread.shared === true || thread.mine === false || state.canDelete === false));
    if (shared !== state.shared) {
      state.shared = shared;
      for (const q of state.questions.filter(item => item.active)) {
        const answer = els.feed.querySelector('article[data-id="' + CSS.escape(q.id) + '"] .rx-a');
        if (answer) fillAnswer(answer, q);
      }
      syncComposer();
    }
    syncDelete();
  }
  function fileOpenable(f) {
    return !!(f && f.available !== false && typeof f.url === 'string' && f.url !== '');
  }
  function whoLine(q) {
    if (!q || (q.name == null && q.origin == null)) return '';
    if (!q.name && !q.origin) return '';
    const parts = [];
    if (q.name) parts.push(String(q.name));
    if (q.origin === 'web') parts.push('Сайт');
    else if (q.origin === 'telegram') parts.push('Telegram');
    else if (q.origin) parts.push(String(q.origin));
    return parts.join(' · ');
  }

  /* ---------------- мелочи ---------------- */

  function el(tag, cls, text) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }
  function html(tag, cls, markup) {
    // Только HTML, собранный сервером (formatting.to_page_html): ссылки — в новой вкладке.
    const e = el(tag, cls);
    e.innerHTML = (markup || '').replace(/(<\/blockquote>|<\/pre>)\n/g, '$1');
    for (const a of e.querySelectorAll('a[href]')) { a.target = '_blank'; a.rel = 'noopener noreferrer'; }
    return e;
  }
  function svg(paths, cls) {
    const ns = 'http://www.w3.org/2000/svg';
    const s = document.createElementNS(ns, 'svg');
    s.setAttribute('viewBox', '0 0 24 24');
    s.setAttribute('aria-hidden', 'true');
    if (cls) s.setAttribute('class', cls);
    const p = document.createElementNS(ns, 'path');
    p.setAttribute('d', paths);
    s.append(p);
    return s;
  }
  let toastTimer = 0;
  function toast(msg) {
    els.toast.textContent = msg;
    els.toast.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { els.toast.hidden = true; }, 2600);
  }
  function showError(msg) {
    els.error.textContent = msg || '';
    els.error.hidden = !msg;
  }
  function plural(n, forms) {
    const a = Math.abs(n) % 100, b = a % 10;
    if (a > 10 && a < 20) return forms[2];
    if (b > 1 && b < 5) return forms[1];
    if (b === 1) return forms[0];
    return forms[2];
  }
  const MSK = { timeZone: 'Europe/Moscow' };
  function dayKey(d) { return d.toLocaleDateString('ru-RU', MSK); }
  function when(iso) {
    const d = new Date(iso || '');
    if (isNaN(d)) return '';
    const time = d.toLocaleTimeString('ru-RU', Object.assign({ hour: '2-digit', minute: '2-digit' }, MSK));
    if (dayKey(d) === dayKey(new Date())) return time;
    return d.toLocaleDateString('ru-RU', Object.assign({ day: 'numeric', month: 'short' }, MSK)) + ', ' + time;
  }
  function group(iso) {
    const d = new Date(iso || '');
    if (isNaN(d)) return 'Ранее';
    const now = new Date();
    if (dayKey(d) === dayKey(now)) return 'Сегодня';
    if (dayKey(d) === dayKey(new Date(now.getTime() - 864e5))) return 'Вчера';
    if (now - d < 7 * 864e5) return 'Последние 7 дней';
    return 'Ранее';
  }
  function fontsReady() {
    if (!state.fonts) state.fonts = window.TgChart ? window.TgChart.fontsReady() : Promise.resolve();
    return state.fonts;
  }
  function setUrl(threadId, push) {
    const url = threadId ? '/research?t=' + encodeURIComponent(threadId) : '/research';
    if (url === location.pathname + location.search) return;
    (push ? history.pushState : history.replaceState).call(history, { t: threadId || null }, '', url);
  }
  function active() { return state.questions.find(q => q.active) || null; }

  /* ---------------- беседы ---------------- */

  function listEmptyText() {
    if (state.query.trim()) return 'Ничего не найдено.';
    if (state.mine) return 'Здесь появятся ваши беседы.';
    return 'Здесь появятся беседы.';
  }
  function renderListStatus() {
    if (els.threadsEmpty) {
      els.threadsEmpty.textContent = listEmptyText();
      els.threadsEmpty.hidden = !!(state.listLoading || state.threads.length);
    }
    if (els.threadsStatus) {
      const text = state.listError || (state.listLoading && !state.threads.length ? 'Загружаю…' : '');
      els.threadsStatus.textContent = text;
      els.threadsStatus.hidden = !text;
    }
    if (els.more) {
      els.more.hidden = state.hasMore !== true;
      els.more.disabled = !!state.listLoading;
    }
  }
  function renderThreads() {
    els.threads.textContent = '';
    let last = '';
    for (const t of state.threads) {
      const g = group(t.last_at);
      if (g !== last) { els.threads.append(el('div', 'rx-group', g)); last = g; }
      const b = el('button', 'rx-thread');
      b.type = 'button';
      b.dataset.id = t.id || '';
      const title = t.title || 'Без вопроса';
      const count = typeof t.questions === 'number' ? t.questions : null;
      b.title = count === null ? title : (title + ' · ' + count + ' ' + plural(count, ['вопрос', 'вопроса', 'вопросов']));
      b.setAttribute('aria-current', t.id === state.current ? 'true' : 'false');
      b.append(el('span', 'rx-thread-title', title));
      if (t.active) b.append(el('span', 'rx-thread-live'));
      b.addEventListener('click', () => { closeSide(); if (t.id !== state.current) openThread(t.id, true); });
      els.threads.append(b);
    }
    renderListStatus();
  }
  function sideOpen() { return root.classList.contains('is-side-open'); }
  function openSide() {
    root.classList.add('is-side-open');
    els.scrim.hidden = false;
    els.sideToggle.setAttribute('aria-expanded', 'true');
    // Фокус — в панель: на открытую беседу, иначе на «Новая беседа» (клавиатура и экранный диктор).
    const target = els.threads.querySelector('[aria-current="true"]') || els.newBtn;
    requestAnimationFrame(() => target.focus({ preventScroll: true }));
  }
  function closeSide(back) {
    const was = sideOpen();
    root.classList.remove('is-side-open');
    els.scrim.hidden = true;
    els.sideToggle.setAttribute('aria-expanded', 'false');
    if (was && back) els.sideToggle.focus({ preventScroll: true });
  }
  function renderEngine(engine) {
    const text = engine && !engine.ok ? engine.text : '';
    els.engine.textContent = text || '';
    els.engine.hidden = !text;
  }
  function loadThreads(opts) {
    const append = !!(opts && opts.append);
    const refresh = !!(opts && opts.refresh);
    const key = catalogKey();
    const offset = append ? state.threads.length : 0;
    let token = state.listToken;
    let signal = null;
    if (!refresh) {
      // Новый поиск, фильтр или страница отменяют прошлый запрос. Фоновое обновление — нет:
      // иначе оно сотрёт то, что пользователь только что набрал.
      token = ++state.listToken;
      if (state.listAbort) state.listAbort.abort();
      state.listAbort = typeof AbortController === 'function' ? new AbortController() : null;
      signal = state.listAbort ? state.listAbort.signal : null;
      state.listLoading = true;
      state.listError = '';
      if (!append) {
        state.threads = [];
        state.tailIds = new Set();
        state.paged = false;
        state.hasMore = false;
      }
      renderThreads();
    }
    state.listAt = Date.now();
    return API.threads(offset, PAGE, signal).then(data => {
      if (token !== state.listToken || key !== catalogKey()) return data;
      if (data.shared === true) state.archiveShared = true;
      const rows = dedupeThreads(data.threads || []);
      if (append) {
        for (const row of rows) {
          if (state.threads.some(t => t.id === row.id)) continue;
          state.threads.push(row);
          state.tailIds.add(row.id);
        }
        state.paged = state.tailIds.size > 0;
        state.hasMore = data.has_more === true;
      } else if (refresh) {
        const headIds = new Set(rows.map(t => t.id));
        const tail = state.threads.filter(t => state.tailIds.has(t.id) && !headIds.has(t.id));
        state.threads = rows.concat(tail);
        if (!state.paged) state.hasMore = data.has_more === true;
      } else {
        state.tailIds = new Set();
        state.paged = false;
        state.threads = rows;
        state.hasMore = data.has_more === true;
      }
      const listedError = state.listError;
      state.listError = '';
      renderThreads();
      renderEngine(data.engine);
      if (listedError && els.error.textContent === listedError) showError('');
      return data;
    }).catch(err => {
      if (isAbort(err) || token !== state.listToken || key !== catalogKey()) return;
      if (refresh) return;
      state.listError = (err && err.message) || 'Список не загрузился';
      showError(state.listError);
      renderListStatus();
    }).finally(() => {
      if (!refresh && token === state.listToken && key === catalogKey()) {
        state.listLoading = false;
        renderListStatus();
      }
    });
  }

  /* ---------------- беседа ---------------- */

  function clearFeed() {
    for (const m of state.mounted) { try { if (m.destroy) m.destroy(); } catch (e) { /* уже убран */ } }
    state.mounted = [];
    els.feed.textContent = '';
  }
  function setEmpty(empty) {
    const was = els.main.classList.contains('is-empty');
    els.main.classList.toggle('is-empty', empty);
    els.del.hidden = empty || !state.current || state.canDelete === false;
    if (els.newTop) els.newTop.hidden = empty;
    // Беседа снова пустая — логотип набирается заново (при открытии страницы его начал static/logo.js).
    if (empty && !was && window.KulturaLogo && els.logo) window.KulturaLogo.play(els.logo);
  }
  function setTitle() {
    const first = state.questions[0];
    els.title.textContent = first ? first.question.replace(/\s+/g, ' ').slice(0, 160) : '';
    document.title = first ? els.title.textContent.slice(0, 60) + ' — kultura.research' : 'kultura.research';
  }

  function newThread(push, focus) {
    clearTimeout(state.pollTimer);
    state.threadGen += 1;                    // поздний ответ открытой беседы уже не подменяет пустую
    state.current = null;
    state.questions = [];
    state.shared = state.archiveShared;
    state.canDelete = null;
    clearFeed();
    resetDelete();
    setTitle();
    setEmpty(true);
    setUrl(null, push);
    renderThreads();
    syncComposer();
    if (focus) els.input.focus();            // не при открытии страницы: на телефоне выскочила бы клавиатура
  }

  function openThread(id, push) {
    showError('');
    const gen = ++state.threadGen;
    return API.thread(id).then(data => {
      if (gen !== state.threadGen) return;
      const thread = (data && data.thread) || {};
      state.current = thread.id || id;
      state.questions = thread.questions || [];
      applyThreadFlags(thread);
      setUrl(state.current, push);
      renderThread();
      renderThreads();
      schedulePoll();
    }).catch(err => {
      if (gen !== state.threadGen || isAbort(err)) return;
      showError(err.message);
      newThread(false);
    });
  }

  function renderThread(keepPlace) {
    const top = keepPlace ? window.scrollY : 0;
    const focused = keepPlace ? document.activeElement : null;
    clearFeed();
    resetDelete();
    setTitle();
    setEmpty(state.questions.length === 0);
    for (const q of state.questions) els.feed.append(renderTurn(q));
    syncComposer();
    if (keepPlace) {
      window.scrollTo(0, top);
      if (focused && focused !== document.body && document.contains(focused)) {
        try { focused.focus({ preventScroll: true }); } catch (e) { /* фокус уже там */ }
      }
      return;
    }
    // К началу последнего вопроса — когда графики уже нарисованы (они ждут те же шрифты, раньше в очереди).
    const last = els.feed.lastElementChild;
    if (last) fontsReady().then(() => requestAnimationFrame(() => last.scrollIntoView({ block: 'start' })));
  }

  // Файлы вопроса в ленте: картинка — миниатюрой, остальное — значком с именем; открываются в новой вкладке
  // (сайт проверяет доступ участника к Research).
  function questionFiles(files) {
    const box = el('div', 'rx-q-files');
    for (const f of files) {
      // Старый ответ без available и с url — ссылка, как раньше. Нет файла в архиве — только текст.
      if (!fileOpenable(f)) {
        const name = f && f.name ? String(f.name) : 'без имени';
        box.append(el('span', 'rx-q-file is-archived', 'Файл «' + name + '» в архиве недоступен'));
        continue;
      }
      const a = el('a', 'rx-q-file' + (f.kind === 'image' ? ' is-image' : ''));
      a.href = f.url;
      a.target = '_blank';
      a.rel = 'noopener';
      a.title = f.name || '';
      if (f.kind === 'image') {
        const img = el('img');
        img.src = f.url;
        img.alt = f.name || '';
        img.loading = 'lazy';
        a.append(img);
      } else {
        a.append(el('span', 'rx-file-badge', badge(f.name)), el('span', 'rx-file-name', f.name || ''),
          el('span', 'rx-file-size', bytes(f.size)));
      }
      box.append(a);
    }
    return box;
  }

  function renderTurn(q) {
    const turn = el('article', 'rx-turn');
    turn.dataset.id = q.id;
    const ask = el('div', 'rx-q');
    const who = whoLine(q);
    if (who) ask.append(el('div', 'rx-q-who', who));
    const model = MODEL_NAMES[q.model] ? MODEL_NAMES[q.model] + (EFFORT_NAMES[q.effort] ? ' · ' + EFFORT_NAMES[q.effort].toLowerCase() : '') : '';
    const tags = [model, q.mode === 'report' ? 'ИССЛЕДОВАНИЕ' : '', q.fast ? 'БЫСТРО' : ''].filter(Boolean);
    if (tags.length) ask.append(el('div', 'rx-q-meta', tags.join(' · ')));
    ask.append(el('div', 'rx-q-text', q.question));
    if (q.files && q.files.length) ask.append(questionFiles(q.files));
    turn.append(ask);
    const answer = el('div', 'rx-a');
    turn.append(answer);
    fillAnswer(answer, q);
    return turn;
  }

  // Строки хода работы сервера бота (kultura_bot/engine/progress.Tracker.render):
  // «Собираю отчёт · 0:42», «▰▰▰▱▱▱▱▱▱▱ ≈ 2 мин осталось», «Сейчас: …», «Сделано: …».
  function parseProgress(text) {
    const lines = String(text || '').split('\n').map(s => s.trim()).filter(Boolean);
    const out = { title: '', clock: '', fraction: null, left: '', rest: [] };
    if (!lines.length) return out;
    const head = lines[0].split(' · ');
    out.title = head[0];
    if (head.length > 1) out.clock = head[head.length - 1];
    for (const line of lines.slice(1)) {
      const m = out.fraction === null ? line.match(/^([▰▱]+)\s*(.*)$/) : null;
      if (m) {
        out.fraction = (m[1].match(/▰/g) || []).length / m[1].length;
        out.left = m[2];
      } else {
        out.rest.push(line);
      }
    }
    return out;
  }

  function runBox(q) {
    const box = el('div', 'rx-run');
    const head = el('div', 'rx-run-head');
    head.append(el('span', 'rx-dot'));
    let p = { title: '', clock: '', fraction: null, left: '', rest: [] };
    if (q.status === 'queued') {
      head.append(el('span', 'rx-shimmer', 'В очереди'));
      box.append(head, el('div', 'rx-run-line', q.progress || 'Сервер бота возьмёт вопрос, когда освободится.'));
    } else if (q.status === 'taken' || !q.progress) {
      head.append(el('span', 'rx-shimmer', 'Начинаю…'));
      box.append(head);
    } else {
      p = parseProgress(q.progress);
      head.append(el('span', 'rx-shimmer', p.title || 'Отвечаю'));
      if (p.clock) head.append(el('span', 'rx-clock', p.clock));
      box.append(head);
      if (p.fraction !== null) {
        const meter = el('div', 'rx-meter');
        const fill = el('span');
        fill.style.width = Math.max(4, Math.round(p.fraction * 100)) + '%';
        meter.append(fill);
        box.append(meter);
      }
      if (p.left) box.append(el('div', 'rx-run-line', p.left));
      for (const line of p.rest) box.append(el('div', 'rx-run-line' + (/^Сделано:/.test(line) ? ' is-mono' : ''), line));
    }
    if (q.stopping) box.append(el('div', 'rx-run-line', 'Останавливаю: шаг, который уже идёт, дойдёт до конца…'));
    // У каждого вопроса своя кнопка остановки, если сервер разрешил действие участнику.
    if (state.shared && q.can_stop === true) {
      const stopBtn = el('button', 'rx-pill rx-turn-stop', q.stopping ? 'Останавливаю…' : 'Остановить');
      stopBtn.type = 'button';
      stopBtn.disabled = !!q.stopping;
      stopBtn.addEventListener('click', () => stopQuestion(q.id));
      box.append(stopBtn);
    }
    return box;
  }

  function costLine(cost) {
    if (!cost || !cost.steps) return '';
    let line = '$' + Number(cost.usd || 0).toFixed(2) + ' · ' + cost.steps + ' ' +
      plural(cost.steps, ['запрос', 'запроса', 'запросов']) + ' к модели';
    if (cost.fast_steps) line += ' · быстрых ' + cost.fast_steps + ', цена ×2';
    return line;
  }

  function fillAnswer(box, q) {
    box.textContent = '';
    if (q.active) { box.append(runBox(q)); return; }
    const meta = el('div', 'rx-meta-line');
    const cost = costLine(q.cost);
    if (cost) meta.append(el('span', null, cost));
    if (q.finished_at) meta.append(el('span', null, when(q.finished_at)));
    if (q.status !== 'done') {
      box.append(el('div', 'rx-fail' + (q.status === 'error' ? ' is-error' : ''),
        q.shown || (q.status === 'stopped' ? 'Остановлено.' : 'Ответа нет.')));
      if (meta.childElementCount) box.append(meta);
      return;
    }
    if (q.notice) box.append(el('div', 'rx-notice', q.notice));
    const later = [];
    for (const card of q.cards || []) {
      if (card.kind === 'chart') box.append(chartCard(card, later));
      else if (card.kind === 'report') box.append(reportCard(card, later));
    }
    if (q.answer_html) box.append(html('div', 'rx-prose', q.answer_html));
    if (q.how_html) {
      const fold = el('details', 'rx-how');
      const sum = el('summary');
      sum.append(svg('M9 6l6 6-6 6', 'rx-how-chev'), document.createTextNode('Как считается'));
      fold.append(sum, html('div', 'rx-prose rx-prose-sm', q.how_html));
      box.append(fold);
    }
    if (meta.childElementCount) box.append(meta);
    if (later.length) fontsReady().then(() => later.forEach(fn => fn()));
  }

  function chartCard(card, later) {
    const wrap = el('div', 'rx-card');
    if (card.caption_html) wrap.append(html('div', 'rx-prose', card.caption_html));
    const box = el('div');
    wrap.append(box);
    later.push(() => {
      if (!window.TgChart) { box.append(el('p', 'rx-notice', 'График не загрузился.')); return; }
      const howNode = card.how_html ? html('div', 'rep-text', card.how_html) : null;
      state.mounted.push(window.TgChart.mount(box, card.spec, { mode: 'app', toast, howNode }));
    });
    return wrap;
  }

  function reportCard(card, later) {
    const wrap = el('div', 'rx-report');
    const box = el('div');
    wrap.append(box);
    if (card.page) {
      const foot = el('div', 'rx-report-foot');
      const a = el('a', null, 'Открыть отдельной страницей');
      a.href = card.page;
      a.target = '_blank';
      a.rel = 'noopener';
      foot.append(a, el('span', null, 'там же — ссылка для браузера'));
      wrap.append(foot);
    }
    later.push(() => {
      if (!window.TgReport) { box.append(el('p', 'rx-notice', 'Отчёт не загрузился.')); return; }
      state.mounted.push(window.TgReport.mount(box, card.view, { toast }));
    });
    return wrap;
  }

  function updateQuestion(q, quiet) {
    if (!q) return;
    const i = state.questions.findIndex(x => x.id === q.id);
    if (i < 0) return;
    const before = state.questions[i];
    state.questions[i] = q;
    const turn = els.feed.querySelector('article[data-id="' + CSS.escape(q.id) + '"]');
    if (!turn) return;
    if (before.status !== q.status || before.progress !== q.progress || before.stopping !== q.stopping ||
        before.active !== q.active || before.can_stop !== q.can_stop || before.answer_html !== q.answer_html) {
      fillAnswer(turn.querySelector('.rx-a'), q);
    }
    // К своему ответу прокручиваем. Чужой ход, который подтянулся опросом, экран не двигает.
    if (!quiet && before.active && !q.active && state.localAsks.has(q.id)) {
      loadThreads({ refresh: true });
      const answer = turn.querySelector('.rx-a');
      if (answer) answer.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    } else if (before.active && !q.active) {
      loadThreads({ refresh: true });
    }
    syncComposer();
  }

  // Сервер задаёт порядок. Свой вопрос, которого в ответе ещё нет, остаётся в конце и не пропадает.
  // quiet — опрос открытой беседы: новые ходы дописываются, черновик и место на странице не трогаем.
  function mergeThread(questions, quiet) {
    const incoming = questions || [];
    const incomingIds = new Set(incoming.map(q => q && q.id));
    const pending = state.questions.filter(q => q && q.id && !incomingIds.has(q.id));
    const apply = q => {
      const prev = state.questions.find(item => item.id === q.id);
      if (prev && prev.active && state.localAsks.has(q.id)) return;
      updateQuestion(q, true);
    };
    const same = !pending.length && incoming.length === state.questions.length &&
      incoming.every((q, i) => state.questions[i] && state.questions[i].id === q.id);
    if (same) { incoming.forEach(apply); return; }
    const known = state.questions.length;
    const extended = !pending.length && incoming.length >= known &&
      state.questions.every((q, i) => incoming[i] && incoming[i].id === q.id);
    if (extended) {
      incoming.slice(0, known).forEach(apply);
      incoming.slice(known).forEach(q => placeQuestion(q, false));
      syncComposer();
      return;
    }
    const prefix = state.questions.slice(0, incoming.length);
    const tail = state.questions.slice(incoming.length);
    const prefixSame = prefix.length === incoming.length &&
      incoming.every((q, i) => prefix[i] && prefix[i].id === q.id) &&
      tail.every(q => pending.some(p => p.id === q.id));
    if (prefixSame) { incoming.forEach(apply); return; }
    state.questions = incoming.concat(pending);
    renderThread(!!quiet);
  }

  /* ---------------- опрос ---------------- */

  function schedulePoll() {
    clearTimeout(state.pollTimer);
    if (!state.current) return;
    state.pollTimer = setTimeout(poll, POLL_MS);
  }
  function poll() {
    clearTimeout(state.pollTimer);
    if (!state.current) return;
    if (document.hidden) { schedulePoll(); return; }
    if (state.polling) return;
    state.polling = true;
    const gen = state.threadGen;
    const threadId = state.current;
    const running = state.questions.filter(q => q.active);
    const jobs = running.map(q => API.question(q.id).then(d => {
      if (gen !== state.threadGen || state.current !== threadId) return;
      updateQuestion(d.question);
    }).catch(() => {}));
    jobs.push(API.thread(threadId).then(data => {
      if (gen !== state.threadGen || state.current !== threadId) return;
      const thread = (data && data.thread) || {};
      applyThreadFlags(thread);
      mergeThread(thread.questions || [], true);
    }).catch(() => {}));
    Promise.all(jobs).then(() => {
      if (gen !== state.threadGen || state.current !== threadId) return;
      if (Date.now() - state.listAt > LIST_EVERY_MS) loadThreads({ refresh: true });
    }).finally(() => {
      state.polling = false;
      if (state.current) schedulePoll();
    });
  }

  /* ---------------- вопрос ---------------- */

  function composerStops() {
    if (state.shared) return false;
    const running = active();
    return !!(running && running.can_stop !== false);
  }
  function syncComposer() {
    const stop = composerStops();
    const running = active();
    els.send.classList.toggle('is-stop', stop);
    els.send.setAttribute('aria-label', stop ? 'Остановить' : 'Спросить');
    els.send.title = stop ? 'Остановить' : 'Спросить';
    els.send.disabled = stop ? !!(running && running.stopping) : (state.sending || !els.input.value.trim());
  }

  function grow() {
    els.input.style.height = 'auto';
    els.input.style.height = Math.min(els.input.scrollHeight, Math.round(window.innerHeight * 0.4)) + 'px';
  }

  function placeQuestion(q, scroll) {
    const i = state.questions.findIndex(x => x.id === q.id);
    const turn = renderTurn(q);
    if (i >= 0) {
      state.questions[i] = q;
      const prev = els.feed.querySelector('article[data-id="' + CSS.escape(q.id) + '"]');
      if (prev) prev.replaceWith(turn);
      else els.feed.append(turn);
      return;
    }
    state.questions.push(q);
    els.feed.append(turn);
    if (scroll) requestAnimationFrame(() => turn.scrollIntoView({ block: 'start', behavior: 'smooth' }));
  }

  // typed — вопрос из поля: после отправки поле очищается; готовый вопрос набранный текст не трогает.
  async function ask(text, typed) {
    const question = (text || '').trim();
    if (!question || state.sending || (!state.shared && active())) return;
    showError('');
    state.sending = true;
    syncComposer();
    const requestId = newRequestId();          // новый на каждую отправку; повтор сети ниже шлёт тот же
    const gen = state.threadGen;
    const body = { question, model: pick.model, effort: pick.effort, mode: state.mode,
      fast: !!(els.fast && els.fast.getAttribute('aria-pressed') === 'true'), request_id: requestId };
    if (state.current) body.thread_id = state.current;
    const attached = typed ? state.files.slice() : [];         // готовый вопрос — без файлов: он о данных сети
    try {
      if (attached.length) body.files = await Promise.all(attached.map(async f => ({ name: f.name, data: await base64Of(f.file) })));
    } catch (err) {
      showError(err.message);
      state.sending = false;
      syncComposer();
      return;
    }
    if (gen !== state.threadGen) {
      state.sending = false;
      syncComposer();
      return;
    }
    return postQuestion(body).then(data => {
      if (gen !== state.threadGen) {
        loadThreads({ refresh: true });
        return;
      }
      const q = data.question;
      if (q.thread_id && q.thread_id !== state.current) {
        state.current = q.thread_id;
        state.questions = [];
        state.shared = data.shared === true || state.archiveShared;
        state.canDelete = null;
        clearFeed();
        setUrl(q.thread_id, true);
      }
      placeQuestion(q, true);
      state.localAsks.add(q.id);
      setTitle();
      setEmpty(false);
      if (typed) {
        els.input.value = '';
        grow();
        clearFiles(attached);                                   // ушедшие с вопросом; добавленные за это время — остаются
      }
      if (els.fast) els.fast.setAttribute('aria-pressed', 'false');     // быстрый режим — только для этого вопроса
      loadThreads({ refresh: true });
      schedulePoll();
    }).catch(err => showError(err.message)).finally(() => {
      state.sending = false;
      syncComposer();
    });
  }

  function stopQuestion(id) {
    const running = state.questions.find(q => q.id === id);
    if (!running || running.stopping || running.can_stop === false) return;
    API.stop(id).then(data => updateQuestion(data.question)).catch(err => { toast(err.message); syncComposer(); });
  }
  function stop() {
    const running = active();
    if (!running || running.stopping || running.can_stop === false) return;
    els.send.disabled = true;
    stopQuestion(running.id);
  }

  /* ---------------- удаление беседы ---------------- */

  function resetDelete() {
    els.headActions.textContent = '';
    els.headActions.append(els.del);
    if (els.newTop) els.headActions.append(els.newTop);
    els.del.hidden = !state.current || state.canDelete === false;
  }
  function syncDelete() {
    if (!els.headActions.contains(els.del)) return;    // на экране подтверждение — не сбрасывать его опросом
    els.del.hidden = !state.current || state.canDelete === false;
  }
  els.del.addEventListener('click', () => {
    const id = state.current;
    if (!id) return;
    els.headActions.textContent = '';
    els.headActions.append(el('span', 'rx-confirm', 'Удалить беседу?'));
    const yes = el('button', 'rx-pill rx-pill-danger', 'Удалить');
    yes.type = 'button';
    const no = el('button', 'rx-pill', 'Отмена');
    no.type = 'button';
    no.addEventListener('click', resetDelete);
    yes.addEventListener('click', () => {
      yes.disabled = true;
      API.remove(id).then(() => {
        state.threads = state.threads.filter(t => t.id !== id);
        state.tailIds.delete(id);
        newThread(true);
        toast('Беседа удалена');
      }).catch(err => { yes.disabled = false; toast(err.message); });
    });
    els.headActions.append(yes, no);
  });

  /* ---------------- поле вопроса ---------------- */

  /* глубина ответа: кнопка справа и меню, как выбор усилия у моделей */

  const effortItems = [...els.effortMenu.querySelectorAll('[data-mode]')];
  function effortOpen() { return !els.effortMenu.hidden; }
  function setMode(mode) {
    state.mode = mode;
    for (const item of effortItems) item.setAttribute('aria-checked', item.dataset.mode === mode ? 'true' : 'false');
    const current = effortItems.find(item => item.dataset.mode === mode);
    if (current) els.effortLabel.textContent = current.dataset.label;
    els.effortBtn.dataset.mode = mode;
  }
  function openEffort() {
    els.effortMenu.hidden = false;
    els.effortBtn.setAttribute('aria-expanded', 'true');
    // Вниз, если там хватает места (пустая беседа), иначе вверх (поле прижато к низу).
    const r = els.effortBtn.getBoundingClientRect();
    const h = els.effortMenu.offsetHeight;
    els.effortMenu.classList.toggle('is-up', window.innerHeight - r.bottom < h + 16 && r.top > h + 16);
    (effortItems.find(item => item.getAttribute('aria-checked') === 'true') || effortItems[0]).focus();
  }
  function closeEffort(back) {
    if (!effortOpen()) return;
    els.effortMenu.hidden = true;
    els.effortBtn.setAttribute('aria-expanded', 'false');
    if (back) els.effortBtn.focus();
  }
  els.effortBtn.addEventListener('click', () => (effortOpen() ? closeEffort() : openEffort()));
  effortItems.forEach((item, i) => {
    item.addEventListener('click', () => { setMode(item.dataset.mode); closeEffort(true); });
    item.addEventListener('keydown', e => {
      const step = e.key === 'ArrowDown' ? 1 : e.key === 'ArrowUp' ? -1 : 0;
      if (step) {
        e.preventDefault();
        effortItems[(i + step + effortItems.length) % effortItems.length].focus();
      } else if (e.key === 'Tab') {
        closeEffort();
      }
    });
  });
  document.addEventListener('click', e => {
    if (effortOpen() && !e.target.closest('#rsEffort')) closeEffort();
  });

  /* быстрый режим: молния; подсказка — при наведении, на телефоне (наведения нет) — сообщением */

  const noHover = window.matchMedia && window.matchMedia('(hover: none)').matches;
  if (els.fast) {
    els.fast.addEventListener('click', () => {
      const on = els.fast.getAttribute('aria-pressed') !== 'true';
      els.fast.setAttribute('aria-pressed', on ? 'true' : 'false');
      if (on && noHover && els.fastTip) toast(els.fastTip.textContent.replace(/\s+/g, ' ').trim());
    });
  }
  /* модель OpenAI и уровень рассуждения (2026-12-15): одно меню, две группы; выбор помнит браузер
     для этого входа. Уровни — только из списка выбранной модели (data-efforts); не подходит прежний —
     ближайший ниже по шкале, как providers.fit_effort на сервере бота. */
  const picker = $('rsModelPicker');
  const pick = { model: '', effort: '' };
  if (picker) {
    const button = $('rsModelBtn'), menu = $('rsModelMenu');
    const models = [...menu.querySelectorAll('[data-model]')];
    const efforts = [...menu.querySelectorAll('[data-effort]')];
    const scale = efforts.map(o => o.dataset.effort);
    const allowed = id => {
      const item = models.find(o => o.dataset.model === id);
      return item && item.dataset.efforts ? item.dataset.efforts.split(' ') : [];
    };
    const fit = (id, wanted) => {
      const list = allowed(id);
      if (!list.length) return '';
      if (list.includes(wanted)) return wanted;
      const lower = list.filter(e => scale.indexOf(e) < scale.indexOf(wanted));
      return lower.length ? lower[lower.length - 1] : list[0];
    };
    const visible = () => [...models, ...efforts].filter(o => !o.hidden);
    function render() {
      const model = models.find(o => o.dataset.model === pick.model);
      const list = allowed(pick.model);
      models.forEach(o => o.setAttribute('aria-checked', String(o === model)));
      efforts.forEach(o => {
        o.hidden = !list.includes(o.dataset.effort);
        o.setAttribute('aria-checked', String(o.dataset.effort === pick.effort));
      });
      $('rsModelEffortHead').hidden = !list.length;
      const effort = efforts.find(o => o.dataset.effort === pick.effort);
      $('rsModelLabel').textContent = model.dataset.label + (effort ? ' · ' + effort.dataset.label.toLowerCase() : '');
    }
    function choose(model, effort, remember) {
      if (typeof model !== 'string' || !models.some(o => o.dataset.model === model)) return false;
      pick.model = model;
      // Уровень не выбран (был пункт Claude) — уровень из настроек бота, подогнанный под модель.
      pick.effort = fit(model, effort || pick.effort || picker.dataset.effort || picker.dataset.botEffort);
      render();
      place();
      if (remember) try { localStorage.setItem(picker.dataset.storageKey, JSON.stringify(pick)); } catch (_) {}
      return true;
    }
    function closeModel(focus = false) {
      menu.hidden = true; button.setAttribute('aria-expanded', 'false');
      if (focus) button.focus();
    }
    function place() {
      // Меню длинное: открываем туда, где больше места, и не даём ему уйти за край экрана.
      // Зовётся и после выбора модели: список уровней меняет высоту меню.
      if (menu.hidden) return;
      const r = button.getBoundingClientRect(), below = innerHeight - r.bottom - 16, above = r.top - 16;
      menu.style.maxHeight = '';
      const up = menu.offsetHeight > below && above > below;
      menu.classList.toggle('is-up', up);
      if (menu.offsetHeight > (up ? above : below)) menu.style.maxHeight = Math.max(160, up ? above : below) + 'px';
    }
    function openModel() {
      menu.hidden = false; button.setAttribute('aria-expanded', 'true');
      place();
      (models.find(o => o.dataset.model === pick.model) || models[0]).focus();
    }
    let saved = null;
    try { saved = JSON.parse(localStorage.getItem(picker.dataset.storageKey) || 'null'); } catch (_) {}
    if (!(saved && choose(saved.model, saved.effort))) choose(picker.dataset.model, picker.dataset.effort);
    button.addEventListener('click', () => (menu.hidden ? openModel() : closeModel()));
    button.addEventListener('keydown', e => {
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); openModel(); }
    });
    // Модель — меню остаётся открытым (рядом выбор уровня); уровень — меню закрывается.
    models.forEach(o => o.addEventListener('click', () => { choose(o.dataset.model, pick.effort, true); o.focus(); }));
    efforts.forEach(o => o.addEventListener('click', () => { choose(pick.model, o.dataset.effort, true); closeModel(true); }));
    picker.addEventListener('keydown', e => {
      if (e.key === 'Escape') { e.preventDefault(); closeModel(true); }
      if (e.key === 'Tab') closeModel();
      if (!menu.hidden && ['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(e.key) && e.target !== button) {
        e.preventDefault();
        const items = visible(), i = items.indexOf(document.activeElement);
        const next = e.key === 'Home' ? 0 : e.key === 'End' ? items.length - 1
          : (i + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length;
        items[next].focus();
      }
    });
    document.addEventListener('click', e => { if (!picker.contains(e.target)) closeModel(); });
    picker.addEventListener('focusout', e => { if (!picker.contains(e.relatedTarget)) closeModel(); });
  }
  els.form.addEventListener('submit', e => {
    e.preventDefault();
    if (composerStops()) stop(); else ask(els.input.value, true);
  });
  els.input.addEventListener('input', () => { grow(); syncComposer(); });
  els.input.addEventListener('keydown', e => {
    // Enter — отправить, Shift+Enter — новая строка (как в чатах моделей); во время набора иероглифов — нет.
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      if (!composerStops()) ask(els.input.value, true);
    }
  });

  /* ---------------- файлы к вопросу ---------------- */

  // Пределы — с сервера (kultura_bot/settings.py, WEB_FILES_*); тип сайт ещё раз проверит по содержимому.
  const LIMITS = { count: +root.dataset.filesMax || 5, file: +root.dataset.fileMax || 10485760,
    total: +root.dataset.filesTotal || 20971520 };
  const EXT_KIND = { jpg: 'image', jpeg: 'image', png: 'image', webp: 'image', gif: 'image', pdf: 'pdf',
    xlsx: 'table', csv: 'table', tsv: 'table', txt: 'text', md: 'text', json: 'text' };
  const ACCEPTED = 'Понимаю картинки (JPEG, PNG, WebP, GIF), PDF, Excel (.xlsx), CSV и текст.';
  const PLACEHOLDER = els.input.placeholder;
  let fileSeq = 0;

  function extOf(name) { const m = /\.([A-Za-z0-9]{1,5})$/.exec(name || ''); return m ? m[1].toLowerCase() : ''; }
  function badge(name) { return (extOf(name) || 'файл').toUpperCase().slice(0, 4); }
  function bytes(n) {
    if (n >= 1048576) return (n / 1048576).toFixed(1).replace('.', ',') + ' МБ';
    return Math.max(1, Math.round(n / 1024)) + ' КБ';
  }
  function kindOf(file) {
    const kind = EXT_KIND[extOf(file.name)];
    if (kind) return kind;
    if (/^image\/(jpeg|png|webp|gif)$/.test(file.type)) return 'image';
    return file.type === 'application/pdf' ? 'pdf' : '';
  }
  function base64Of(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result || '').split(',', 2)[1] || '');
      reader.onerror = () => reject(new Error('Файл «' + file.name + '» не прочитался — приложите его ещё раз'));
      reader.readAsDataURL(file);
    });
  }
  function addFiles(list) {
    showError('');
    const problems = [];
    for (const file of list) {
      const name = file.name || 'картинка.png';
      if (state.files.length >= LIMITS.count) { problems.push('Не больше ' + LIMITS.count + ' файлов к вопросу.'); break; }
      const kind = kindOf(file);
      if (!kind) { problems.push('Файл «' + name + '» я не читаю. ' + ACCEPTED); continue; }
      if (file.size > LIMITS.file) { problems.push('Файл «' + name + '» больше ' + bytes(LIMITS.file) + '.'); continue; }
      const total = state.files.reduce((sum, f) => sum + f.size, 0) + file.size;
      if (total > LIMITS.total) { problems.push('Все файлы вопроса вместе — не больше ' + bytes(LIMITS.total) + '.'); continue; }
      state.files.push({ id: ++fileSeq, file, name, size: file.size, kind,
        preview: kind === 'image' ? URL.createObjectURL(file) : '' });
    }
    if (problems.length) showError(problems.join(' '));
    renderFiles();
    syncComposer();
  }
  function removeFile(id) {
    const gone = state.files.find(f => f.id === id);
    if (gone && gone.preview) URL.revokeObjectURL(gone.preview);
    state.files = state.files.filter(f => f.id !== id);
    renderFiles();
    els.input.focus();
  }
  function clearFiles(sent) {
    const gone = sent || state.files;
    for (const f of gone) if (f.preview) URL.revokeObjectURL(f.preview);
    state.files = state.files.filter(f => !gone.includes(f));
    renderFiles();
  }
  function renderFiles() {
    els.files.textContent = '';
    els.files.hidden = !state.files.length;
    for (const f of state.files) {
      const chip = el('div', 'rx-file');
      chip.title = f.name;
      if (f.preview) {
        const img = el('img', 'rx-file-thumb');
        img.src = f.preview;
        img.alt = '';
        chip.append(img);
      } else {
        chip.append(el('span', 'rx-file-badge', badge(f.name)));
      }
      const meta = el('span', 'rx-file-meta');
      meta.append(el('span', 'rx-file-name', f.name), el('span', 'rx-file-size', bytes(f.size)));
      const x = el('button', 'rx-file-x');
      x.type = 'button';
      x.setAttribute('aria-label', 'Убрать файл ' + f.name);
      x.append(svg('M7 7l10 10M17 7L7 17'));
      x.addEventListener('click', () => removeFile(f.id));
      chip.append(meta, x);
      els.files.append(chip);
    }
    els.input.placeholder = state.files.length ? 'Что сделать с файлами? Например: сверь накладную с заказом' : PLACEHOLDER;
  }
  function hasFiles(e) { return !!(e.dataTransfer && [...(e.dataTransfer.types || [])].includes('Files')); }

  els.attach.addEventListener('click', () => els.fileInput.click());
  els.fileInput.addEventListener('change', () => {
    addFiles([...els.fileInput.files]);
    els.fileInput.value = '';                                  // тот же файл можно выбрать снова
    els.input.focus();
  });
  // Картинка из буфера (снимок экрана) — файлом; текст из Excel вставляется текстом, как обычно.
  els.input.addEventListener('paste', e => {
    const data = e.clipboardData;
    const files = data ? [...(data.files || [])] : [];
    if (files.length && !data.getData('text/plain')) {
      e.preventDefault();
      addFiles(files);
    }
  });
  // Перетаскивание: на поле — подсветка; файл, брошенный мимо поля, тоже ложится в вопрос (а не открывается).
  for (const type of ['dragenter', 'dragover']) {
    document.addEventListener(type, e => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      els.form.classList.add('is-drop');
    });
  }
  document.addEventListener('dragleave', e => { if (!e.relatedTarget) els.form.classList.remove('is-drop'); });
  document.addEventListener('drop', e => {
    els.form.classList.remove('is-drop');
    if (!hasFiles(e)) return;
    e.preventDefault();
    addFiles([...e.dataTransfer.files]);
  });

  /* ---------------- готовые вопросы ---------------- */

  // Готовый вопрос задаётся сразу — с выбранной глубиной («Ответ» или «Исследование») и молнией.
  if (els.suggest) {
    for (const b of els.suggest.querySelectorAll('.rx-sq')) b.addEventListener('click', () => ask(b.dataset.question, false));
  }
  let searchTimer = 0;
  if (els.search) {
    els.search.addEventListener('input', () => {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => {
        const next = els.search.value;
        if (next === state.query) return;
        state.query = next;
        loadThreads();
      }, SEARCH_MS);
    });
  }
  if (els.mine) {
    els.mine.addEventListener('click', () => {
      state.mine = els.mine.getAttribute('aria-pressed') !== 'true';
      els.mine.setAttribute('aria-pressed', state.mine ? 'true' : 'false');
      loadThreads();
    });
  }
  if (els.more) {
    els.more.addEventListener('click', () => {
      if (state.hasMore === true && !state.listLoading) loadThreads({ append: true });
    });
  }
  els.newBtn.addEventListener('click', () => { closeSide(); newThread(true, true); });
  if (els.newTop) els.newTop.addEventListener('click', () => newThread(true, true));
  els.sideToggle.addEventListener('click', () => (sideOpen() ? closeSide() : openSide()));
  els.sideClose.addEventListener('click', () => closeSide(true));
  els.scrim.addEventListener('click', () => closeSide());
  document.addEventListener('keydown', e => {
    if (e.key !== 'Escape') return;
    if (effortOpen()) closeEffort(true);
    else if (sideOpen()) closeSide(true);
  });
  els.infoOpen.addEventListener('click', () => {
    closeSide();
    if (els.info.showModal) els.info.showModal(); else els.info.setAttribute('open', '');
  });
  els.infoClose.addEventListener('click', () => els.info.close());
  els.info.addEventListener('click', e => { if (e.target === els.info) els.info.close(); });   // нажатие мимо окна
  window.addEventListener('popstate', () => {
    const id = new URLSearchParams(location.search).get('t');
    if (id) openThread(id, false); else newThread(false);
  });
  document.addEventListener('visibilitychange', () => { if (!document.hidden) poll(); });

  /* ---------------- старт ---------------- */

  syncComposer();
  loadThreads().then(() => {
    const id = new URLSearchParams(location.search).get('t');
    if (id) openThread(id, false); else newThread(false);
  });
})();
