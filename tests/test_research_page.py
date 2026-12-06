"""
Страница kultura.research на сайте (решение владельца 2026-11-09): вопросы боту из браузера — краткий ответ
или Research, беседы сохраняются. Сайт кладёт вопрос в очередь (kultura_bot/web.py), отвечает сервер бота
тем же кодом, что в Telegram (kultura_bot/engine/service.answer + WebOut).

Что проверяется:
- очередь на сайте: проверка вопроса, беседы не смешиваются между людьми, в беседе — по одному вопросу,
  предел вопросов в работе; сервер бота берёт старый вопрос, права — ещё раз; ход работы и «Остановить»;
  график и отчёт ложатся в вопрос (та же проверка описаний, что у Telegram) и хранятся целиком; итог;
  молчание сервера дольше STALE_S — ошибка, поздний итог её заменяет; прошлые ответы беседы — серверу бота;
- маршруты: страница и API — только администратору, POST — только JSON; API сервера бота — только по его
  ключу; настоящий клиент сервера бота (engine/site.py) с маршрутами сайта;
- сервер бота: вопрос с сайта идёт тем же путём (те же инструменты), график — на сайт, а не в Telegram,
  «Как считается» и кнопки — полями итога, строка цены — данными; отчёт; «Остановить» со страницы;
  диалог начат заново — прошлые ответы беседы перед вопросом; предел на человека общий с Telegram;
  беседы сайта не попадают в чистку меню и в «повторите вопрос» Telegram;
- страница в Chromium: пустая беседа — логотип набирается, панель бесед скрыта и выезжает по кнопке,
  три готовых вопроса с подсказками; глубина ответа — меню справа («Ответ» / «Исследование»), молния
  быстрого режима с подсказкой; вопрос, ход работы, ответ с графиком и отчётом, «Как считается»
  свёрнуто, кнопок следующего шага нет, беседа по адресу, телефон без горизонтальной прокрутки, готовый
  вопрос задаётся нажатием.

Запуск: `py -3 -m pytest tests/test_research_page.py`.
"""
import copy
import importlib.util
import json
import os
import sys
import threading
import time
from types import SimpleNamespace

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
os.environ.setdefault('SESSION_COOKIE_SECURE', '0')

from kultura_bot import settings as bot_settings  # noqa: E402
from kultura_bot.charts.fixtures import BELGIUM, REVENUE  # noqa: E402
from kultura_bot.engine import service, tools  # noqa: E402
from test_kultura_bot import OWNER_TG, bot, env, resp, text, use  # noqa: E402,F401

ADMIN = {'id': 1, 'login': 'owner', 'display_name': 'Владелец', 'is_admin': True, 'active': True}
ANNA = {'id': 2, 'login': 'anna', 'display_name': 'Анна', 'is_admin': True, 'active': True}
REPORT = {'title': 'Бельгия: +58% к августу', 'summary': '**Итог:** бельгийское пиво выросло.\n\n[[По барам]]',
          'sections': [{'heading': 'Раздел: литры', 'text': 'Текст раздела.', 'chart': BELGIUM,
                        'table': {'columns': ['Бар', 'Литры'], 'rows': [['Большой', 120.5], ['Лиговский', 98]]},
                        'how': 'Литры по чекам.'}],
          'how': 'Общие правила.', 'source': 'iiko'}


@pytest.fixture
def site_db(tmp_path, monkeypatch):
    from core.mcp import db
    from kultura_bot import web
    from kultura_bot import web_files
    db.set_db_path(str(tmp_path / 'mcp.db'))
    files_dir = str(tmp_path / 'research_files')
    monkeypatch.setattr(web_files, '_DIR_OVERRIDE', files_dir)
    users = {1: dict(ADMIN), 2: dict(ANNA)}
    monkeypatch.setattr(web, '_is_admin', lambda uid: users.get(int(uid)) if users.get(int(uid), {}).get('is_admin')
                        else None)
    monkeypatch.setattr(web, '_expired_at', 0.0)
    yield SimpleNamespace(users=users, files_dir=files_dir)
    db.set_db_path(None)


# ------------------------------------------------------------------ файлы для проверок

def _b64(data: bytes) -> str:
    import base64
    return base64.b64encode(data).decode('ascii')


def png_bytes(size=(40, 30)) -> bytes:
    import io
    from PIL import Image
    out = io.BytesIO()
    Image.new('RGB', size, (250, 120, 30)).save(out, 'PNG')
    return out.getvalue()


def xlsx_bytes() -> bytes:
    import io
    from openpyxl import Workbook
    book = Workbook()
    sheet = book.active
    sheet.title = 'Остатки'
    for row in (['Позиция', 'Остаток', 'Цена'], ['IPA', 12.5, 230], ['Стаут', None, 310]):
        sheet.append(row)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


PDF = b'%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n'


# ------------------------------------------------------------------ очередь на сайте

def test_shared_threads_queue_in_order_and_keep_personal_limits(site_db):
    from kultura_bot import web
    for bad, kwargs, error in (('', {}, 'Напишите вопрос'), ('x' * 8001, {}, 'длиннее 8000'),
                               ('Вопрос', {'mode': 'long'}, 'mode'), ('Вопрос', {'thread_id': 'tNOTMINE00000000'},
                                                                          'Нет такой беседы')):
        with pytest.raises(web.WebError, match=error):
            web.ask(ADMIN, bad, **kwargs)
    first = web.ask(ADMIN, '  Выручка вчера по барам  ')
    assert first['status'] == 'queued' and first['active'] and first['question'] == 'Выручка вчера по барам'
    assert web.valid_id(first['id'], 'q') and web.valid_id(first['thread_id'], 't') and first['mode'] == 'answer'
    second = web.ask(ANNA, 'И ещё', thread_id=first['thread_id'])
    assert web.get(2, first['id'])['name'] == ADMIN['display_name']
    assert [r['id'] for r in web.thread(2, first['thread_id'])['questions']] == [first['id'], second['id']]
    assert web.threads(2)[0]['questions'] == 2 and not web.get(2, first['id'])['can_stop']
    web.ask(ADMIN, 'Второй', mode='report')
    web.ask(ADMIN, 'Третий')
    with pytest.raises(web.WebError, match='Уже идут 3'):
        web.ask(ADMIN, 'Четвёртый')
    listed = web.threads(1)
    assert [t['title'] for t in listed][-1] == 'Выручка вчера по барам' and all(t['active'] for t in listed)
    assert [t['reports'] for t in listed if t['title'] == 'Второй'] == [1]


def test_engine_takes_question_and_page_sees_everything(site_db):
    from kultura_bot import web
    from kultura_bot.charts import reports
    asked = web.ask(ADMIN, 'Сравни бельгийское пиво с августом', mode='report')
    job = web.claim()
    assert job['id'] == asked['id'] and job['chat_id'] == 'web:' + asked['thread_id'] and job['mode'] == 'report'
    assert job['actor'] == {'user_id': 1, 'login': 'owner', 'display_name': 'Владелец'} and job['history'] == []
    assert web.claim() is None, 'вопрос уже взят'
    assert web.beat(asked['id'], 'Собираю отчёт · 0:05\nСейчас: думаю — 3 с') == {'stop': False, 'gone': False}
    running = web.get(1, asked['id'])
    assert running['status'] == 'running' and running['progress'].startswith('Собираю отчёт')

    bad = web.add_card(asked['id'], web.CHART_TOOL, {'chart': {'kind': 'pie'}})
    assert bad['isError'] and 'Описание графика' in bad['content'][0]['text']
    chart = web.add_card(asked['id'], web.CHART_TOOL, {
        'chart': REVENUE, 'caption': '**Выручка** выросла.\n\n>> Как считается\n>> Сумма чеков за день.\n\n[[По дням]]',
        'how': 'Источник — iiko.'})
    assert not chart['isError'] and json.loads(chart['content'][0]['text'])['format'] == 'web'
    report = web.add_card(asked['id'], web.REPORT_TOOL, {'report': copy.deepcopy(REPORT)})
    report_id = json.loads(report['content'][0]['text'])['report_id']
    assert reports.get(report_id) is not None, 'отчёт — и в tg_reports: отдельная страница и ссылка для браузера'
    assert web.finish(asked['id'], {'status': 'done', 'answer': '**Итог:** 5 тыс. ₽ <script>x</script>',
                                    'how': 'Формула: сумма.', 'ask': ['Дальше', 'Дальше', ''], 'cost_usd': 0.4237,
                                    'steps': 6, 'fast_steps': 0}) == {'ok': True, 'status': 'done'}
    done = web.get(1, asked['id'])
    assert done['status'] == 'done' and not done['active'] and done['progress'] == ''
    assert '<b>Итог:</b>' in done['answer_html'] and '&lt;script&gt;' in done['answer_html'], 'разметка — только своя'
    assert done['how_html'] == 'Формула: сумма.' and done['ask'] == ['Дальше']
    assert done['cost']['line'] == 'Ответ обошёлся в $0.42 (запросов к модели: 6).'
    chart_card, report_card = done['cards']
    assert chart_card['kind'] == 'chart' and chart_card['spec']['title'] == REVENUE['title']
    assert '<b>Выручка</b>' in chart_card['caption_html'] and 'Как считается' not in chart_card['caption_html']
    assert 'Сумма чеков за день.' in chart_card['how_html'] and 'Источник — iiko.' in chart_card['how_html']
    assert chart_card['ask'] == ['По дням'], '«[[…]]» в подписи — кнопка, а не текст'
    assert report_card['kind'] == 'report' and report_card['page'] == f'/tg/report/{report_id}'
    assert report_card['view']['title'] == REPORT['title'] and report_card['ask'] == ['По барам']
    assert report_card['view']['sections'][0]['table']['rows'][0] == ['Большой', 120.5]
    assert web.finish(asked['id'], {'status': 'error'}) == {'ok': False, 'status': 'done'}, 'итог — один раз'
    reports.delete(report_id)                       # прошло 90 дней: в tg_reports отчёта нет
    kept = web.get(1, asked['id'])['cards'][1]
    assert kept['view']['title'] == REPORT['title'] and kept['page'] is None, 'в вопросе отчёт хранится целиком'
    beat = web.beat(asked['id'], 'поздно')
    assert beat == {'stop': True, 'gone': True}, 'вопрос закрыт — работать незачем'


