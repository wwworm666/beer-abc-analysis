"""
Сервер бота @MCPkulturabot (kultura_bot/engine/): инструкции, каталог инструментов с сайта,
разговор с Claude, оформление, Telegram, очередь и ответы. Сайт, Claude и Telegram
подменены — сеть не нужна. API бота на сайте и сквозная связь «сервер бота -> сайт» —
tests/test_kultura_bot_site.py.

Что проверяется:
- инструкции: все agents/*.md разбираются, ошибки заголовка называют файл, разделы
  совпадают с разделами сайта; сервер бота не импортирует код сайта;
- каталог: правила и инструменты — с сайта по MCP; поиск первым, видимые сразу — без
  defer_loading, остальные отложены, скрытых нет, ask_agent только у бота; агенту —
  инструменты его разделов (объединение коннекторов) и правила разделов
  (common_instructions); порядок и отпечаток неизменны, новые инструменты сайта — новый
  отпечаток;
- разговор: параметры запроса (модель, усилие, кэш, context editing, fallbacks,
  block_binding); отвергнутая необязательная возможность выключается, запрос повторяется;
  история только дописывается; инструмент вызывается на сайте; график — в чат разговора;
  сайт не ответил — ошибка инструмента; неизвестный инструмент; pause_turn; предел шагов;
  шаг, оборванный посреди вызова инструмента; дневной предел; ask_agent;
- ошибки и цена: describe_error, scrub, цена (в том числе запасной модели);
- оформление и Telegram: Markdown -> HTML, нарезка, однострочный и длинный код, 429 и
  «слишком длинное»;
- сервер: настройки с сайта (нет токена, нет ключа, пауза, ключ не принят, ключ сервера
  отозван), незнакомцу «закрытый бот» раз в час, /start <код>, группы, /new в очереди,
  вопросы из очереди переживают перезапуск, права ещё раз перед ответом, сайт не ответил,
  ошибка Claude держится в отчёте, расход уходит в отчёт, фото и PDF, неподдерживаемые
  файлы, остановка сервера, оборванные ответы, 409, запуск без ключа.

Запуск: `py -3 -m pytest tests/test_kultura_bot.py`.
"""
import copy
import json
import statistics
import os
import re
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

from kultura_bot import settings  # noqa: E402
from kultura_bot.engine import (agent, claude, config, formatting, progress, report_text, service,  # noqa: E402
                                 telegram_io, tools)
from kultura_bot.engine.site import SiteError  # noqa: E402
from kultura_bot.engine.store import Store  # noqa: E402

TOKEN = '1234567890:' + 'T' * 35
KEY = 'sk-ant-api03-' + 'k' * 40
ENGINE_KEY = 'kmcp_' + 'e' * 40
OWNER_TG = '555'
OWNER = {'tg_user_id': OWNER_TG, 'user_id': 1, 'login': 'owner', 'display_name': 'Владелец'}
TOOL_NAME_RE = r'^[a-zA-Z0-9_-]{1,128}$'


# ------------------------------------------------------------------ подмены

def resp(*blocks, stop='end_turn', model='claude-opus-5-5', usage=(1000, 200, 0, 0)):
    return SimpleNamespace(content=list(blocks), stop_reason=stop, model=model,
                           usage=SimpleNamespace(input_tokens=usage[0], output_tokens=usage[1],
                                                 cache_read_input_tokens=usage[2],
                                                 cache_creation_input_tokens=usage[3]))


def text(value):
    return {'type': 'text', 'text': value}


def thinking():
    return {'type': 'thinking', 'thinking': '', 'signature': 'sig-' + str(time.time_ns())}


def use(name, args, id_='toolu_1'):
    return {'type': 'tool_use', 'id': id_, 'name': name, 'input': args}


def site_tool(name, description='инструмент'):
    return {'name': name, 'title': name, 'description': description,
            'inputSchema': {'type': 'object', 'properties': {}, 'additionalProperties': False},
            'annotations': {}}


DOMAIN_TOOLS = {
    'common': ['common_audit_recent', 'common_bars_reference', 'common_bot_journal', 'common_chart_send',
               'common_docs_read', 'common_instructions', 'common_notify_owner', 'common_report_send', 'common_whoami'],
    'content': ['content_plan_get', 'content_reviews_list'],
    'stocks': ['stocks_orders_board', 'stocks_taps_list'],
    'analytics': ['analytics_dashboard', 'analytics_sales'],
    'staff': ['staff_salary_month', 'staff_schedule_get'],
}


class FakeSite:
    """Сайт для сервера бота: API бота и MCP — в памяти; каждый вызов запоминается."""

    def __init__(self):
        self.key = ENGINE_KEY
        self.cfg = {'telegram': {'token': TOKEN, 'username': 'MCPkulturabot'}, 'anthropic_key': KEY,
                    'paused': False}
        self.links = {OWNER_TG: dict(OWNER)}
        self.codes = {}
        self.guests = {}                    # ник строчными -> человек по нику (settings.TELEGRAM_USERNAMES)
        self.actor_calls = []               # (tg_user_id, username, name) — что сервер бота спросил у сайта
        self.reports = []
        self.calls = []                     # (name, arguments)
        self.down = False
        self.config_error = None
        self.extra_tools = []
        self.results = {}                   # имя -> {'content', 'isError'}
        self.notes = []                     # (chat_id, text) — записки «Как считается»
        self.note_error = None
        self.report_error = None            # текст — common_report_send отвечает ошибкой
        self.replied_found = {}             # (chat_id, message_id) -> {kind, id, title, text}
        self.replied_error = None
        self.replied_calls = []
        self.formats = {}                   # chat_id -> 'rich' | 'plain' (команда /rich)
        self.format_calls = []              # (chat_id, format, tg_user_id)
        self.demo_calls = []                # чаты, куда сайт слал пример графика
        self.demo_error = None
        self.journal_records = []           # записи журнала вопросов и ответов, принятые «сайтом»
        self.journal_error = None           # SiteError — сайт не принял пачку
        self.journal_rejects = set()        # uid, которые «сайт» отвергает
        self.feedback = []                  # (chat_id, message_id, tg_user_id, reactions)
        self.web_queue = []                 # вопросы со страницы сайта, которые «сайт» отдаст серверу бота
        self.web_beats = []                 # (qid, ход работы)
        self.web_cards = []                 # (qid, инструмент, аргументы) — графики и отчёты вопроса с сайта
        self.web_finished = []              # (qid, итог)
        self.web_stop = set()               # qid, где на странице нажали «Остановить»
        self.web_files = {}                 # (qid, n) -> байты файла, приложенного к вопросу с сайта

    def _check(self):
        if self.down:
            raise SiteError('offline', 'Сайт https://beerkultura.ru не отвечает (ConnectionError).')

    def config(self):
        if self.config_error is not None:
            raise self.config_error
        self._check()
        return copy.deepcopy(self.cfg)

    def link(self, code, tg_user_id, tg_name):
        self._check()
        actor = self.codes.pop(code, None)
        if actor is None:
            return {'ok': False, 'text': 'Ссылка не подошла'}
        self.links[str(tg_user_id)] = dict(actor, tg_user_id=str(tg_user_id))
        return {'ok': True, 'text': f'Готово: вы подключены как {actor["display_name"]}.'}

    def actor(self, tg_user_id, username='', name=''):
        self._check()
        self.actor_calls.append((str(tg_user_id), username, name))
        found = self.links.get(str(tg_user_id))
        if found is None and username.lower() in self.guests:      # как сайт: ник закрепляется за аккаунтом
            found = self.links[str(tg_user_id)] = dict(self.guests.pop(username.lower()), tg_user_id=str(tg_user_id))
        return copy.deepcopy(found)

    def report(self, payload):
        self._check()
        self.reports.append(copy.deepcopy(payload))
        return {'ok': True}

    def note(self, chat_id, text_value, title=''):
        self._check()
        if self.note_error is not None:
            raise self.note_error
        self.notes.append((str(chat_id), text_value))
        return 'rep_' + f'{len(self.notes):022x}'

    def replied(self, chat_id, message_id):
        self._check()
        self.replied_calls.append((str(chat_id), int(message_id)))
        if self.replied_error is not None:
            raise self.replied_error
        return copy.deepcopy(self.replied_found.get((str(chat_id), int(message_id))))

    def chat_format(self, chat_id):
        self._check()
        fmt = self.formats.get(str(chat_id))
        return {'format': fmt, 'rich': fmt == 'rich'}

    def set_chat_format(self, chat_id, fmt, tg_user_id=''):
        self._check()
        self.formats[str(chat_id)] = fmt
        self.format_calls.append((str(chat_id), fmt, str(tg_user_id)))
        return {'ok': True, 'format': fmt, 'rich': fmt == 'rich'}

    def journal(self, records):
        self._check()
        if self.journal_error is not None:
            raise self.journal_error
        saved, rejected = [], []
        for record in records:
            if record['uid'] in self.journal_rejects:
                rejected.append({'uid': record['uid'], 'error': 'status — один из …'})
            else:
                self.journal_records.append(copy.deepcopy(record))
                saved.append(record['uid'])
        return {'saved': saved, 'rejected': rejected}

    def journal_feedback(self, chat_id, message_id, tg_user_id, reactions):
        self._check()
        self.feedback.append((str(chat_id), int(message_id), str(tg_user_id), list(reactions)))
        return {'found': True}

    def rich_demo(self, chat_id):
        self._check()
        if self.demo_error is not None:
            raise self.demo_error
        self.demo_calls.append(str(chat_id))
        return {'message_id': 55, 'chart_id': 'Y' * 22, 'format': 'rich'}

    def web_next(self):
        self._check()
        return copy.deepcopy(self.web_queue.pop(0)) if self.web_queue else None

    def web_beat(self, qid, progress):
        self._check()
        self.web_beats.append((qid, progress))
        return {'stop': qid in self.web_stop, 'gone': False}

    def web_card(self, qid, tool, args):
        self._check()
        self.web_cards.append((qid, tool, copy.deepcopy(args)))
        key = 'chart_id' if tool == tools.CHART_TOOL else 'report_id'
        return {'content': [text(json.dumps({key: f'w{len(self.web_cards)}', 'format': 'web'}))], 'isError': False}

    def web_finish(self, qid, body):
        self._check()
        self.web_finished.append((qid, copy.deepcopy(body)))
        return {'ok': True, 'status': body.get('status')}

    def web_file(self, qid, n, limit):
        self._check()
        if (qid, n) not in self.web_files:
            raise SiteError('http', f'Сайт ответил 404 на /api/bot/web/{qid}/files/{n}')
        data = self.web_files[(qid, n)]
        if len(data) > limit:
            raise SiteError('http', 'файл больше предела')
        return data

    def instructions(self, connector='/mcp'):
        self._check()
        return f'Правила коннектора {connector}.'

    def tools(self, connector='/mcp'):
        self._check()
        domain = connector.rsplit('/', 1)[-1]
        names = list(DOMAIN_TOOLS['common'])
        if domain == 'mcp':
            for key, items in DOMAIN_TOOLS.items():
                if key != 'common':
                    names += items
        else:
            names += DOMAIN_TOOLS[domain]
        return [site_tool(n) for n in names] + list(self.extra_tools)

    def call_tool(self, name, arguments):
        self._check()
        self.calls.append((name, copy.deepcopy(arguments)))
        if name == 'common_instructions':
            return {'content': [text(f'# Раздел ({arguments["domain"]})\n\nПравила {arguments["domain"]}.')],
                    'isError': False}
        if name == tools.CHART_TOOL:
            return {'content': [text(json.dumps({'chart_id': 'X' * 22, 'chat_id': arguments.get('chat_id')}))],
                    'isError': False}
        if name == tools.REPORT_TOOL:
            if self.report_error:
                return {'content': [text(self.report_error)], 'isError': True}
            return {'content': [text(json.dumps({'report_id': 'rep_' + 'a' * 22, 'chat_id': arguments.get('chat_id'),
                                                 'message_id': 9}))], 'isError': False}
        return copy.deepcopy(self.results.get(name, {'content': [text(json.dumps({'ok': name}))],
                                                     'isError': False}))


class FakeClient:
    """client.beta.messages.stream: ответы по сценарию; каждый запрос запоминается копией.

    Бот шлёт запросы потоком (agent.send): with ...stream(**params) as s: s.get_final_message().
    with_options(...) запоминается в options (быстрый запрос — max_retries=0)."""

    def __init__(self, *script):
        self.script = list(script)
        self.calls = []
        self.options = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(stream=self._stream))

    def with_options(self, **options):
        self.options.append(options)
        return self

    def _stream(self, **params):
        self.calls.append(copy.deepcopy(params))
        item = self.script.pop(0)
        return _FakeStream(item(params) if callable(item) and not isinstance(item, Exception) else item)


class _FakeStream:
    def __init__(self, item):
        self.item = item

    def __enter__(self):
        if isinstance(self.item, Exception):          # ошибка до потока (HTTP 4xx/5xx)
            raise self.item
        return self

    def __exit__(self, *exc):
        return False

    def get_final_message(self):
        if isinstance(self.item, BaseException):
            raise self.item
        return self.item


class FakeTelegram:
    def __init__(self, token=TOKEN):
        self.token = token
        self.sent = []          # (chat_id, text, reply_to)
        self.markups = []       # reply_markup каждого send_markdown (None — без кнопок)
        self.updates = []
        self.webhook_deleted = 0
        self.typing_count = 0
        self.status_sent = []   # сообщения о прогрессе (engine/progress.py)
        self.status_edits = []
        self.deleted = []
        self.files = {}
        self.rich = []          # богатые сообщения: (chat_id, rich_message, reply_to)
        self.rich_reply = None  # (None, причина) — Telegram отказал богатому сообщению
        self.drafts = []        # черновики: (chat_id, draft_id, rich_message, can_stop)
        self.draft_ok = True
        self.callbacks = []     # answerCallbackQuery: (id, текст)
        self.edits = []         # edit_plain: (chat_id, message_id, текст)
        self.plain_markups = [] # кнопки у send_plain
        self.profile = {'name': 'MCPkulturabot', 'short_description': '', 'description': ''}
        self.profile_sets = []  # set_profile: (поле, значение)
        self.photos = []        # set_profile_photo: загруженные файлы
        self.photo_kinds = []   # (живая ли аватарка, кадр для статичных мест)
        self.photo_error = ''   # что Telegram ответит на фото ('' — получилось)
        self.commands = []      # общее меню команд (getMyCommands / setMyCommands без scope)
        self.scoped = {}        # свои меню: (scope в JSON, язык) -> команды (ставила прежняя программа)
        self.menu_buttons = {}  # кнопка «Меню»: chat_id (None — общая) -> {type: …}
        self.commands_checks = 0

    def get_me(self):
        return {'ok': True, 'result': {'id': 999, 'username': 'MCPkulturabot'}}

    def delete_webhook(self):
        self.webhook_deleted += 1
        return {'ok': True}

    def get_commands(self, scope=None, language_code=''):
        self.commands_checks += 1
        if scope is None and not language_code:
            return list(self.commands)
        return list(self.scoped.get((json.dumps(scope, sort_keys=True), language_code), []))

    def delete_commands(self, scope=None, language_code=''):
        self.scoped.pop((json.dumps(scope, sort_keys=True), language_code), None)
        return ''

    def get_menu_button(self, chat_id=None):
        return dict(self.menu_buttons.get(chat_id, {'type': 'commands'}))

    def reset_menu_button(self, chat_id=None):
        self.menu_buttons[chat_id] = {'type': 'commands'}
        return ''

    def set_commands(self, commands=None):
        self.commands = list(commands or [])
        return ''

    def get_updates(self, offset):
        return self.updates.pop(0) if self.updates else {'ok': True, 'result': []}

    def get_profile(self, field):
        return self.profile.get(field)

    def set_profile(self, field, value):
        self.profile_sets.append((field, value))
        self.profile[field] = value
        return ''

    def set_profile_photo(self, data, animated=False, main_frame_s=0.0):
        if self.photo_error:
            return self.photo_error
        self.photos.append(data)
        self.photo_kinds.append((animated, main_frame_s))
        return ''

    def typing(self, chat_id):
        self.typing_count += 1

    def send_status(self, chat_id, text_value, reply_to=None):
        self.status_sent.append((str(chat_id), text_value, reply_to))
        return 900 + len(self.status_sent)

    def edit_status(self, chat_id, message_id, text_value):
        self.status_edits.append((message_id, text_value))
        return True

    def delete_message(self, chat_id, message_id):
        self.deleted.append(message_id)
        return True

    def send_plain(self, chat_id, text_value, reply_to=None, reply_markup=None):
        self.sent.append((str(chat_id), text_value, reply_to))
        self.plain_markups.append(reply_markup)
        return 1

    def send_rich(self, chat_id, rich_message, reply_to=None, reply_markup=None):
        if self.rich_reply is not None:
            return self.rich_reply
        self.rich.append((str(chat_id), copy.deepcopy(rich_message), reply_to))
        return 700 + len(self.rich), ''

    def send_rich_draft(self, chat_id, draft_id, rich_message, can_stop=False):
        self.drafts.append((str(chat_id), draft_id, copy.deepcopy(rich_message), can_stop))
        return self.draft_ok

    def answer_callback(self, callback_id, text_value=''):
        self.callbacks.append((callback_id, text_value))

    def edit_plain(self, chat_id, message_id, text_value):
        self.edits.append((str(chat_id), message_id, text_value))
        return True

    def send_markdown(self, chat_id, markdown, reply_to=None, reply_markup=None):
        self.sent.append((str(chat_id), markdown, reply_to))
        self.markups.append(reply_markup)
        return [1]

    def download(self, file_id, max_bytes):
        return self.files.get(file_id, b'jpegbytes')


def api_error(cls, code, message='ошибка', body=None):
    import httpx2
    req = httpx2.Request('POST', 'https://api.anthropic.com/v1/messages')
    return cls(message, response=httpx2.Response(code, request=req), body=body)


def stream_error(kind, message='ошибка'):
    """Ошибка посреди потока: событие error при HTTP 200 (так её отдаёт SDK)."""
    import anthropic
    body = {'type': 'error', 'error': {'type': kind, 'message': message}}
    return api_error(anthropic.APIStatusError, 200, str(body), body=body)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, 'DAILY_BUDGET_USD', 15.0)
    monkeypatch.setattr(settings, 'FAST_MODE', True)
    monkeypatch.setattr(settings, 'SHOW_COST', False)          # строку цены проверяет свой тест
    monkeypatch.setattr(settings, 'PROGRESS_AFTER_S', {'answer': 3600, 'report': 3600})   # прогресс — в своих тестах
    monkeypatch.setattr(settings, 'QUESTION_BUDGET_USD', 2.0)
    monkeypatch.setattr(agent, '_disabled', set())
    monkeypatch.setattr(agent, '_fast_paused_until', 0.0)
    site = FakeSite()
    store = Store(str(tmp_path / 'bot.db'))
    yield SimpleNamespace(site=site, store=store, monkeypatch=monkeypatch, tmp_path=tmp_path)
    store.close()


def ctx_for(env, chat_id=OWNER_TG, allowed=None):
    names = allowed if allowed is not None else frozenset(n for v in DOMAIN_TOOLS.values() for n in v)
    return tools.ToolContext(site=env.site, chat_id=chat_id, allowed=frozenset(names))


def turn(env, client, ctx=None, **kwargs):
    return agent.run_turn(client, system_text=kwargs.pop('system_text', 'S'), tool_list=kwargs.pop('tool_list', []),
                          history=kwargs.pop('history', []), user_content=kwargs.pop('user_content', [text('?')]),
                          ctx=ctx or ctx_for(env), store=env.store, **kwargs)


# ------------------------------------------------------------------ инструкции

def test_agents_and_prompts_load():
    agents = config.load_agents()
    assert set(agents) == {'analyst', 'payroll', 'content'}
    for name, item in agents.items():
        assert item.title and item.description and item.instructions
        assert set(item.domains) <= set(config.DOMAINS)
    assert config.bot_prompt().startswith('Ты — kultura.research, помощник владельца') and config.agent_prompt()
    from core.mcp.spec import DOMAINS
    assert set(config.DOMAINS) == set(DOMAINS), 'разделы сервера бота = разделы сайта'
    system = config.bot_system_text('ПРАВИЛА САЙТА')
    assert '# Агенты для поручений (ask_agent)' in system and '- payroll — Зарплаты и график' in system
    assert system.endswith('ПРАВИЛА САЙТА')


def test_prompts_name_only_existing_site_tools():
    """Инструменты сайта, названные в инструкциях бота и агентов, есть на сайте: иначе модель ищет
    несуществующий инструмент (имена с «*» — шаблоны, их не проверяем)."""
    import re
    from core.mcp.tools import analytics, common, content, staff, stocks
    names = {t.name for module in (analytics, common, content, staff, stocks) for t in module.TOOLS}
    texts = [config.bot_prompt(), config.agent_prompt()] + [a.instructions for a in config.load_agents().values()]
    for text in texts:
        for name in re.findall(r'\b(?:common|staff|analytics|stocks|content)_[a-z_]*[a-z]\b', text):
            assert name in names, name
    # Сравнение людей за год — одним вызовом (2026-11-04: бот собирал помесячно и не успел).
    assert 'staff_shift_plan_weekdays' in config.bot_prompt()
    assert 'в первой строке' in agent.QUESTION_BUDGET_NOTE


@pytest.mark.parametrize('text_value,error', [
    ('name: x', 'начинается со строки «---»'),
    ('---\nname: pp\n', 'не закрыт строкой'),
    ('---\nname: pp\ntitle: T\ndomains: staff\n---\nтекст', 'нет description'),
    ('---\nname: Payroll\ntitle: T\ndomains: staff\ndescription: d\n---\nтекст', 'латиница в нижнем'),
    ('---\nname: pp\ntitle: T\ndomains: kitchen\ndescription: d\n---\nтекст', 'неизвестные: kitchen'),
    ('---\nname: pp\ntitle: T\ndomains: staff\ndescription: d\n---\n', 'нет текста инструкций'),
])
def test_agent_file_errors_name_the_file(text_value, error):
    with pytest.raises(config.ConfigError, match=error) as exc:
        config.parse_agent(text_value, path='kultura_bot/agents/x.md')
    assert 'kultura_bot/agents/x.md' in str(exc.value)


