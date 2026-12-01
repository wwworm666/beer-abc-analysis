"""Фронтенд общей истории /research на синтетическом HTTP. Приложение и прод не поднимаются.

Каталог, поиск, «Мои», страница, устаревший ответ, автор и канал, архивный файл,
флаги удаления и остановки, уточнение в общей беседе и request_id. Данные выдуманы.
"""
import json
import os
import re
import subprocess
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

ROOT = Path(__file__).resolve().parents[1]
MSK = timezone(timedelta(hours=3))
NOW = datetime.now(MSK).replace(microsecond=0).isoformat()
SHARED = 't' + 'S' * 16
OLD = 't' + 'O' * 16
XSS = 't' + 'X' * 16
IDLE = 't' + 'I' * 16
PAGE = 60
RID = re.compile(r'[A-Za-z0-9_:\-]{1,128}\Z')


def test_research_js_parses():
    subprocess.run(['node', '--check', str(ROOT / 'static' / 'js' / 'research.js')], check=True)


def test_shared_history_markup_stays_in_the_light_page():
    html = (ROOT / 'templates' / 'research.html').read_text(encoding='utf-8')
    css = (ROOT / 'static' / 'research.css').read_text(encoding='utf-8')
    assert 'id="rsSearch"' in html and 'id="rsMine"' in html and 'id="rsMore"' in html
    assert 'id="rsThreads"' in html and 'id="rsDelete"' in html and 'id="rsInput"' in html
    assert 'Ваша история — только ваша' not in html
    assert 'id="rsNewTop"' in html and 'title="Новая беседа"' in html and 'if not has_thread' in html
    assert 'prefers-color-scheme: dark' not in css and '[data-theme="dark"]' not in css
    tokens, _, rest = css.partition('html, body {')
    assert tokens and not re.findall(r'#[0-9A-Fa-f]{3,8}\b', rest.replace('#000 0%', ''))


def _browser():
    env = os.environ.get('TG_CHART_CHROMIUM')
    candidates = [env] if env else []
    local = os.environ.get('LOCALAPPDATA') or ''
    candidates += [
        r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',
        r'C:\Program Files\Microsoft\Edge\Application\msedge.exe',
        r'C:\Program Files\Google\Chrome\Application\chrome.exe',
        r'C:\Program Files (x86)\Google\Chrome\Application\chrome.exe',
        os.path.join(local, 'Google', 'Chrome', 'Application', 'chrome.exe'),
        '/opt/pw-browsers/chromium', '/usr/bin/chromium', '/usr/bin/chromium-browser',
        '/usr/bin/google-chrome',
    ]
    return next((path for path in candidates if path and os.path.exists(path)), '')


def _question(qid, thread_id, text, **extra):
    row = {
        'id': qid, 'thread_id': thread_id, 'question': text, 'model': 'gpt-6-astra', 'mode': 'answer',
        'fast': False, 'status': 'queued', 'active': True, 'progress': '', 'stopping': False,
        'answer_html': '', 'how_html': '', 'notice': '', 'ask': [], 'cards': [], 'shown': '',
        'files': [], 'cost': None, 'asked_at': NOW, 'finished_at': None,
    }
    row.update(extra)
    return row