def test_stop_stale_history_and_access(site_db):
    from kultura_bot import web
    queued = web.ask(ADMIN, 'В очереди')
    assert web.stop(1, queued['id'])['status'] == 'stopped' and web.claim() is None, 'в очереди — сразу закрыт'

    first = web.ask(ADMIN, 'Как прошёл сентябрь?', mode='report')
    web.claim()
    web.add_card(first['id'], web.REPORT_TOOL, {'report': copy.deepcopy(REPORT)})
    web.finish(first['id'], {'status': 'done', 'answer': '', 'steps': 3, 'cost_usd': 1.2})
    second = web.ask(ADMIN, 'Добавь октябрь', thread_id=first['thread_id'], mode='report')
    job = web.claim()
    assert job['id'] == second['id'] and len(job['history']) == 1
    past = job['history'][0]
    assert past['question'] == 'Как прошёл сентябрь?' and past['reports'][0]['title'] == REPORT['title']
    assert 'Раздел: литры' in past['report_text'] and 'Большой' in past['report_text'], 'последний отчёт — целиком'
    stopping = web.stop(1, second['id'])
    assert stopping['status'] == 'taken' and stopping['stopping'], 'в работе — остановит сервер бота'
    assert web.beat(second['id'], 'Отвечаю')['stop'] is True
    web.finish(second['id'], {'status': 'stopped', 'shown': 'Остановил.', 'steps': 1, 'cost_usd': 0.05})
    assert web.get(1, second['id'])['shown'] == 'Остановил.'

    silent = web.ask(ADMIN, 'Сервер замолчит')
    web.claim()
    assert web.expire_stale(time.time() + web.STALE_S + 1, force=True) == 1
    stale = web.get(1, silent['id'])
    assert stale['status'] == 'error' and stale['shown'] == web.STALE_TEXT
    assert web.finish(silent['id'], {'status': 'done', 'answer': 'Всё же ответ', 'steps': 2})['ok'], \
        'поздний итог важнее ошибки ожидания'
    assert web.get(1, silent['id'])['answer_html'] == 'Всё же ответ'

    revoked = web.ask(ADMIN, 'Админство сняли')
    site_db.users[1]['is_admin'] = False
    assert web.claim() is None
    assert web.get(1, revoked['id']) is None
    assert web.get(2, revoked['id'])['status'] == 'error' and web.get(2, revoked['id'])['shown'] == web.NO_ACCESS_TEXT
    site_db.users[1]['is_admin'] = True
    assert web.delete_thread(1, first['thread_id']) and web.thread(1, first['thread_id']) is None
    assert not web.delete_thread(2, silent['thread_id']), 'чужую беседу не удалить'


def test_engine_state_for_the_banner(site_db, monkeypatch):
    from kultura_bot import credentials, store, web
    monkeypatch.setattr(credentials, 'paused', lambda: True)
    assert 'на паузе' in web.engine_state()['text']
    monkeypatch.setattr(credentials, 'paused', lambda: False)
    monkeypatch.setattr(credentials, 'anthropic_key', lambda: '')
    assert 'Нет ключа' in web.engine_state()['text']
    monkeypatch.setattr(credentials, 'anthropic_key', lambda: 'sk-ant-x')
    monkeypatch.setattr(store, 'get_status', lambda: {'state': 'running', 'at_ts': time.time() - 30})
    assert web.engine_state() == {'ok': True, 'text': ''}
    monkeypatch.setattr(store, 'get_status', lambda: {'state': 'running', 'at_ts': time.time() - 3600})
    assert 'не на связи' in web.engine_state()['text']


# ------------------------------------------------------------------ маршруты

@pytest.fixture
def web_app(site_db, monkeypatch):
    from flask import Flask
    from core import auth_guard
    from kultura_bot import site_api
    from routes.bot_api import bot_api_bp
    from routes.research import research_bp
    from routes.tg_miniapp import tg_miniapp_bp
    app = Flask('research_test', template_folder=os.path.join(ROOT, 'templates'),
                static_folder=os.path.join(ROOT, 'static'))
    app.register_blueprint(research_bp)
    app.register_blueprint(bot_api_bp)
    app.register_blueprint(tg_miniapp_bp)
    app.jinja_env.globals['app_version'] = 'test'
    user = {'value': dict(ADMIN)}
    monkeypatch.setattr(auth_guard, '_load_user', lambda: user['value'])
    monkeypatch.setattr(auth_guard, 'current_user', lambda: user['value'])
    import routes.research as research_routes
    monkeypatch.setattr(research_routes, 'current_user', lambda: user['value'])
    engine = SimpleNamespace(token_id='st_engine')
    monkeypatch.setattr(site_api, 'verify_engine', lambda raw: engine if raw == 'kmcp_engine' else None)
    return SimpleNamespace(app=app, client=app.test_client(), user=user, users=site_db.users)


ENGINE = {'Authorization': 'Bearer kmcp_engine'}


def test_page_tables_preserve_cells_markup_and_surrounding_text():
    from xml.etree import ElementTree
    from kultura_bot.engine import formatting
    md = ('До таблицы.\n\n| Категория | Доля | Примечание |\n| :--- | --- | :---: |\n'
          '| **Север** | **26%** | [план](https://example.org/plan) |\n'
          '| Юг | 13% | <сводка> \\| план |\n| **Итого** | 39% | |\n\n'
          'По дням.\nДень | Выручка | Доля\n--- | ---: | ---\n'
          'Пн | ≈ 300 ₽ (вечернее событие) | 21%\nОстальные дни | —\n\nПосле таблицы.')
    content = ElementTree.fromstring('<main>' + formatting.to_page_html(md) + '</main>')
    before, first, middle, second, after = list(content)
    assert [el.text for el in (before, middle, after)] == ['До таблицы.', 'По дням.', 'После таблицы.']
    heads = first.findall('.//thead/tr/th')
    assert [(h.text, h.get('scope'), h.get('class')) for h in heads] == [
        ('Категория', 'col', None), ('Доля', 'col', 'num'), ('Примечание', 'col', 'center')]
    rows = first.findall('.//tbody/tr')
    assert [c.text for c in rows[0].iter('b')] == ['Север', '26%']
    assert rows[0].find('td/a').get('href') == 'https://example.org/plan'
    assert rows[1].findall('td')[2].text == '<сводка> | план'
    assert rows[2].find('td/b').text == 'Итого' and rows[2].findall('td')[2].text is None
    days = [[(c.text or '').replace('\xa0', ' ') for c in row] for row in second.findall('.//tbody/tr')]
    assert days == [['Пн', '≈ 300 ₽ (вечернее событие)', '21%'], ['Остальные дни', '—', '']]
    assert '≈\xa0300\xa0₽' in second.find('.//tbody/tr/td[2]').text
    assert '<table>' not in formatting.to_html(md), 'обычное сообщение Telegram использует свой формат'
    for other in ('Север | Юг', 'Литерал:\n```\n| x | y |\n|--|--|\n| 1 | 2 |\n```', '| x | y |\n|---|'):
        assert formatting.to_page_html(other) == formatting.to_html(other)


def test_failed_table_keeps_answer_and_next_table(monkeypatch):
    from kultura_bot.engine import formatting
    render = formatting._page_table

    def fail_first(header, rules, rows):
        if header[0] == 'Первая':
            raise ValueError('table unavailable')
        return render(header, rules, rows)

    monkeypatch.setattr(formatting, '_page_table', fail_first)
    out = formatting.to_page_html('| Первая | Цена |\n|---|---|\n| <Юг> | 10 |\n\n'
                                  'Текст доступен.\n\n| Вторая | Цена |\n|---|---|\n| Север | 15 |')
    assert '&lt;Юг&gt; | 10' in out and 'Текст доступен.' in out and '<td>Север</td>' in out


def test_page_and_api_are_for_admins_and_json_only(web_app):
    c = web_app.client
    page = c.get('/research')
    assert page.status_code == 200
    body = page.get_data(as_text=True)
    assert 'kultura.research' in body and 'id="rsInput"' in body and '/static/js/research.js?v=test' in body
    assert '$5.00 на вопрос' in body and '$10.00' in body and 'порог $5<' in body and 'порог $10<' in body
    assert 'сверх порога' in body
    # Снимок владельца (2026-11-09, второй): глубина ответа — оба названия по-русски, меню справа, как выбор
    # усилия у моделей; молния — «до 2,5 раза быстрее, в 2 раза дороже» (FAST_SPEEDUP_UP_TO,
    # FAST_PRICE_MULTIPLIER; владелец написал наоборот — цифры из прайса Anthropic).
    assert '>Ответ<' in body and '>Исследование<' in body and '>Research<' not in body and 'rsMode' not in body
    assert 'id="rsFast"' not in body
    assert body.index('id="rsEffortBtn"') < body.index('id="rsSend"')
    assert 'sidebar-link' not in body and 'dashboard/styles' not in body and 'admin_mcp.css' not in body, \
        'свой дизайн (2026-11-09): без меню, шапки и стилей сайта'
    # Правки владельца по снимку (2026-11-09): заголовка и плашки нет, логотип набирается; готовые вопросы —
    # три сложных среза с подсказками (WEB_SUGGESTIONS), без вкладок.
    assert 'Что посчитать?' not in body and 'rx-hero-kicker' not in body and 'данные сети' not in body
    assert 'data-kultura-logo="research"' in body and '/static/logo.js?v=test' in body
    assert body.index('data-kultura-logo="research"') < body.index('/static/logo.js'), 'скрипт — сразу за логотипом'
    assert 'class="rx-main is-empty"' in body
    shown = [item for item in bot_settings.WEB_SUGGESTIONS if f'data-question="{item["question"]}"' in body]
    assert len(shown) == 3 and all(item['hint'] in body for item in shown), 'три случайных из списка'
    assert body.count('class="rx-sq"') == 3 and 'role="tab"' not in body
    assert 'id="rsAttach"' in body and 'type="file"' in body and 'data-files-max="5"' in body, 'файлы — скрепкой'
    assert 'Ваша история — только ваша' not in body
    assert 'title="Новая беседа" hidden>' in body, '«+» в пустой беседе не мелькает до скрипта'
    opened = c.get('/research?t=t' + 'A' * 16).get_data(as_text=True)
    assert 'class="rx-main"' in opened and 'title="Новая беседа">' in opened, \
        'беседа по ссылке не рисуется сначала пустой'
    assert '<html lang="ru" data-theme="light">' in body and 'content="light only"' in body, \
        'только светлая тема — «никаких тёмных тем никогда» (2026-11-09)'
    assert '/static/research/kultura-research-mark.svg' in body, 'знак — из набора бренда'
    css = open(os.path.join(ROOT, 'static', 'research.css'), encoding='utf-8').read()
    assert 'prefers-color-scheme: dark' not in css and '[data-theme="dark"]' not in css, 'тёмных правил нет'
    assert "'IBM Plex Sans'" in css and "'IBM Plex Mono'" in css, 'шрифты — IBM Plex, как у сайта'
    import re as _re
    tokens, _, rest = css.partition('html, body {')
    assert not _re.findall(r'#[0-9A-Fa-f]{3,8}\b', rest.replace('#000 0%', '')), 'цвета — только в блоке токенов'
    r = c.post('/api/research/ask', data={'question': 'форма'})
    assert r.status_code == 400 and 'JSON' in r.get_json()['error'], 'форма с чужого сайта не пройдёт'
    asked = c.post('/api/research/ask', json={'question': 'Выручка вчера', 'mode': 'answer', 'fast': True}).get_json()
    q = asked['question']
    assert q['status'] == 'queued' and q['fast'] is False
    listing = c.get('/api/research/threads').get_json()
    assert listing['threads'][0]['id'] == q['thread_id'] and listing['fast'] is False
    assert listing['suggestions'] == [{'question': x['question'], 'hint': x['hint']} for x in bot_settings.WEB_SUGGESTIONS]
    assert 'engine' in listing and c.get('/api/research/threads').headers['Cache-Control'] == 'no-store'
    assert c.get(f'/api/research/threads/{q["thread_id"]}').get_json()['thread']['questions'][0]['id'] == q['id']
    assert c.get(f'/api/research/questions/{q["id"]}').get_json()['question']['status'] == 'queued'
    assert c.post(f'/api/research/questions/{q["id"]}/stop', json={}).get_json()['question']['status'] == 'stopped'
    assert c.get('/api/research/questions/qNOTFOUND0000000').status_code == 404
    assert c.delete(f'/api/research/threads/{q["thread_id"]}').get_json() == {'ok': True}
    assert c.delete(f'/api/research/threads/{q["thread_id"]}').status_code == 404
    web_app.user['value'] = dict(ADMIN, is_admin=False)
    assert c.get('/api/research/threads').status_code == 403 and c.get('/research').status_code == 403
    assert c.post('/api/research/ask', json={'question': 'x'}).status_code == 403