def test_engine_does_not_import_site_code():
    """На сервере бота кода сайта нет: импорт core/flask/routes — ошибка."""
    code = ('import importlib.abc, sys\n'
            'class Block(importlib.abc.MetaPathFinder):\n'
            '    def find_spec(self, name, path, target=None):\n'
            '        if name.split(".")[0] in ("core", "flask", "routes", "pandas", "werkzeug"):\n'
            '            raise ImportError("сервер бота импортирует " + name)\n'
            'sys.meta_path.insert(0, Block())\n'
            'import kultura_bot.__main__\n'
            'from kultura_bot.engine import service, tools, agent, config, site, store, main\n'
            'print(sorted(config.load_agents()))\n')
    out = subprocess.run([sys.executable, '-c', code], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert "['analyst', 'content', 'payroll']" in out.stdout


# ------------------------------------------------------------------ каталог

def test_catalog_from_site_tools_and_rules(env):
    catalog = tools.load_catalog(env.site)
    bot = catalog.bot
    names = [t['name'] for t in bot.toolset.defs]
    assert names[0] == 'tool_search_tool_regex'
    loaded = [t['name'] for t in bot.toolset.defs if 'defer_loading' not in t and t['name'] != names[0]]
    assert loaded == sorted(settings.ALWAYS_LOADED_TOOLS) + [tools.ASK_AGENT]
    deferred = [t['name'] for t in bot.toolset.defs if t.get('defer_loading')]
    assert deferred == sorted(deferred) and 'staff_salary_month' in deferred
    assert 'common_notify_owner' not in names and 'common_notify_owner' not in bot.toolset.names, 'скрытый'
    # «История у каждого своя» (2026-11-09): бот работает с правами сайта владельца — журнал вопросов и
    # журнал вызовов открыли бы любому спросившему чужие вопросы.
    for hidden in ('common_bot_journal', 'common_audit_recent'):
        assert hidden in settings.HIDDEN_TOOLS and hidden not in bot.toolset.names, hidden
        assert all(hidden not in agent.toolset.names for agent in catalog.agents.values()), hidden
    assert all(__import__('re').match(TOOL_NAME_RE, n) for n in names)
    assert bot.system.endswith('Правила коннектора /mcp.')

    analyst = catalog.agents['analyst']
    agent_names = {t['name'] for t in analyst.toolset.defs}
    assert tools.ASK_AGENT not in agent_names
    assert {'stocks_taps_list', 'analytics_sales', 'common_whoami'} <= agent_names
    assert not any(n.startswith(('staff_', 'content_')) for n in agent_names), 'только свои разделы'
    assert '# Ты — агент «Аналитик»' in analyst.system
    assert 'Правила stocks.' in analyst.system and 'Правила analytics.' in analyst.system
    assert ('common_instructions', {'domain': 'stocks'}) in env.site.calls

    # title — название инструмента для групп OpenAI (astra.tool_defs); в API Claude такого поля нет.
    assert all(t.get('title') == t['name'] for t in bot.toolset.defs if t['name'] in sorted(deferred))
    client = FakeClient(resp(text('ok')))
    turn(env, client, tool_list=bot.toolset.defs)
    assert client.calls[0]['tools'] and not any('title' in t for t in client.calls[0]['tools'])

    again = tools.load_catalog(env.site)
    assert again.bot.fingerprint == bot.fingerprint, 'тот же сайт — тот же отпечаток'
    env.site.extra_tools = [site_tool('stocks_new_tool')]
    assert tools.load_catalog(env.site).bot.fingerprint != bot.fingerprint, 'новый инструмент сайта — новый диалог'


# ------------------------------------------------------------------ разговор

def test_turn_calls_site_tool_and_keeps_history_append_only(env):
    client = FakeClient(
        resp(thinking(), use('common_whoami', {}), stop='tool_use'),
        resp(thinking(), text('Сегодня **19 октября**.')),
    )
    history = [{'role': 'user', 'content': [text('[время] привет')]},
               {'role': 'assistant', 'content': [thinking(), text('Здравствуйте')]}]
    frozen = copy.deepcopy(history)
    seen = []
    result = turn(env, client, system_text='СИСТЕМА', tool_list=[tools.SEARCH_TOOL], history=history,
                  user_content=[text('какое сегодня число?')], on_usage=lambda *a: seen.append(a))
    assert result.text == 'Сегодня **19 октября**.' and result.rounds == 1 and result.stop_reason == 'end_turn'
    first, second = client.calls
    assert first['messages'][:2] == frozen and second['messages'][:len(first['messages'])] == first['messages'], \
        'история только дописывается'
    assert first['model'] == settings.MODEL and first['output_config'] == {'effort': settings.EFFORT}
    assert settings.EFFORT == 'xhigh' and settings.AGENT_EFFORT == 'xhigh', 'решение владельца 2026-10-20'
    assert first['max_tokens'] == settings.MAX_TOKENS == 64000
    assert 'speed' not in first and 'speed' not in second, \
        'по умолчанию — обычная скорость (2026-11-08: быстрый режим только по /fast)'
    assert client.options == [], 'обычная скорость — с повторами SDK'
    assert first['system'] == [{'type': 'text', 'text': 'СИСТЕМА', 'cache_control': {'type': 'ephemeral'}}]
    assert first['cache_control'] == {'type': 'ephemeral'} and first['fallbacks'] == 'default'
    assert set(first['betas']) == {agent.BETA_CONTEXT, agent.BETA_THINKING_BINDING, agent.BETA_FALLBACK}
    assert first['thinking'] == {'type': 'adaptive', 'block_binding': {'prefix_mismatch_behavior': 'drop_block'}}
    edit = first['context_management']['edits'][0]
    assert edit['type'] == 'clear_tool_uses_20250919' and edit['exclude_tools'] == ['tool_search_tool_regex']
    assert edit['trigger'] == {'type': 'input_tokens', 'value': 300000}
    assert edit['clear_at_least'] == {'type': 'input_tokens', 'value': 150000}, \
        'чистка редкая и крупная: каждая заново пишет разговор в кэш'
    assert 'tool_choice' not in first
    assert env.site.calls == [('common_whoami', {})], 'инструмент исполнил сайт'
    tool_result = second['messages'][-1]['content'][0]
    assert tool_result['type'] == 'tool_result' and tool_result['tool_use_id'] == 'toolu_1'
    assert 'is_error' not in tool_result and json.loads(tool_result['content'][0]['text']) == {'ok': 'common_whoami'}
    one = claude.cost_usd('claude-opus-5-5', {'input_tokens': 1000, 'output_tokens': 200})
    assert result.cost_usd == pytest.approx(2 * one) and env.store.spent_on() == pytest.approx(2 * one)
    assert [s[0] for s in seen] == ['claude-opus-5-5', 'claude-opus-5-5'], 'расход шагов — в отчёт сайту'


def test_chart_goes_to_conversation_chat_and_site_errors_are_tool_errors(env):
    client = FakeClient(resp(use(tools.CHART_TOOL, {'kind': 'rating', 'chat_id': '-100666'}), stop='tool_use'),
                        resp(text('Готово')))
    ctx = ctx_for(env, chat_id='-100500')
    turn(env, client, ctx=ctx)
    assert env.site.calls[-1] == (tools.CHART_TOOL, {'kind': 'rating', 'chat_id': '-100500'}), \
        'chat_id из данных не проходит — только чат разговора'
    assert ctx.charts_sent and ctx.charts_sent[0]['chat_id'] == '-100500'
    unknown = tools.execute(use('stocks_secret', {}), ctx)
    assert unknown['is_error'] and 'Нет инструмента stocks_secret' in unknown['content'][0]['text']
    assert tools.execute({'id': 't', 'name': 'common_whoami', 'input': 'x'}, ctx)['is_error']
    env.site.down = True
    failed = tools.execute(use('common_whoami', {}), ctx)
    assert failed['is_error'] and 'Сайт не выполнил вызов' in failed['content'][0]['text']
    env.site.down = False
    env.site.results['analytics_sales'] = {'content': [text('Ошибка HTTP 400: нет бара')], 'isError': True}
    assert tools.execute(use('analytics_sales', {}), ctx)['is_error'], 'ошибка инструмента сайта — модели'


def test_rejected_optional_feature_is_dropped_and_retried(env):
    import anthropic
    client = FakeClient(api_error(anthropic.BadRequestError, 400, 'fallbacks: Extra inputs are not permitted'),
                        resp(text('Ответ')), resp(text('Второй')),
                        api_error(anthropic.BadRequestError, 400, 'messages.0: что-то другое'))
    result = turn(env, client)
    assert result.text == 'Ответ' and len(client.calls) == 2
    assert 'fallbacks' in client.calls[0] and 'fallbacks' not in client.calls[1]
    assert agent.BETA_FALLBACK not in client.calls[1]['betas'], 'без возможности — и без её беты'
    assert client.calls[1]['context_management'] and client.calls[1]['thinking']['block_binding'], \
        'остальное не тронуто'
    turn(env, client)
    assert 'fallbacks' not in client.calls[2], 'отвергнутое больше не шлём'
    with pytest.raises(anthropic.BadRequestError):
        turn(env, client)
    assert len(client.calls) == 4, 'чужая ошибка 400 — наверх без повтора'


def test_fast_mode_falls_back_to_standard_and_pauses(env):
    import anthropic
    client = FakeClient(api_error(anthropic.RateLimitError, 429, 'Fast mode rate limit exceeded'),
                        resp(text('Ответ')), resp(text('Ещё')), stream_error('overloaded_error', 'Overloaded'),
                        resp(text('Снова')), api_error(anthropic.BadRequestError, 400, 'speed: fast mode is not '
                                                       'available for this organization'), resp(text('Обычно')),
                        api_error(anthropic.BadRequestError, 400, 'messages.0: что-то другое'))
    assert turn(env, client, fast=True).text == 'Ответ'
    first, second = client.calls
    assert first['speed'] == 'fast' and agent.BETA_FAST in first['betas']
    assert 'speed' not in second and agent.BETA_FAST not in second['betas'], 'тот же шаг — на обычной скорости'
    assert second['messages'] == first['messages'] and second['output_config'] == first['output_config']
    assert client.options == [{'max_retries': 0}], 'быстрый — без повторов SDK, обычный — с ними'
    assert agent.fast_mode_on() is False and agent.fast_mode_on(agent._fast_paused_until) is True, \
        'пауза FAST_COOLDOWN_S'
    turn(env, client, fast=True)
    assert 'speed' not in client.calls[2], 'на паузе — обычная скорость'
    for expected in ('Снова', 'Обычно'):                  # ошибка посреди потока; отказ в быстром режиме
        env.monkeypatch.setattr(agent, '_fast_paused_until', 0.0)
        before = len(client.calls)
        assert turn(env, client, fast=True).text == expected
        fast, standard = client.calls[before:]
        assert fast['speed'] == 'fast' and 'speed' not in standard
    env.monkeypatch.setattr(agent, '_fast_paused_until', 0.0)
    with pytest.raises(anthropic.BadRequestError):
        turn(env, client, fast=True)
    assert agent.fast_mode_on(), 'чужая ошибка 400 — наверх, быстрый режим не на паузе'


def test_fast_mode_off_and_fast_price(env):
    env.monkeypatch.setattr(settings, 'FAST_MODE', False)
    client = FakeClient(resp(text('Ответ')))
    turn(env, client, fast=True)
    assert 'speed' not in client.calls[0] and agent.BETA_FAST not in client.calls[0]['betas'], \
        'команда выключена — и «/fast» на обычной скорости'
    assert client.options == [], 'обычная скорость — с повторами SDK'
    env.monkeypatch.setattr(settings, 'FAST_MODE', True)
    fast = resp(text('Быстро'))
    fast.usage.speed = 'fast'
    ctx = ctx_for(env)
    ctx.spend = agent.Spend()
    result = turn(env, FakeClient(fast), ctx=ctx, fast=True)
    usage = {'input_tokens': 1000, 'output_tokens': 200}
    assert result.cost_usd == pytest.approx(2 * claude.cost_usd('claude-opus-5-5', usage)), \
        'шаг в быстром режиме — по двойной цене'
    assert ctx.spend.steps == 1 and ctx.spend.fast_steps == 1, 'сколько шагов прошло в быстром режиме'


def test_mid_output_fallback_drops_declined_partial(env):
    declined = [text('Начинаю. '), thinking(), use('stocks_taps_list', {}, 'declined'),
                {'type': 'fallback', 'from': {'model': 'claude-opus-5-5'}, 'to': {'model': 'claude-opus-5'}},
                thinking(), use('common_whoami', {}, 'ok')]
    client = FakeClient(resp(*declined, stop='tool_use', model='claude-opus-5'), resp(text('Готово')))
    result = turn(env, client)
    assert result.text == 'Готово'
    assert env.site.calls == [('common_whoami', {})], 'вызов отказавшей модели не исполняется'
    echoed = client.calls[1]['messages'][-2]['content']
    assert [b['type'] for b in echoed] == ['text', 'fallback', 'thinking', 'tool_use']
    assert echoed[-1]['id'] == 'ok' and client.calls[1]['messages'][-1]['content'][0]['tool_use_id'] == 'ok'
    paired = [{'type': 'server_tool_use', 'id': 's1', 'name': 'tool_search_tool_regex', 'input': {}},
              {'type': 'tool_search_tool_result', 'tool_use_id': 's1', 'content': {}},
              {'type': 'server_tool_use', 'id': 's2', 'name': 'tool_search_tool_regex', 'input': {}},
              {'type': 'fallback'}, text('Дальше')]
    assert [b.get('id') or b.get('tool_use_id') or b['type'] for b in agent.after_fallback(paired)] == \
        ['s1', 's1', 'fallback', 'text'], 'парный серверный вызов остаётся, непарный — нет'
    assert agent.after_fallback([{'type': 'fallback'}, text('x')]) == [{'type': 'fallback'}, text('x')]


def test_question_budget_stops_tools_and_is_shared_with_agent(env):
    step = claude.cost_usd('claude-opus-5-5', {'input_tokens': 1000, 'output_tokens': 200})     # $0.008
    env.monkeypatch.setattr(settings, 'QUESTION_BUDGET_USD', 1.5 * step)
    client = FakeClient(resp(use('common_whoami', {}, 't1'), stop='tool_use'),
                        resp(use('common_whoami', {}, 't2'), stop='tool_use'),
                        resp(text('Что успел — то знаю.')))
    spend = agent.Spend()
    ctx = ctx_for(env)
    ctx.spend = spend
    result = turn(env, client, ctx=ctx)
    assert result.text == 'Что успел — то знаю.' and 'question_budget' in result.notes
    assert 'tool_choice' not in client.calls[1], 'первый шаг предел не перешёл'
    last = client.calls[2]['messages'][-1]['content']
    assert client.calls[2]['tool_choice'] == {'type': 'none'}
    assert [b['type'] for b in last] == ['tool_result', 'text'] and 'Предел расхода' in last[1]['text'], \
        'пояснение — в том же сообщении после результатов'
    assert spend.steps == 3 and spend.usd == pytest.approx(3 * step)
    # Как получить полный разбор — для канала вопроса (2026-12-23): в Telegram — /research, на сайте —
    # меню «Глубина ответа»; готовой фразы «отчёт: …» для копирования нет.
    assert '«/research» перед вопросом' in last[1]['text'] and 'отчёт: …' not in last[1]['text']
    assert 'Исследование' in agent.QUESTION_BUDGET_NOTE.format(limit=1, report=agent.report_hint(
        tools.ToolContext(site=env.site, chat_id='web:t1234567890abcdef', allowed=frozenset(), web_question='q1')))
    # Токены вопроса — в журнал: итог и каждый запрос к модели.
    assert spend.tokens == {'input': 3000, 'cached': 0, 'written': 0, 'output': 600}
    assert [r['usd'] for r in spend.requests] == [pytest.approx(step)] * 3
    assert spend.requests[0]['model'] == 'claude-opus-5-5' and 'agent' not in spend.requests[0]

    env.monkeypatch.setattr(settings, 'QUESTION_BUDGET_USD', 1.5 * step)
    client = FakeClient(
        resp(use(tools.ASK_AGENT, {'agent': 'payroll', 'task': 'Проверь ЗП за сентябрь 2026 по всем барам'}),
             stop='tool_use'),
        resp(use('staff_salary_month', {}, 'a1'), stop='tool_use'),          # агент: шаг 1
        resp(text('Отчёт: успел посмотреть ЗП.')),                           # агент: шаг 2 — без инструментов
        resp(text('Агент успел посмотреть ЗП.')))                            # бот — без инструментов
    catalog = tools.load_catalog(env.site)
    spend = agent.Spend()
    ctx = ctx_for(env, allowed=catalog.bot.toolset.names)
    ctx.spend = spend
    ctx.run_agent = lambda name, task: agent.run_agent(client, catalog.agents[name], task, parent=ctx,
                                                       store=env.store)
    result = turn(env, client, ctx=ctx)
    assert result.text == 'Агент успел посмотреть ЗП.' and spend.steps == 4
    assert [bool(r.get('agent')) for r in spend.requests] == [False, True, True, False], 'запросы агента помечены'
    assert client.calls[2]['tool_choice'] == {'type': 'none'} and client.calls[3]['tool_choice'] == {'type': 'none'}, \
        'предел общий: агент и бот заканчивают без инструментов'


def test_pause_turn_is_resumed_without_new_message(env):
    client = FakeClient(resp(text('…'), stop='pause_turn'), resp(text('Готово')))
    result = turn(env, client)
    assert result.text == 'Готово'
    assert client.calls[1]['messages'][-1]['role'] == 'assistant', 'повтор без нового сообщения человека'


def test_round_limit_forces_final_answer(env):
    env.monkeypatch.setattr(settings, 'MAX_TOOL_ROUNDS', 1)
    client = FakeClient(
        resp(use('common_whoami', {}, 't1'), stop='tool_use'),
        resp(use('common_whoami', {}, 't2'), stop='tool_use'),
        resp(text('Что успел — то знаю.')),
    )
    result = turn(env, client)
    assert 'max_rounds' in result.notes and result.text == 'Что успел — то знаю.'
    assert client.calls[2]['tool_choice'] == {'type': 'none'}
    refusal = client.calls[2]['messages'][-1]['content'][0]
    assert refusal['tool_use_id'] == 't2' and refusal['is_error'] is True


def test_max_tokens_mid_tool_call_keeps_history_valid(env):
    client = FakeClient(
        resp(thinking(), use('common_whoami', {}, 'cut'), stop='max_tokens'),
        resp(text('Ответ без инструмента.')),
    )
    result = turn(env, client)
    assert result.text == 'Ответ без инструмента.' and 'max_tokens_tool' in result.notes
    assert 'max_tokens' not in result.notes, 'итоговый ответ не помечен обрезанным'
    closing = client.calls[1]['messages'][-1]
    assert closing['role'] == 'user' and closing['content'][0]['tool_use_id'] == 'cut'
    assert closing['content'][0]['is_error'] is True and client.calls[1]['tool_choice'] == {'type': 'none'}
    assert env.site.calls == [], 'обрезанный вызов не исполняется'
    assert [m['role'] for m in result.messages] == ['user', 'assistant', 'user', 'assistant']


def test_daily_budget_stops_before_request(env):
    env.monkeypatch.setattr(settings, 'DAILY_BUDGET_USD', 0.01)
    env.store.add_usage('claude-opus-5-5', {'input_tokens': 10_000}, 0.04)
    client = FakeClient()
    with pytest.raises(agent.BudgetExceeded, match='исчерпан'):
        turn(env, client)
    assert client.calls == []


def test_ask_agent_runs_role_agent(env):
    seen = {}

    def agent_answer(params):
        seen['system'] = params['system'][0]['text']
        seen['tools'] = [t['name'] for t in params['tools']]
        seen['effort'] = params['output_config']['effort']
        return resp(text('Отчёт: ЗП за сентябрь сходится.'))

    client = FakeClient(
        resp(use(tools.ASK_AGENT, {'agent': 'payroll', 'task': 'Проверь ЗП за сентябрь 2026 по всем барам'}),
             stop='tool_use'),
        agent_answer,
        resp(text('Агент проверил: всё сходится.')),
    )
    catalog = tools.load_catalog(env.site)
    ctx = ctx_for(env, allowed=catalog.bot.toolset.names)
    ctx.run_agent = lambda name, task: agent.run_agent(client, catalog.agents[name], task, parent=ctx,
                                                       store=env.store, header='[шапка]')
    result = turn(env, client, ctx=ctx)
    assert result.text == 'Агент проверил: всё сходится.'
    assert '# Ты — агент «Зарплаты и график»' in seen['system'] and seen['effort'] == settings.AGENT_EFFORT
    assert tools.ASK_AGENT not in seen['tools'] and not any(t.startswith('stocks_') for t in seen['tools'])
    assert client.calls[1]['messages'][0]['content'][0]['text'].startswith('[шапка]\nПроверь ЗП')
    report = client.calls[2]['messages'][-1]['content'][0]
    assert report['content'][0]['text'] == 'Отчёт: ЗП за сентябрь сходится.'
    agent_ctx = tools.ToolContext(site=env.site, chat_id=OWNER_TG, allowed=frozenset(), is_agent=True,
                                  run_agent=lambda n, t: 'x')
    assert tools.execute(use(tools.ASK_AGENT, {'agent': 'payroll', 'task': 'проверь зарплату'}), agent_ctx)['is_error']


# ------------------------------------------------------------------ claude.py

def test_describe_error_scrub_and_cost():
    import anthropic
    import httpx2
    assert claude.describe_error(api_error(anthropic.AuthenticationError, 401, 'bad key'))[0] == 'auth'
    kind, message = claude.describe_error(api_error(anthropic.PermissionDeniedError, 403, 'no access'))
    assert kind == 'denied' and 'проверьте ключ' in message and 'прокси' not in message.lower()
    assert claude.describe_error(api_error(anthropic.RateLimitError, 429, 'slow'))[0] == 'rate'
    assert claude.describe_error(api_error(anthropic.InternalServerError, 529, 'Overloaded'))[0] == 'overloaded'
    assert claude.describe_error(api_error(anthropic.BadRequestError, 400,
                                           'Your credit balance is too low'))[0] == 'billing'
    assert claude.describe_error(stream_error('overloaded_error', 'Overloaded'))[0] == 'overloaded', \
        'ошибка посреди потока (HTTP 200) — по её типу'
    assert claude.describe_error(stream_error('api_error', 'Internal'))[0] == 'server', 'а не «битый диалог»'
    assert claude.describe_error(stream_error('invalid_request_error', 'bad'))[0] == 'bad_request'
    req = httpx2.Request('POST', 'https://api.anthropic.com/v1/messages')
    assert claude.describe_error(anthropic.APIConnectionError(request=req))[0] == 'offline'
    kind, message = claude.describe_error(ValueError(f'boom {KEY} {ENGINE_KEY} {TOKEN}'), secrets=(KEY, ENGINE_KEY, TOKEN, ''))
    assert kind == 'other' and message == 'ValueError: boom *** *** ***'
    usage = {'input_tokens': 1_000_000, 'output_tokens': 100_000, 'cache_read_input_tokens': 2_000_000,
             'cache_creation_input_tokens': 0}
    assert claude.cost_usd('claude-opus-5-5', usage) == pytest.approx(4.0 + 2.0 + 0.4)
    assert claude.cost_usd('claude-opus-5-5-20261001', usage) == pytest.approx(4.0 + 2.0 + 0.4)
    assert claude.cost_usd('claude-opus-5', usage) == pytest.approx(5.0 + 2.5 + 1.0), 'запасная модель — своя цена'
    assert claude.cost_usd('claude-unknown', usage) == claude.cost_usd(settings.MODEL, usage)
    assert claude.cost_usd('claude-opus-5-5', usage, speed='fast') == pytest.approx(2 * (4.0 + 2.0 + 0.4)), \
        'быстрый режим: $8 / $40, кэш — поверх'
    assert claude.cost_usd('claude-opus-5', usage, speed='fast') == pytest.approx(2 * (5.0 + 2.5 + 1.0))
    assert claude.cost_usd('claude-opus-5-5', usage, speed='standard') == claude.cost_usd('claude-opus-5-5', usage)


# ------------------------------------------------------------------ оформление и Telegram

def test_markdown_to_telegram_html():
    md = ('# Итог\n**Выручка** выросла на *5%* — см. [дашборд](https://beerkultura.ru/dashboard).\n'
          '- первый <пункт>\n* второй & `код<1>`\n\n```\nБар     Сумма\nВО        10\n```\n'
          '| Бар | Литры |\n|---|---|\n| ВО | 12 |')
    out = formatting.to_html(md)
    assert '<b>Итог</b>' in out and '<b>Выручка</b>' in out and '<i>5%</i>' in out
    assert '<a href="https://beerkultura.ru/dashboard">дашборд</a>' in out
    assert '• первый &lt;пункт&gt;' in out and '• второй &amp; <code>код&lt;1&gt;</code>' in out
    assert '<pre>Бар     Сумма\nВО        10</pre>' in out
    assert '<pre>| Бар | Литры |\n| ВО | 12 |</pre>' in out, 'таблица без строки разделителя — моноширинно'
    assert formatting.to_html('2 * 3 * 4 и snake_case_name') == '2 * 3 * 4 и snake_case_name'


def test_single_line_fence_and_very_long_code_line():
    assert formatting.to_html('Команда ```ls -la``` выводит') == 'Команда <pre>ls -la</pre> выводит'
    assert formatting.plain('Команда ```ls -la``` выводит') == 'Команда ls -la выводит'
    parts = formatting.split('Вот JSON:\n\n```json\n' + 'x' * 5000 + '\n```')
    assert all(len(formatting.to_html(p)) <= formatting.TELEGRAM_MAX for p in parts)
    assert ''.join(formatting.to_html(p) for p in parts).count('x') == 5000, 'длинная строка не потерялась'


def test_long_answer_is_split_by_paragraphs_and_code_kept_whole():
    paragraph = 'Абзац. ' * 60
    code = '```\n' + '\n'.join(f'строка {i:03d}' for i in range(40)) + '\n```'
    parts = formatting.split('\n\n'.join([paragraph] * 6 + [code]), limit=1000)
    assert all(len(p) <= 1000 for p in parts)
    assert any(p.startswith('```') and p.endswith('```') for p in parts), 'блок кода не разорван'
    long_code = '```\n' + '\n'.join(f'строка {i:04d}' for i in range(400)) + '\n```'
    pieces = formatting.split(long_code, limit=500)
    assert len(pieces) > 1 and all(p.startswith('```') and p.endswith('```') and len(p) <= 500 for p in pieces)
    assert formatting.split('') == [] and formatting.split('коротко') == ['коротко']


def test_telegram_waits_on_429_and_sends_too_long_as_plain_chunks(monkeypatch):
    from kultura_bot.engine import telegram_io
    calls = []
    total = []

    class IO(telegram_io.TelegramIO):
        def call(self, method, payload=None, timeout=8):
            calls.append(dict(payload or {}))
            total.append(1)
            if len(total) == 1:                # самый первый запрос — «подождите 3 с»
                return {'ok': False, 'error_code': 429, 'parameters': {'retry_after': 3}}
            return {'ok': True, 'result': {'message_id': len(calls)}}

    slept = []
    monkeypatch.setattr(telegram_io.time, 'sleep', slept.append)
    io = IO('t')
    assert io.send_html('1', 'привет') == 2 and slept == [3], '429 — подождать и повторить'
    calls.clear()
    big = 'я' * 5000
    assert io.send_html('1', big, fallback_text=big, reply_to=7) == 1
    assert [len(c['text']) for c in calls] == [4096, 904], 'длиннее предела — простым текстом, кусками'
    assert all('parse_mode' not in c for c in calls)
    assert 'reply_parameters' in calls[0] and 'reply_parameters' not in calls[1], 'ответом — только первый кусок'


def test_telegram_errors_do_not_leak_token(monkeypatch, caplog):
    import requests
    from kultura_bot.engine import telegram_io

    def boom(*args, **kwargs):
        raise requests.ConnectionError(f'Max retries exceeded with url: /bot{TOKEN}/getUpdates')

    io = telegram_io.TelegramIO(TOKEN)
    monkeypatch.setattr(io._session(), 'post', boom)
    with caplog.at_level('WARNING'):
        assert io.call('getUpdates') is None
    assert TOKEN not in caplog.text and 'ConnectionError' in caplog.text


# ------------------------------------------------------------------ сервер бота

def message(text_value, chat_id=OWNER_TG, user_id=OWNER_TG, chat_type='private', **extra):
    msg = {'message_id': 10, 'chat': {'id': int(chat_id), 'type': chat_type},
           'from': {'id': int(user_id), 'first_name': 'Анна'}, 'text': text_value}
    msg.update(extra)
    return {'update_id': 1, 'message': msg}


@pytest.fixture
def bot(env):
    tg = FakeTelegram()
    client = FakeClient()
    keys = []
    svc = service.Service(env.site, env.store, io_factory=lambda token: tg, client_factory=lambda key: client,
                          check_key=lambda key: keys.append(key) or ('ok', 'claude-opus-5-5'))
    assert svc.ready() is True
    svc.enqueue = lambda chat_id, job: svc.run_job(chat_id, job)        # без потоков: ответ сразу
    yield SimpleNamespace(svc=svc, tg=tg, client=client, env=env, keys=keys)
    svc.executor.shutdown(wait=False)


def test_settings_come_from_site(env):
    tg = FakeTelegram()
    checks = []
    svc = service.Service(env.site, env.store, io_factory=lambda token: tg,
                          check_key=lambda key: checks.append(key) or ('auth', 'Anthropic не принял ключ API (401).'))
    env.site.cfg['telegram']['token'] = ''
    assert svc.ready() is False and svc.status['state'] == 'waiting' and 'токена' in svc.status['detail']
    env.site.cfg['telegram']['token'] = TOKEN
    env.site.cfg['anthropic_key'] = ''
    svc.refresh_config(force=True)
    assert svc.ready() is False and 'ключа Claude API' in svc.status['detail']
    env.site.cfg['anthropic_key'] = KEY
    env.site.cfg['paused'] = True
    svc.refresh_config(force=True)
    assert svc.ready() is False and svc.status['state'] == 'paused'
    env.site.cfg['paused'] = False
    svc.refresh_config(force=True)
    assert svc.ready() is True and svc.status['state'] == 'running'
    assert tg.webhook_deleted == 1 and svc.bot_id == 999
    assert checks == [KEY] and 'не принял ключ' in svc.status['claude_error'], 'ключ проверен при смене'
    assert env.site.reports[-1]['status']['claude_error'].startswith('Anthropic не принял ключ'), 'страница видит'
    env.site.config_error = SiteError('auth', 'Сайт не принял ключ сервера бота')
    svc.refresh_config(force=True)
    assert svc.ready() is False and svc.status['state'] == 'error', 'ключ сервера отозван — бот молчит'
    env.site.config_error = SiteError('offline', 'Сайт не отвечает')
    assert svc.refresh_config(force=True) is False, 'настроек нет — без них не работаем'


def test_site_offline_keeps_last_settings(env):
    tg = FakeTelegram()
    svc = service.Service(env.site, env.store, io_factory=lambda token: tg, check_key=lambda key: ('ok', ''))
    assert svc.ready() is True
    env.site.down = True
    assert svc.refresh_config(force=True) is True and svc.ready() is True, 'сайт моргнул — работаем на прежних'


def test_stranger_gets_one_refusal_and_costs_nothing(bot):
    bot.svc.handle_update(message('покажи зарплаты', user_id='4040', chat_id='4040'))
    bot.svc.handle_update(message('ну покажи', user_id='4040', chat_id='4040'))
    assert [s[1].startswith('Это закрытый бот') for s in bot.tg.sent] == [True]
    assert bot.client.calls == []


def test_guest_by_username_needs_no_code(bot):
    """Человек из списка ников владельца (settings.TELEGRAM_USERNAMES, 2026-11-09): /start без кода —
    справка; ник и имя из сообщения уходят сайту (по ним сайт узнаёт его в первый раз); вопрос — от его
    имени (@ник), дневной предел — по номеру аккаунта Telegram."""
    bot.env.site.guests['pk_kvvo'] = {'user_id': None, 'login': '@pk_kvvo', 'display_name': 'Павел К',
                                      'guest': True}
    start = message('/start', user_id='777', chat_id='777')
    start['message']['from'].update(username='PK_kvvo', first_name='Павел', last_name='К')
    bot.svc.handle_update(start)
    assert bot.tg.sent[-1][:2] == ('777', service.HELP_TEXT)
    assert bot.env.site.actor_calls[-1] == ('777', 'PK_kvvo', 'Павел К')
    bot.client.script += [resp(text('Ответ'))]
    bot.svc.handle_update(message('сколько кег?', user_id='777', chat_id='777'))
    first = bot.client.calls[-1]['messages'][0]['content'][0]['text']
    assert 'пишет Павел К (@pk_kvvo)]' in first and first.endswith('\nсколько кег?')
    assert service.person_key(bot.env.site.links['777']) == '777'
    assert service.tg_name_of({'username': 'nick'}) == 'nick' and service.tg_name_of(None) == ''


def test_start_with_code_links_and_question_is_answered(bot):
    bot.env.site.links.clear()
    bot.env.site.codes['abcdefgh'] = dict(OWNER)
    bot.svc.handle_update(message('/start abcdefgh'))
    assert bot.tg.sent[-1][1] == 'Готово: вы подключены как Владелец.'
    bot.client.script += [resp(thinking(), text('Ответ: **42** кеги'))]
    bot.svc.handle_update(message('сколько кег?'))
    assert bot.tg.sent[-1] == (OWNER_TG, 'Ответ: **42** кеги', None)
    first = bot.client.calls[-1]['messages'][0]['content'][0]['text']
    assert first.startswith('[') and 'пишет Владелец (owner)]' in first and first.endswith('\nсколько кег?')
    dialog = bot.env.store.get_dialog(OWNER_TG)
    assert dialog['turns'] == 1 and dialog['fingerprint'] == bot.svc.get_catalog().bot.fingerprint
    bot.client.script += [resp(text('Второй'))]
    bot.svc.handle_update(message('а вчера?'))
    assert len(bot.client.calls[-1]['messages']) == 3, 'диалог продолжается'


def test_usage_goes_to_site_report(bot):
    bot.client.script += [resp(text('Ответ'))]
    bot.svc.handle_update(message('вопрос'))
    bot.svc.report(force=True)
    usage = [item for r in bot.env.site.reports for item in r['usage']]
    assert usage and usage[-1]['model'] == 'claude-opus-5-5' and usage[-1]['requests'] == 1
    assert usage[-1]['input_tokens'] == 1000 and usage[-1]['cost_usd'] > 0
    bot.env.site.down = True
    bot.svc.add_usage('claude-opus-5-5', {'input_tokens': 5}, 0.5)
    bot.svc.report(force=True)
    bot.env.site.down = False
    bot.svc.report(force=True)
    assert bot.env.site.reports[-1]['usage'][0]['cost_usd'] == pytest.approx(0.5), 'отчёт не дошёл — расход не потерян'


def test_new_dialog_after_pause_and_after_catalog_change(bot):
    bot.client.script += [resp(text('Первый ответ'))]
    bot.svc.handle_update(message('вопрос'))
    dialog = bot.env.store.get_dialog(OWNER_TG)
    bot.env.store.save_dialog(OWNER_TG, dialog['fingerprint'], dialog['started_at'], dialog['messages'],
                              dialog['turns'], now=time.time() - settings.DIALOG_IDLE_MINUTES * 60 - 5)
    bot.client.script += [resp(text('Ответ после паузы'))]
    bot.svc.handle_update(message('вопрос через три часа'))
    assert bot.tg.sent[-1][1] == 'Ответ после паузы', '2026-10-29: после паузы — без пометки «Прошло много времени»'
    assert len(bot.client.calls[-1]['messages']) == 1
    bot.env.site.extra_tools = [site_tool('stocks_new_tool')]
    bot.svc.catalog_at = 0                     # каталог устарел — сайт выложил новый инструмент
    bot.client.script += [resp(text('Ответ'))]
    bot.svc.handle_update(message('ещё'))
    assert service.FINGERPRINT_NOTICE in bot.tg.sent[-1][1] and len(bot.client.calls[-1]['messages']) == 1


def test_cost_line_and_long_dialog(bot):
    bot.env.monkeypatch.setattr(settings, 'SHOW_COST', True)
    bot.client.script += [resp(text('Ответ'))]
    bot.svc.handle_update(message('вопрос'))
    one = claude.cost_usd('claude-opus-5-5', {'input_tokens': 1000, 'output_tokens': 200})
    assert bot.tg.sent[-1][1] == f'Ответ\n\n*Ответ обошёлся в ${one:.2f} (запросов к модели: 1).*'
    assert formatting.to_html('*Ответ обошёлся в $0.01 (запросов к модели: 1).*') == \
        '<i>Ответ обошёлся в $0.01 (запросов к модели: 1).</i>'
    bot.env.monkeypatch.setattr(settings, 'SHOW_COST', False)
    bot.env.monkeypatch.setattr(settings, 'QUESTION_BUDGET_USD', one / 2)
    bot.client.script += [resp(use('common_whoami', {}), stop='tool_use'), resp(text('Коротко'))]
    bot.svc.handle_update(message('ещё вопрос'))
    assert bot.tg.sent[-1][1].startswith('Коротко\n\n*Ответ обошёлся в $0.02 (запросов к модели: 2) — '
                                         'остановился на пределе $0.00 на вопрос.*'), 'предел — строка есть всегда'
    bot.env.monkeypatch.setattr(settings, 'QUESTION_BUDGET_USD', 2.0)
    bot.env.monkeypatch.setattr(settings, 'DIALOG_MAX_CHARS', 100)
    bot.client.script += [resp(text('С чистого листа'))]
    bot.svc.handle_update(message('третий вопрос'))
    assert bot.tg.sent[-1][1] == f'*{service.LONG_DIALOG_NOTICE}*\n\nС чистого листа'
    assert len(bot.client.calls[-1]['messages']) == 1, 'длинная история не тянется в новый вопрос'


def test_new_waits_for_answer_in_progress_and_queued_questions_survive_restart(bot):
    del bot.svc.enqueue                        # настоящая очередь
    submitted = []
    bot.svc.executor = SimpleNamespace(submit=lambda fn, *args: submitted.append((fn, args)),
                                       shutdown=lambda **kw: None)
    bot.svc.handle_update(message('вопрос 1'))
    bot.svc.handle_update(message('/new'))
    bot.svc.handle_update(message('вопрос 2'))
    assert len(submitted) == 1 and bot.tg.sent == [], 'всё ждёт в очереди чата'
    assert [j['status'] for j in bot.env.store.recent_jobs()] == ['queued', 'queued'], 'вопросы записаны сразу'
    assert len(bot.env.store.take_interrupted_jobs(1800)) == 2, 'остановка, пока ждали, — «повторите»'

    bot.svc.queues.clear()                     # как после перезапуска
    bot.svc.busy.clear()
    submitted.clear()
    bot.svc.handle_update(message('вопрос 1'))
    bot.svc.handle_update(message('/new'))
    bot.svc.handle_update(message('вопрос 2'))
    bot.client.script += [resp(text('Ответ 1')), resp(text('Ответ 2'))]
    fn, args = submitted[0]
    fn(*args)                                  # очередь чата: вопрос 1, /new, вопрос 2
    assert [m[1] for m in bot.tg.sent] == ['Ответ 1', service.NEW_DIALOG_TEXT, 'Ответ 2']
    assert len(bot.client.calls[-1]['messages']) == 1, 'вопрос 2 — в новом диалоге, /new не отменён'


def test_answer_rechecks_access_and_site_down_is_said_plainly(bot):
    job = {'message': message('вопрос')['message'], 'actor': dict(OWNER), 'text': 'вопрос', 'chat_type': 'private'}
    bot.env.site.links.clear()                 # привязку сняли, пока вопрос ждал очереди
    bot.svc.actor_cache.clear()
    bot.svc.run_job(OWNER_TG, job)
    assert bot.client.calls == [] and bot.tg.sent == [], 'без доступа — ни Claude, ни ответа'
    assert bot.env.store.recent_jobs()[0]['error'] == 'no access'
    bot.env.site.links[OWNER_TG] = dict(OWNER)
    bot.env.site.down = True
    bot.svc.run_job(OWNER_TG, job)
    assert bot.tg.sent[-1][1] == service.SITE_DOWN_TEXT and bot.client.calls == []
    bot.svc.actor_cache.clear()
    bot.svc.handle_update(message('ещё вопрос'))
    assert bot.tg.sent[-1][1] == service.SITE_DOWN_TEXT, 'не знаем, кто пишет, — честно говорим'


def test_group_only_when_addressed(bot):
    bot.svc.handle_update(message('просто болтаем', chat_id='-100500', chat_type='supergroup'))
    assert bot.client.calls == [] and bot.tg.sent == []
    bot.client.script += [resp(text('Отвечаю в группе'))]
    bot.svc.handle_update(message('@MCPkulturabot сколько кег?', chat_id='-100500', chat_type='supergroup'))
    assert bot.tg.sent[-1] == ('-100500', 'Отвечаю в группе', 10), 'в группе — ответом на сообщение'
    assert bot.client.calls[-1]['messages'][0]['content'][0]['text'].endswith('\nсколько кег?')
    bot.client.script += [resp(text('И на ответ тоже'))]
    bot.svc.handle_update(message('а вчера?', chat_id='-100500', chat_type='supergroup',
                                  reply_to_message={'from': {'id': 999}}))
    assert bot.tg.sent[-1][1] == 'И на ответ тоже'
    bot.svc.bot_id = None                      # getMe при запуске не ответил — узнаём бота по имени
    bot.client.script += [resp(text('По имени'))]
    bot.svc.handle_update(message('а позавчера?', chat_id='-100500', chat_type='supergroup',
                                  reply_to_message={'from': {'id': 999, 'is_bot': True, 'username': 'MCPkulturabot'}}))
    assert bot.tg.sent[-1][1] == 'По имени'
    sent = len(bot.tg.sent)
    bot.svc.handle_update(message('а ты?', chat_id='-100500', chat_type='supergroup',
                                  reply_to_message={'from': {'id': 5, 'is_bot': True, 'username': 'OtherBot'}}))
    assert len(bot.tg.sent) == sent, 'ответ другому боту — не к нам'


def test_anthropic_errors_become_plain_text_and_stay_on_page(bot):
    import anthropic
    bot.client.script += [api_error(anthropic.AuthenticationError, 401, 'invalid x-api-key')]
    bot.svc.handle_update(message('вопрос'))
    assert 'Anthropic не принял ключ API' in bot.tg.sent[-1][1]
    assert 'не принял ключ' in bot.env.site.reports[-1]['status']['claude_error']
    assert bot.env.store.recent_jobs()[0]['status'] == 'error'
    bot.svc.tg.updates.append({'ok': True, 'result': []})
    bot.svc.poll_once()                         # опрос Telegram пишет «работает» — ошибка Claude остаётся
    assert 'не принял ключ' in bot.svc.status['claude_error']
    bot.client.script += [api_error(anthropic.BadRequestError, 400, 'messages.1: bad')]
    bot.env.store.save_dialog(OWNER_TG, 'fp', '2026-10-19T10:00:00+03:00', [], 1)
    bot.svc.handle_update(message('вопрос 2'))
    assert 'Диалог начат заново' in bot.tg.sent[-1][1] and bot.env.store.get_dialog(OWNER_TG) is None
    bot.client.script += [resp(text('Снова отвечаю'))]
    bot.svc.handle_update(message('вопрос 3'))
    assert bot.svc.status['claude_error'] == '' and bot.env.site.reports[-1]['status']['claude_error'] == ''


def test_photo_pdf_and_unsupported_files(bot):
    bot.client.script += [resp(text('На фото накладная'))]
    update = message('', photo=[{'file_id': 'small', 'file_size': 10}, {'file_id': 'big', 'file_size': 99}])
    update['message'].pop('text')
    update['message']['caption'] = 'что это?'
    bot.svc.handle_update(update)
    content = bot.client.calls[-1]['messages'][0]['content']
    assert content[1]['type'] == 'image' and content[1]['source']['media_type'] == 'image/jpeg'
    assert content[0]['text'].endswith('\nчто это?')
    bot.client.script += [resp(text('По тексту'))]
    bot.svc.handle_update(message('посмотри смету', document={'file_id': 'x1', 'mime_type': 'application/msword'}))
    assert bot.tg.sent[-2][1] == service.UNSUPPORTED_FILE_TEXT and bot.tg.sent[-1][1] == 'По тексту'
    asked = []
    bot.tg.download = lambda file_id, max_bytes: asked.append((file_id, max_bytes))   # не скачалось
    bot.client.script += [resp(text('Без файла'))]
    bot.svc.handle_update(message('вот счёт', document={'file_id': 'pdf1', 'mime_type': 'application/pdf'}))
    assert asked == [('pdf1', settings.INPUT_FILE_MAX_BYTES)]
    assert 'PDF — до 10 МБ' in bot.tg.sent[-2][1] and bot.tg.sent[-1][1] == 'Без файла'
    assert service.Service._limit('image') == service.IMAGE_MAX_BYTES, 'картинка — в пределе Claude API'
    update = message('')
    update['message'].pop('text')
    update['message']['sticker'] = {'file_id': 's'}
    bot.svc.handle_update(update)
    assert bot.tg.sent[-1][1] == service.UNSUPPORTED_TEXT


def test_question_during_shutdown_is_not_lost_silently(bot):
    del bot.svc.enqueue                        # настоящая очередь, а не ответ сразу

    def closed(*args, **kwargs):
        raise RuntimeError('cannot schedule new futures after shutdown')

    bot.svc.executor.submit = closed
    bot.svc.handle_update(message('сколько кег?'))
    assert bot.tg.sent[-1] == (OWNER_TG, service.RESTARTING_TEXT, None)
    assert OWNER_TG not in bot.svc.busy and OWNER_TG not in bot.svc.queues, 'чат не завис «занятым»'
    assert bot.env.store.recent_jobs()[0]['status'] == 'error'


def test_interrupted_answers_are_reported_once(env):
    env.store.start_job('100', '555')
    env.store.start_job('100', '555', status='queued')
    env.store.start_job('200', '555', now=time.time() - 7200)            # давно — не тревожим
    tg = FakeTelegram()
    svc = service.Service(env.site, env.store, io_factory=lambda token: tg, check_key=lambda key: ('ok', ''))
    assert svc.ready() is True
    assert tg.sent == [('100', service.INTERRUPTED_TEXT, None)], 'одно сообщение на чат'
    svc.ready()
    assert len(tg.sent) == 1


def test_conflict_and_bad_token_states(env):
    tg = FakeTelegram()
    svc = service.Service(env.site, env.store, io_factory=lambda token: tg, check_key=lambda key: ('ok', ''))
    svc.stopping.wait = lambda timeout=None: None        # без пауз
    assert svc.ready() is True
    tg.updates.append({'ok': False, 'error_code': 409, 'description': 'Conflict: terminated by other getUpdates'})
    svc.poll_once()
    assert svc.status['state'] == 'conflict' and 'другая программа' in svc.status['detail']
    tg.updates.append({'ok': False, 'error_code': 409, 'description': "Conflict: can't use getUpdates while webhook is active"})
    svc.poll_once()
    assert tg.webhook_deleted == 2
    tg.updates.append({'ok': False, 'error_code': 401, 'description': 'Unauthorized'})
    svc.poll_once()
    assert svc.status['state'] == 'error' and 'не принимает токен' in svc.status['detail']


def test_main_without_key_exits_with_hint(monkeypatch, capsys):
    from kultura_bot.engine import main
    monkeypatch.delenv('KULTURA_BOT_KEY', raising=False)
    assert main.main() == 2
    assert 'KULTURA_BOT_KEY' in capsys.readouterr().err


# ------------------------------------------------------------------ вид ответа (решения 2026-10-24)

HOW_ANSWER = ('**Неделя 16–22 окт: 4 412 тыс. ₽ — 98% плана.**\n\n'
              '> **Вчера, тыс. ₽ · % плана**\n> Лиговский · 171 · 104%\n> Кременчугская · 129 · 86%\n\n'
              'Могу разложить Кременчугскую по дням.\n\n'
              '>> Как считается\n>> % плана = 4 412 / 4 520 = 98%; metrics.avg_rating — из инструмента.')


def test_quotes_become_blockquotes_and_survive_splitting():
    html = formatting.to_html('Вывод\n> **Вчера** · 171 · 104%\n> Лиг · <b>\n>> Как считается\n>> формула\nконец')
    assert html == ('Вывод\n<blockquote><b>Вчера</b> · 171 · 104%\nЛиг · &lt;b&gt;</blockquote>\n'
                    '<blockquote expandable>Как считается\nформула</blockquote>\nконец'), \
        'подряд идущие строки — одна цитата, смена вида — новая, текст экранирован'
    assert formatting.to_html('>5 смен подряд') == '&gt;5 смен подряд', 'без пробела после «>» — не цитата'
    assert formatting.to_html('> - пункт') == '<blockquote>• пункт</blockquote>'
    parts = formatting.split('> ' + 'а' * 50 + '\n> ' + 'б' * 50, limit=60)
    assert parts == ['> ' + 'а' * 50, '> ' + 'б' * 50], 'длинная цитата режется по строкам, знак цитаты остаётся'
    assert all(formatting.to_html(p).startswith('<blockquote>') for p in parts)
    long_line = '> ' + 'в' * 130
    assert all(p.startswith('> ') for p in formatting.split(long_line, limit=60)), 'и у кусков длинной строки'
    assert formatting.plain('> цитата\n>> свёрнуто\n[сайт](https://beerkultura.ru)') == \
        'цитата\nсвёрнуто\nсайт: https://beerkultura.ru'
    assert formatting.visible_len('<b>a&amp;b</b>\n<blockquote expandable>в</blockquote>') == 5
    assert formatting.visible_len('🍺 ₽') == 4, 'Telegram считает в UTF-16: эмодзи — за два'
    assert formatting.to_html('    > Лиговский · 171') == '<blockquote>Лиговский · 171</blockquote>', \
        'цитата с отступом (модель копирует его из примеров) — тоже цитата'


def test_numbers_keep_together_across_line_breaks():
    """Решение 2026-10-25: перенос не отрывает «426 ₽» от «1» и «₽» от «24 тыс.» — пробелы внутри
    числа и перед единицей неразрывные. Код, адреса и обычные слова не трогаются; длина та же."""
    nb = '\u00a0'
    html = formatting.to_html('**−24 тыс. ₽** к 1 931 тыс. ₽; 12 345 678 л, 16,4 %, 2 ч, 100 шт\n'
                              '> Кременчугская · 503 · −16,4%\n- 2 часа, 5 литров, 2–13 сен 2026\n'
                              '`1 426 ₽` [1 426 ₽](https://beerkultura.ru/r?n=1%20426)\n```\n1 426 ₽\n```')
    assert f'<b>−24{nb}тыс.{nb}₽</b> к 1{nb}931{nb}тыс.{nb}₽; 12{nb}345{nb}678{nb}л, 16,4{nb}%, 2{nb}ч, 100{nb}шт' in html
    assert '• 2 часа, 5 литров, 2–13 сен 2026' in html, 'слова и даты — как были'
    assert '<code>1 426 ₽</code>' in html and '<pre>1 426 ₽</pre>' in html, 'код — как есть'
    assert f'<a href="https://beerkultura.ru/r?n=1%20426">1{nb}426{nb}₽</a>' in html, 'адрес — как был'
    assert formatting.visible_len(formatting.to_html('к 1 426 ₽')) == len('к 1 426 ₽')
    assert formatting.plain('**Итог 1 426 ₽**') == f'Итог 1{nb}426{nb}₽'
    assert formatting.nbsp('5 120 часов, 1 2345') == f'5{nb}120 часов, 1 2345', 'группа — ровно три цифры'


def test_split_how_and_with_link():
    visible, how = formatting.split_how(HOW_ANSWER)
    assert visible.endswith('Могу разложить Кременчугскую по дням.') and '>>' not in visible
    assert how == '% плана = 4 412 / 4 520 = 98%; metrics.avg_rating — из инструмента.'
    assert formatting.split_how('Ответ без пояснения') == ('Ответ без пояснения', '')
    other = 'Ответ\n\n>> Ещё 5 позиций\n>> Палм · 2'
    assert formatting.split_how(other) == (other, ''), 'свёрнутый хвост списка — не «Как считается»'
    visible, how = formatting.split_how('Ответ\n\n>> **Как считается:** доля = 136 / 327 = 42%\n>> iiko')
    assert (visible, how) == ('Ответ', 'доля = 136 / 327 = 42%\niiko'), 'текст в строке заголовка не теряется'
    url = 'https://t.me/MCPkulturabot/app?startapp=rep_' + 'a' * 22
    assert formatting.with_link('Могу показать по дням.', 'Как считается', url) == \
        f'Могу показать по дням. [Как считается]({url})', 'ни строки места: в конец последней строки'
    assert formatting.with_link('Итог 98%', 'Как считается', url).endswith(f'98% · [Как считается]({url})')
    assert formatting.with_link('> Лиг · 171', 'Как считается', url) == f'> Лиг · 171\n[Как считается]({url})', \
        'после цитаты — отдельной строкой'
    assert f'<a href="{url}">Как считается</a>' in formatting.to_html(formatting.with_link('Итог.', 'Как считается',
                                                                                             url))


def test_how_goes_behind_link_or_button(bot):
    mp = bot.env.monkeypatch
    mp.setattr(settings, 'MINIAPP_SHORT_NAME', 'app')
    bot.client.script += [resp(text(HOW_ANSWER))]
    bot.svc.handle_update(message('как выручка?'))
    sent = bot.tg.sent[-1][1]
    note_id = 'rep_' + f'{1:022x}'
    assert bot.env.site.notes == [(OWNER_TG, '% плана = 4 412 / 4 520 = 98%; metrics.avg_rating — из инструмента.')]
    assert sent.endswith(f'по дням. [Как считается](https://t.me/MCPkulturabot/app?startapp={note_id})')
    assert '>>' not in sent and bot.tg.markups[-1] is None, 'с коротким именем — ссылка текстом, без кнопок'

    mp.setattr(settings, 'MINIAPP_SHORT_NAME', '')
    bot.client.script += [resp(text(HOW_ANSWER))]
    bot.svc.handle_update(message('ещё раз'))
    assert bot.tg.sent[-1][1].endswith('Могу разложить Кременчугскую по дням.')
    assert bot.tg.markups[-1] == {'inline_keyboard': [[{'text': 'Как считается', 'web_app': {
        'url': 'https://beerkultura.ru/tg/chart?id=rep_' + f'{2:022x}'}}]]}, 'личка без имени — кнопка web_app'

    group = '-100500'
    bot.client.script += [resp(text(HOW_ANSWER))]
    bot.svc.handle_update(message('@MCPkulturabot как выручка?', chat_id=group, chat_type='supergroup'))
    assert bot.tg.sent[-1][1].endswith('по дням. [Как считается](https://beerkultura.ru/tg/report/rep_'
                                       + f'{3:022x})'), 'группа без имени — страница сайта'

    bot.env.site.note_error = SiteError('offline', 'Сайт не отвечает')
    bot.client.script += [resp(text(HOW_ANSWER))]
    bot.svc.handle_update(message('и ещё'))
    sent = bot.tg.sent[-1][1]
    assert sent.endswith('>> Как считается\n>> % плана = 4 412 / 4 520 = 98%; metrics.avg_rating — из инструмента.')
    assert formatting.to_html(sent).count('<blockquote expandable>') == 1, 'сайт не ответил — свёрнутая цитата'


def test_card_with_empty_text_sends_nothing_more(bot):
    bot.client.script += [resp(use('common_chart_send', {'chart': {}, 'caption': 'Ответ подписью'}),
                               stop='tool_use'), resp(text(''))]
    bot.svc.handle_update(message('график выручки'))
    assert bot.tg.sent == [], 'подпись к графику — это ответ: второго сообщения нет'
    bot.env.monkeypatch.setattr(settings, 'SHOW_COST', True)
    bot.client.script += [resp(use('common_report_send', {'report': {}}), stop='tool_use'), resp(text(''))]
    bot.svc.handle_update(message('отчёт: сентябрь'))
    assert len(bot.tg.sent) == 1 and bot.tg.sent[0][1].startswith('*Ответ обошёлся в $'), \
        'пока строка цены включена — только она'
    call = [c for c in bot.env.site.calls if c[0] == 'common_report_send'][-1]
    assert call[1]['chat_id'] == OWNER_TG, 'отчёт — только в чат разговора'


def test_report_mode_trigger_budget_and_header(bot):
    mp = bot.env.monkeypatch
    step = claude.cost_usd('claude-opus-5-5', {'input_tokens': 1000, 'output_tokens': 200})
    mp.setattr(settings, 'QUESTION_BUDGET_USD', 1.5 * step)
    mp.setattr(settings, 'REPORT_BUDGET_USD', 10 * step)
    bot.svc.handle_update(message('/research'))
    assert bot.tg.sent[-1][1] == service.REPORT_EMPTY_TEXT and not bot.client.calls
    bot.client.script += [resp(use('common_whoami', {}, 't1'), stop='tool_use'),
                          resp(use('common_whoami', {}, 't2'), stop='tool_use'),
                          resp(use('common_whoami', {}, 't3'), stop='tool_use'),
                          resp(text('Отчёт ушёл.')), resp(text('Готово.'))]
    bot.svc.handle_update(message('/research как прошёл сентябрь'))
    first = bot.client.calls[-5]['messages'][0]['content'][0]['text']
    assert 'режим: отчёт' in first and first.endswith('\nкак прошёл сентябрь'), 'команда снята, режим назван'
    assert all('tool_choice' not in c for c in bot.client.calls[-5:]), 'предел отчёта больше: три шага с инструментами'
    assert bot.env.site.calls[-1][0] == tools.REPORT_TOOL and bot.tg.sent == [bot.tg.sent[0]], \
        'текстом ответила дважды — страницу собрал бот, сообщения нет'
    bot.client.script += [resp(use('common_whoami', {}, 't4'), stop='tool_use'),
                          resp(use('common_whoami', {}, 't5'), stop='tool_use'), resp(text('Коротко.'))]
    bot.svc.handle_update(message('отчёт по выручке за вчера'))
    assert 'режим: отчёт' not in bot.client.calls[-3]['messages'][-1]['content'][0]['text'], \
        '«отчёт» без двоеточия — обычный вопрос'
    assert bot.client.calls[-1]['tool_choice'] == {'type': 'none'}, 'обычный предел — меньше'
    bot.client.script += [resp(text('Ок')), resp(text('Ок'))]
    bot.svc.handle_update(message('Исследуй продажи бельгийских сортов'))
    assert 'режим: отчёт' in bot.client.calls[-2]['messages'][-1]['content'][0]['text']


LONG_ANSWER = ('**Сентябрь, все бары: 15 820 тыс. ₽ — 97% плана, +6,1% к августу.**\n\n'
               '> **Сентябрь, тыс. ₽ · % плана**\n> Лиговский · 4 310 · 104%\n> Кременчугская · 3 650 · 89%\n\n'
               '## По дням\n\nПятницы дали 31% выручки.\n\n**Отклонения**\nКременчугская · 89% · ниже плана.\n\n'
               '>> Как считается\n>> % плана = факт / план × 100.')


def report_args(title='Итог'):
    return {'report': {'title': title, 'summary': 'Итог.', 'sections': [{'heading': 'Раздел', 'text': 'Текст.'}],
                       'source': 'iiko'}, 'chat_id': '1'}


def test_report_answered_with_text_is_asked_for_a_page(bot):
    """2026-10-28: «/report» пришёл обычным сообщением — модель ответила текстом. Теперь бот один раз
    просит оформить ответ страницей (только common_report_send), текст после страницы не шлёт."""
    bot.client.script += [resp(text(LONG_ANSWER)),
                          resp(use(tools.REPORT_TOOL, report_args(), 'r1'), stop='tool_use'),
                          resp(text('Отчёт отправлен.'))]
    bot.svc.handle_update(message('/research как прошёл сентябрь'))
    nudge = bot.client.calls[1]['messages'][-1]['content'][0]['text']
    assert nudge == service.REPORT_NUDGE
    name, args = bot.env.site.calls[-1]
    assert name == tools.REPORT_TOOL and args['chat_id'] == OWNER_TG, 'страница — в чат разговора'
    assert bot.tg.sent == [], 'ответ — страница, текст после неё («Отчёт отправлен.») не уходит'
    dialog = bot.env.store.get_dialog(OWNER_TG)
    assert any(m['role'] == 'user' and m['content'][0].get('text') == service.REPORT_NUDGE for m in dialog['messages'])
    assert bot.env.store._conn.execute('SELECT error FROM jobs ORDER BY id DESC LIMIT 1').fetchone()[0] == \
        'report: страница после просьбы'


def test_report_page_is_built_from_text_when_model_refuses(bot):
    """Просьба не помогла — страницу из текста собирает сам бот: заголовок — лид, выжимка — начало,
    разделы — по заголовкам, «Как считается» — в how; в чат — только страница."""
    bot.client.script += [resp(text(LONG_ANSWER)), resp(text('Отчёт уже выше.'))]
    bot.svc.handle_update(message('отчёт: как прошёл сентябрь'))
    name, args = bot.env.site.calls[-1]
    report = args['report']
    assert name == tools.REPORT_TOOL and args['chat_id'] == OWNER_TG
    assert report['title'] == 'Сентябрь, все бары: 15 820 тыс. ₽ — 97% плана, +6,1% к августу.'
    assert report['summary'].startswith('**Сентябрь, все бары') and '> Лиговский · 4 310 · 104%' in report['summary']
    assert [s['heading'] for s in report['sections']] == ['По дням', 'Отклонения']
    assert report['how'].startswith('% плана = факт / план × 100.') and report_text.AUTO_NOTE in report['how']
    assert bot.tg.sent == [], 'текст ответа — на странице, не сообщением'
    assert bot.env.store._conn.execute('SELECT error FROM jobs ORDER BY id DESC LIMIT 1').fetchone()[0] == \
        'report: страница собрана из текста'
    bold_tail = report_text.build('**Итог: 97% плана.**\n\n## По барам\nЛиговский 104%.\n\n'
                                  '**Дальше: проверить Кременчугскую — 89% плана.**')
    assert bold_tail['sections'][-1]['text'].endswith('**Дальше: проверить Кременчугскую — 89% плана.**'), \
        'строка жирным без текста под ней — вывод, не пропадает'


def test_report_budget_leaves_steps_only_for_the_page(bot):
    """Предел отчёта исчерпан — не «ответь текстом», а ещё REPORT_FINISH_ROUNDS шагов, где можно только
    отправить отчёт: данные больше не запрашиваются, график в чат не уходит."""
    mp = bot.env.monkeypatch
    step = claude.cost_usd('claude-opus-5-5', {'input_tokens': 1000, 'output_tokens': 200})
    mp.setattr(settings, 'REPORT_BUDGET_USD', 1.5 * step)
    bot.client.script += [resp(use('common_whoami', {}, 't1'), stop='tool_use'),
                          resp(use('common_whoami', {}, 't2'), stop='tool_use'),
                          resp(use('common_whoami', {}, 't3'), stop='tool_use'),
                          resp(use(tools.REPORT_TOOL, report_args(), 't4'), stop='tool_use')]
    bot.svc.handle_update(message('/research сентябрь'))
    called = [n for n, _ in bot.env.site.calls if n in ('common_whoami', tools.REPORT_TOOL)]
    assert called == ['common_whoami', 'common_whoami', tools.REPORT_TOOL], 'после предела — только отчёт'
    after_limit = bot.client.calls[2]['messages'][-1]['content']
    assert after_limit[-1] == {'type': 'text', 'text': tools.REPORT_ONLY_TEXT}
    refused = bot.client.calls[3]['messages'][-1]['content'][0]
    assert refused['is_error'] and refused['content'][0]['text'] == tools.REPORT_ONLY_TEXT
    assert all('tool_choice' not in c for c in bot.client.calls), 'инструменты не отключены: отчёт отправить можно'
    assert len(bot.client.calls) == 4, 'доставленный отчёт завершает вопрос без платного подтверждения'
    assert [m[1] for m in bot.tg.sent] == [service.cost_line(agent.Spend(usd=4 * step, steps=4, limit=1.5 * step))], \
        'в чат — страница и строка «остановился на пределе»: отчёт мог выйти неполным'


def test_report_finish_rounds_run_out_then_page_from_text(bot):
    """И шаги «только отчёт» кончились — последний запрос без инструментов, страницу из текста собирает бот."""
    mp = bot.env.monkeypatch
    step = claude.cost_usd('claude-opus-5-5', {'input_tokens': 1000, 'output_tokens': 200})
    mp.setattr(settings, 'REPORT_BUDGET_USD', 0.5 * step)
    mp.setattr(settings, 'REPORT_FINISH_ROUNDS', 1)
    bot.client.script += [resp(use('common_whoami', {}, 't1'), stop='tool_use'),
                          resp(use('common_whoami', {}, 't2'), stop='tool_use'),
                          resp(use('common_whoami', {}, 't3'), stop='tool_use'),
                          resp(text(LONG_ANSWER))]
    bot.svc.handle_update(message('/research сентябрь'))
    assert bot.client.calls[-1]['tool_choice'] == {'type': 'none'}
    assert bot.client.calls[-1]['messages'][-1]['content'][0]['content'][0]['text'] == agent.REPORT_FINISH_OVER
    assert len(bot.client.calls) == 4, 'просьбы нет: шаги «только отчёт» уже были'
    assert bot.env.site.calls[-1][0] == tools.REPORT_TOOL
    assert len(bot.tg.sent) == 1 and 'остановился на пределе' in bot.tg.sent[0][1], 'текст — на странице'


# Вход Opus 5.5 — $4 за млн токенов: ровно $4.90, $9.90 и $0.30, без выхода и кэша.
USD_4_90 = (1_225_000, 0, 0, 0)
USD_9_90 = (2_475_000, 0, 0, 0)
USD_0_30 = (75_000, 0, 0, 0)


def _opus_cost(usage):
    return claude.cost_usd('claude-opus-5-5', {
        'input_tokens': usage[0], 'output_tokens': usage[1],
        'cache_read_input_tokens': usage[2], 'cache_creation_input_tokens': usage[3]})


def _usage_row(bot):
    bot.svc.report(force=True)
    rows = [item for item in bot.env.site.reports[-1]['usage']]
    return {'cost_usd': sum(item['cost_usd'] for item in rows),
            'requests': sum(item['requests'] for item in rows),
            'input_tokens': sum(item['input_tokens'] for item in rows)}


def test_question_ceiling_of_five_dollars_ends_with_text_and_no_tools(bot):
    """Штатный предел вопроса $5: расход $4.90 ещё позволяет инструмент, шаг $0.30 его закрывает.
    Следующий запрос — финальный текст, инструменты запрещены."""
    bot.env.monkeypatch.setattr(settings, 'QUESTION_BUDGET_USD', 5.0)
    limit = bot.svc.question_limit(False, 'user:1')
    assert limit == 5.0 and _opus_cost(USD_4_90) == pytest.approx(4.90) and _opus_cost(USD_0_30) == pytest.approx(0.30)
    bot.client.script += [resp(use('common_whoami', {}, 't1'), stop='tool_use', usage=USD_4_90),
                          resp(use('common_whoami', {}, 't2'), stop='tool_use', usage=USD_0_30),
                          resp(text('Кеги: 42.'), usage=USD_0_30)]
    bot.svc.handle_update(message('сколько кег?'))
    assert len(bot.client.calls) == 3
    assert 'tool_choice' not in bot.client.calls[0] and 'tool_choice' not in bot.client.calls[1], \
        '$4.90 ещё ниже $5: оба шага с инструментами'
    assert bot.client.calls[2]['tool_choice'] == {'type': 'none'}
    closing = bot.client.calls[2]['messages'][-1]['content']
    assert [block['type'] for block in closing] == ['tool_result', 'text'] and 'Предел расхода' in closing[1]['text']
    assert [name for name, _ in bot.env.site.calls if name == 'common_whoami'] == ['common_whoami', 'common_whoami']
    expected = _opus_cost(USD_4_90) + 2 * _opus_cost(USD_0_30)
    assert bot.tg.sent[-1][1] == 'Кеги: 42.\n\n' + service.cost_line(agent.Spend(usd=expected, steps=3, limit=limit))
    assert bot.env.store.spent_on() == pytest.approx(expected)
    assert bot.env.store.spent_by('user:1') == pytest.approx(expected)
    assert _usage_row(bot) == {'cost_usd': pytest.approx(expected), 'requests': 3,
                               'input_tokens': USD_4_90[0] + 2 * USD_0_30[0]}


def test_report_ceiling_of_ten_dollars_stops_collection_and_builds_page(bot):
    """Штатный предел отчёта $10: $9.90 ещё собирает данные, шаг $0.30 сбор прекращает.
    Попытки оформить страницу кончаются — страницу по уже собранному тексту собирает бот."""
    bot.env.monkeypatch.setattr(settings, 'REPORT_BUDGET_USD', 10.0)
    limit = bot.svc.question_limit(True, 'user:1')
    assert limit == 10.0 and _opus_cost(USD_9_90) == pytest.approx(9.90)
    bot.client.script += [resp(use('common_whoami', {}, 't1'), stop='tool_use', usage=USD_9_90),
                          resp(use('common_whoami', {}, 't2'), stop='tool_use', usage=USD_0_30),
                          resp(use('common_whoami', {}, 't3'), stop='tool_use', usage=USD_0_30),
                          resp(use('common_whoami', {}, 't4'), stop='tool_use', usage=USD_0_30),
                          resp(use('common_whoami', {}, 't5'), stop='tool_use', usage=USD_0_30),
                          resp(use('common_whoami', {}, 't6'), stop='tool_use', usage=USD_0_30),
                          resp(text(LONG_ANSWER), usage=USD_0_30)]
    bot.svc.handle_update(message('/research сентябрь'))
    assert len(bot.client.calls) == 2 + settings.REPORT_FINISH_ROUNDS + 2
    assert 'tool_choice' not in bot.client.calls[1], '$9.90 ещё ниже $10: сбор продолжается'
    assert bot.client.calls[2]['messages'][-1]['content'][-1] == {'type': 'text', 'text': tools.REPORT_ONLY_TEXT}
    refused = [bot.client.calls[i]['messages'][-1]['content'][0] for i in (3, 4, 5)]
    assert [block['content'][0]['text'] for block in refused] == [tools.REPORT_ONLY_TEXT] * 3
    assert all(block['is_error'] for block in refused), 'после предела данные больше не запрашиваются'
    assert bot.client.calls[-1]['tool_choice'] == {'type': 'none'}
    assert bot.client.calls[-1]['messages'][-1]['content'][0]['content'][0]['text'] == agent.REPORT_FINISH_OVER
    assert [name for name, _ in bot.env.site.calls if name == 'common_whoami'] == ['common_whoami', 'common_whoami']
    sent = [item for item in bot.env.site.calls if item[0] == tools.REPORT_TOOL]
    assert len(sent) == 1 and sent[0][1]['chat_id'] == OWNER_TG
    assert sent[0][1]['report']['title'] == 'Сентябрь, все бары: 15 820 тыс. ₽ — 97% плана, +6,1% к августу.'
    expected = _opus_cost(USD_9_90) + 6 * _opus_cost(USD_0_30)
    assert bot.tg.sent == [(OWNER_TG, service.cost_line(agent.Spend(usd=expected, steps=7, limit=limit)), None)]
    assert 'Дневной предел' not in bot.tg.sent[0][1]
    assert tuple(bot.env.store._conn.execute(
        'SELECT status, error FROM jobs ORDER BY id DESC LIMIT 1').fetchone()) == ('done', 'report: страница собрана из текста')
    assert bot.env.store.spent_on() == pytest.approx(expected) and bot.env.store.spent_by('user:1') == pytest.approx(expected)
    counted = _usage_row(bot)
    assert counted['cost_usd'] == pytest.approx(expected) and counted['requests'] == 7


def test_ready_text_on_the_crossing_step_is_kept(bot):
    """Текст шага, который сам перешагнул предел, остаётся ответом: нового запроса нет.
    У отчёта просьбы оформить страницу тоже нет — предел уже взят, страница собирается из этого текста."""
    mp = bot.env.monkeypatch
    mp.setattr(settings, 'QUESTION_BUDGET_USD', 5.0)
    mp.setattr(settings, 'REPORT_BUDGET_USD', 10.0)
    mp.setattr(settings, 'DAILY_BUDGET_USD', 40.0)
    mp.setattr(settings, 'USER_DAILY_BUDGET_USD', 40.0)
    ready = 'Кеги нашлись: 42.'
    bot.client.script += [resp(use('common_whoami', {}, 'q1'), stop='tool_use', usage=USD_4_90),
                          resp(text(ready), usage=USD_0_30)]
    bot.svc.handle_update(message('сколько кег?'))
    question = _opus_cost(USD_4_90) + _opus_cost(USD_0_30)
    assert len(bot.client.calls) == 2 and 'tool_choice' not in bot.client.calls[1]
    assert bot.tg.sent[-1][1] == ready + '\n\n' + service.cost_line(agent.Spend(usd=question, steps=2, limit=5.0))
    assert 'Предел расхода' not in bot.tg.sent[-1][1], 'готовый текст не заменён пометкой предела'

    assert bot.svc.question_limit(True, 'user:1') == 10.0, '$9.90 следующего отчёта ещё ниже потолка'
    bot.client.script += [resp(use('common_whoami', {}, 'r1'), stop='tool_use', usage=USD_9_90),
                          resp(text(LONG_ANSWER), usage=USD_0_30)]
    bot.svc.handle_update(message('/research сентябрь'))
    assert len(bot.client.calls) == 4, 'дорогой текст не выбрасывается и не переспрашивается'
    assert 'tool_choice' not in bot.client.calls[3]
    assert all(service.REPORT_NUDGE not in json.dumps(call, ensure_ascii=False) for call in bot.client.calls)
    page = [item for item in bot.env.site.calls if item[0] == tools.REPORT_TOOL][-1][1]['report']
    assert page['title'] == 'Сентябрь, все бары: 15 820 тыс. ₽ — 97% плана, +6,1% к августу.'
    report = _opus_cost(USD_9_90) + _opus_cost(USD_0_30)
    assert bot.tg.sent[-1][1] == service.cost_line(agent.Spend(usd=report, steps=2, limit=10.0))
    assert tuple(bot.env.store._conn.execute(
        'SELECT status, error FROM jobs ORDER BY id DESC LIMIT 1').fetchone()) == ('done', 'report: страница собрана из текста')
    assert bot.env.store.spent_on() == pytest.approx(question + report)
    assert bot.env.store.spent_by('user:1') == pytest.approx(question + report)
    counted = _usage_row(bot)
    assert counted['requests'] == 4 and counted['cost_usd'] == pytest.approx(question + report)
    saved = json.dumps(bot.env.store.get_dialog(OWNER_TG)['messages'], ensure_ascii=False)
    assert LONG_ANSWER.split('\n', 1)[0] in saved, 'текст дорогого шага остаётся в диалоге'


def test_report_mode_sends_no_separate_chart_cards(bot):
    bot.client.script += [resp(use(tools.CHART_TOOL, {'chart': {}, 'caption': 'Итог'}, 'c1'), stop='tool_use'),
                          resp(use(tools.REPORT_TOOL, report_args(), 'r1'), stop='tool_use'), resp(text(''))]
    bot.svc.handle_update(message('/research сентябрь'))
    refused = bot.client.calls[1]['messages'][-1]['content'][0]
    assert refused['is_error'] and refused['content'][0]['text'] == tools.REPORT_CHART_TEXT
    assert [n for n, _ in bot.env.site.calls if n in (tools.CHART_TOOL, tools.REPORT_TOOL)] == [tools.REPORT_TOOL]
    ctx = tools.ToolContext(site=bot.env.site, chat_id='1', allowed=frozenset({tools.CHART_TOOL}), is_agent=True,
                            report_mode=True)
    out = tools.execute({'id': 'a1', 'name': tools.CHART_TOOL, 'input': {}}, ctx)
    assert out['is_error'] and out['content'][0]['text'] == tools.AGENT_CHART_TEXT, 'агент в режиме отчёта — тоже'


def test_report_page_failure_falls_back_to_text_with_reason(bot):
    bot.env.site.report_error = 'Ошибка HTTP 400: summary длиннее 3000'
    bot.client.script += [resp(text('**Итог: 5 тыс. ₽.**')), resp(text('Не получилось.'))]
    bot.svc.handle_update(message('/research итог'))
    sent = bot.tg.sent[-1][1]
    assert sent.startswith('*Страницу отчёта собрать не удалось (Ошибка HTTP 400: summary длиннее 3000)')
    assert '**Итог: 5 тыс. ₽.**' in sent, 'ответ всё равно дошёл — сообщением'


def test_fast_mode_only_by_command(bot):
    """2026-11-08: «Нужно убрать фаст режим в боте, слишком дорого обходится. Пусть запускается по команде
    только, по умолчанию просто Opus 5.5 xhigh». Обычный вопрос, отчёт и их агенты — обычная скорость;
    «/fast вопрос» — этот вопрос и его агенты быстро; следующий — снова обычная."""
    bot.env.monkeypatch.setattr(settings, 'SHOW_COST', True)
    bot.client.script += [resp(text('Коротко.'))]
    bot.svc.handle_update(message('выручка вчера'))
    call = bot.client.calls[-1]
    assert 'speed' not in call and agent.BETA_FAST not in call['betas'], 'по умолчанию — обычная скорость'
    assert call['model'] == 'claude-opus-5-5' and call['output_config'] == {'effort': 'xhigh'}
    assert 'быстром режиме' not in bot.tg.sent[-1][1]

    fast_answer = resp(text('Быстро.'))
    fast_answer.usage.speed = 'fast'
    agent_answer = resp(text('Отчёт агента.'))
    agent_answer.usage.speed = 'fast'
    bot.client.script += [
        resp(use(tools.ASK_AGENT, {'agent': 'payroll', 'task': 'Проверь ЗП за сентябрь 2026 по всем барам'}),
             stop='tool_use'), agent_answer, fast_answer]
    before = len(bot.client.calls)
    bot.svc.handle_update(message('/fast зарплата за сентябрь'))
    calls = bot.client.calls[before:]
    assert len(calls) == 3 and all(c['speed'] == 'fast' for c in calls), '«/fast» — вопрос и его агент быстро'
    assert calls[0]['messages'][-1]['content'][0]['text'].endswith('зарплата за сентябрь'), 'команда — не в вопросе'
    assert '/fast' not in calls[0]['messages'][-1]['content'][0]['text']
    assert 'запросов к модели: 3; в быстром режиме — 2, цена ×2' in bot.tg.sent[-1][1], \
        'в строке цены — сколько шагов прошло в быстром режиме'

    bot.client.script += [resp(text('Опять обычно.'))]
    bot.svc.handle_update(message('а за август?'))
    assert 'speed' not in bot.client.calls[-1], 'следующий вопрос — снова обычная скорость'

    bot.client.script += [
        resp(use(tools.ASK_AGENT, {'agent': 'payroll', 'task': 'Проверь ЗП за сентябрь 2026 по всем барам'}),
             stop='tool_use'),
        resp(text('Отчёт агента.')),
        resp(use(tools.REPORT_TOOL, report_args(), 'r1'), stop='tool_use'), resp(text(''))]
    before = len(bot.client.calls)
    bot.svc.handle_update(message('/research зарплата за сентябрь'))
    assert all('speed' not in c for c in bot.client.calls[before:]), 'отчёт и агент отчёта — обычная скорость'
    bot.client.script += [resp(use(tools.REPORT_TOOL, report_args(), 'r2'), stop='tool_use'), resp(text(''))]
    before = len(bot.client.calls)
    bot.svc.handle_update(message('/fast отчёт: зарплата за сентябрь'))
    assert all(c['speed'] == 'fast' for c in bot.client.calls[before:]), 'быстрый отчёт — только явно'
    assert 'режим: отчёт' in bot.client.calls[before]['messages'][-1]['content'][0]['text']

    before, sent = len(bot.client.calls), len(bot.tg.sent)
    bot.svc.handle_update(message('/fast'))
    assert bot.tg.sent[-1][1] == service.FAST_EMPTY_TEXT and len(bot.client.calls) == before, \
        '«/fast» без вопроса — подсказка, без запроса к модели'
    assert len(bot.tg.sent) == sent + 1

    bot.env.monkeypatch.setattr(settings, 'FAST_MODE', False)
    bot.client.script += [resp(text('Обычно.'))]
    bot.svc.handle_update(message('/fast выручка вчера'))
    assert 'speed' not in bot.client.calls[-1], 'команда выключена — обычная скорость'
    assert service.FAST_OFF_NOTICE in bot.tg.sent[-1][1], 'и пометка об этом'
    before = len(bot.client.calls)
    bot.svc.handle_update(message('/fast'))
    assert bot.tg.sent[-1][1] == service.FAST_OFF_TEXT and len(bot.client.calls) == before


def test_fast_command_in_menu_and_help_only_when_enabled(monkeypatch):
    monkeypatch.setattr(settings, 'FAST_MODE', True)
    assert {'command': 'fast', 'description': 'Быстрый ответ, если доступен для модели'} in \
        telegram_io.menu_commands()
    assert '/fast вопрос — быстрый ответ' in service._help_text() and 'Без команды — обычная скорость' in service._help_text()
    monkeypatch.setattr(settings, 'FAST_MODE', False)
    assert 'fast' not in [c['command'] for c in telegram_io.menu_commands()], 'выключен — в меню его нет'
    assert '/fast' not in service._help_text(), 'и в справке'


def test_report_command_is_research_and_old_name_still_works(bot):
    """2026-11-08: «Report замени на research» — команда отчёта /research, как имя бота kultura.research;
    прежняя /report по привычке работает так же, но в меню и справке её нет."""
    names = [c['command'] for c in telegram_io.menu_commands()]
    assert settings.REPORT_COMMAND == 'research' and 'research' in names and 'report' not in names
    assert '/research вопрос — отчёт' in service.HELP_TEXT and '/report' not in service.HELP_TEXT
    assert '«/research как прошёл сентябрь по барам»' in service.REPORT_EMPTY_TEXT
    for command in ('/research', '/report', '/research@MCPkulturabot'):
        bot.client.script += [resp(use(tools.REPORT_TOOL, report_args(), 'r' + str(len(bot.client.calls))),
                                   stop='tool_use'), resp(text(''))]
        before = len(bot.client.calls)
        bot.svc.handle_update(message(command + ' как прошёл сентябрь'))
        asked = bot.client.calls[before]['messages'][-1]['content'][0]['text']
        assert 'режим: отчёт' in asked and asked.endswith('\nкак прошёл сентябрь'), command
        assert 'speed' not in bot.client.calls[before], 'отчёт — на обычной скорости'
    bot.client.script += [resp(use(tools.REPORT_TOOL, report_args(), 'r-fast'), stop='tool_use'), resp(text(''))]
    before = len(bot.client.calls)
    bot.svc.handle_update(message('/fast /research как прошёл сентябрь'))
    calls = bot.client.calls[before:]
    asked = calls[0]['messages'][-1]['content'][0]['text']
    assert all(c['speed'] == 'fast' for c in calls), '«/fast /research …» — быстрый отчёт'
    assert 'режим: отчёт' in asked and asked.endswith('\nкак прошёл сентябрь') and '/research' not in asked


def test_question_limit_never_crosses_the_daily_stop(bot):
    """Остаток дня меньше предела отчёта: предел отчёта — остаток минус DAILY_RESERVE_USD, поэтому отчёт
    доходит до своего предела и уходит страницей, а не обрывается «Дневной предел исчерпан»."""
    mp = bot.env.monkeypatch
    step = claude.cost_usd('claude-opus-5-5', {'input_tokens': 1000, 'output_tokens': 200})
    mp.setattr(settings, 'DAILY_RESERVE_USD', 5 * step)
    mp.setattr(settings, 'DAILY_BUDGET_USD', 6.5 * step)
    mp.setattr(settings, 'REPORT_BUDGET_USD', 100 * step)
    assert bot.svc.question_limit(True) == pytest.approx(1.5 * step)
    assert bot.svc.question_limit(False) == pytest.approx(1.5 * step), 'и обычный вопрос'
    bot.client.script += [resp(use('common_whoami', {}, 't1'), stop='tool_use'),
                          resp(use('common_whoami', {}, 't2'), stop='tool_use'),
                          resp(use(tools.REPORT_TOOL, report_args(), 't3'), stop='tool_use'), resp(text(''))]
    bot.svc.handle_update(message('/research сентябрь'))
    assert f'предел ${1.5 * step:.2f}' in bot.client.calls[0]['messages'][-1]['content'][0]['text']
    assert bot.env.site.calls[-1][0] == tools.REPORT_TOOL
    assert len(bot.tg.sent) == 1 and 'остановился на пределе' in bot.tg.sent[0][1] and \
        'Дневной предел' not in bot.tg.sent[0][1]
    mp.setattr(settings, 'DAILY_BUDGET_USD', 0)
    assert bot.svc.question_limit(True) == settings.REPORT_BUDGET_USD, 'без дневного предела — как в настройках'


def test_report_text_limits_match_site_and_shapes():
    from kultura_bot.charts import reports
    for name in ('TITLE_MAX', 'HEADING_MAX', 'TEXT_MAX', 'HOW_MAX', 'SECTIONS_MAX'):
        assert getattr(report_text, name) == getattr(reports, name), name
    built = report_text.build('', 'как прошёл сентябрь')
    assert built['title'] == 'как прошёл сентябрь' and built['sections'][0]['heading'] == 'Ответ целиком'
    long_text = '**Итог.**\n\n' + ('абзац ' * 300 + '\n\n') * 8
    parts = report_text.build(long_text)['sections']
    assert all(len(p['text']) <= reports.TEXT_MAX for p in parts) and parts[-1]['heading'].endswith('(продолжение)')
    many = '**Итог.**\n\n' + ''.join(f'## Раздел {i}\nтекст {i}\n' for i in range(30))
    sections = report_text.build(many)['sections']
    assert len(sections) == reports.SECTIONS_MAX and '**Раздел 29**' in sections[-1]['text']
    reports.normalize_report(report_text.build(LONG_ANSWER))            # формат сайта принимает


def test_code_version_reads_git_without_git(tmp_path):
    git = tmp_path / '.git'
    (git / 'refs' / 'heads').mkdir(parents=True)
    (git / 'HEAD').write_text('ref: refs/heads/main\n')
    (git / 'refs' / 'heads' / 'main').write_text('a1a666dfc35489fd98976df17b2891717795f5ff\n')
    version = lambda: config.code_version(str(tmp_path), deployed_file='')      # noqa: E731 — без файла update.sh
    assert version() == 'a1a666dfc354'
    (git / 'refs' / 'heads' / 'main').unlink()
    (git / 'packed-refs').write_text('# pack-refs\ncc6849a99999aaaabbbbccccddddeeeeffff0000 refs/heads/main\n')
    assert version() == 'cc6849a99999'
    (git / 'HEAD').write_text('0123456789abcdef0123456789abcdef01234567\n')
    assert version() == '0123456789ab', 'отделённый HEAD'
    (git / 'HEAD').write_text('мусор')
    assert version() == '' and config.code_version(str(tmp_path / 'нет'), deployed_file='') == ''
    deployed = tmp_path / 'deployed'
    deployed.write_text('f1f01478901f40bcff0458a1b17694c78c68ffb2\n')
    assert config.code_version(str(tmp_path), deployed_file=str(deployed)) == 'f1f01478901f', \
        'файл update.sh — первым: версия идёт за main и после правок только сайта'
    deployed.write_text('мусор')
    assert config.code_version(str(tmp_path), deployed_file=str(deployed)) == '', 'мусор в файле — к .git'


def test_status_report_carries_code_version(bot, tmp_path):
    bot.svc.report(force=True)
    assert bot.env.site.reports[-1]['status']['version'] == config.code_version()
    deployed = tmp_path / 'deployed'
    deployed.write_text('a1a666dfc35489fd98976df17b2891717795f5ff')
    bot.env.monkeypatch.setattr(config, 'DEPLOYED_FILE', str(deployed))
    bot.svc.report(force=True)
    assert bot.env.site.reports[-1]['status']['version'] == 'a1a666dfc354', 'читается при каждом отчёте'


def test_report_daily_budget_keeps_the_answer(bot):
    """Дневной предел исчерпан последним шагом ответа: просьбы (запрос к Claude) нет, но страница из
    текста собирается — готовый ответ не теряется, диалог сохраняется."""
    step = claude.cost_usd('claude-opus-5-5', {'input_tokens': 1000, 'output_tokens': 200})
    bot.env.monkeypatch.setattr(settings, 'DAILY_BUDGET_USD', 0.5 * step)
    bot.client.script += [resp(text(LONG_ANSWER))]
    bot.svc.handle_update(message('/research сентябрь'))
    assert len(bot.client.calls) == 1 and bot.env.site.calls[-1][0] == tools.REPORT_TOOL
    assert bot.env.store.get_dialog(OWNER_TG) is not None and bot.tg.sent == []
    assert tuple(bot.env.store._conn.execute('SELECT status, error FROM jobs ORDER BY id DESC LIMIT 1').fetchone()) == \
        ('done', 'report: страница собрана из текста')


def test_report_unknown_send_status_is_not_repeated(bot):
    """Отправка «статус неизвестен» (Telegram не ответил, страница могла дойти): ни просьбы, ни страницы
    из текста — второй отчёт в чате не нужен; текст модели уходит как есть."""
    bot.env.site.report_error = 'Статус неизвестен: Telegram не ответил, сообщение могло дойти. Не повторяйте.'
    bot.client.script += [resp(use(tools.REPORT_TOOL, report_args(), 'r1'), stop='tool_use'),
                          resp(text('Отчёт мог уже прийти — проверьте чат.'))]
    bot.svc.handle_update(message('/research сентябрь'))
    assert [n for n, _ in bot.env.site.calls if n == tools.REPORT_TOOL] == [tools.REPORT_TOOL]
    assert len(bot.client.calls) == 2 and [m[1] for m in bot.tg.sent] == ['Отчёт мог уже прийти — проверьте чат.']


BOT_AUTHOR = {'id': 999, 'is_bot': True, 'username': 'MCPkulturabot', 'first_name': 'Культура'}


def test_reply_to_report_continues_that_work(bot):
    """2026-10-29: ответ в Telegram на сообщение бота с отчётом — продолжение той работы: отчёт целиком
    (с сайта) идёт перед вопросом; обычный вопрос — пузырь, «/research …» — новая версия отчёта."""
    report_text = 'Отчёт «Бельгия +58,0%» (id rep_1), собран 28 окт.\n\n## Раздел 1. Весь рост дал Квак'
    bot.env.site.replied_found[(OWNER_TG, 50)] = {'kind': 'report', 'id': 'rep_1', 'title': 'Бельгия +58,0%',
                                                  'text': report_text}
    reply = {'message_id': 50, 'from': BOT_AUTHOR, 'caption': 'Бельгия в ивент…'}
    bot.client.script += [resp(text('Квак дал 42% выручки Бельгии.'))]
    bot.svc.handle_update(message('а какая доля у Квака?', reply_to_message=reply))
    asked = bot.client.calls[-1]['messages'][-1]['content'][0]['text']
    assert '[Ответ на отчёт «Бельгия +58,0%» — продолжение той работы.' in asked
    assert f'<<<\n{report_text}\n>>>\nа какая доля у Квака?' in asked and 'режим: отчёт' not in asked
    assert bot.env.site.replied_calls == [(OWNER_TG, 50)]
    bot.client.script += [resp(use(tools.REPORT_TOOL, report_args(), 'r1'), stop='tool_use'), resp(text(''))]
    bot.svc.handle_update(message('/research добавь октябрь', reply_to_message=reply))
    asked = bot.client.calls[-2]['messages'][-1]['content'][0]['text']
    assert 'режим: отчёт' in asked and f'<<<\n{report_text}\n>>>\nдобавь октябрь' in asked, 'новая версия отчёта'


def test_reply_to_chart_or_plain_bot_message_and_site_down(bot):
    bot.env.site.replied_found[(OWNER_TG, 60)] = {'kind': 'chart', 'id': 'X' * 22, 'title': 'Средний чек',
                                                  'text': 'График «Средний чек». Описание: {"kind":"stack"}'}
    bot.client.script += [resp(text('Ок')), resp(text('Ок')), resp(text('Ок')), resp(text('Ок'))]
    bot.svc.handle_update(message('почему вырос?', reply_to_message={'message_id': 60, 'from': BOT_AUTHOR,
                                                                    'caption': 'Чек +83 ₽ в ивент.'}))
    asked = bot.client.calls[-1]['messages'][-1]['content'][0]['text']
    assert '[Ответ на график «Средний чек»' in asked and 'Подпись к графику (ответ бота):\nЧек +83 ₽ в ивент.' in asked
    bot.svc.handle_update(message('подробнее', reply_to_message={'message_id': 61, 'from': BOT_AUTHOR,
                                                                'text': 'Вчера 4 412 тыс. ₽.'}))
    asked = bot.client.calls[-1]['messages'][-1]['content'][0]['text']
    assert '[Ответ на сообщение бота — его текст между строками <<< и >>>.]\n<<<\nВчера 4 412 тыс. ₽.\n>>>' in asked
    bot.env.site.replied_error = SiteError('offline', 'Сайт не отвечает')
    bot.svc.handle_update(message('ещё', reply_to_message={'message_id': 62, 'from': BOT_AUTHOR, 'text': 'Итог 5.'}))
    assert '<<<\nИтог 5.\n>>>' in bot.client.calls[-1]['messages'][-1]['content'][0]['text'], 'сайт молчит — хотя бы текст'
    bot.svc.handle_update(message('сам себе', reply_to_message={'message_id': 63, 'from': {'id': int(OWNER_TG)},
                                                               'text': 'мой вопрос'}))
    assert '<<<' not in bot.client.calls[-1]['messages'][-1]['content'][0]['text'], 'ответ не боту — без блока'
    assert (OWNER_TG, 63) not in bot.env.site.replied_calls


# ------------------------------------------------------------------ прогресс (2026-10-29)

class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


def test_progress_estimate_is_from_history_and_budget():
    """«≈ осталось» — медиана (длительность − прошло) среди прошлых работ, шедших дольше; без истории —
    типичные значения; «не дольше» — остаток предела при нынешнем темпе трат плюс шаги на завершение."""
    history = [100, 200, 300, 400, 500, 600]
    assert progress.remaining_estimate(history, 0, 'report') == 350
    assert progress.remaining_estimate(history, 250, 'report') == 200, 'медиана (50, 150, 250, 350): прошедшее учтено'
    assert progress.remaining_estimate(history, 700, 'report') is None, 'дольше всех прошлых'
    assert progress.remaining_estimate([100, 200], 0, 'report') == \
        statistics.median(progress.DEFAULT_SECONDS['report']), 'мало истории — типичные значения'
    assert progress.upper_bound(elapsed=10, spent=0.5, limit=5, steps=3, finish_steps=3) is None, 'темп ещё не ясен'
    bound = progress.upper_bound(elapsed=60, spent=1.0, limit=5.0, steps=6, finish_steps=3)
    assert bound == pytest.approx(4.0 / (1.0 / 60) + 3 * 10)
    assert progress.left_text(30) == 'меньше минуты' and progress.left_text(150) == '≈ 2 мин'
    assert progress.bar(0.4) == '▰▰▰▰▱▱▱▱▱▱' and progress.plural(4, ('шаг', 'шага', 'шагов')) == 'шага'
    assert progress.typical_seconds([1, 2, 3]) is None and progress.typical_seconds([10, 20, 30, 40, 50]) == 40


def test_progress_text_shows_what_happens_now(monkeypatch):
    monkeypatch.setattr(settings, 'SHOW_COST', True)
    clock = Clock()
    spend = agent.Spend(limit=5.0)
    finishing = {'on': False}
    tracker = progress.Tracker('report', spend, limit=5.0, durations=[200, 300, 400, 500, 600],
                               tool_typical={'analytics_compare_periods': 40.0},
                               titles={'analytics_compare_periods': 'Сравнение периодов'},
                               is_finishing=lambda: finishing['on'], clock=clock)
    clock.now += 100
    spend.usd, spend.steps = 1.10, 8
    tracker.tool_start('analytics_compare_periods')
    clock.now += 12
    lines = tracker.render().split('\n')
    assert lines[0] == '<b>Собираю отчёт · 1:52</b>'
    assert lines[1] == '▰▰▰▱▱▱▱▱▱▱ ≈ 5 мин осталось, не дольше 8 мин', \
        'медиана (200…600 − 112) = 288 с; граница: $3.90 при $1.10 за 112 с + 3 шага по 14 с = 439 с'
    assert lines[2] == 'Сейчас: «Сравнение периодов» — 12 с, обычно до 40 с'
    assert lines[3] == 'Сделано: 8 шагов, 0 запросов данных · $1.10 из $5.00'
    tracker.tool_done('analytics_compare_periods')
    assert tracker.tool_times == [('analytics_compare_periods', 12)] and tracker.tool_calls == 1
    tracker.agent_start('Зарплата')
    tracker.tool_start('staff_salary')
    assert 'Сейчас: агент «Зарплата»: «staff_salary» — 0 с' in tracker.render()
    tracker.tool_done('staff_salary')
    tracker.agent_done()
    clock.now += 900                                       # дольше всех прошлых отчётов
    spend.usd, spend.steps = 4.0, 30
    second = tracker.render().split('\n')[1]
    assert second.startswith('▰▰▰') and 'дольше обычного, не дольше' in second, 'шкала назад не ходит'
    finishing['on'] = True
    assert 'заканчиваю: собираю ответ из того, что уже есть' in tracker.render()
    monkeypatch.setattr(settings, 'SHOW_COST', False)
    assert '$' not in tracker.render()


def test_progress_message_appears_updates_and_goes_away():
    clock = Clock()
    tg = FakeTelegram()
    tracker = progress.Tracker('answer', agent.Spend(), limit=2.0, durations=[], tool_typical={}, titles={},
                               clock=clock)
    reporter = progress.Reporter(tg, '555', tracker, after_s=10, every_s=6, reply_to=7)
    reporter.tick()
    assert tg.typing_count == 1 and tg.status_sent == [], 'короткий ответ — только «печатает…»'
    clock.now += 10
    reporter.tick()
    assert len(tg.status_sent) == 1 and tg.status_sent[0][2] == 7 and tracker.shown_at == 10
    assert tg.status_sent[0][1].startswith('<b>Отвечаю · 0:10</b>')
    clock.now += 3
    reporter.tick()
    assert tg.status_edits == [], 'правка не чаще раза в every_s'
    clock.now += 3
    reporter.tick()
    assert len(tg.status_edits) == 1 and tg.status_edits[0][1].startswith('<b>Отвечаю · 0:16</b>')
    reporter.stop()
    assert tg.deleted == [901], 'ответ ушёл — сообщение о прогрессе убрано'

    down = FakeTelegram()
    down.send_status = lambda *a, **k: None                # Telegram не принял сообщение
    tracker = progress.Tracker('report', agent.Spend(), limit=5.0, durations=[], tool_typical={}, titles={},
                               clock=clock)
    reporter = progress.Reporter(down, '555', tracker, after_s=3, every_s=6)
    attempts = []
    down.send_status = lambda *a, **k: attempts.append(clock.now)
    for _ in range(10):
        clock.now += 1
        reporter.tick()
    assert len(attempts) == 2 and tracker.shown_eta is None, 'повтор не чаще раза в 6 с; не показано — не в точность'


def test_answer_records_history_and_cleans_progress(bot):
    """Удачная работа — в историю оценки (job_stats, tool_stats); сообщение о прогрессе убирается после ответа;
    точность «осталось» уходит сайту."""
    bot.env.monkeypatch.setattr(settings, 'PROGRESS_AFTER_S', {'answer': 0, 'report': 0})
    bot.client.script += [resp(use('common_whoami', {}, 't1'), stop='tool_use'), resp(text('Готово.'))]
    bot.svc.handle_update(message('кто я'))
    assert len(bot.tg.status_sent) == 1 and bot.tg.deleted == [901]
    assert bot.tg.sent[-1][1] == 'Готово.'
    row = bot.env.store._conn.execute('SELECT mode, steps, tool_calls, shown_eta FROM job_stats').fetchone()
    assert (row['mode'], row['steps'], row['tool_calls']) == ('answer', 2, 1)
    assert row['shown_eta'] == pytest.approx(statistics.median(progress.DEFAULT_SECONDS['answer']), abs=2)
    assert bot.env.store.tool_durations()['common_whoami'][0] >= 0
    bot.svc.report(force=True)
    assert bot.env.site.reports[-1]['status']['eta'] == {'n': 0, 'ok': 0}
    bot.env.store.add_job_stats(99, 'report', 300, steps=20, tool_calls=8, cost_usd=3, shown_eta=200, shown_at=60)
    bot.env.store.add_job_stats(98, 'report', 300, steps=20, tool_calls=8, cost_usd=3, shown_eta=100, shown_at=60)
    assert bot.env.store.eta_accuracy('report') == {'n': 2, 'ok': 1}, 'обещали 200, вышло 240 — точно; 100 — нет'


def test_no_dialog_notice_on_reply_or_under_a_card(bot):
    """Пометка «бот начал заново» — только над текстовым ответом и не при ответе на сообщение бота."""
    bot.client.script += [resp(text('Первый'))]
    bot.svc.handle_update(message('вопрос'))
    bot.env.site.extra_tools = [site_tool('stocks_new_tool')]
    bot.svc.catalog_at = 0
    bot.client.script += [resp(use(tools.CHART_TOOL, {'chart': {}, 'caption': 'Ответ'}, 'c1'), stop='tool_use'),
                          resp(text(''))]
    bot.svc.handle_update(message('график'))
    assert bot.tg.sent[-1][1] == 'Первый', 'под картинкой пометки нет'
    bot.env.site.extra_tools = [site_tool('stocks_new_tool'), site_tool('stocks_newer_tool')]
    bot.svc.catalog_at = 0
    bot.client.script += [resp(text('С опорой на отчёт'))]
    bot.svc.handle_update(message('а почему?', reply_to_message={'message_id': 70, 'from': BOT_AUTHOR, 'text': 'Итог'}))
    assert bot.tg.sent[-1][1] == 'С опорой на отчёт', 'ответ на сообщение бота — без пометки'


def test_header_has_weekdays_and_windows():
    from datetime import datetime
    from kultura_bot.engine.store import msk_now
    tz = msk_now().tzinfo
    text_value = service.calendar_text(datetime(2026, 10, 23, 9, 12, tzinfo=tz))
    assert text_value == ('рабочий день бара пт 23 окт (2026-10-23) · вчера чт 22 окт (2026-10-22) · '
                          'последние 7 дней 16–22 окт (2026-10-16..2026-10-22) · '
                          'предыдущие 7 дней 9–15 окт (2026-10-09..2026-10-15) · '
                          'этот месяц до вчера 1–22 окт (2026-10-01..2026-10-22) · '
                          'прошлый месяц 1–30 сен (2026-09-01..2026-09-30)')
    night = service.calendar_text(datetime(2026, 11, 1, 3, 0, tzinfo=tz))
    assert night.startswith('рабочий день бара сб 31 окт'), 'до 06:00 — ещё вчерашний рабочий день'
    monday = service.calendar_text(datetime(2026, 11, 2, 9, 0, tzinfo=tz))
    assert 'последние 7 дней 26 окт – 1 ноя (2026-10-26..2026-11-01)' in monday
    assert 'этот месяц до вчера 1 ноя (2026-11-01..2026-11-01)' in monday
    first = service.calendar_text(datetime(2026, 12, 1, 12, 0, tzinfo=tz))
    assert 'этот месяц' not in first and 'прошлый месяц 1–30 ноя' in first, 'первое число — месяц ещё пуст'


def test_buttons_go_under_the_last_part(monkeypatch):
    from kultura_bot.engine import telegram_io
    calls = []

    class IO(telegram_io.TelegramIO):
        def call(self, method, payload=None, timeout=8):
            calls.append(dict(payload or {}))
            return {'ok': True, 'result': {'message_id': len(calls)}}

    markup = {'inline_keyboard': [[{'text': 'Как считается', 'web_app': {'url': 'https://x/y'}}]]}
    long_answer = ('абзац ' * 400 + '\n\n') * 2
    IO('t').send_markdown('1', long_answer, reply_markup=markup)
    assert len(calls) == 2 and 'reply_markup' not in calls[0] and calls[1]['reply_markup'] == markup


# ------------------------------------------------------------------ замечания независимой проверки 2026-10-24

def test_unsafe_link_targets_are_not_links():
    for url in ('https://beerkultura.ru:x@evil.example/login', 'https://"@evil.example/login',
                'https://beerkultura.ru"@evil.example/login', 'javascript:alert(1)'):
        assert '<a ' not in formatting.to_html(f'[Войти]({url})'), url
    assert formatting.to_html('[ок](https://beerkultura.ru/x)') == '<a href="https://beerkultura.ru/x">ок</a>'


def test_how_blocks_all_cut_and_heading_variants():
    visible, how = formatting.split_how('Итог\n>> Как считается\n>> первый\n\nЕщё\n>> **Как считается:** % плана = 1\n'
                                        '>> второй')
    assert visible == 'Итог\n\nЕщё' and how == 'первый\n\n% плана = 1\nвторой', 'все блоки — в одну записку'
    for head, body in (('«Как считается» — (факт − план) / план', '(факт − план) / план'),
                       ('Как считается: −5% к плану', '−5% к плану'), ('_Как считается_', '')):
        assert formatting.split_how(f'Ответ\n>> {head}\n>> x')[1] == (f'{body}\nx' if body else 'x'), head
    body = 'б' * 130
    for prefix in ('> ', '>> '):
        parts = formatting.split(prefix + body, limit=40)
        assert ''.join(p[len(prefix):] for p in parts) == body, 'длинная строка цитаты — без повторов'
        assert all(len(p) <= 40 for p in parts)
    assert formatting.truncate_utf16('ab🍺c', 3) == 'ab' and formatting.truncate_utf16('ab🍺c', 4) == 'ab🍺'


def test_report_command_forms_and_group_mention(bot):
    assert bot.svc._command('/research\nкак сентябрь') == ('research', 'как сентябрь')
    assert bot.svc._command('/research@MCPkulturabot\tвопрос') == ('research', 'вопрос')
    assert bot.svc._strip_mention('@MCPkulturabot, отчёт: сентябрь') == 'отчёт: сентябрь'
    bot.client.script += [resp(text('Ок')), resp(text('Ок'))]
    bot.svc.handle_update(message('@MCPkulturabot, отчёт: сентябрь', chat_id='-100500', chat_type='supergroup'))
    assert 'режим: отчёт' in bot.client.calls[-2]['messages'][-1]['content'][0]['text']
    bot.client.script += [resp(text('Ок')), resp(text('Ок'))]
    pdf = message('', document={'file_id': 'f1', 'mime_type': 'application/pdf'}, caption='/research')
    pdf['message'].pop('text')
    bot.svc.handle_update(pdf)
    first = bot.client.calls[-2]['messages'][-1]['content']
    assert 'режим: отчёт' in first[0]['text'] and first[1]['type'] == 'document', '«/research» подписью к PDF'


def test_narration_before_card_is_not_a_second_bubble(bot):
    bot.client.script += [resp(text('Посмотрю выручку.'), use('common_whoami', {}, 't0'), stop='tool_use'),
                          resp(use('common_chart_send', {'chart': {}, 'caption': 'Ответ'}, 't1'), stop='tool_use'),
                          resp(text(''))]
    bot.svc.handle_update(message('график'))
    assert bot.tg.sent == [], 'текст до карточки — не ответ'
    bot.client.script += [resp(text('Смотрю.'), use('common_chart_send', {'chart': {}, 'caption': 'Ответ'}, 't2'),
                               stop='tool_use'), resp(text('И ещё одно уточнение.'))]
    bot.svc.handle_update(message('ещё график'))
    assert [m[1] for m in bot.tg.sent] == ['И ещё одно уточнение.'], 'текст после карточки остаётся'


def test_agents_build_no_report_pages(bot):
    catalog = bot.svc.get_catalog()
    assert tools.REPORT_TOOL in catalog.bot.toolset.names
    assert all(tools.REPORT_TOOL not in a.toolset.names for a in catalog.agents.values()), \
        'отчёт собирает бот, агент его не шлёт'
    bot.client.script += [
        resp(use(tools.ASK_AGENT, {'agent': 'payroll', 'task': 'Проверь ЗП за сентябрь 2026 по всем барам'}),
             stop='tool_use'),
        resp(text('Отчёт агента.')), resp(text('Готово.')), resp(text('Готово.'))]
    bot.svc.handle_update(message('/research зарплата за сентябрь'))
    agent_first = bot.client.calls[1]['messages'][0]['content'][0]['text']
    assert 'режим: отчёт' not in agent_first and 'последние 7 дней' in agent_first


# ------------------------------------------------------------------ богатые сообщения (2026-11-06)

RICH_ANSWER = ('## Неделя 27 окт – 2 ноя: 4 412 тыс. ₽, 98% плана\nвсе бары\n\n'
               '| Бар | тыс. ₽ | % плана |\n|---|---|---|\n| Лиговский | 1 412 | 104% |\n\n'
               '*iiko · данные на 3 ноя, 09:12 МСК*\n\n'
               '[[По дням]] [[По сотрудникам]]\n\n'
               '>> Как считается\n>> % плана = 4 412 / 4 497 = 98%.')


def kinds(rich_message):
    return [b['type'] for b in rich_message['blocks']]


def test_rich_chat_answers_with_one_rich_message(bot):
    bot.env.site.formats[OWNER_TG] = 'rich'
    bot.client.script += [resp(text(RICH_ANSWER))]
    bot.svc.handle_update(message('как прошла неделя?'))
    asked = bot.client.calls[-1]['messages'][-1]['content'][0]['text']
    assert '· оформление: богатое сообщение ·' in asked, 'модель знает вид ответа'
    assert bot.tg.sent == [] and len(bot.tg.rich) == 1
    chat_id, sent, reply_to = bot.tg.rich[0]
    assert chat_id == OWNER_TG and reply_to is None
    assert kinds(sent) == ['heading', 'paragraph', 'table', 'details', 'footer', 'buttons']
    assert sent['blocks'][3]['blocks'][0]['text'] == '% плана = 4 412 / 4 497 = 98%.'
    assert sent['blocks'][5]['buttons'] == [{'text': 'По дням', 'callback_data': 'ask:По дням'},
                                            {'text': 'По сотрудникам', 'callback_data': 'ask:По сотрудникам'}]
    assert bot.env.site.notes == [], '«Как считается» внутри сообщения — записка на сайте не нужна'
    stored = bot.env.store.get_sent(OWNER_TG, 701)
    assert stored.startswith('## Неделя') and 'Как считается:\n% плана' in stored and '[[' not in stored


def test_rich_refused_falls_back_to_plain_view(bot):
    bot.env.site.formats[OWNER_TG] = 'rich'
    bot.tg.rich_reply = (None, 'Bad Request: rich messages are not supported')
    bot.client.script += [resp(text(RICH_ANSWER))]
    bot.svc.handle_update(message('как прошла неделя?'))
    assert len(bot.tg.sent) == 1 and '[[' not in bot.tg.sent[0][1], 'тот же ответ прежним видом'
    assert bot.env.site.notes, '«Как считается» в прежнем виде — записка и ссылка'
    assert bot.tg.markups[-1]['inline_keyboard'][-1] == [{'text': 'По дням', 'callback_data': 'ask:По дням'},
                                                         {'text': 'По сотрудникам', 'callback_data': 'ask:По сотрудникам'}]
    bot.tg.rich_reply = (None, 'unknown')                      # Telegram не ответил — второй раз не шлём
    bot.client.script += [resp(text(RICH_ANSWER))]
    bot.svc.handle_update(message('ещё раз'))
    assert len(bot.tg.sent) == 1


def test_plain_chat_buttons_go_under_the_message(bot):
    bot.client.script += [resp(text('Итог недели — 98% плана.\n\n[[По дням]]'))]
    bot.svc.handle_update(message('как прошла неделя?'))
    assert bot.tg.rich == [] and bot.tg.sent[-1][1] == 'Итог недели — 98% плана.'
    assert bot.tg.markups[-1] == {'inline_keyboard': [[{'text': 'По дням', 'callback_data': 'ask:По дням'}]]}
    assert 'оформление' not in bot.client.calls[-1]['messages'][-1]['content'][0]['text']


def test_rich_command_sends_examples_and_asks(bot):
    bot.svc.handle_update(message('/rich'))
    assert bot.tg.drafts and bot.tg.drafts[0][2]['blocks'][0]['type'] == 'thinking', '«Готовлю примеры…»'
    assert len(bot.tg.rich) == 2 and bot.env.site.demo_calls == [OWNER_TG], 'два примера бот, график — сайт'
    for _, sample, _ in bot.tg.rich:
        assert 'table' in kinds(sample) and 'details' in kinds(sample)
        assert all(b['callback_data'].startswith('demo:') for b in sample['blocks'][-1]['buttons'])
    question = bot.tg.sent[-1][1]
    assert 'три примера' in question and 'прежний вид' in question
    assert bot.tg.plain_markups[-1] == {'inline_keyboard': [[{'text': 'Всё видно — включить', 'callback_data': 'fmt:rich'},
                                                             {'text': 'Оставить прежний вид', 'callback_data': 'fmt:plain'}]]}
    assert bot.client.calls == [], 'примеры — без запросов к модели'

    bot.tg.rich_reply = (None, 'Bad Request: method not found')
    bot.svc.handle_update(message('/rich'))
    assert 'не принял новый вид' in bot.tg.sent[-1][1] and len(bot.env.site.demo_calls) == 1


def callback(data, chat_id=OWNER_TG, user_id=OWNER_TG, message_id=70, chat_type='private', **msg_extra):
    msg = {'message_id': message_id, 'chat': {'id': int(chat_id), 'type': chat_type}, 'from': BOT_AUTHOR}
    msg.update(msg_extra)
    return {'update_id': 5, 'callback_query': {'id': 'cb1', 'from': {'id': int(user_id), 'first_name': 'Анна'},
                                               'message': msg, 'chat_instance': 'x', 'data': data}}


def test_format_choice_by_button_and_command(bot):
    bot.svc.handle_update(callback('fmt:rich'))
    assert bot.env.site.format_calls == [(OWNER_TG, 'rich', OWNER_TG)]
    assert bot.tg.callbacks == [('cb1', 'Включил новый вид')]
    assert bot.tg.edits[-1][:2] == (OWNER_TG, 70) and 'в новом виде' in bot.tg.edits[-1][2]
    bot.client.script += [resp(text('## Итог'))]
    bot.svc.handle_update(message('итог?'))
    assert len(bot.tg.rich) == 1, 'выбор действует сразу, без ожидания кэша'
    bot.svc.handle_update(message('/rich off'))
    assert bot.env.site.format_calls[-1] == (OWNER_TG, 'plain', OWNER_TG) and 'прежний вид' in bot.tg.sent[-1][1]
    bot.svc.handle_update(callback('fmt:rich', user_id='777'))
    assert bot.tg.callbacks[-1] == ('cb1', 'Это закрытый бот сети «Культура»') and len(bot.env.site.format_calls) == 2
    bot.svc.handle_update(callback('demo:По дням'))
    assert bot.tg.callbacks[-1][1].startswith('В настоящем ответе бот разложит')


def test_next_step_button_asks_with_context(bot):
    bot.env.store.save_sent(OWNER_TG, 70, '## Неделя: 98% плана\n| Бар | % |\n| Лиговский | 104% |')
    bot.client.script += [resp(text('По дням: пятница — 96%.'))]
    bot.svc.handle_update(callback('ask:По дням', rich_message={'blocks': []}))
    assert bot.tg.callbacks == [('cb1', 'Спрашиваю: «По дням»')]
    asked = bot.client.calls[-1]['messages'][-1]['content'][0]['text']
    assert '[Ответ на сообщение бота' in asked and '<<<\n## Неделя: 98% плана' in asked and asked.endswith('По дням')
    assert bot.tg.sent[-1] == (OWNER_TG, 'По дням: пятница — 96%.', 70), 'ответ — на то сообщение'
    bot.svc.handle_update(callback('ask:По дням'))
    assert len(bot.client.calls) == 1, 'двойное нажатие — один вопрос'


def test_reply_to_rich_message_without_saved_text(bot):
    blocks = [{'type': 'heading', 'text': 'Итог', 'size': 3},
              {'type': 'table', 'cells': [[{'text': 'Лиговский', 'align': 'left', 'valign': 'middle'},
                                           {'text': '104%', 'align': 'right', 'valign': 'middle'}]]}]
    bot.client.script += [resp(text('Ок'))]
    bot.svc.handle_update(message('а почему?', reply_to_message={'message_id': 80, 'from': BOT_AUTHOR,
                                                                'rich_message': {'blocks': blocks}}))
    asked = bot.client.calls[-1]['messages'][-1]['content'][0]['text']
    assert '<<<\nИтог\nЛиговский | 104%\n>>>' in asked


def test_stop_button_stops_the_work(bot):
    bot.env.site.formats[OWNER_TG] = 'rich'
    original = bot.env.site.call_tool

    def press_stop(name, args):
        if name == 'common_whoami':                    # пока идёт вызов инструмента — нажали «Остановить»
            job_id = bot.svc.running[OWNER_TG][0]
            bot.svc.handle_update({'update_id': 9, 'stopped_message_generation': {
                'chat': {'id': int(OWNER_TG), 'type': 'private'}, 'draft_id': job_id}})
        return original(name, args)

    bot.env.site.call_tool = press_stop
    bot.client.script += [resp(use('common_whoami', {}, 't1'), stop='tool_use'), resp(text('не дойдёт'))]
    bot.svc.handle_update(message('долгий вопрос'))
    assert bot.tg.sent[-1][1] == service.STOPPING_TEXT, 'нажатие дошло — сразу видно'
    assert bot.tg.edits[-1] == (OWNER_TG, 1, service.STOPPED_TEXT), 'потом то же сообщение — «Остановил»'
    assert len(bot.client.calls) == 1, 'следующего шага нет'
    assert bot.env.store.get_dialog(OWNER_TG) is None, 'остановленный ответ в диалог не пишется'
    assert OWNER_TG not in bot.svc.running
    job = bot.env.store.recent_jobs(1)[0]
    assert (job['status'], job['error']) == ('error', 'stopped')
    # чужой черновик (старый id) ничего не останавливает
    bot.svc.handle_update({'update_id': 10, 'stopped_message_generation': {'chat': {'id': int(OWNER_TG)}, 'draft_id': 1}})


def test_progress_draft_in_private_rich_chat():
    clock = Clock()
    tg = FakeTelegram()
    tracker = progress.Tracker('answer', agent.Spend(), limit=2.0, durations=[], tool_typical={},
                               titles={'analytics_compare_periods': 'Сравнение периодов'}, clock=clock)
    from kultura_bot.engine import rich as rich_mod
    reporter = progress.Reporter(tg, '555', tracker, after_s=10, every_s=6, draft_id=42, draft_every_s=4,
                                 make_draft=rich_mod.draft)
    reporter.tick()
    assert tg.typing_count == 0 and len(tg.drafts) == 1, 'черновик сразу, без «печатает…»'
    chat_id, draft_id, draft, can_stop = tg.drafts[0]
    assert (chat_id, draft_id, can_stop) == ('555', 42, True)
    assert draft['blocks'][0] == {'type': 'thinking', 'text': 'Разбираю вопрос…'}
    assert draft['blocks'][1]['text'].startswith('0:00 · ')
    tracker.tool_start('analytics_compare_periods')
    clock.now += 2
    reporter.tick()
    assert len(tg.drafts) == 1, 'обновление не чаще раза в draft_every_s'
    clock.now += 2
    reporter.tick()
    assert tg.drafts[-1][2]['blocks'][0]['text'] == 'Смотрю «Сравнение периодов»…'
    tg.draft_ok = False
    clock.now += 10
    reporter.tick()
    assert reporter.draft_id is None and len(tg.status_sent) == 1, 'черновик не принят — прежний прогресс'
    reporter.stop()


# ------------------------------------------------------------------ предел на человека (2026-11-06)

def test_user_usage_is_counted_per_person_and_day(env):
    env.store.add_user_usage('555', 1.25, day='2026-11-06')
    env.store.add_user_usage('555', 0.75, day='2026-11-06')
    env.store.add_user_usage('777', 3.0, day='2026-11-06')
    assert env.store.spent_by('555', day='2026-11-06') == pytest.approx(2.0)
    assert env.store.spent_by('777', day='2026-11-06') == pytest.approx(3.0)
    assert env.store.spent_by('555', day='2026-11-07') == 0.0
    env.store.add_user_usage('555', 1.0, day='2027-03-01')
    assert env.store.spent_by('555', day='2026-11-06') == 0.0, 'старше STATS_KEEP_DAYS — удалено'


def test_budget_reset_clears_today_once(bot):
    """settings.USER_BUDGET_RESET_AT (2026-11-09, «сбрось на сегодня всем лимиты на запросы»): при запуске
    сервер бота обнуляет расход всех людей за сутки этого момента — один раз на значение; вчерашний расход и
    расход после сброса не трогает; сброс за прошлые сутки сегодня ничего не делает; общий расход — как был."""
    from datetime import date, timedelta
    from kultura_bot.engine.store import msk_day
    today = msk_day()
    yesterday = (date.fromisoformat(today) - timedelta(days=1)).isoformat()
    store, mp = bot.env.store, bot.env.monkeypatch
    mp.setattr(settings, 'DAILY_BUDGET_USD', 0)                # как в настройках: общего предела нет
    mp.setattr(settings, 'USER_DAILY_BUDGET_USD', 15.0)
    store.add_user_usage('user:1', 16.0)
    store.add_user_usage('777', 3.0)
    store.add_user_usage('user:1', 9.0, day=yesterday)
    store.add_usage('claude-opus-5-5', {'input_tokens': 10}, 19.0)
    with pytest.raises(agent.BudgetExceeded):
        agent.check_budget(store, 'user:1')

    mp.setattr(settings, 'USER_BUDGET_RESET_AT', today + ' 18:30')
    assert bot.svc.apply_budget_reset() == 2
    assert store.spent_by('user:1') == 0.0 and store.spent_by('777') == 0.0
    assert store.spent_by('user:1', day=yesterday) == pytest.approx(9.0), 'вчерашние сутки не трогает'
    assert store.spent_on() == pytest.approx(19.0), 'общий расход для отчёта сайту — как был'
    agent.check_budget(store, 'user:1')                        # предел снова свободен
    store.add_user_usage('user:1', 2.0)
    assert bot.svc.apply_budget_reset() == 0 and store.spent_by('user:1') == pytest.approx(2.0), \
        'тот же сброс второй раз (перезапуск) не применяется'
    mp.setattr(settings, 'USER_BUDGET_RESET_AT', yesterday + ' 23:00')
    assert bot.svc.apply_budget_reset() == 0 and store.spent_by('user:1') == pytest.approx(2.0), \
        'сброс за прошлые сутки сегодняшний расход не трогает'
    mp.setattr(settings, 'USER_BUDGET_RESET_AT', '')
    assert bot.svc.apply_budget_reset() == 0


def test_budget_reset_setting_is_well_formed():
    value = settings.USER_BUDGET_RESET_AT
    assert value == '' or re.fullmatch(r'\d{4}-\d{2}-\d{2} \d{2}:\d{2}', value), value


def test_person_over_limit_is_stopped_others_are_answered(bot):
    mp = bot.env.monkeypatch
    mp.setattr(settings, 'DAILY_BUDGET_USD', 0)
    mp.setattr(settings, 'USER_DAILY_BUDGET_USD', 15.0)
    bot.env.site.links['777'] = {'tg_user_id': '777', 'user_id': 2, 'login': 'anna', 'display_name': 'Анна'}
    # Предел — на администратора сайта (user:<id>), а не на Telegram: с 2026-11-09 он общий с вопросами
    # со страницы сайта.
    assert service.person_key(OWNER) == 'user:1'
    bot.env.store.add_user_usage('user:1', 15.0)
    bot.client.script += [resp(text('Ответ Анне.'))]
    bot.svc.handle_update(message('вопрос', user_id=OWNER_TG))
    assert bot.tg.sent[-1][1].startswith('Ваш дневной предел расхода исчерпан: 15.00 $ из 15.00 $ на человека')
    assert bot.client.calls == [], 'модель не спрашивали'
    bot.svc.handle_update(message('вопрос', chat_id='777', user_id='777'))
    assert bot.tg.sent[-1] == ('777', 'Ответ Анне.', None), 'у другого человека свой предел'
    assert bot.env.store.spent_by('user:2') > 0 and bot.env.store.spent_by('user:1') == pytest.approx(15.0)
    assert bot.env.site.journal_records[0]['status'] == 'budget'


def test_main_admin_has_no_limits_others_keep_them(bot):
    """Решение владельца 2026-12-23: «убери лимиты у Артема, у остальных оставь, Артем главный админ без
    лимитов». Главный админ (settings.UNLIMITED_LOGINS) спрашивает, хотя за день уже потратил больше
    предела на человека, и вопрос идёт дальше $5 — инструменты не отнимаются, подсказки о пределе нет;
    расход его вопросов считается, как у всех. У другого администратора пределы прежние."""
    mp = bot.env.monkeypatch
    mp.setattr(settings, 'DAILY_BUDGET_USD', 0)
    mp.setattr(settings, 'USER_DAILY_BUDGET_USD', 15.0)
    mp.setattr(settings, 'QUESTION_BUDGET_USD', 5.0)
    mp.setattr(settings, 'UNLIMITED_LOGINS', ('owner',))
    mp.setattr(settings, 'SHOW_COST', False)        # строка цены — только у вопроса, упёршегося в предел
    bot.env.site.links['777'] = {'tg_user_id': '777', 'user_id': 2, 'login': 'anna', 'display_name': 'Анна'}
    bot.env.store.add_user_usage('user:1', 20.0)
    bot.env.store.add_user_usage('user:2', 15.0)
    bot.client.script += [resp(use('common_whoami', {}, 't1'), stop='tool_use', usage=USD_4_90),
                          resp(use('common_whoami', {}, 't2'), stop='tool_use', usage=USD_0_30),
                          resp(use('common_whoami', {}, 't3'), stop='tool_use', usage=USD_0_30),
                          resp(text('Ответ владельцу.'), usage=USD_0_30)]
    bot.svc.handle_update(message('вопрос', user_id=OWNER_TG))
    assert len(bot.client.calls) == 4 and all('tool_choice' not in call for call in bot.client.calls), \
        '$5.20 после второго шага — инструменты остаются'
    assert not any('Предел расхода' in json.dumps(call['messages'], ensure_ascii=False) for call in bot.client.calls)
    expected = _opus_cost(USD_4_90) + 3 * _opus_cost(USD_0_30)
    assert bot.tg.sent[-1][1] == 'Ответ владельцу.', 'предела не было — строки «остановился на пределе» нет'
    assert 'остановился на пределе' not in service.cost_line(agent.Spend(usd=expected, steps=4, limit=0.0))
    assert bot.env.store.spent_by('user:1') == pytest.approx(20.0 + expected), 'расход считается, как у всех'
    record = bot.env.site.journal_records[-1]
    assert record['status'] == 'done' and 'question_budget' not in record['notes'] and record['login'] == 'owner'
    bot.svc.handle_update(message('вопрос', chat_id='777', user_id='777'))
    assert bot.tg.sent[-1][1].startswith('Ваш дневной предел расхода исчерпан: 15.00 $ из 15.00 $ на человека'), \
        'у остальных предел прежний'
    assert len(bot.client.calls) == 4, 'модель за Анну не спрашивали'


def test_unlimited_is_a_site_admin_by_exact_login(env):
    assert 'Artem' in settings.UNLIMITED_LOGINS, 'решение владельца 2026-12-23: Артем — главный админ без лимитов'
    assert service.unlimited({'tg_user_id': '1', 'user_id': 7, 'login': 'Artem', 'display_name': 'Артем'})
    assert service.unlimited({'user_id': 7, 'login': 'Artem', 'display_name': 'Артем'}), 'и со страницы сайта'
    assert not service.unlimited({'tg_user_id': '1', 'user_id': 2, 'login': 'anna'})
    assert not service.unlimited({'tg_user_id': '9', 'user_id': None, 'login': 'Artem'}), \
        'человек по нику Telegram — не администратор сайта'
    assert not service.unlimited({'user_id': 7, 'login': 'artem'}), 'логин — с учётом регистра'
    assert not service.unlimited(None)
    mp = env.monkeypatch
    mp.setattr(settings, 'DAILY_BUDGET_USD', 0)
    mp.setattr(settings, 'USER_DAILY_BUDGET_USD', 15.0)
    svc = service.Service(env.site, env.store, io_factory=lambda token: FakeTelegram(),
                          check_key=lambda key: ('ok', ''))
    env.store.add_user_usage('user:7', 100.0)
    assert svc.question_limit(False, 'user:7', unlimited=True) == 0.0
    assert svc.question_limit(True, 'user:7', unlimited=True) == 0.0, 'и у исследования'
    assert agent.Spend(usd=100.0, limit=0.0).at_limit() is False, '0 — без предела'
    agent.check_budget(env.store, 'user:7', unlimited=True)                 # $100 за день — можно
    with pytest.raises(agent.BudgetExceeded, match='Ваш дневной предел'):
        agent.check_budget(env.store, 'user:7')
    mp.setattr(settings, 'DAILY_BUDGET_USD', 50.0)
    env.store.add_usage('m', {}, 60.0)
    with pytest.raises(agent.BudgetExceeded, match='Общий дневной предел'):
        agent.check_budget(env.store, 'user:7', unlimited=True)            # общий стоп-кран — на всех
    actor = {'user_id': 7, 'login': 'Artem', 'display_name': 'Артем'}
    assert 'предел' not in svc.header(actor, 'report', 0.0), 'не «предел $0.00»: без предела'
    assert 'предел $10.00' in svc.header(actor, 'report', 10.0)
    svc.executor.shutdown(wait=False)


def test_agent_of_main_admin_has_no_limits_too(monkeypatch):
    seen = {}

    def fake_turn(client, **kw):
        seen['ctx'] = kw['ctx']
        return agent.TurnResult(text='отчёт агента', messages=[])

    monkeypatch.setattr(agent, 'run_turn', fake_turn)
    persona = tools.Persona(system='агент', toolset=tools.Toolset(defs=[], names=frozenset()), fingerprint='x')
    parent = tools.ToolContext(site=None, chat_id='1', allowed=frozenset(), user='user:7', unlimited=True)
    assert agent.run_agent(object(), persona, 'задача', parent=parent, store=None) == 'отчёт агента'
    assert seen['ctx'].unlimited is True and seen['ctx'].user == 'user:7' and seen['ctx'].is_agent


def test_progress_without_limit_shows_only_spent(monkeypatch):
    monkeypatch.setattr(settings, 'SHOW_COST', True)
    spend = agent.Spend(limit=0.0)
    tracker = progress.Tracker('answer', spend, limit=0.0, durations=[], tool_typical={}, titles={}, clock=Clock())
    spend.usd, spend.steps = 7.25, 3
    assert tracker.render().split('\n')[-1] == 'Сделано: 3 шага, 0 запросов данных · $7.25', 'не «из $0.00»'


def test_question_limit_follows_the_persons_rest(env):
    mp = env.monkeypatch
    mp.setattr(settings, 'DAILY_BUDGET_USD', 0)
    mp.setattr(settings, 'USER_DAILY_BUDGET_USD', 15.0)
    mp.setattr(settings, 'DAILY_RESERVE_USD', 1.0)
    svc = service.Service(env.site, env.store, io_factory=lambda token: FakeTelegram(),
                          check_key=lambda key: ('ok', ''))
    assert svc.question_limit(False, '555') == settings.QUESTION_BUDGET_USD
    env.store.add_user_usage('555', 13.5)
    assert svc.question_limit(False, '555') == pytest.approx(0.5), 'остаток человека минус запас'
    assert svc.question_limit(False, '777') == settings.QUESTION_BUDGET_USD, 'у другого — свой остаток'
    mp.setattr(settings, 'DAILY_BUDGET_USD', 14.0)
    env.store.add_usage('m', {}, 13.8)
    assert svc.question_limit(False, '777') == pytest.approx(0.01), 'общий предел, если задан, — тоже'
    agent.check_budget(env.store, '777')             # 13.80 из 14.00 — ещё можно
    env.store.add_usage('m', {}, 0.3)
    with pytest.raises(agent.BudgetExceeded, match='Общий дневной предел'):
        agent.check_budget(env.store, '777')
    svc.executor.shutdown(wait=False)


def test_person_limit_is_shared_with_agents(bot):
    """Предел человека — вопросы этого человека целиком: шаги агентов идут в тот же расход."""
    bot.env.monkeypatch.setattr(settings, 'DAILY_BUDGET_USD', 0)
    bot.client.script += [
        resp(use(tools.ASK_AGENT, {'agent': 'payroll', 'task': 'Проверь ЗП'}), stop='tool_use'),
        resp(text('Отчёт агента.')), resp(text('Готово.'))]
    bot.svc.handle_update(message('зарплата'))
    steps = len(bot.client.calls)
    one = claude.cost_usd('claude-opus-5-5', {'input_tokens': 1000, 'output_tokens': 200})
    assert steps == 3, 'вопрос, шаг агента, итог'
    assert bot.env.store.spent_by('user:1') == pytest.approx(steps * one)
    assert bot.env.store.spent_by('user:1') == pytest.approx(bot.env.store.spent_on()), 'весь расход — на спросившего'


# ------------------------------------------------------------------ профиль в Telegram (2026-11-06)

def mp4_info(data):
    """Длительность, ширина, высота ролика MP4 и есть ли звук — по коробкам mvhd, tkhd, hdlr
    (без ffprobe: тест сервера бота). Нужен и тестам аватарки kultura.pulse."""
    def find(tag, start=0):
        i = data.find(tag, start)
        assert i > 0, tag
        return i + 4
    i = find(b'mvhd')
    version = data[i]
    if version == 1:
        timescale, duration = int.from_bytes(data[i + 20:i + 24], 'big'), int.from_bytes(data[i + 24:i + 32], 'big')
    else:
        timescale, duration = int.from_bytes(data[i + 12:i + 16], 'big'), int.from_bytes(data[i + 16:i + 20], 'big')
    box = find(b'tkhd') - 8                             # начало коробки: размер (4 байта) и тег
    tail = box + int.from_bytes(data[box:box + 4], 'big')   # ширина и высота — последние 8 байт, 16.16
    width, height = int.from_bytes(data[tail - 8:tail - 4], 'big') >> 16, int.from_bytes(data[tail - 4:tail], 'big') >> 16
    return duration / timescale, width, height, b'soun' in data


def _jpeg_size(data):
    """Ширина и высота JPEG по маркеру SOF (без Pillow: тест сервера бота)."""
    i = 2
    while i < len(data):
        marker, length = data[i + 1], int.from_bytes(data[i + 2:i + 4], 'big')
        if marker in (0xC0, 0xC1, 0xC2):
            return int.from_bytes(data[i + 7:i + 9], 'big'), int.from_bytes(data[i + 5:i + 7], 'big')
        i += 2 + length
    return None


def test_profile_fits_telegram_limits():
    assert settings.PROFILE_SYNC and settings.BOT_NAME == 'kultura.research'
    assert 0 < len(settings.BOT_NAME) <= 64, 'setMyName: до 64 символов'
    assert 0 < len(settings.BOT_SHORT_DESCRIPTION) <= 120, 'setMyShortDescription: до 120 символов'
    assert 0 < len(settings.BOT_DESCRIPTION) <= 512, 'setMyDescription: до 512 символов'
    path = os.path.join(os.path.dirname(os.path.abspath(settings.__file__)), settings.BOT_AVATAR)
    data = open(path, 'rb').read()
    assert path.endswith('.mp4') and data[4:8] == b'ftyp', 'живая аватарка — видео MPEG4 (GIF Telegram не берёт)'
    seconds, width, height, sound = mp4_info(data)
    assert seconds <= 10 and width == height and 160 <= width <= 1280 and not sound, 'видео профиля Telegram'
    assert len(data) <= 2 * 1024 * 1024
    assert 0 < settings.BOT_AVATAR_MAIN_FRAME_S < seconds, 'кадр для статичных мест — внутри ролика'
    assert os.path.exists(os.path.join(os.path.dirname(path), 'avatar.svg')), 'статичный знак рядом'


def test_bot_sets_its_name_descriptions_and_avatar_once(bot):
    tg = bot.tg
    assert [field for field, _ in tg.profile_sets] == ['name', 'short_description', 'description']
    assert tg.profile['name'] == 'kultura.research' and tg.profile['description'] == settings.BOT_DESCRIPTION
    assert len(tg.photos) == 1 and tg.photos[0][4:8] == b'ftyp'
    assert tg.photo_kinds == [(True, settings.BOT_AVATAR_MAIN_FRAME_S)], 'живая аватарка с кадром для списка чатов'
    assert bot.svc.status['profile'] == ''
    # Перезапуск с тем же профилем и тем же файлом: Telegram не трогаем.
    assert bot.svc.sync_profile() == {'name': 'same', 'short_description': 'same', 'description': 'same',
                                      'avatar': 'same', 'menu': 'same'}
    assert len(tg.profile_sets) == 3 and len(tg.photos) == 1
    # Имя поменяли в @BotFather — вернётся к settings; новое имя в settings — уйдёт только оно.
    tg.profile['name'] = 'Другое'
    bot.env.monkeypatch.setattr(settings, 'BOT_SHORT_DESCRIPTION', '')
    result = bot.svc.sync_profile()
    assert result['name'] == 'set' and tg.profile['name'] == 'kultura.research'
    assert result['short_description'] == 'skip' and len(tg.photos) == 1


def test_avatar_failure_is_shown_and_retried_bot_keeps_answering(env):
    tg = FakeTelegram()
    tg.photo_error = 'Bad Request: PHOTO_INVALID_DIMENSIONS'
    svc = service.Service(env.site, env.store, io_factory=lambda token: tg, client_factory=lambda key: FakeClient(),
                          check_key=lambda key: ('ok', 'claude-opus-5-5'))
    assert svc.ready() is True and svc.status['state'] == 'running'
    assert svc.status['profile'] == 'не обновился: аватарка — Bad Request: PHOTO_INVALID_DIMENSIONS'
    svc.report(force=True)
    assert env.site.reports[-1]['status']['profile'].startswith('не обновился: аватарка')
    tg.photo_error = ''
    assert svc.ready() is True and tg.photos == [], 'час не прошёл — не повторяем на каждом опросе'
    svc.profile_at -= service.PROFILE_RETRY_S
    assert svc.ready() is True and len(tg.photos) == 1, 'через час — ещё попытка, без перезапуска'
    assert svc.status['profile'] == ''
    svc.profile_at -= service.PROFILE_RETRY_S
    assert svc.ready() is True and len(tg.photos) == 1, 'всё встало — больше не сверяем до перезапуска'
    svc.executor.shutdown(wait=False)


def test_new_avatar_file_is_uploaded_again(bot, tmp_path):
    other = tmp_path / 'other.jpg'
    other.write_bytes(b'\xff\xd8\xff' + b'\x00' * 64)
    bot.env.monkeypatch.setattr(settings, 'BOT_AVATAR', str(other))   # абсолютный путь: os.path.join берёт его
    assert bot.svc.sync_profile()['avatar'] == 'set' and len(bot.tg.photos) == 2
    assert bot.tg.photo_kinds[-1][0] is False, 'JPEG — обычной картинкой'
    bot.env.monkeypatch.setattr(settings, 'BOT_AVATAR', 'assets/nope.jpg')
    assert bot.svc.sync_profile()['avatar'] == 'нет файла kultura_bot/assets/nope.jpg'


def test_profile_sync_does_not_break_startup(env):
    class Broken(FakeTelegram):
        def get_profile(self, field):
            raise RuntimeError('сбой')
    svc = service.Service(env.site, env.store, io_factory=lambda token: Broken(), client_factory=lambda key: FakeClient(),
                          check_key=lambda key: ('ok', 'claude-opus-5-5'))
    assert svc.ready() is True and svc.status['state'] == 'running'
    assert svc.status['profile'] == 'не обновился: сбой RuntimeError', 'сбой виден, через час — ещё попытка'
    svc.executor.shutdown(wait=False)


def test_telegram_profile_photo_goes_as_multipart(monkeypatch):
    sent = {}

    class Resp:
        status_code = 200

        @staticmethod
        def json():
            return {'ok': True, 'result': True}

    def post(url, **kwargs):
        sent.update(url=url, **kwargs)
        return Resp()

    io = telegram_io.TelegramIO(TOKEN)
    monkeypatch.setattr(io._session(), 'post', post)
    assert io.set_profile_photo(b'\xff\xd8\xffjpeg') == ''
    assert sent['url'].endswith('/setMyProfilePhoto') and 'json' not in sent
    assert json.loads(sent['data']['photo']) == {'type': 'static', 'photo': 'attach://avatar'}
    assert sent['files']['avatar'] == ('avatar.jpg', b'\xff\xd8\xffjpeg', 'image/jpeg')
    assert io.set_profile_photo(b'mp4', animated=True, main_frame_s=5.0) == ''
    assert json.loads(sent['data']['photo']) == {'type': 'animated', 'animation': 'attach://avatar',
                                                 'main_frame_timestamp': 5.0}
    assert sent['files']['avatar'] == ('avatar.mp4', b'mp4', 'video/mp4')
    calls = []
    monkeypatch.setattr(io, 'call', lambda method, payload=None, timeout=8: calls.append((method, payload)) or
                        {'ok': False, 'error_code': 429, 'description': 'Too Many Requests: retry after 60'})
    assert io.set_profile('name', 'kultura.os') == 'Too Many Requests: retry after 60'
    assert calls == [('setMyName', {'name': 'kultura.os'})]
    monkeypatch.setattr(io, 'call', lambda method, payload=None, timeout=8:
                        {'ok': True, 'result': {'short_description': 'текст'}})
    assert io.get_profile('short_description') == 'текст'
    monkeypatch.setattr(io, 'call', lambda method, payload=None, timeout=8: None)
    assert io.get_profile('name') is None and io.set_profile('name', 'x') == 'нет связи с Telegram'


# ------------------------------------------------------------------ меню (2026-11-06)

def test_menu_fits_telegram_and_every_command_works():
    import re
    names = [item['command'] for item in settings.MENU]
    assert names == ['sales', 'stock', 'staff', 'content', 'research', 'fast', 'model', 'history', 'new', 'help']
    assert len(set(names)) == len(names) and 'rich' not in names and 'start' not in names, \
        'в меню — работа с данными; вид ответов и привязка — нет'
    for item in settings.MENU:
        assert re.fullmatch(r'[a-z0-9_]{1,32}', item['command']), 'команда Telegram: латиница, цифры, «_»'
        assert 1 <= len(item['description']) <= 256
        for question in item.get('questions', ()):
            assert len(question) <= formatting.BUTTON_TEXT_MAX
            assert formatting.menu_data(question) == formatting.MENU_PREFIX + question, 'влез в 64 байта целиком'
    sections = [item['command'] for item in settings.MENU if item.get('questions')]
    assert sections == ['sales', 'stock', 'staff', 'content'], 'по команде на каждый раздел сайта'
    assert set(names) - set(sections) == {settings.REPORT_COMMAND, settings.FAST_COMMAND, 'model', 'history', 'new',
                                          'help'}, \
        'остальные бот и так знает'
    assert telegram_io.menu_commands() == [{'command': i['command'], 'description': i['description']}
                                           for i in settings.MENU if settings.FAST_MODE or i['command'] != settings.FAST_COMMAND]
    assert all('/' + command in service.HELP_TEXT for command in sections)
    assert '/rich' in service.HELP_TEXT, 'вид ответов — в справке, не в меню'
    assert '/model' in service.HELP_TEXT, 'модель OpenAI и уровень рассуждения (2026-12-15)'


def test_menu_is_set_on_start_and_only_when_changed(bot):
    assert bot.tg.commands == telegram_io.menu_commands()
    assert bot.svc.sync_profile()['menu'] == 'same'
    bot.tg.commands = [{'command': 'rich', 'description': 'Новый вид ответов: примеры и включение'}]  # прежнее меню
    assert bot.svc.sync_profile()['menu'] == 'set' and bot.tg.commands == telegram_io.menu_commands()


def test_section_command_sends_question_buttons(bot):
    bot.svc.handle_update(message('/sales'))
    _, text_value, reply_to = bot.tg.sent[-1]
    assert text_value.startswith('Продажи и планы. Выберите вопрос') and reply_to is None
    rows = bot.tg.plain_markups[-1]['inline_keyboard']
    assert [row[0]['text'] for row in rows] == list(settings.MENU[0]['questions'])
    assert all(len(row) == 1 for row in rows), 'по кнопке в ряд'
    assert rows[1][0]['callback_data'] == 'go:Неделя против плана'
    assert bot.client.calls == [], 'меню — без запроса к модели'
    bot.svc.handle_update(message('/staff@MCPkulturabot', chat_id='-100', chat_type='group'))
    assert bot.tg.sent[-1][1].startswith('Смены и зарплаты.') and bot.tg.sent[-1][2] == 10, 'в группе — ответом'


def test_menu_button_asks_a_new_question(bot):
    bot.client.script += [resp(text('Неделя: 98% плана.'))]
    bot.svc.handle_update(callback('go:Неделя против плана', text='Продажи и планы. Выберите вопрос…'))
    assert bot.tg.callbacks[-1] == ('cb1', 'Спрашиваю: «Неделя против плана»')
    asked = bot.client.calls[-1]['messages'][-1]['content'][0]['text']
    assert asked.endswith('Неделя против плана')
    assert '[Ответ на сообщение бота' not in asked, 'меню — не продолжение прошлой работы'
    assert bot.tg.sent[-1] == (OWNER_TG, 'Неделя: 98% плана.', None), 'в личке — отдельным сообщением'
    assert bot.env.site.journal_records[-1]['source'] == 'menu'
    bot.svc.handle_update(callback('go:Неделя против плана', user_id='777'))
    assert bot.tg.callbacks[-1] == ('cb1', 'Это закрытый бот сети «Культура»') and len(bot.client.calls) == 1


def test_section_command_with_text_is_a_question(bot):
    bot.client.script += [resp(text('Ок'))]
    bot.svc.handle_update(message('/stock Кременчугская'))
    asked = bot.client.calls[-1]['messages'][-1]['content'][0]['text']
    assert asked.endswith('Остатки, заказы и краны: Кременчугская'), 'раздел спереди — модель знает, о чём речь'


def test_old_menus_are_removed_once(bot):
    """2026-11-07: у владельца в меню «скорость, лог…» — свои списки команд, которые поставила прежняя
    программа бота (для лички, языка, его чата); Telegram показывает их вместо общего меню."""
    old = [{'command': 'speed', 'description': 'скорость'}, {'command': 'log', 'description': 'лог'}]
    tg = bot.tg
    tg.scoped[(json.dumps({'type': 'all_private_chats'}, sort_keys=True), 'ru')] = old
    tg.scoped[(json.dumps({'type': 'chat', 'chat_id': OWNER_TG}, sort_keys=True), '')] = old
    tg.scoped[(json.dumps(None, sort_keys=True), 'ru')] = old             # общее, но для русского языка
    tg.menu_buttons[OWNER_TG] = {'type': 'web_app', 'text': 'Лог', 'web_app': {'url': 'https://x'}}
    bot.client.script += [resp(text('Ок'))]
    bot.svc.handle_update(message('вопрос'))                              # чат владельца теперь известен
    assert bot.env.store.known_chats() == [OWNER_TG]
    bot.env.store.set_meta(f'menu_cleared:{bot.svc._bot_key()}', '')     # меню поставлено до чистки
    assert bot.svc.sync_profile()['menu'] == 'set'
    assert tg.scoped == {}, 'старых меню не осталось: у всех общее из settings.MENU'
    assert tg.menu_buttons[OWNER_TG] == {'type': 'commands'}, 'кнопка «Меню» снова открывает команды'
    assert tg.commands == telegram_io.menu_commands()
    checks = tg.commands_checks
    assert bot.svc.sync_profile()['menu'] == 'same' and tg.commands_checks == checks + 1, \
        'чистка — раз на версию меню: дальше только общее меню'


def test_old_menu_check_retries_when_telegram_is_silent(bot):
    class Silent(FakeTelegram):
        def get_menu_button(self, chat_id=None):
            return None
    silent = Silent()
    silent.commands = telegram_io.menu_commands()
    bot.svc.tg = silent
    bot.env.store.set_meta(f'menu_cleared:{bot.svc._bot_key()}', '')
    assert bot.svc.sync_profile()['menu'] == 'Telegram не ответил'
    assert bot.svc.status['profile'] == 'не обновился: меню — Telegram не ответил', 'через час — ещё раз'


# ------------------------------------------------------------------ /model (2026-12-15)

def test_model_command_picks_openai_model_then_effort(bot):
    bot.svc.handle_update(message('/model'))
    assert 'нет ключа OpenAI' in bot.tg.sent[-1][1], 'без ключа OpenAI выбирать не из чего'
    bot.env.site.cfg.update(openai_key='sk-astra')
    bot.svc.refresh_config(force=True)
    bot.svc.handle_update(message('/model'))
    assert 'как в настройках бота' in bot.tg.sent[-1][1] and 'вход / выход' in bot.tg.sent[-1][1]
    rows = bot.tg.plain_markups[-1]['inline_keyboard']
    assert [r[0]['callback_data'] for r in rows] == ['model:' + m for m in settings.OPENAI_MODELS] + ['model:-']
    assert rows[1][0]['text'] == 'GPT-6.2 Sol · $2 / $10', 'цена за 1 млн токенов: вход / выход'
    assert rows[3][0]['text'] == 'GPT-6 Luna · $0,1 / $0,5', 'дробная цена — с запятой, как на /research'
    assert all(len(r[0]['callback_data'].encode()) <= 64 for r in rows)

    bot.svc.handle_update(callback('model:gpt-6.2-sol'))
    assert bot.tg.edits[-1][2].startswith('Модель: GPT-6.2 Sol')
    efforts = bot.tg.plain_markups[-1]['inline_keyboard']
    assert [r[0]['callback_data'] for r in efforts] == ['effort:gpt-6.2-sol:' + e for e in ('low', 'medium', 'high', 'xhigh')]
    assert bot.svc.model_choice(OWNER_TG) == ('', ''), 'выбор — после уровня'

    bot.svc.handle_update(callback('effort:gpt-6.2-sol:high'))
    assert bot.tg.callbacks[-1] == ('cb1', 'Для новых вопросов: GPT-6.2 Sol, высокое')
    assert bot.svc.model_choice(OWNER_TG) == ('gpt-6.2-sol', 'high')
    assert bot.svc.model_choice('777') == ('', ''), 'выбор — у каждого свой'
    bot.svc.handle_update(callback('effort:gpt-6.2-sol:max'))
    assert 'больше нет в списке' in bot.tg.callbacks[-1][1] and bot.svc.model_choice(OWNER_TG)[1] == 'high'
    bot.svc.handle_update(callback('model:gpt-4o'))
    assert 'больше нет в списке' in bot.tg.callbacks[-1][1]

    bot.env.site.cfg.update(openai_key='')
    bot.svc.refresh_config(force=True)
    assert bot.svc.model_choice(OWNER_TG) == ('', ''), 'ключ OpenAI убрали — вопросы идут как в настройках'
    bot.env.site.cfg.update(openai_key='sk-astra')
    bot.svc.refresh_config(force=True)
    bot.svc.handle_update(callback('model:-'))
    assert bot.svc.model_choice(OWNER_TG) == ('', '') and 'как в настройках бота' in bot.tg.edits[-1][2]
    assert bot.client.calls == [], 'меню — без запросов к модели'