def _world():
    threads = [
        {'id': XSS, 'title': '<img src=x onerror=alert(1)>', 'questions': 1, 'reports': 0,
         'active': False, 'last_at': NOW, 'mine': False},
        {'id': SHARED, 'title': 'Общая кега', 'questions': 1, 'reports': 0, 'active': True,
         'last_at': NOW, 'mine': False},
        {'id': OLD, 'title': 'Своя накладная', 'questions': 1, 'reports': 0, 'active': True,
         'last_at': NOW, 'mine': True},
    ]
    for n in range(62):
        threads.append({'id': 't' + f'{n + 1:016x}', 'title': f'{"Моя" if n < 3 else "Беседа"} {n:02d}',
                        'questions': 1, 'reports': 0, 'active': False, 'last_at': NOW, 'mine': n < 3})
    questions = {
        SHARED: [_question('q' + 'S' * 16, SHARED, 'Сколько кег осталось?', name='Иван', origin='telegram',
                           can_stop=True, files=[{'n': 1, 'name': 'отчёт<script>.pdf', 'kind': 'pdf', 'size': 10,
                                                  'available': False, 'url': None}])],
        OLD: [_question('q' + 'O' * 16, OLD, 'Сверь накладную', files=[{
            'n': 1, 'name': 'Накладная.pdf', 'kind': 'pdf', 'size': 1200,
            'url': '/api/research/files/q' + 'O' * 16 + '/1'}])],
        IDLE: [_question('q' + 'I' * 16, IDLE, 'Что уже спрашивали?', name='Анна', origin='web',
                         status='done', active=False, can_stop=False, answer_html='Короткий ответ.')],
    }
    threads.append({'id': IDLE, 'title': 'Ждёт телеграм', 'questions': 1, 'reports': 0,
                    'active': False, 'last_at': NOW, 'mine': False})
    return {'threads': threads, 'questions': questions, 'log': [], 'seq': 0, 'boom': 0,
            'lock': threading.Lock(), 'search_started': threading.Event(), 'search_release': threading.Event(),
            'old_started': threading.Event(), 'old_release': threading.Event(), 'old_held': False}


def _page_html():
    from jinja2 import Environment, FileSystemLoader, select_autoescape
    env = Environment(loader=FileSystemLoader(str(ROOT / 'templates')), autoescape=select_autoescape(['html']))
    return env.get_template('research.html').render(
        app_version='test', fast_mode=False, files_max=5, file_max_bytes=10485760, files_total_bytes=20971520,
        has_thread=False, suggestions=[{'question': 'Сколько кег IPA?', 'hint': 'по барам'}],
        question_budget=2, report_budget=5, user_budget=20, idle_minutes=120, model_choices=[],
        openai_mode=False, fast_speedup='2,5', fast_price='2', file_max_mb=10, files_total_mb=20,
        model_preference_key='kultura.research.model.test').encode('utf-8')


def _serve(world, html):
    root = ROOT

    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, fmt, *args):
            return

        def handle(self):
            try:
                super().handle()
            except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                return

        def do_GET(self):
            self._route()

        def do_POST(self):
            self._route()

        def do_DELETE(self):
            self._route()

        def _route(self):
            try:
                parsed = urlparse(self.path)
                length = int(self.headers.get('Content-Length') or 0)
                raw = self.rfile.read(length) if length else b''
                body = json.loads(raw.decode('utf-8')) if raw else None
                with world['lock']:
                    world['log'].append({'method': self.command, 'path': parsed.path,
                                         'query': parse_qs(parsed.query), 'body': body})
                if parsed.path == '/research':
                    self._bytes(200, html, 'text/html; charset=utf-8')
                    return
                if parsed.path == '/static/js/research.js':
                    self._bytes(200, (root / 'static' / 'js' / 'research.js').read_bytes(),
                                'text/javascript; charset=utf-8')
                    return
                if parsed.path == '/static/research.css':
                    self._bytes(200, (root / 'static' / 'research.css').read_bytes(), 'text/css; charset=utf-8')
                    return
                if parsed.path == '/static/tg_chart/tg_chart.css':
                    self._bytes(200, (root / 'static' / 'tg_chart' / 'tg_chart.css').read_bytes(),
                                'text/css; charset=utf-8')
                    return
                if parsed.path.startswith('/static/') and parsed.path.endswith('.js'):
                    self._bytes(200, b'/* synthetic */\n', 'text/javascript; charset=utf-8')
                    return
                if parsed.path.startswith('/static/'):
                    self._bytes(200, b'', 'text/plain; charset=utf-8')
                    return
                if parsed.path == '/api/research/threads':
                    self._json(200, _catalog(world, parse_qs(parsed.query)))
                    return
                if parsed.path.startswith('/api/research/threads/'):
                    found = _thread(world, parsed.path.rsplit('/', 1)[-1])
                    self._json(200 if found else 404, found or {'error': 'Беседа не найдена'})
                    return
                if parsed.path.startswith('/api/research/questions/') and parsed.path.endswith('/stop'):
                    qid = parsed.path.split('/')[-2]
                    self._json(200, {'question': _stop(world, qid)})
                    return
                if parsed.path.startswith('/api/research/questions/'):
                    found = _find(world, parsed.path.rsplit('/', 1)[-1])
                    self._json(200 if found else 404, {'question': found} if found else {'error': 'Вопроса нет'})
                    return
                if parsed.path == '/api/research/ask':
                    code, payload = _ask(world, body or {})
                    self._json(code, payload)
                    return
                self._json(404, {'error': 'Нет такого адреса'})
            except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                return

        def _json(self, code, payload):
            self._bytes(code, json.dumps(payload, ensure_ascii=False).encode('utf-8'),
                        'application/json; charset=utf-8')

        def _bytes(self, code, raw, content_type):
            self.send_response(code)
            self.send_header('Content-Type', content_type)
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    httpd = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