def test_ready_questions_are_deep_slices_three_at_random():
    """Снимки владельца (2026-11-09): «оставляем три вопроса, но реально сложных, неочевидных — не базовые
    метрики, как цифры из дашборда»; «придумай ещё 10 в таком же стиле и чередуй их случайным образом при
    открытии страницы». Вопрос уходит боту целиком, подсказка — одна строка под ним."""
    import random
    from routes import research as research_routes
    items = bot_settings.WEB_SUGGESTIONS
    assert len(items) == 13 and len({x['question'] for x in items}) == 13 and bot_settings.WEB_SUGGESTIONS_SHOWN == 3
    picks = {tuple(x['question'] for x in research_routes._pick_suggestions(random.Random(seed))) for seed in range(12)}
    assert all(len(pick) == 3 and len(set(pick)) == 3 for pick in picks)
    assert len(picks) > 3, 'при каждом открытии — другие три'
    assert {q for pick in picks for q in pick} <= {x['question'] for x in items}
    menu = {q for item in bot_settings.MENU for q in item.get('questions', ())}
    for item in items:
        assert item['question'] not in menu, 'не вопрос из меню разделов: там — базовые срезы'
        assert 60 <= len(item['question']) <= 180, 'разбор с периодом и разрезом, но читается в 2–3 строки'
        assert 3 <= len(item['hint']) <= 60
    assert bot_settings.FAST_SPEEDUP_UP_TO == 2.5 and bot_settings.FAST_PRICE_MULTIPLIER == 2.0


def test_files_are_checked_by_content_and_prepared_for_the_bot(site_db, monkeypatch):
    """Файлы к вопросу (2026-11-09, «кнопка добавить картинку, PDF и т. д.»): тип — по содержимому; боту —
    картинка (большая — уменьшенной копией), PDF, текст таблицы; неизвестное — отказ с тем, что принимается."""
    import zipfile, io
    from kultura_bot import web_files
    ready = web_files.prepare([{'name': 'фото.png', 'data': _b64(png_bytes())},
                               {'name': 'панорама.png', 'data': _b64(png_bytes((3000, 600)))},
                               {'name': 'C:\\Users\\x\\Накладная.pdf', 'data': _b64(PDF)},
                               {'name': 'Остатки.xlsx', 'data': _b64(xlsx_bytes())},
                               {'name': 'выгрузка.csv', 'data': _b64('Позиция;Остаток\nIPA;12\n'.encode('cp1251'))}])
    assert [(f['name'], f['kind'], f['ext']) for f in ready] == [
        ('фото.png', 'image', 'png'), ('панорама.png', 'image', 'png'), ('Накладная.pdf', 'pdf', 'pdf'),
        ('Остатки.xlsx', 'table', 'xlsx'), ('выгрузка.csv', 'table', 'csv')]
    assert ready[0]['bot_data'] is None, 'маленькая картинка — боту как есть'
    from PIL import Image
    small = Image.open(io.BytesIO(ready[1]['bot_data']))
    assert ready[1]['bot_ext'] == 'jpg' and max(small.size) == bot_settings.WEB_IMAGE_MAX_SIDE, 'большая — уменьшена'
    sheet = ready[3]['bot_data'].decode('utf-8')
    assert 'Файл «Остатки.xlsx» (Excel)' in sheet and 'Лист «Остатки»' in sheet and 'IPA;12.5;230' in sheet
    assert 'Позиция;Остаток' in ready[4]['bot_data'].decode('utf-8'), 'CSV из Excel в cp1251 — читается'
    docx = io.BytesIO()
    with zipfile.ZipFile(docx, 'w') as archive:
        archive.writestr('word/document.xml', '<w/>')
    for raw, error in ((b'\x00\x00\x00\x18ftypheic' + b'\x00' * 16, 'HEIC'), (docx.getvalue(), 'Word'),
                       (b'MZ\x90\x00binary', 'не читаю'), (b'', 'пустой')):
        with pytest.raises(web_files.FileError, match=error):
            web_files.prepare([{'name': 'x.bin', 'data': _b64(raw)}])
    with pytest.raises(web_files.FileError, match='повреждённым'):
        web_files.prepare([{'name': 'x.pdf', 'data': 'не base64!'}])
    with pytest.raises(web_files.FileError, match='Не больше 5'):
        web_files.prepare([{'name': f'{i}.pdf', 'data': _b64(PDF)} for i in range(6)])
    monkeypatch.setattr(bot_settings, 'WEB_FILES_TOTAL_MAX_BYTES', len(PDF) + 10)
    with pytest.raises(web_files.FileError, match='вместе'):
        web_files.prepare([{'name': 'a.pdf', 'data': _b64(PDF)}, {'name': 'b.pdf', 'data': _b64(PDF)}])
    monkeypatch.setattr(bot_settings, 'WEB_FILE_MAX_BYTES', 10)
    with pytest.raises(web_files.FileError, match='больше'):
        web_files.prepare([{'name': 'a.pdf', 'data': _b64(PDF)}])


def test_participants_share_files_and_failed_enqueue_leaves_no_files(site_db):
    from kultura_bot import web
    files = [{'name': 'Накладная.pdf', 'data': _b64(PDF)}, {'name': 'фото.png', 'data': _b64(png_bytes())},
             {'name': 'Остатки.xlsx', 'data': _b64(xlsx_bytes())}]
    q = web.ask(ADMIN, 'Сверь накладную с остатками', files=files)
    assert [(f['name'], f['kind'], f['url']) for f in q['files']] == [
        ('Накладная.pdf', 'pdf', f'/api/research/files/{q["id"]}/0'), ('фото.png', 'image', f'/api/research/files/{q["id"]}/1'),
        ('Остатки.xlsx', 'table', f'/api/research/files/{q["id"]}/2')]
    assert sorted(os.listdir(os.path.join(site_db.files_dir, q['id']))) == ['0.pdf', '1.png', '2.bot.txt', '2.xlsx']
    assert web.user_file(1, q['id'], 0)['data'] == PDF and web.user_file(2, q['id'], 0)['data'] == PDF
    assert web.user_file(999, q['id'], 0) is None
    assert web.engine_file(q['id'], 0) is None, 'пока вопрос в очереди, сервер бота файл не берёт'
    job = web.claim()
    assert [(f['name'], f['kind'], f['mime']) for f in job['files']] == [
        ('Накладная.pdf', 'pdf', 'application/pdf'), ('фото.png', 'image', 'image/png'),
        ('Остатки.xlsx', 'table', 'text/plain; charset=utf-8')]
    assert 'IPA;12.5' in web.engine_file(q['id'], 2)['data'].decode('utf-8'), 'боту — текст таблицы'
    assert web.engine_file(q['id'], 7) is None
    web.finish(q['id'], {'status': 'done', 'answer': 'Расхождений нет.', 'steps': 2, 'cost_usd': 0.3})
    follow = web.ask(ADMIN, 'А по второй накладной?', thread_id=q['thread_id'])
    job = web.claim()
    assert job['id'] == follow['id'] and job['files'] == []
    assert job['history'][0]['files'] == 'Накладная.pdf (PDF), фото.png (картинка), Остатки.xlsx (таблица)'
    before = set(os.listdir(site_db.files_dir))
    with pytest.raises(web.WebError, match='Нет такой беседы'):
        web.ask(ADMIN, 'Третий', thread_id='t' + 'x' * 16, files=files[:1])
    assert set(os.listdir(site_db.files_dir)) == before, 'вопрос не записан — файлов нет'
    assert web.delete_thread(1, q['thread_id']) is True
    assert not os.path.exists(os.path.join(site_db.files_dir, q['id'])) and web.user_file(1, q['id'], 0) is None


def test_old_table_gets_the_files_column(tmp_path, monkeypatch):
    """Таблица вопросов, созданная до файлов (2026-11-09), получает колонку files сама — старые вопросы
    открываются как были."""
    import sqlite3
    from core.mcp import db
    from kultura_bot import web
    monkeypatch.setattr(web, '_is_admin', lambda uid: ADMIN if uid == 1 else None)
    path = str(tmp_path / 'old.db')
    old = [line for line in web.SCHEMA[0].splitlines() if 'files' not in line]
    old[-2] = old[-2].rstrip(',')
    conn = sqlite3.connect(path)
    conn.execute('\n'.join(old))
    conn.execute("INSERT INTO bot_web_questions (id, thread_id, user_id, login, name, question, mode, status, "
                 "asked_ts) VALUES ('q" + 'C' * 16 + "', 't" + 'C' * 16 + "', 1, 'owner', 'В', 'Старый', 'answer', "
                 "'done', 1)")
    conn.commit()
    conn.close()
    db.set_db_path(path)
    monkeypatch.setattr(web, '_expired_at', 0.0)
    try:
        assert web.get(1, 'q' + 'C' * 16)['files'] == [] and web.thread(1, 't' + 'C' * 16)['questions']
    finally:
        db.set_db_path(None)


def test_engine_api_needs_the_engine_key(web_app):
    c = web_app.client
    q = c.post('/api/research/ask', json={'question': 'Остатки'}).get_json()['question']
    assert c.get('/api/bot/web/next').status_code == 401
    assert c.post(f'/api/bot/web/{q["id"]}/finish', json={'status': 'done'}).status_code == 401
    job = c.get('/api/bot/web/next', headers=ENGINE).get_json()['job']
    assert job['id'] == q['id'] and c.get('/api/bot/web/next', headers=ENGINE).get_json() == {'job': None}
    assert c.post(f'/api/bot/web/{q["id"]}/beat', json={'progress': 'Отвечаю'}, headers=ENGINE).get_json() == \
        {'stop': False, 'gone': False}
    card = c.post(f'/api/bot/web/{q["id"]}/card', json={'tool': tools.CHART_TOOL, 'args': {'chart': BELGIUM}},
                  headers=ENGINE).get_json()
    assert card['isError'] is False
    assert c.post(f'/api/bot/web/{q["id"]}/card', json={'tool': 'common_notify_owner', 'args': {}},
                  headers=ENGINE).status_code == 400
    assert c.post('/api/bot/web/bad/finish', json={'status': 'done'}, headers=ENGINE).status_code == 400
    assert c.post(f'/api/bot/web/{q["id"]}/finish', json={'status': 'weird'}, headers=ENGINE).status_code == 400
    answer = '| Бар | Выручка |\n|---|---|\n| Север | 123 ₽ |'
    assert c.post(f'/api/bot/web/{q["id"]}/finish', json={'status': 'done', 'answer': answer, 'steps': 2},
                  headers=ENGINE).get_json() == {'ok': True, 'status': 'done'}
    page = c.get(f'/api/research/questions/{q["id"]}').get_json()['question']
    assert '<td>Север</td>' in page['answer_html'] and page['cards'][0]['spec']['title'] == BELGIUM['title']


def test_file_routes_share_originals_and_recheck_research_access(web_app):
    c = web_app.client
    asked = c.post('/api/research/ask', json={'question': 'Что в накладной?', 'files': [
        {'name': 'Накладная.pdf', 'data': _b64(PDF)}, {'name': 'Остатки.xlsx', 'data': _b64(xlsx_bytes())}]})
    assert asked.status_code == 200, asked.get_json()
    q = asked.get_json()['question']
    r = c.get(f'/api/research/files/{q["id"]}/0')
    assert r.status_code == 200 and r.data == PDF and r.mimetype == 'application/pdf'
    assert r.headers['Content-Disposition'].startswith('inline;') and r.headers['X-Content-Type-Options'] == 'nosniff'
    assert "filename*=UTF-8''" in r.headers['Content-Disposition'] and 'private' in r.headers['Cache-Control']
    assert c.get(f'/api/research/files/{q["id"]}/1').headers['Content-Disposition'].startswith('attachment;')
    assert c.get(f'/api/research/files/{q["id"]}/5').status_code == 404
    assert c.get(f'/api/bot/web/{q["id"]}/files/0').status_code == 401, 'серверу бота — только с ключом'
    assert c.get(f'/api/bot/web/{q["id"]}/files/0', headers=ENGINE).status_code == 404, 'вопрос ещё в очереди'
    assert c.get('/api/bot/web/next', headers=ENGINE).get_json()['job']['files'][1]['kind'] == 'table'
    r = c.get(f'/api/bot/web/{q["id"]}/files/1', headers=ENGINE)
    assert r.status_code == 200 and 'Лист «Остатки»' in r.get_data(as_text=True) and r.headers['Cache-Control'] == 'no-store'
    bad = c.post('/api/research/ask', json={'question': 'x', 'files': [{'name': 'a.exe', 'data': _b64(b'MZ\x90')}]})
    assert bad.status_code == 400 and 'не читаю' in bad.get_json()['error']
    web_app.user['value'] = dict(ANNA)
    assert c.get(f'/api/research/files/{q["id"]}/0').data == PDF
    web_app.user['value'] = dict(ANNA, is_admin=False)
    assert c.get(f'/api/research/files/{q["id"]}/0').status_code == 403


def test_web_report_is_shared_but_publication_is_author_controlled(web_app):
    c = web_app.client
    q = c.post('/api/research/ask', json={'question': 'Бельгия', 'mode': 'report'}).get_json()['question']
    job = c.get('/api/bot/web/next', headers=ENGINE).get_json()['job']
    card = c.post(f'/api/bot/web/{job["id"]}/card', headers=ENGINE,
                  json={'tool': tools.REPORT_TOOL, 'args': {'report': copy.deepcopy(REPORT)}}).get_json()
    report_id = json.loads(card['content'][0]['text'])['report_id']
    assert c.get(f'/tg/report/{report_id}').status_code == 200
    assert c.post(f'/api/tg/reports/{report_id}/link').status_code == 200
    web_app.user['value'] = dict(ANNA)
    assert c.get(f'/tg/report/{report_id}').status_code == 200
    assert c.post(f'/api/tg/reports/{report_id}/link').status_code == 404
    web_app.user['value'] = dict(ANNA, is_admin=False)
    assert c.get(f'/tg/report/{report_id}').status_code == 404
    web_app.user['value'] = dict(ADMIN)
    assert c.delete(f'/api/research/threads/{q["thread_id"]}').get_json() == {'ok': True}
    assert c.get(f'/tg/report/{report_id}').status_code == 404, 'беседу удалили — отчёт ничей'


def test_engine_client_talks_to_real_routes(web_app):
    """Настоящий клиент сервера бота (engine/site.py) -> маршруты сайта в этом же процессе."""
    import requests
    from test_kultura_bot_site import BASE, FlaskAdapter
    from kultura_bot.engine.site import Site
    adapter = FlaskAdapter(web_app.app)

    def session_factory():
        session = requests.Session()
        session.trust_env = False
        session.mount('https://', adapter)
        return session

    site = Site(BASE, 'kmcp_engine', session_factory=session_factory)
    q = web_app.client.post('/api/research/ask', json={'question': 'Смены на неделю'}).get_json()['question']
    job = site.web_next()
    assert job['id'] == q['id'] and service.Service.web_job(job)['chat_id'] == 'web:' + q['thread_id']
    assert site.web_beat(q['id'], 'Отвечаю') == {'stop': False, 'gone': False}
    assert site.web_card(q['id'], tools.REPORT_TOOL, {'report': copy.deepcopy(REPORT)})['isError'] is False
    assert site.web_finish(q['id'], {'status': 'done', 'answer': 'Готово.', 'steps': 1}) == {'ok': True,
                                                                                         'status': 'done'}
    assert site.web_next() is None


# ------------------------------------------------------------------ сервер бота

QID = 'q' + 'A' * 16
TID = 't' + 'B' * 16


def test_finished_answer_is_published_after_worker_restart_without_a_second_delivery(tmp_path, monkeypatch):
    from kultura_bot.engine.store import Store
    from kultura_bot.engine.site import SiteError
    path = str(tmp_path / 'worker.db')
    body = {'status': 'done', 'answer': 'Готовый результат', 'message_ids': [24]}
    delivered = []

    def offline(qid, payload):
        raise SiteError('offline', 'Сайт недоступен')

    clock = time.time()
    monkeypatch.setattr(service.time, 'sleep', lambda delay: None)
    with_store = Store(path)
    try:
        worker = SimpleNamespace(site=SimpleNamespace(web_finish=offline), store=with_store)
        assert not service.Service.web_finish(worker, QID, body)
    finally:
        with_store.close()
    monkeypatch.setattr(service.time, 'time', lambda: clock + 60)
    restarted = Store(path)
    try:
        worker = SimpleNamespace(site=SimpleNamespace(web_finish=lambda qid, payload: delivered.append((qid, payload))),
                                 store=restarted)
        service.Service.flush_research_results(worker)
        service.Service.flush_research_results(worker)
        assert delivered == [(QID, body)]
    finally:
        restarted.close()


def web_job(qid=QID, tid=TID, **extra):
    job = {'id': qid, 'thread_id': tid, 'chat_id': 'web:' + tid, 'question': 'Выручка вчера по барам',
           'mode': 'answer', 'fast': False, 'asked_ts': time.time() - 5, 'history': [],
           'actor': {'user_id': 1, 'login': 'owner', 'display_name': 'Владелец'}}
    job.update(extra)
    return job


def test_web_question_goes_the_same_way_but_to_the_site(bot):
    site = bot.env.site
    site.web_queue.append(web_job())
    bot.client.script += [
        resp(use(tools.CHART_TOOL, {'chart': copy.deepcopy(BELGIUM), 'caption': 'Подпись', 'chat_id': '999'}),
             stop='tool_use'),
        resp(text('**Итог:** 5 тыс. ₽\n\n>> Как считается\n>> Сумма за день.\n\n[[По дням]]'))]
    assert bot.svc.take_web_job() is True
    assert site.web_cards == [(QID, tools.CHART_TOOL, {'chart': BELGIUM, 'caption': 'Подпись', 'chat_id': '999'})]
    assert not [c for c in site.calls if c[0] == tools.CHART_TOOL], 'график — на сайт, а не в Telegram'
    assert bot.tg.sent == [], 'в Telegram ничего'
    first = bot.client.calls[0]['messages'][-1]['content'][0]['text']
    assert 'спрашивают со страницы сайта kultura.research' in first and first.endswith('Выручка вчера по барам')
    assert 'speed' not in bot.client.calls[0], 'обычная скорость'
    qid, body = site.web_finished[-1]
    assert qid == QID and body['status'] == 'done' and body['answer'] == '**Итог:** 5 тыс. ₽'
    assert body['how'] == 'Сумма за день.' and body['ask'] == ['По дням'] and body['steps'] == 2
    assert body['cost_usd'] > 0 and body['fast_steps'] == 0 and body['error'] == '' and body['shown'] == ''
    assert site.web_beats and site.web_beats[0][0] == QID and site.web_beats[0][1].startswith('Отвечаю')
    record = site.journal_records[-1]
    assert (record['chat_id'], record['chat_type'], record['source'], record['format']) == \
        ('web:' + TID, 'web', 'web', 'web')
    assert record['login'] == 'owner' and record['tg_user_id'] == '' and record['cards'][0]['chart_id'] == 'w1'
    assert bot.env.store.get_dialog('web:' + TID) is not None, 'беседа — свой диалог, как чат'
    assert bot.env.store.spent_by('user:1') == pytest.approx(record['cost_usd'], abs=1e-4), \
        'предел на человека — общий с Telegram'
    assert 'web:' + TID not in bot.env.store.known_chats(), 'беседы сайта — не чаты Telegram (меню не чистим)'