def _catalog(world, query):
    text = (query.get('q') or [''])[0]
    mine = (query.get('mine') or [''])[0] == '1'
    offset = int((query.get('offset') or ['0'])[0] or 0)
    limit = int((query.get('limit') or ['60'])[0] or 60)
    if text == 'старый':
        world['search_started'].set()
        world['search_release'].wait(4)
        rows = [{'id': 't' + 'A' * 16, 'title': 'Находка старый', 'questions': 1, 'reports': 0,
                 'active': False, 'last_at': NOW}]
    elif text == 'новый':
        rows = [{'id': 't' + 'B' * 16, 'title': 'Находка новый', 'questions': 1, 'reports': 0,
                 'active': False, 'last_at': NOW}]
    elif text:
        rows = []
    else:
        with world['lock']:
            rows = [dict(row) for row in world['threads'] if not mine or row['mine']]
        for row in rows:
            row.pop('mine', None)
    page = rows[offset:offset + limit]
    return {'threads': page, 'has_more': offset + limit < len(rows), 'engine': {'ok': True, 'text': ''}}


def _thread(world, thread_id):
    if thread_id == OLD and not world['old_held']:
        world['old_started'].set()
        world['old_release'].wait(4)
        world['old_held'] = True
    with world['lock']:
        questions = [dict(q) for q in world['questions'].get(thread_id, [])]
    if thread_id in (SHARED, IDLE):
        return {'thread': {'id': thread_id, 'can_delete': False, 'questions': questions}}
    if thread_id == OLD:
        return {'thread': {'id': thread_id, 'questions': questions}}
    if questions or any(row['id'] == thread_id for row in world['threads']):
        return {'thread': {'id': thread_id, 'can_delete': True, 'questions': questions}}
    return None


def _find(world, qid):
    with world['lock']:
        for rows in world['questions'].values():
            for row in rows:
                if row['id'] == qid:
                    return dict(row)
    return None


def _stop(world, qid):
    with world['lock']:
        for rows in world['questions'].values():
            for row in rows:
                if row['id'] == qid:
                    row['stopping'] = True
                    return dict(row)
    return None


def _ask(world, body):
    with world['lock']:
        if body.get('question') == 'сбой':
            world['boom'] += 1
            if world['boom'] == 1:
                return 503, {'error': 'upstream'}
        world['seq'] += 1
        thread_id = body.get('thread_id') or ('t' + f'{1000 + world["seq"]:016x}')
        qid = 'q' + f'{world["seq"]:016x}'
        row = _question(qid, thread_id, body.get('question') or '', name='Анна', origin='web', can_stop=True)
        world['questions'].setdefault(thread_id, []).append(row)
        if not any(item['id'] == thread_id for item in world['threads']):
            world['threads'].insert(0, {'id': thread_id, 'title': row['question'][:120], 'questions': 1,
                                        'reports': 0, 'active': True, 'last_at': NOW, 'mine': True})
        return 200, {'question': dict(row)}