def test_web_question_files_reach_the_model(bot):
    """Файлы вопроса с сайта — модели, как фото и PDF из Telegram: PDF — документом, картинка — картинкой,
    таблица — текстом; имена — строкой к вопросу; не скачался — пометка под ответом."""
    import base64
    site = bot.env.site
    site.web_files[(QID, 0)] = PDF
    site.web_files[(QID, 1)] = png_bytes()
    site.web_files[(QID, 2)] = 'Файл «Остатки.xlsx» (Excel):\nЛист «Остатки»:\nIPA;12.5'.encode('utf-8')
    site.web_queue.append(web_job(files=[
        {'n': 0, 'name': 'Накладная.pdf', 'kind': 'pdf', 'mime': 'application/pdf', 'size': len(PDF)},
        {'n': 1, 'name': 'фото.png', 'kind': 'image', 'mime': 'image/png', 'size': 100},
        {'n': 2, 'name': 'Остатки.xlsx', 'kind': 'table', 'mime': 'text/plain; charset=utf-8', 'size': 40},
        {'n': 3, 'name': 'нет.pdf', 'kind': 'pdf', 'mime': 'application/pdf', 'size': 10},
        {'n': 'x', 'name': 'плохой', 'kind': 'pdf'}]))
    bot.client.script += [resp(text('Расхождений нет.'))]
    assert bot.svc.take_web_job() is True
    content = bot.client.calls[0]['messages'][-1]['content']
    assert content[0]['text'].endswith('[Приложены файлы: Накладная.pdf (PDF), фото.png (картинка), '
                                       'Остатки.xlsx (таблица), нет.pdf (PDF)]')
    assert [b['type'] for b in content[1:]] == ['document', 'image', 'text']
    assert base64.b64decode(content[1]['source']['data']) == PDF and content[2]['source']['media_type'] == 'image/png'
    assert 'IPA;12.5' in content[3]['text']
    qid, body = site.web_finished[-1]
    assert body['status'] == 'done' and 'Файл «нет.pdf» не скачался' in body['notice']
    block = service.web_history_block([{'question': 'Сверь', 'files': 'Накладная.pdf (PDF)', 'answer': 'Да.'}])
    assert 'К вопросу были приложены файлы: Накладная.pdf (PDF)' in block


def test_web_report_stop_and_history(bot):
    site = bot.env.site
    from test_kultura_bot import report_args
    site.web_queue.append(web_job(mode='report', question='Как прошёл сентябрь'))
    bot.client.script += [resp(use(tools.REPORT_TOOL, report_args(), 'r1'), stop='tool_use'),
                          resp(text('Отчёт отправлен.'))]
    bot.svc.take_web_job()
    assert 'режим: отчёт' in bot.client.calls[0]['messages'][-1]['content'][0]['text']
    assert site.web_cards[-1][1] == tools.REPORT_TOOL
    assert site.web_finished[-1][1]['answer'] == '' and site.web_finished[-1][1]['status'] == 'done', \
        'ответ — страница отчёта, текст после неё не нужен'

    stopped = 'q' + 'S' * 16
    site.web_stop.add(stopped)
    calls = len(bot.client.calls)
    site.web_queue.append(web_job(qid=stopped, tid='t' + 'S' * 16))
    bot.svc.take_web_job()
    assert len(bot.client.calls) == calls, 'нажали «Остановить» — модель не спрашивали'
    assert site.web_finished[-1] == (stopped, {'status': 'stopped', 'error': '', 'shown': service.STOPPED_TEXT,
                                              'cost_usd': 0.0, 'steps': 0, 'fast_steps': 0})

    later = 'q' + 'H' * 16
    history = [{'question': 'Прошлый вопрос', 'mode': 'answer', 'answer': 'Прошлый ответ: 98% плана.',
                'reports': [], 'charts': [{'title': 'Выручка', 'caption': 'Подпись графика'}]}]
    site.web_queue.append(web_job(qid=later, tid='t' + 'H' * 16, question='А за неделю?', history=history))
    bot.client.script += [resp(text('За неделю — 97%.'))]
    bot.svc.take_web_job()
    asked = bot.client.calls[-1]['messages'][-1]['content'][0]['text']
    assert '[Ответ на сообщение бота — продолжение беседы на странице сайта' in asked
    assert 'Прошлый ответ: 98% плана.' in asked and 'График «Выручка»: Подпись графика' in asked
    assert asked.endswith('А за неделю?')


@pytest.mark.parametrize('followup,should_resume', [('Продолжи', True), ('Другой вопрос', False)])
def test_web_gateway_interruption_keeps_confirmed_results(bot, monkeypatch, followup, should_resume):
    from kultura_bot.engine import agent, gateway

    bot.svc.config['claudehub_key'] = 'test-hub'
    monkeypatch.setattr(bot_settings, 'DIALOG_MAX_CHARS', 100)
    observed = []

    def model_turn(client, *, history, user_content, **kwargs):
        observed.append(history)
        messages = [*history, {'role': 'user', 'content': user_content}]
        if len(observed) == 1:
            messages.extend([
                {'role': 'assistant', 'content': [use('analytics_dashboard', {}, 'receipt-1')]},
                {'role': 'user', 'content': [tools.tool_result('receipt-1', 'confirmed value 47')]},
            ])
            raise agent.InterruptedGatewayTurn(gateway.TemporaryGatewayError('HTTP 502'), messages)
        return agent.TurnResult(text='Готово', messages=messages)

    monkeypatch.setattr(agent, 'run_turn', model_turn)
    site = bot.env.site
    site.web_queue.append(web_job(model='claude-opus-5-5'))
    assert bot.svc.take_web_job()
    failed = site.web_finished[-1][1]
    assert failed['status'] == 'error' and 'Продолжи' in failed['shown']
    assert 'confirmed value 47' in str(bot.env.store.get_dialog('web:' + TID)['messages'])

    site.web_queue.append(web_job(qid='q' + 'C' * 16, model='claude-opus-5-5', question=followup))
    assert bot.svc.take_web_job()
    assert site.web_finished[-1][1]['status'] == 'done'
    assert ('confirmed value 47' in str(observed[-1])) is should_resume


def test_gateway_resume_keeps_one_question_and_rejects_late_first_result(site_db):
    from kultura_bot import web
    now = int(time.time())
    question = web.ask(ADMIN, 'Составь отчёт', mode='report', now=now)
    qid = question['id']
    assert web.claim(now)['id'] == qid
    digest = '5' * 64
    failure = {'status': 'error', 'error': 'server: HTTP 502', 'retry_checkpoint': digest,
               'cost_usd': .04, 'steps': 2, 'fast_steps': 0}
    assert web.finish(qid, failure, now)['status'] == 'queued'
    assert web.finish(qid, failure, now) == {'ok': False, 'status': 'queued'}
    following = web.ask(ANNA, 'Что дальше?', thread_id=question['thread_id'], now=now)
    assert web.claim(now + 59, shared=True, recovery=True) is None
    assert web.claim(now + 61, shared=True) is None
    claimed = web.claim(now + 61, shared=True, recovery=True)
    assert claimed['id'] == qid and claimed['recovery'] == {
        'checkpoint': digest, 'cost_usd': .04, 'steps': 2, 'fast_steps': 0}
    assert web.finish(qid, failure, now + 62) == {'ok': False, 'status': 'taken'}
    assert web.finish(qid, dict(failure, recovery_attempt=digest), now + 63)['status'] == 'error'
    assert web.claim(now + 64, shared=True, recovery=True)['id'] == following['id']
    assert len(web.thread(ADMIN, question['thread_id'])['questions']) == 2


@pytest.mark.parametrize('newer', [False, True])
def test_operator_can_resume_only_the_latest_confirmed_failure_once(site_db, newer):
    from kultura_bot import web
    now = int(time.time())
    q = web.ask(ADMIN, 'Проверь отчёт', mode='report', now=now)
    web.claim(now)
    web.finish(q['id'], {'status': 'error', 'error': 'server: ClaudeHub отклонил запрос: HTTP 502',
                         'steps': 2, 'cost_usd': .03, 'shown': 'Выполненные шаги сохранены.'}, now)
    digest = '6' * 64
    assert not web.resume_failed_gateway_question(q['id'], digest, finished_ts=now - 1)
    if newer:
        web.ask(ADMIN, 'Следующий вопрос', thread_id=q['thread_id'], now=now)
        assert not web.resume_failed_gateway_question(q['id'], digest, finished_ts=now)
        return
    assert web.resume_failed_gateway_question(q['id'], digest, finished_ts=now)
    assert not web.resume_failed_gateway_question(q['id'], digest, finished_ts=now)
    assert web.claim(now + 2, recovery=True)['recovery']['steps'] == 2


def test_worker_resumes_only_matching_checkpoint_with_original_budget(bot, monkeypatch):
    from kultura_bot.engine import agent, gateway
    bot.svc.config['claudehub_key'] = 'test-hub'
    site = bot.env.site
    seen = []

    def model_turn(client, *, history, user_content, ctx, **kwargs):
        seen.append(history)
        if len(seen) == 1:
            ctx.spend.usd, ctx.spend.steps = .04, 2
            saved = [{'role': 'user', 'content': user_content},
                     {'role': 'assistant', 'content': [use('analytics_dashboard', {}, 'receipt-1')]},
                     {'role': 'user', 'content': [tools.tool_result('receipt-1', 'confirmed value 47')]}]
            raise agent.InterruptedGatewayTurn(gateway.TemporaryGatewayError('HTTP 502'), saved)
        assert ctx.spend.usd == .04 and ctx.spend.steps == 2
        assert 'confirmed value 47' in str(history) and 'Продолжи тот же вопрос' in str(user_content)
        ctx.spend.usd += .02
        ctx.spend.steps += 1
        return agent.TurnResult(text='Готово', messages=history)

    monkeypatch.setattr(agent, 'run_turn', model_turn)
    site.web_queue.append(web_job(model='claude-opus-5-5'))
    assert bot.svc.take_web_job()
    first = site.web_finished[-1][1]
    recovery = dict(checkpoint=first['retry_checkpoint'], cost_usd=.04, steps=2, fast_steps=0)
    site.web_queue.append(web_job(model='claude-opus-5-5', recovery=dict(recovery, checkpoint='0' * 64)))
    assert bot.svc.take_web_job()
    assert len(seen) == 1 and site.web_finished[-1][1]['cost_usd'] == .04
    site.web_queue.append(web_job(model='claude-opus-5-5', recovery=recovery))
    assert bot.svc.take_web_job()
    final = site.web_finished[-1][1]
    assert len(seen) == 2 and final['status'] == 'done' and final['steps'] == 3 and final['cost_usd'] == .06
    assert final['recovery_attempt'] == recovery['checkpoint']


def test_old_ack_cannot_drop_saved_response_from_resumed_question(tmp_path):
    from kultura_bot.engine.store import Store
    store = Store(str(tmp_path / 'worker.db'))
    try:
        old = {'status': 'error', 'retry_checkpoint': '1' * 64}
        new = {'status': 'done', 'recovery_attempt': '1' * 64}
        store.save_research_result(QID, old)
        store.save_research_result(QID, new)
        store.drop_research_result(QID, old)
        store.save_research_result(QID, old)
        assert store.pending_research_results(time.time() + 1) == [(QID, new)]
        written = dict(new, write_report=True, recovery_attempt='2' * 64)
        store.save_research_result(QID, written)
        store.drop_research_result(QID, new)
        store.save_research_result(QID, new)
        assert store.pending_research_results(time.time() + 1) == [(QID, written)]
    finally:
        store.close()


def test_partial_stream_saves_previous_results_without_queueing_replay(bot, monkeypatch):
    from kultura_bot.engine import agent, gateway
    bot.svc.config['claudehub_key'] = 'test-hub'

    def incomplete(client, *, user_content, **kwargs):
        steps = [{'role': 'user', 'content': user_content},
                 {'role': 'assistant', 'content': [use('analytics_dashboard', {}, 'receipt')]},
                 {'role': 'user', 'content': [tools.tool_result('receipt', 'value 47')]}]
        raise agent.InterruptedGatewayTurn(gateway.IncompleteGatewayStream('partial'), steps)

    monkeypatch.setattr(agent, 'run_turn', incomplete)
    bot.env.site.web_queue.append(web_job(model='claude-opus-5-5'))
    assert bot.svc.take_web_job()
    result = bot.env.site.web_finished[-1][1]
    assert result['status'] == 'error' and 'retry_checkpoint' not in result
    assert 'value 47' in str(bot.env.store.get_dialog('web:' + TID)['messages'])


def test_report_writing_is_claimed_once_and_fences_prior_attempts(site_db):
    from kultura_bot import web
    now = int(time.time())
    qid = web.ask(ADMIN, 'Итоги месяца', mode='report', now=now)['id']
    web.claim(now)
    first = {'status': 'error', 'retry_checkpoint': '1' * 64, 'steps': 2, 'cost_usd': .04}
    assert web.finish(qid, first, now)['status'] == 'queued'
    assert web.claim(now + 61, recovery=True)['id'] == qid
    failure = {'status': 'error', 'recovery_attempt': '1' * 64, 'report_checkpoint': '2' * 64,
               'steps': 8, 'cost_usd': .29}
    assert web.finish(qid, failure, now + 62)['status'] == 'queued'
    assert web.claim(now + 63, recovery=True) is None
    writing = web.claim(now + 64, recovery=True, write_report=True)
    assert writing['id'] == qid and writing['recovery'] == {
        'checkpoint': '2' * 64, 'write_report': True, 'cost_usd': .29, 'steps': 8, 'fast_steps': 0}
    assert not web.finish(qid, failure, now + 65)['ok']
    final = {'status': 'done', 'recovery_attempt': '2' * 64, 'write_report': True,
             'answer': 'Готово', 'steps': 9, 'cost_usd': .38}
    assert web.finish(qid, final, now + 66) == {'ok': True, 'status': 'done'}
    assert web.claim(now + 67, recovery=True, write_report=True) is None


@pytest.mark.parametrize('age', [0, 14 * 3600])
def test_worker_writes_report_only_from_completed_reads(bot, monkeypatch, age):
    from kultura_bot.charts import reports
    from kultura_bot.engine import agent, gateway
    site = bot.env.site
    bot.svc.config['claudehub_key'] = 'test-hub'
    calls = []

    def run(client, *, ctx, history, user_content, tool_list, **kwargs):
        calls.append(kwargs.get('text_only', False))
        if len(calls) == 1:
            ctx.spend.usd, ctx.spend.steps = .29, 8
            data = [{'role': 'user', 'content': user_content},
                    {'role': 'assistant', 'content': [use('analytics_dashboard', {}, 'receipt')]},
                    {'role': 'user', 'content': [tools.tool_result('receipt', 'Север 47 л, Юг 23 л')]}]
            raise agent.InterruptedGatewayTurn(gateway.IncompleteGatewayStream('partial'), data)
        assert ctx.report_only and history == [] and tool_list == [] and ctx.spend.steps == 8
        assert 'Север 47 л, Юг 23 л' in str(user_content)
        ctx.spend.steps += 1
        ctx.spend.usd += .05
        return agent.TurnResult(text='# Итоги\n\nПродажи по барам.\n\n## Объём\n'
                                     '| Бар | Продано, л |\n|---|---|\n| Север | 47 |\n| Юг | 23 |', messages=[])

    monkeypatch.setattr(agent, 'run_turn', run)
    site.web_queue.append(web_job(model='claude-opus-5-5', mode='report'))
    assert bot.svc.take_web_job()
    failed = site.web_finished[-1][1]
    assert failed.get('report_checkpoint') and 'retry_checkpoint' not in failed
    review = {}
    if age:
        store = bot.env.store
        dialog = store.get_dialog('web:' + TID)
        finished = int(time.time()) - age
        store.save_dialog('web:' + TID, dialog['fingerprint'], dialog['started_at'], dialog['messages'],
                          dialog['turns'], now=finished)
        review = {'source_finished_ts': finished, 'reviewed_ts': int(time.time())}
    site.web_queue.append(web_job(model='claude-opus-5-5', mode='report', recovery={
        'checkpoint': failed['report_checkpoint'], 'write_report': True, 'cost_usd': .29,
        'steps': 8, 'fast_steps': 0, **review}))
    assert bot.svc.take_web_job()
    assert calls == [False, True] and len(site.web_cards) == 1
    assert site.web_cards[0][1] == tools.REPORT_TOOL and '47' in str(site.web_cards[0][2]['report'])
    result = site.web_finished[-1][1]
    assert result['status'] == 'done' and result['write_report'] and result['steps'] == 9
    assert result['cost_usd'] == pytest.approx(.34)
    body = reports.normalize_report(site.web_cards[0][2]['report'])
    chart = reports.view({'id': 'test', 'body': body, 'created_at': ''})['sections'][0]['chart']
    assert chart['series'][0]['data'] == [47, 23] and chart['unit'] == 'л'


@pytest.mark.parametrize('mode,threshold', [('answer', 5), ('report', 10)])
@pytest.mark.parametrize('interruption', ['502', 'stream'])
@pytest.mark.parametrize('origin', ['web', 'telegram'])
def test_interrupted_final_over_question_budget_writes_from_this_questions_data(bot, monkeypatch, mode,
                                                                                threshold, interruption, origin):
    from kultura_bot.engine import gateway, providers

    site = bot.env.site
    final = 'За выбранный период продано 47 литров.'
    site.results['analytics_dashboard'] = {'content': [text('Получено 47 литров.')]}
    site.web_queue.append(web_job(question='Предыдущая тема'))
    bot.client.script.append(resp(text('Чужая старая цифра 888.')))
    bot.svc.take_web_job()
    monkeypatch.setattr(bot_settings, 'QUESTION_BUDGET_USD', 5)
    monkeypatch.setattr(bot_settings, 'GATEWAY_RETRY_DELAYS_S', ())
    prices = iter([threshold + .20, .09])
    monkeypatch.setattr(providers, 'cost_usd', lambda *_: next(prices))
    failure = (gateway.TemporaryGatewayError('HTTP 502') if interruption == '502'
               else gateway.IncompleteGatewayStream('partial'))
    bot.client.script += [resp(use('analytics_dashboard', {}, 'receipt'), stop='tool_use'), failure, resp(text(final))]
    job = web_job(qid='q' + 'C' * 16, mode=mode, question='Сколько литров продано?')
    if origin == 'telegram':
        job.update(origin=origin, delivery={'chat_id': OWNER_TG, 'message_id': 9})
        job['actor']['tg_user_id'] = OWNER_TG
    site.web_queue.append(job)
    assert bot.svc.take_web_job()

    result = site.web_finished[-1][1]
    assert result['status'] == 'done' and result['steps'] == 2
    assert result['cost_usd'] == pytest.approx(threshold + .29)
    assert len(bot.client.calls) == 4 and [n for n, _ in site.calls].count('analytics_dashboard') == 1
    writer = bot.client.calls[-1]
    assert writer['tools'] == [] and writer['tool_choice'] == {'type': 'none'}
    assert 'Получено 47 литров.' in str(writer['messages']) and '888' not in str(writer['messages'])
    if mode == 'report' and origin == 'telegram':
        reports = [args for name, args in site.calls if name == tools.REPORT_TOOL]
        assert len(reports) == len(result['telegram_cards']) == 1
        assert reports[0]['chat_id'] == OWNER_TG and final in reports[0]['report']['summary']
    elif mode == 'report':
        assert len(site.web_cards) == 1 and final in site.web_cards[0][2]['report']['summary']
    else:
        assert result['answer'] == final
        if origin == 'telegram':
            assert sum(chat == OWNER_TG and final in body for chat, body, _ in bot.tg.sent) == 1
    dialog = bot.env.store.get_dialog('web:' + TID)
    assert final in str(dialog['messages'][-1]) and 'receipt' in str(dialog['messages'])


@pytest.mark.parametrize('day_exhausted,expected_calls', [(True, 1), (False, 3)])
def test_unavailable_final_keeps_prepared_text_without_publishing_raw_receipts(bot, monkeypatch, day_exhausted,
                                                                              expected_calls):
    from kultura_bot.engine import gateway, providers

    site = bot.env.site
    draft = 'По одному из двух баров подтверждено 47 литров.'
    site.results['analytics_dashboard'] = {'content': [text('internal rows 987')]}
    monkeypatch.setattr(bot_settings, 'GATEWAY_RETRY_DELAYS_S', ())
    monkeypatch.setattr(providers, 'cost_usd', lambda *_: 15.20 if day_exhausted else 10.20)
    bot.client.script += [resp(text(draft), use('analytics_dashboard', {}, 'receipt'), stop='tool_use'),
                          gateway.TemporaryGatewayError('HTTP 502'), gateway.TemporaryGatewayError('HTTP 502')]
    site.web_queue.append(web_job(mode='report'))
    assert bot.svc.take_web_job()
    result = site.web_finished[-1][1]
    assert result['status'] == 'done' and result['steps'] == 1 and len(bot.client.calls) == expected_calls
    assert len(site.web_cards) == 1
    summary = site.web_cards[0][2]['report']['summary']
    assert draft in summary and 'Частичный результат' in summary and '987' not in str(site.web_cards)
    assert 'internal rows 987' in str(bot.env.store.get_dialog('web:' + TID)['messages'])