def _asks(world):
    return [item['body'] for item in world['log'] if item['method'] == 'POST' and item['path'] == '/api/research/ask']


def test_shared_history_page_on_synthetic_api():
    pytest.importorskip('playwright.sync_api')
    exe = _browser()
    if not exe:
        pytest.skip('Chromium, Chrome или Edge не найдены')
    from playwright.sync_api import sync_playwright

    world = _world()
    httpd = _serve(world, _page_html())
    base = f'http://127.0.0.1:{httpd.server_port}'
    errors = []
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=exe, headless=True)
            page = browser.new_page(viewport={'width': 1280, 'height': 860})
            page.on('pageerror', lambda exc: errors.append(str(exc)))
            page.goto(base + '/research')
            page.wait_for_function("document.querySelectorAll('#rsThreads .rx-thread').length === 60")
            listed = page.text_content('#rsThreads')
            assert '<img src=x onerror=alert(1)>' in listed and 'Сегодня' in listed
            assert page.locator('#rsThreads img').count() == 0
            first = next(item for item in world['log'] if item['path'] == '/api/research/threads')
            assert first['query']['offset'] == ['0'] and first['query']['limit'] == ['60']
            assert 'q' not in first['query'] and 'mine' not in first['query']

            page.click('#rsSideToggle')
            page.fill('#rsSearch', 'старый')
            assert world['search_started'].wait(5)
            page.fill('#rsSearch', 'новый')
            page.wait_for_function("document.querySelector('#rsThreads').textContent.includes('Находка новый')")
            world['search_release'].set()
            page.wait_for_timeout(600)
            found = page.text_content('#rsThreads')
            assert 'Находка новый' in found and 'Находка старый' not in found
            queries = [item['query'].get('q', [''])[0] for item in world['log']
                       if item['path'] == '/api/research/threads']
            assert 'старый' in queries and 'новый' in queries

            page.fill('#rsSearch', 'неттакого')
            page.wait_for_function("document.querySelector('#rsThreadsEmpty').textContent.includes('Ничего не найдено')")
            assert page.locator('#rsMore').is_hidden()
            page.fill('#rsSearch', '')
            page.wait_for_function("document.querySelectorAll('#rsThreads .rx-thread').length === 60")
            page.click('#rsMine')
            page.wait_for_function(
                "(() => { const t = document.querySelector('#rsThreads').textContent;"
                " return t.includes('Моя 00') && !t.includes('Общая кега'); })()")
            mine = [item for item in world['log'] if item['path'] == '/api/research/threads' and 'mine' in item['query']]
            assert mine[-1]['query']['mine'] == ['1'] and mine[-1]['query']['limit'] == ['60']
            page.click('#rsMine')
            page.wait_for_function("document.querySelector('#rsThreads').textContent.includes('Общая кега')")
            page.wait_for_selector('#rsMore', state='visible')
            page.click('#rsMore')
            page.wait_for_function("document.querySelector('#rsThreads').textContent.includes('Беседа 61')")
            offsets = [item['query'].get('offset', [''])[0] for item in world['log']
                       if item['path'] == '/api/research/threads']
            assert '60' in offsets
            assert 'Общая кега' in page.text_content('#rsThreads') and page.locator('#rsMore').is_hidden()

            page.click(f'#rsThreads .rx-thread[data-id="{OLD}"]')
            assert world['old_started'].wait(5)
            page.click('#rsSideToggle')
            page.click(f'#rsThreads .rx-thread[data-id="{SHARED}"]')
            page.wait_for_function("document.querySelector('.rx-q-who') && "
                                   "document.querySelector('.rx-q-who').textContent.includes('Иван')")
            world['old_release'].set()
            page.wait_for_timeout(700)
            assert page.inner_text('.rx-q-who') == 'Иван · Telegram'
            assert 'Сверь накладную' not in page.text_content('#rsFeed')
            assert page.locator('#rsFeed a, #rsFeed img, #rsFeed script').count() == 0
            assert 'Файл «отчёт<script>.pdf» в архиве недоступен' in page.inner_text('#rsFeed')
            assert page.locator('#rsDelete').is_hidden()
            assert page.locator('.rx-turn-stop').count() == 1
            assert page.get_attribute('#rsSend', 'aria-label') == 'Спросить'
            assert '?t=' + SHARED in page.url

            page.fill('#rsInput', 'уточни кеги')
            assert page.is_enabled('#rsSend')
            page.keyboard.press('Enter')
            page.wait_for_function("document.querySelectorAll('.rx-q-text').length === 2")
            assert page.locator('.rx-q-text').all_text_contents() == ['Сколько кег осталось?', 'уточни кеги']
            assert page.locator('.rx-run').count() == 2
            assert page.locator('.rx-q-who').nth(1).inner_text() == 'Анна · Сайт'
            assert page.get_attribute('#rsSend', 'aria-label') == 'Спросить'

            mark = len(_asks(world))
            page.fill('#rsInput', 'сбой')
            page.keyboard.press('Enter')
            page.wait_for_function("document.querySelectorAll('.rx-q-text').length === 3")
            burst = _asks(world)[mark:]
            assert len(burst) == 2 and burst[0]['request_id'] == burst[1]['request_id']
            assert RID.fullmatch(burst[0]['request_id']) and burst[0]['thread_id'] == SHARED
            page.fill('#rsInput', 'сбой')
            page.keyboard.press('Enter')
            page.wait_for_function("document.querySelectorAll('.rx-q-text').length === 4")
            second = _asks(world)[mark + 2:]
            assert len(second) == 1 and second[0]['request_id'] != burst[0]['request_id']
            assert second[0]['question'] == 'сбой' and RID.fullmatch(second[0]['request_id'])
            assert page.locator('.rx-q-text').all_text_contents() == [
                'Сколько кег осталось?', 'уточни кеги', 'сбой', 'сбой']

            page.locator('.rx-turn-stop').first.click()
            page.wait_for_selector('.rx-run-line')
            page.wait_for_function(
                "Array.from(document.querySelectorAll('.rx-run-line')).some(n => n.textContent.includes('Останавливаю'))")
            assert any(item['path'].endswith('/stop') for item in world['log'])

            page.click('#rsSideToggle')
            page.click(f'#rsThreads .rx-thread[data-id="{OLD}"]')
            page.wait_for_function("document.querySelector('.rx-q-text').textContent.includes('Сверь накладную')")
            assert page.locator('.rx-q-who').count() == 0
            assert page.locator('.rx-turn-stop').count() == 0
            assert page.get_attribute('a.rx-q-file', 'href') == '/api/research/files/q' + 'O' * 16 + '/1'
            assert page.locator('#rsDelete').is_visible()
            assert page.get_attribute('#rsSend', 'aria-label') == 'Остановить'

            phone = browser.new_page(viewport={'width': 390, 'height': 844})
            phone.on('pageerror', lambda exc: errors.append(str(exc)))
            phone.goto(base + '/research?t=' + SHARED)
            phone.wait_for_selector('.rx-q-who')
            assert 'Иван · Telegram' in phone.inner_text('.rx-q-who')
            assert phone.evaluate('document.documentElement.scrollWidth') <= 391
            assert phone.get_attribute('#rsSend', 'aria-label') == 'Спросить'
            phone.fill('#rsInput', 'ещё одно')
            assert phone.is_enabled('#rsSend')

            page.goto(base + '/research')
            page.wait_for_selector('#rsSuggest .rx-sq')
            page.locator('#rsSuggest .rx-sq').click()
            page.wait_for_selector('.rx-turn .rx-run')
            assert page.inner_text('.rx-q-text') == 'Сколько кег IPA?'
            assert page.get_attribute('#rsSend', 'aria-label') == 'Остановить'
            assert RID.fullmatch(_asks(world)[-1]['request_id'])

            live = browser.new_page(viewport={'width': 1280, 'height': 860})
            live.on('pageerror', lambda exc: errors.append(str(exc)))
            live.goto(base + '/research?t=' + IDLE)
            live.wait_for_function("document.querySelector('.rx-prose') && "
                                   "document.querySelector('.rx-prose').textContent.includes('Короткий ответ')")
            live.fill('#rsInput', 'черновик про кеги')
            # Первое открытие само прокручивает к последнему ходу после шрифтов.
            # Ждём этот кадр, потом ставим место чтения и сразу читаем его.
            live.evaluate("""async () => {
                if (document.fonts && document.fonts.ready) await document.fonts.ready;
                await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
            }""")
            spot = live.evaluate("""() => {
                document.documentElement.style.height = 'auto';
                document.body.style.height = 'auto';
                document.querySelector('.rx-feed').style.minHeight = '2200px';
                const input = document.getElementById('rsInput');
                const sc = document.scrollingElement;
                input.blur();
                sc.scrollTop = 280;
                const afterScroll = window.scrollY;
                input.focus({ preventScroll: true });
                return {
                    draft: input.value,
                    focus: document.activeElement.id,
                    top: window.scrollY,
                    afterScroll,
                    scrollTop: sc.scrollTop,
                    clientHeight: sc.clientHeight,
                    scrollHeight: sc.scrollHeight,
                    overflow: getComputedStyle(document.documentElement).overflowY + '/' +
                        getComputedStyle(document.body).overflowY
                };
            }""")
            assert spot['draft'] == 'черновик про кеги' and spot['focus'] == 'rsInput' and spot['top'] >= 200, spot

            def same_place():
                now = live.evaluate("""() => ({
                    draft: document.getElementById('rsInput').value,
                    focus: document.activeElement.id,
                    top: window.scrollY
                })""")
                assert now['draft'] == spot['draft'] and now['focus'] == 'rsInput'
                assert abs(now['top'] - spot['top']) <= 3, now['top']

            with world['lock']:
                world['questions'][IDLE].append(_question(
                    'q' + 'T' * 16, IDLE, 'Из телеграма: сколько кег?', name='Иван', origin='telegram',
                    can_stop=False))
            live.wait_for_function("document.querySelector('#rsFeed').textContent.includes('Из телеграма: сколько кег')")
            assert 'Иван · Telegram' in live.inner_text('#rsFeed')
            same_place()
            with world['lock']:
                arrived = world['questions'][IDLE][-1]
                arrived.update(active=False, status='done', can_stop=False, answer_html='Кеги нашлись.')
            live.wait_for_function("document.querySelector('#rsFeed').textContent.includes('Кеги нашлись')")
            same_place()
            assert live.get_attribute('#rsSend', 'aria-label') == 'Спросить'

            live.evaluate("""() => {
                let hidden = false;
                Object.defineProperty(document, 'hidden', {
                    configurable: true,
                    get() { return hidden; }
                });
                window.__setHidden = (value) => {
                    hidden = value;
                    document.dispatchEvent(new Event('visibilitychange'));
                };
                window.__setHidden(true);
            }""")

            def thread_gets():
                path = '/api/research/threads/' + IDLE
                return sum(1 for item in world['log'] if item['method'] == 'GET' and item['path'] == path)

            live.wait_for_timeout(400)
            seen = thread_gets()
            live.wait_for_timeout(2300)
            assert thread_gets() == seen
            with world['lock']:
                world['questions'][IDLE].append(_question(
                    'q' + 'H' * 16, IDLE, 'Скрытый вопрос из телеграма', name='Иван', origin='telegram',
                    can_stop=False))
            live.wait_for_timeout(2300)
            assert thread_gets() == seen
            assert 'Скрытый вопрос' not in live.text_content('#rsFeed')
            live.evaluate('window.__setHidden(false)')
            live.wait_for_function("document.querySelector('#rsFeed').textContent.includes('Скрытый вопрос из телеграма')")
            same_place()
            assert errors == []
            browser.close()
    finally:
        world['search_release'].set()
        world['old_release'].set()
        httpd.shutdown()
        httpd.server_close()