@pytest.mark.parametrize('mode', ['answer', 'report'])
def test_permanent_outage_without_a_draft_delivers_confirmed_metrics_and_preserves_checkpoint(bot, monkeypatch, mode):
    from kultura_bot.engine import gateway, providers

    site = bot.env.site
    bot.svc.config['claudehub_key'] = 'test-hub'
    monkeypatch.setattr(bot_settings, 'GATEWAY_RETRY_DELAYS_S', ())
    monkeypatch.setattr(providers, 'cost_usd', lambda *_: 10.20)
    site.results['analytics_dashboard'] = {'content': [text('{"checks":47,"revenue":0,"internal":"PRIVATE ROW"}')]}
    bot.client.script += [resp(use('analytics_dashboard', {'bar': 'test-bar', 'date_from': '2026-11-01',
                                                            'date_to': '2026-11-30'}, 'receipt'), stop='tool_use'),
                          gateway.IncompleteGatewayStream('partial'), gateway.TemporaryGatewayError('HTTP 502')]
    site.web_queue.append(web_job(mode=mode, model='claude-opus-5-5'))
    assert bot.svc.take_web_job()
    result = site.web_finished[-1][1]
    assert result['status'] == 'done' and result['steps'] == 1
    visible = result['answer'] if mode == 'answer' else json.dumps(site.web_cards[0][2], ensure_ascii=False)
    assert 'Частичный результат' in visible and '47' in visible and '0 ₽' in visible
    assert 'test-bar' in visible and '2026-11-30' in visible and 'PRIVATE ROW' not in visible
    assert 'retry_checkpoint' not in result and len(bot.client.calls) == 3
    history = bot.env.store.get_dialog('web:' + TID)['messages']
    assert history[-1] == service.GATEWAY_CHECKPOINT and 'PRIVATE ROW' in str(history)
    monkeypatch.setattr(bot_settings, 'DIALOG_MAX_CHARS', 100)
    monkeypatch.setattr(providers, 'cost_usd', lambda *_: .02)
    bot.client.script.append(resp(text('В периоде 47 чеков.')))
    site.web_queue.append(web_job(qid='q' + 'C' * 16, model='claude-opus-5-5', question='Продолжи'))
    assert bot.svc.take_web_job() and site.web_finished[-1][1]['answer'] == 'В периоде 47 чеков.'
    assert 'PRIVATE ROW' in str(bot.client.calls[-1]['messages'])
    assert [n for n, _ in site.calls].count('analytics_dashboard') == 1


def test_outage_without_any_confirmed_data_keeps_an_explicit_failure(bot, monkeypatch):
    from kultura_bot.engine import gateway, providers

    site = bot.env.site
    monkeypatch.setattr(bot_settings, 'GATEWAY_RETRY_DELAYS_S', ())
    monkeypatch.setattr(providers, 'cost_usd', lambda *_: 5.20)
    bot.client.script += [resp(use('common_instructions', {'domain': 'analytics'}, 'lookup'), stop='tool_use'),
                          gateway.TemporaryGatewayError('HTTP 502')]
    site.web_queue.append(web_job())
    assert bot.svc.take_web_job()
    result = site.web_finished[-1][1]
    assert result['status'] == 'error' and not result.get('answer')
    assert len(bot.client.calls) == 2 and not site.web_cards


def test_retained_evidence_requires_a_fresh_operator_review(site_db):
    from kultura_bot import web
    old = int(time.time()) - 14 * 3600
    qid = web.ask(ADMIN, 'Итоги месяца', mode='report', now=old)['id']
    web.claim(old)
    web.finish(qid, {'status': 'error', 'error': 'server: ClaudeHub вернул незавершённый поток сообщения.',
                     'shown': 'Выполненные шаги сохранены.', 'steps': 8}, old)
    digest = '2' * 64
    assert not web.resume_failed_gateway_question(qid, digest, finished_ts=old, write_report=True)
    assert web.resume_failed_gateway_question(qid, digest, finished_ts=old, write_report=True, retained_evidence=True)
    data = web.claim(recovery=True, write_report=True)['recovery']
    assert data['source_finished_ts'] == old and abs(time.time() - data['reviewed_ts']) < 5


def test_web_jobs_wait_for_a_free_slot_and_bad_jobs_are_closed(bot, monkeypatch):
    site = bot.env.site
    monkeypatch.setattr(bot_settings, 'MAX_PARALLEL_DIALOGS', 2)
    site.web_queue.append(web_job())
    bot.svc.busy.update({'1', '2'})
    assert bot.svc.take_web_job() is False and len(site.web_queue) == 1, 'мест нет — вопрос ждёт на сайте'
    bot.svc.busy.clear()
    site.web_queue[0]['chat_id'] = '555'                 # беседа сайта — только web:t…
    assert bot.svc.take_web_job() is True
    assert site.web_finished[-1][0] == QID and site.web_finished[-1][1]['status'] == 'error'
    assert bot.tg.sent == []
    assert service.Service.web_job(web_job(actor={'login': 'x'})) is None, 'без id администратора — нет'


def test_interrupted_web_question_is_not_sent_to_telegram(bot):
    bot.env.store.start_job('web:' + TID, '', status='queued')
    bot.env.store.start_job(OWNER_TG, OWNER_TG, status='queued')
    bot.svc._interrupted_checked = False
    bot.svc.ready()
    chats = [chat for chat, *_ in bot.tg.sent]
    assert chats == [OWNER_TG], '«повторите вопрос» — только в Telegram; вопрос с сайта закроет сайт'


def test_old_site_dialogs_are_pruned(env):
    env.store.save_dialog('web:' + TID, 'f', 'start', [{'role': 'user', 'content': []}], 1, now=time.time() - 3 * 3600)
    env.store.save_dialog('web:t' + 'N' * 16, 'f', 'start', [], 1)
    env.store.save_dialog(OWNER_TG, 'f', 'start', [], 1, now=time.time() - 3 * 3600)
    assert env.store.prune_dialogs('web:', bot_settings.DIALOG_IDLE_MINUTES * 60) == 1
    assert env.store.get_dialog('web:' + TID) is None and env.store.get_dialog('web:t' + 'N' * 16) is not None
    assert env.store.get_dialog(OWNER_TG) is not None, 'чаты Telegram не трогаем'


def test_web_loop_waits_while_paused(bot):
    bot.svc.config['paused'] = True
    assert bot.svc.web_ready() is False
    bot.svc.config['paused'] = False
    assert bot.svc.web_ready() is True


# ------------------------------------------------------------------ страница в браузере

CHROMIUM = os.environ.get('TG_CHART_CHROMIUM') or '/opt/pw-browsers/chromium'
browser_only = pytest.mark.skipif(importlib.util.find_spec('playwright') is None or not os.path.exists(CHROMIUM),
                                  reason='Playwright или Chromium не установлены')
SHOTS = os.environ.get('RESEARCH_SHOTS')         # папка для снимков страницы (ручная проверка вида)


@browser_only
def test_page_in_browser(web_app, monkeypatch):
    from playwright.sync_api import sync_playwright
    from werkzeug.serving import make_server
    from kultura_bot import web
    monkeypatch.setattr(web, 'engine_state', lambda now=None: {'ok': True, 'text': ''})
    engine = web_app.app.test_client()
    srv = make_server('127.0.0.1', 0, web_app.app, threaded=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f'http://127.0.0.1:{srv.server_port}'
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=CHROMIUM, headless=True)
            page = browser.new_page(viewport={'width': 1280, 'height': 860}, device_scale_factor=2 if SHOTS else 1)
            errors = []
            page.on('pageerror', lambda exc: errors.append(str(exc)))
            page.goto(base + '/research')
            page.wait_for_selector('.rx-main.is-empty #rsInput')
            # Логотип набирается: «kultura» — 7 букв, «research» — 8, точка — оранжевый квадрат.
            page.wait_for_function("document.querySelectorAll('#rsStart .kultura-logo-svg path').length === 15")
            assert page.locator('#rsStart .kultura-logo-svg rect[fill="#FF4B0A"]').count() == 1
            assert page.get_attribute('#rsStart .kultura-logo-svg', 'aria-label') == 'kultura.research'
            assert page.locator('.sidebar, .rx-hero-kicker').count() == 0
            assert not page.is_visible('#rsNew'), 'беседы — за краем, пока не открыть (решение владельца)'
            assert page.is_visible('#rsSideToggle') and not page.is_visible('#rsNewTop')
            assert page.locator('.rx-sq:visible').count() == 3, 'три готовых вопроса'
            pool = {x['question']: x['hint'] for x in bot_settings.WEB_SUGGESTIONS}
            first = page.get_attribute('.rx-sq >> nth=0', 'data-question')
            assert first in pool and pool[first] in page.inner_text('#rsSuggest'), 'случайные — из списка'
            assert page.is_disabled('#rsSend'), 'пустой вопрос не отправить'
            assert page.locator('#rsFast').count() == 0
            # Глубина ответа: меню справа, выбранное — галочкой, Esc закрывает.
            assert page.inner_text('#rsEffortBtn').strip() == 'Ответ' and not page.is_visible('#rsEffortMenu')
            page.click('#rsEffortBtn')
            page.wait_for_selector('#rsEffortMenu', state='visible')
            assert page.get_attribute('#rsEffortBtn', 'aria-expanded') == 'true'
            assert page.get_attribute('#rsEffortMenu [data-mode="answer"]', 'aria-checked') == 'true'
            assert 'несколько минут' in page.inner_text('#rsEffortMenu')
            page.keyboard.press('Escape')
            page.wait_for_selector('#rsEffortMenu', state='hidden')
            assert page.evaluate('document.activeElement.id') == 'rsEffortBtn', 'фокус — обратно на кнопку'
            if SHOTS:
                page.screenshot(path=os.path.join(SHOTS, 'research-empty.png'))
            page.click('#rsSideToggle')
            page.wait_for_selector('.rx-app.is-side-open')
            page.wait_for_function("document.activeElement && document.activeElement.id === 'rsNew'")
            page.keyboard.press('Escape')
            page.wait_for_selector('.rx-app:not(.is-side-open)')
            assert page.evaluate('document.activeElement.id') == 'rsSideToggle', 'фокус — обратно на кнопку'
            page.click('#rsEffortBtn')
            page.click('#rsEffortMenu [data-mode="report"]')
            assert page.inner_text('#rsEffortBtn').strip() == 'Исследование' and not page.is_visible('#rsEffortMenu')
            # Файлы: скрепкой — карточки над текстом; лишний — крестиком; неизвестный тип — отказ сразу.
            page.set_input_files('#rsFileInput', files=[
                {'name': 'Накладная.pdf', 'mimeType': 'application/pdf', 'buffer': PDF},
                {'name': 'фото.png', 'mimeType': 'image/png', 'buffer': png_bytes()}])
            page.wait_for_function("document.querySelectorAll('#rsFiles .rx-file').length === 2")
            assert 'Что сделать с файлами' in page.get_attribute('#rsInput', 'placeholder')
            assert page.locator('#rsFiles .rx-file-thumb').count() == 1, 'у картинки — миниатюра'
            page.click('#rsFiles .rx-file:has-text("фото.png") .rx-file-x')
            assert page.locator('#rsFiles .rx-file').count() == 1
            page.set_input_files('#rsFileInput', files=[{'name': 'a.exe', 'mimeType': 'application/octet-stream',
                                                         'buffer': b'MZ'}])
            assert 'не читаю' in page.inner_text('#rsError') and page.locator('#rsFiles .rx-file').count() == 1
            if SHOTS:
                page.fill('#rsInput', 'Сверь накладную с остатками')
                page.locator('.rx-composer').screenshot(path=os.path.join(SHOTS, 'research-files.png'))
            page.fill('#rsInput', 'Как бельгийское пиво в сентябре против августа?')
            page.keyboard.press('Enter')
            page.wait_for_selector('.rx-turn .rx-run')
            assert page.locator('#rsFiles .rx-file').count() == 0 and page.is_hidden('#rsFiles'), 'ушли с вопросом'
            assert page.inner_text('.rx-q-files') .strip().startswith('PDF')
            assert page.get_attribute('.rx-q-files a', 'href').startswith('/api/research/files/q')
            assert 'В очереди' in page.text_content('.rx-turn') and 'ИССЛЕДОВАНИЕ' in page.inner_text('.rx-q-meta')
            page.wait_for_selector('.rx-turn .rx-turn-stop')
            assert page.get_attribute('#rsSend', 'aria-label') == 'Спросить', 'можно поставить уточнение в очередь'
            assert not page.locator('.rx-main.is-empty').count()
            job = engine.get('/api/bot/web/next', headers=ENGINE).get_json()['job']
            assert job['mode'] == 'report' and [f['name'] for f in job['files']] == ['Накладная.pdf']
            engine.post(f'/api/bot/web/{job["id"]}/beat', headers=ENGINE,
                        json={'progress': 'Собираю отчёт · 0:42\n▰▰▰▱▱▱▱▱▱▱ ≈ 2 мин осталось\nСейчас: «Сравнение '
                                          'периодов» — 12 с\nСделано: 4 шага, 2 запроса данных · $0.61 из $5.00'})
            page.wait_for_function("[...document.querySelectorAll('.rx-run-line')]"
                                   ".some(e => e.textContent.includes('Сравнение периодов'))")
            assert page.text_content('.rx-run .rx-shimmer') == 'Собираю отчёт' and page.inner_text('.rx-clock') == '0:42'
            assert page.evaluate("document.querySelector('.rx-meter span').style.width") == '30%'
            if SHOTS:
                page.screenshot(path=os.path.join(SHOTS, 'research-progress.png'))
            engine.post(f'/api/bot/web/{job["id"]}/card', headers=ENGINE,
                        json={'tool': tools.CHART_TOOL, 'args': {'chart': BELGIUM, 'caption': '**Бельгия:** +58% к '
                                                                  'августу.', 'how': 'Литры по чекам.'}})
            report = copy.deepcopy(REPORT)
            report['sections'][0]['text'] += '\n\n```\n' + '2026 | ' * 60 + '\n```'
            report['sections'][0]['text'] += ('\n\n| День | Пн | Вт | Ср | Чт | Пт | Сб | Вс |\n'
                                              '|---|---|---|---|---|---|---|---|\n'
                                              '| **Итого** | 1 | 2 | 3 | 4 | 5 | 6 | 7 |')
            engine.post(f'/api/bot/web/{job["id"]}/card', headers=ENGINE,
                        json={'tool': tools.REPORT_TOOL, 'args': {'report': report}})
            engine.post(f'/api/bot/web/{job["id"]}/finish', headers=ENGINE,
                        json={'status': 'done', 'answer': '', 'how': '', 'ask': ['Разбей по барам'],
                              'cost_usd': 1.84, 'steps': 14, 'fast_steps': 0})
            page.wait_for_selector('.rx-report .rep h1')
            page.wait_for_selector('.rx-card .card canvas, .rx-card .card svg')
            answer = page.inner_text('.rx-turn .rx-a')
            assert REPORT['title'] in answer and '$1.84 · 14 запросов к модели' in answer
            assert 'Разбей по барам' not in answer, 'кнопок следующего шага нет (решение владельца)'
            assert page.locator('.rx-turn .rx-a details[open]').count() == 0, '«Как считается» — свёрнуто'
            assert page.get_attribute('.rx-report-foot a', 'href').startswith('/tg/report/')
            table = page.locator('.rx-report .rep-text table')
            assert table.locator('th[scope="col"]').count() == 8
            assert table.locator('td b').inner_text() == 'Итого'
            assert table.locator('td').last.inner_text() == '7'
            assert page.get_attribute('#rsSend', 'aria-label') == 'Спросить'
            listed = page.text_content('#rsThreads')            # панель закрыта — текст разметки
            assert 'Как бельгийское пиво' in listed and 'сегодня' in listed.lower(), 'беседы — по дням'
            if SHOTS:
                page.wait_for_timeout(700)
                page.evaluate("document.querySelector('.rx-turn').scrollIntoView({block: 'start'})")
                page.screenshot(path=os.path.join(SHOTS, 'research-desktop.png'))
                page.evaluate("document.querySelector('.rx-report').scrollIntoView({block: 'start'})")
                page.screenshot(path=os.path.join(SHOTS, 'research-report.png'))
            page.fill('#rsInput', 'Разбей по барам')
            page.keyboard.press('Enter')
            page.wait_for_function("document.querySelectorAll('.rx-turn').length === 2")
            follow = engine.get('/api/bot/web/next', headers=ENGINE).get_json()['job']
            assert follow['thread_id'] == job['thread_id'] and follow['history'], 'вопрос — продолжение беседы'
            assert follow['mode'] == 'report', 'вид ответа остаётся выбранным'
            page.locator('.rx-turn').last.locator('.rx-turn-stop').click()
            page.wait_for_function("[...document.querySelectorAll('.rx-run-line')]"
                                   ".some(e => e.textContent.includes('Останавливаю'))")
            engine.post(f'/api/bot/web/{follow["id"]}/finish', headers=ENGINE,
                        json={'status': 'stopped', 'shown': 'Остановил. Уточните вопрос — отвечу заново.'})
            page.wait_for_selector('.rx-turn:last-child .rx-fail')
            url = page.url
            assert '?t=' + job['thread_id'] in url, 'беседа — в адресе'

            phone = browser.new_page(viewport={'width': 390, 'height': 844}, device_scale_factor=2 if SHOTS else 1)
            phone.on('pageerror', lambda exc: errors.append(str(exc)))
            phone.goto(url)
            phone.wait_for_selector('.rx-report .rep h1')
            assert phone.evaluate('document.documentElement.scrollWidth') <= 390 + 1, 'страница не шире телефона'
            scrolls = 'el => el.scrollWidth > el.clientWidth'
            assert phone.locator('.rep-text .tbl-wrap').evaluate(scrolls)
            direct = phone.locator('.rx-report-foot a').get_attribute('href')
            phone.goto(base + direct)
            phone.wait_for_selector('.rep-sec pre')
            assert phone.evaluate('document.documentElement.scrollWidth') <= 391
            assert phone.locator('.rep-sec pre').first.evaluate(scrolls)
            assert phone.locator('.rep-text .tbl-wrap').evaluate(scrolls)
            assert phone.locator('.rep-text table td').last.inner_text() == '7'
            phone.goto(url)
            phone.wait_for_selector('.rx-report .rep h1')
            assert not phone.is_visible('.rx-side .rx-new') or phone.evaluate(
                "document.querySelector('.rx-side').getBoundingClientRect().right <= 0"), 'беседы — за краем'
            if SHOTS:
                phone.wait_for_timeout(900)                    # появление ответа и прокрутка к нему
                phone.screenshot(path=os.path.join(SHOTS, 'research-phone.png'))
            phone.click('#rsSideToggle')
            phone.wait_for_selector('.rx-app.is-side-open')
            phone.wait_for_timeout(350)
            if SHOTS:
                phone.screenshot(path=os.path.join(SHOTS, 'research-phone-threads.png'))
            phone.click('#rsScrim', position={'x': 370, 'y': 400})
            phone.wait_for_selector('.rx-app:not(.is-side-open)')
            phone.goto(base + '/research')
            phone.wait_for_function("document.querySelectorAll('#rsStart .kultura-logo-svg path').length === 15")
            assert phone.evaluate('document.documentElement.scrollWidth') <= 390 + 1
            if SHOTS:
                phone.screenshot(path=os.path.join(SHOTS, 'research-phone-empty.png'))
            page.click('#rsDelete')
            page.click('#rsHeadActions .rx-pill-danger')
            page.wait_for_selector('.rx-main.is-empty')
            # Беседа снова пустая — логотип набирается заново.
            page.wait_for_function("document.querySelectorAll('#rsStart .kultura-logo-svg path').length < 15")
            page.wait_for_function("document.querySelectorAll('#rsStart .kultura-logo-svg path').length === 15")
            # Готовый вопрос — сразу вопрос боту, с выбранной глубиной и молнией; набранный текст остаётся.
            page.click('#rsEffortBtn')
            page.click('#rsEffortMenu [data-mode="answer"]')
            page.fill('#rsInput', 'черновик')
            deep = page.get_attribute('.rx-sq >> nth=2', 'data-question')
            page.locator('.rx-sq').nth(2).click()
            page.wait_for_selector('.rx-turn .rx-run')
            assert page.inner_text('.rx-q-text') == deep and page.input_value('#rsInput') == 'черновик'
            assert page.locator('.rx-q-meta').filter(has_text='БЫСТРО').count() == 0
            ready = engine.get('/api/bot/web/next', headers=ENGINE).get_json()['job']
            assert ready['question'] == deep and ready['mode'] == 'answer' and ready['fast'] is False
            engine.post(f'/api/bot/web/{ready["id"]}/finish', headers=ENGINE,
                        json={'status': 'done', 'answer': 'Кега IPA — на 2 дня.', 'cost_usd': 0.12, 'steps': 3})
            page.wait_for_selector('.rx-turn .rx-prose')
            page.click('#rsDelete')
            page.click('#rsHeadActions .rx-pill-danger')
            page.wait_for_selector('.rx-main.is-empty')
            assert errors == []
            browser.close()
    finally:
        srv.shutdown()
    assert web.threads(1) == []
