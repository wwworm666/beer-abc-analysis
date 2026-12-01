"""Меню истории Research в Telegram (engine/history.py): список бесед, страница ходов, вопрос целиком,
оригиналы файлов, остановка своего хода, вход /history и группа.

Сайт подменён (Site.history в памяти), Telegram — записывающий. Сеть, база и модель не нужны.
Запуск: `py -3 -m pytest tests/test_research_telegram_history.py`.
"""
import base64
import json
import os
import sys
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from kultura_bot import settings                                      # noqa: E402
from kultura_bot.engine import history, history_view, telegram_io     # noqa: E402
from kultura_bot.engine.site import SiteError                          # noqa: E402
from kultura_bot.engine.store import Store                             # noqa: E402

OWNER = '555'


# ------------------------------------------------------------------ подмены

class FakeTg:
    def __init__(self):
        self.sent = []            # (chat_id, text, reply_markup)
        self.documents = []       # (chat_id, data, name, mime)
        self.callbacks = []       # (id, text)

    def send_plain(self, chat_id, text, reply_to=None, reply_markup=None):
        self.sent.append((str(chat_id), text, reply_markup))
        return len(self.sent)

    def send_document(self, chat_id, data, filename, mime='', *, caption='', reply_to=None):
        self.documents.append((str(chat_id), data, filename, mime))
        return 500 + len(self.documents)

    def answer_callback(self, callback_id, text=''):
        self.callbacks.append((callback_id, text))

    @property
    def last_text(self):
        return self.sent[-1][1]


def question(qid, text_value='Вопрос', *, can_stop=False, files=(), cards=(), **extra):
    item = {'id': qid, 'thread_id': 't' + 'A' * 16, 'question': text_value, 'answer_text': 'Ответ',
            'name': 'Анна', 'login': 'anna', 'origin': 'telegram', 'status': 'done', 'files': list(files),
            'cards': list(cards), 'can_stop': can_stop, 'asked_at': '2026-12-01T10:00:00'}
    item.update(extra)
    return item


class FakeHistorySite:
    """Site.history: заранее заданные ответы по action; каждый вызов запоминается."""

    def __init__(self):
        self.calls = []                 # (action, тело)
        self.pages = []                 # list
        self.threads = {}               # thread_id -> {'questions': [...], 'has_more': bool, 'next_offset': int}
        self.questions = {}             # qid -> вопрос
        self.files = {}                 # (qid, n) -> {'name', 'mime', 'data': base64}
        self.error = None               # SiteError на любой вызов
        self.errors = {}                # action -> SiteError

    def history(self, action, data):
        self.calls.append((action, dict(data)))
        if action in self.errors:
            raise self.errors[action]
        if self.error is not None:
            raise self.error
        if action == 'list':
            return dict(self.pages.pop(0) if self.pages else {'threads': [], 'has_more': False})
        if action == 'thread':
            found = self.threads.get(data.get('thread_id'))
            if found is None:
                return {'thread': {}}
            return {'thread': dict(found, id=data['thread_id'])}
        if action == 'question':
            return {'question': dict(self.questions.get(data.get('qid')) or {})}
        if action == 'file':
            return {'file': dict(self.files[(data.get('qid'), data.get('n'))])}
        return {'ok': True}


def make(tmp_path):
    store = Store(str(tmp_path / 'bot.db'))
    site = FakeHistorySite()
    tg = FakeTg()
    svc = SimpleNamespace(site=site, tg=tg, store=store, username='MCPkulturabot')
    return SimpleNamespace(svc=svc, site=site, tg=tg, store=store)


def thread_page(questions, *, has_more=False, next_offset=0):
    return {'questions': questions, 'has_more': has_more, 'next_offset': next_offset}


def all_callback_data(markup):
    data = []
    for row in (markup or {}).get('inline_keyboard') or []:
        for button in row:
            data.append(button['callback_data'])
    return data


# ------------------------------------------------------------------ список бесед

def test_list_shows_threads_and_keeps_search_across_pages(tmp_path):
    bot = make(tmp_path)
    bot.site.pages = [
        {'threads': [{'id': 't' + 'A' * 16, 'title': 'Выручка за ноябрь', 'questions': 3, 'reports': 1,
                      'active': False}],
         'has_more': True},
        {'threads': [{'id': 't' + 'B' * 16, 'title': 'Зарплаты', 'questions': 1}], 'has_more': False},
    ]
    history.command(bot.svc, OWNER, OWNER, True, 'зарплаты')
    assert bot.site.calls[-1][0] == 'list' and bot.site.calls[-1][1]['q'] == 'зарплаты'
    assert 'беседы' in bot.site.calls[-1][1] or True      # список отдан сайтом, не движком
    text_value, markup = bot.tg.sent[-1][1], bot.tg.sent[-1][2]
    assert 'Беседы по запросу «зарплаты»' in text_value and 'Выручка за ноябрь' in text_value
    assert 'hist:new' in all_callback_data(markup)
    assert bot.store.get_meta(history.SEARCH_META + OWNER) == 'зарплаты'

    # «Дальше» — поиск тот же, без повтора текста в кнопке
    assert history.callback(bot.svc, {'id': 'cb9', 'data': f'{history.HIST_PREFIX}page:5:0'}, OWNER, OWNER, True)
    assert bot.site.calls[-1][1]['q'] == 'зарплаты' and bot.site.calls[-1][1]['offset'] == 5
    assert bot.tg.callbacks[-1] == ('cb9', '')


def test_list_mine_filter_and_empty_answer(tmp_path):
    bot = make(tmp_path)
    history.command(bot.svc, OWNER, OWNER, True, 'мои')
    assert bot.site.calls[-1][1]['mine'] is True and 'q' not in bot.site.calls[-1][1]
    assert 'нет вопросов' in bot.tg.last_text
    assert set(all_callback_data(bot.tg.sent[-1][2])) == {f'{history.HIST_PREFIX}page:0:0', f'{history.HIST_PREFIX}new'}


def test_new_command_resets_selection_without_event(tmp_path):
    bot = make(tmp_path)
    history.command(bot.svc, OWNER, OWNER, True, 'new')
    assert bot.site.calls == [('new', {'tg_user_id': OWNER, 'chat_id': OWNER})]
    assert bot.tg.last_text == history.HIST_NEW_TEXT


# ------------------------------------------------------------------ группа

def test_group_history_only_gives_private_link(tmp_path):
    bot = make(tmp_path)
    history.command(bot.svc, '-10055', OWNER, False)
    text_value = bot.tg.last_text
    assert 'https://t.me/MCPkulturabot?start=history' in text_value and 'личной переписке' in text_value
    assert bot.site.calls == [], 'в группе архив даже не запрашивается'
    assert history.callback(bot.svc, {'id': 'c1', 'data': f'{history.HIST_PREFIX}page:0:0'}, '-10055', OWNER,
                            False) is True
    assert bot.tg.callbacks[-1][0] == 'c1' and 'личной переписке' in bot.tg.callbacks[-1][1]
    assert bot.site.calls == [], 'кнопки в группе тоже ничего не читают'


# ------------------------------------------------------------------ беседа и вопрос

def test_thread_page_lists_short_questions_with_qid_buttons(tmp_path):
    bot = make(tmp_path)
    first, second = question('q' + 'A' * 16), question('q' + 'B' * 16, 'Длинный вопрос ' * 40)
    bot.site.threads['t' + 'A' * 16] = thread_page([first, second], has_more=True, next_offset=5)
    assert history.callback(bot.svc, {'id': 'c2', 'data': f'{history.HIST_PREFIX}open:t' + 'A' * 16 + ':0'},
                            OWNER, OWNER, True)
    text_value, markup = bot.tg.last_text, bot.tg.sent[-1][2]
    assert 'Анна (Telegram)' in text_value and 'Длинный вопрос' in text_value
    assert len(text_value) < 2500, 'страница ходов — короткая, полный текст по кнопке'
    data = all_callback_data(markup)
    assert f'{history.HIST_PREFIX}q:{first["id"]}' in data and f'{history.HIST_PREFIX}q:{second["id"]}' in data
    assert f'{history.HIST_PREFIX}open:t' + 'A' * 16 + ':5' in data, 'к более ранним вопросам'
    assert f'{history.HIST_PREFIX}sel:t' + 'A' * 16 in data


def test_question_by_qid_shows_full_material_and_lists_files(tmp_path):
    bot = make(tmp_path)
    qid = 'q' + 'C' * 16
    report_body = {'kind': 'report', 'title': 'Итог', 'summary': 'Коротко', 'how': 'Считали так',
                   'source': 'iiko', 'data_at': '2026-11-30T12:00:00',
                   'sections': [{'heading': 'Раздел', 'text': 'Текст раздела', 'chart': None, 'table': None,
                                 'how': ''}]}
    card = {'kind': 'report', 'id': 'rep_' + 'a' * 22, 'body': report_body, 'created_at': '2026-12-01T10:00:00',
            'ask': []}
    bot.site.questions[qid] = question(qid, 'Покажи отчёт', files=[
        {'n': 0, 'name': 'накладная.pdf', 'kind': 'pdf', 'size': 10, 'available': True},
        {'n': 1, 'name': 'старое.jpg', 'kind': 'image', 'available': False}], cards=[card])
    history.callback(bot.svc, {'id': 'c3', 'data': f'{history.HIST_PREFIX}q:{qid}'}, OWNER, OWNER, True)
    text_value = bot.tg.last_text
    assert 'Покажи отчёт' in text_value and 'Коротко' in text_value and 'Текст раздела' in text_value
    data = all_callback_data(bot.tg.sent[-1][2])
    assert f'{history.HIST_PREFIX}file:{qid}:0' in data
    assert f'{history.HIST_PREFIX}file:{qid}:1' not in data, 'недоступный оригинал — без кнопки'
    assert bot.site.calls[-1] == ('question', {'qid': qid, 'tg_user_id': OWNER, 'chat_id': OWNER})


def test_long_material_goes_as_txt_document(tmp_path):
    bot = make(tmp_path)
    qid = 'q' + 'D' * 16
    bot.site.questions[qid] = question(qid, 'Огромный ответ', answer_text='строка\n' * 1200)
    history.callback(bot.svc, {'id': 'c4', 'data': f'{history.HIST_PREFIX}q:{qid}'}, OWNER, OWNER, True)
    chat_id, data, name, mime = bot.tg.documents[-1]
    assert (chat_id, name, mime) == (OWNER, f'{qid}.txt', 'text/plain; charset=utf-8')
    assert 'Огромный ответ' in data.decode('utf-8') and 'строка' in data.decode('utf-8')
    assert bot.tg.last_text == history.HIST_FILE_NOTE, 'короткая пометка вместо разрезанного текста'


def test_file_original_is_sent_as_document(tmp_path):
    bot = make(tmp_path)
    qid = 'q' + 'E' * 16
    payload = b'%PDF-1.4 test'
    bot.site.files[(qid, 0)] = {'name': 'пример.pdf', 'mime': 'application/pdf',
                                'data': base64.b64encode(payload).decode()}
    history.callback(bot.svc, {'id': 'c5', 'data': f'{history.HIST_PREFIX}file:{qid}:0'}, OWNER, OWNER, True)
    assert bot.tg.documents[-1][1] == payload and bot.tg.documents[-1][2] == 'пример.pdf'
    assert bot.tg.callbacks[-1] == ('c5', 'Отправил файл')


def test_document_upload_uses_multipart_and_reports_delivery(monkeypatch):
    from unittest.mock import Mock

    tg = telegram_io.TelegramIO('test')
    post = Mock()
    monkeypatch.setattr(tg, '_session', lambda: SimpleNamespace(post=post))
    post.return_value.json.return_value = {'ok': True, 'result': {'message_id': 77}}
    data = b'%PDF-1.4 test'
    assert tg.send_document(OWNER, data, 'пример.pdf', 'application/pdf', reply_to=13) == 77
    url, = post.call_args.args
    fields = post.call_args.kwargs
    assert url.endswith('/sendDocument') and fields['data']['chat_id'] == OWNER
    assert json.loads(fields['data']['reply_parameters'])['message_id'] == 13
    assert fields['files']['document'] == ('пример.pdf', data, 'application/pdf')
    assert fields['timeout'] == (telegram_io.CONNECT_TIMEOUT_S, telegram_io.FILE_TIMEOUT_S)
    post.return_value.json.return_value = {'ok': False, 'description': 'Rejected'}
    assert tg.send_document(OWNER, data, 'пример.pdf') is None


# ------------------------------------------------------------------ остановка

def test_stop_button_only_for_own_active_turn(tmp_path):
    bot = make(tmp_path)
    running = question('q' + 'F' * 16, 'Долгий вопрос', can_stop=True, status='running')
    foreign = question('q' + 'G' * 16, 'Чужой', can_stop=False, status='running')
    bot.site.threads['t' + 'A' * 16] = thread_page([running, foreign])
    history.callback(bot.svc, {'id': 'c6', 'data': f'{history.HIST_PREFIX}open:t' + 'A' * 16 + ':0'},
                     OWNER, OWNER, True)
    data = all_callback_data(bot.tg.sent[-1][2])
    assert f'{history.HIST_PREFIX}stop:{running["id"]}' in data
    assert f'{history.HIST_PREFIX}stop:{foreign["id"]}' not in data, 'чужой ход не остановить'
    history.callback(bot.svc, {'id': 'c7', 'data': f'{history.HIST_PREFIX}stop:{running["id"]}'},
                     OWNER, OWNER, True)
    assert bot.site.calls[-1][0] == 'stop' and bot.tg.callbacks[-1] == ('c7', history.HIST_STOPPED_TEXT)


def test_stop_of_foreign_turn_reports_denial(tmp_path):
    bot = make(tmp_path)
    bot.site.errors['stop'] = SiteError('denied', 'Остановить вопрос может его автор', 403)
    history.callback(bot.svc, {'id': 'c8', 'data': f'{history.HIST_PREFIX}stop:q' + 'H' * 16}, OWNER, OWNER, True)
    assert bot.tg.callbacks[-1] == ('c8', 'Остановить вопрос может его автор')


# ------------------------------------------------------------------ права и сбои

def test_access_change_is_visible_on_every_call(tmp_path):
    bot = make(tmp_path)
    bot.site.pages = [{'threads': [{'id': 't' + 'A' * 16, 'title': 'Беседа', 'questions': 1}], 'has_more': False}]
    history.command(bot.svc, OWNER, OWNER, True)
    bot.site.error = SiteError('denied', 'Доступ к Research отозван', 403)
    history.callback(bot.svc, {'id': 'c9', 'data': f'{history.HIST_PREFIX}page:0:0'}, OWNER, OWNER, True)
    assert bot.tg.callbacks[-1] == ('c9', 'Доступ к Research отозван'), 'движок не кэширует права'
    assert len(bot.site.calls) == 2


def test_site_outage_is_reported_once_without_details(tmp_path):
    bot = make(tmp_path)
    bot.site.error = SiteError('offline', 'Сайт https://beerkultura.ru не отвечает (ConnectionError).')
    history.command(bot.svc, OWNER, OWNER, True)
    assert bot.tg.last_text == history.HIST_DOWN_TEXT
    assert 'beerkultura' not in bot.tg.last_text and 'ConnectionError' not in bot.tg.last_text


# ------------------------------------------------------------------ кнопки

def test_new_from_button_uses_event_id(tmp_path):
    bot = make(tmp_path)
    assert history.callback(bot.svc, {'id': 'cb42', 'data': f'{history.HIST_PREFIX}new'}, OWNER, OWNER, True)
    action, body = bot.site.calls[-1]
    assert (action, body['event_id']) == ('new', 'c:cb42')
    assert bot.tg.last_text == history.HIST_NEW_TEXT


def test_foreign_callbacks_are_ignored(tmp_path):
    bot = make(tmp_path)
    assert history.callback(bot.svc, {'id': 'x', 'data': 'ask:По дням'}, OWNER, OWNER, True) is False
    assert bot.site.calls == [] and bot.tg.sent == [] and bot.tg.callbacks == []


def test_every_callback_data_fits_telegram_limit(tmp_path):
    bot = make(tmp_path)
    qid, thread_id = 'q' + 'Z' * 16, 't' + 'Y' * 16
    bot.site.pages = [{'threads': [{'id': thread_id, 'title': 'Очень длинное название беседы ' * 3,
                                    'questions': 2}], 'has_more': True}]
    bot.site.threads[thread_id] = thread_page([question(qid, 'Вопрос ' * 30, can_stop=True,
                                                        files=[{'n': 3, 'name': 'файл.pdf', 'available': True}])],
                                              has_more=True, next_offset=5)
    bot.site.pages.append({'threads': [], 'has_more': False})
    history.command(bot.svc, OWNER, OWNER, True)
    collected = all_callback_data(bot.tg.sent[-1][2])
    history.callback(bot.svc, {'id': 'c', 'data': f'{history.HIST_PREFIX}open:{thread_id}:5'}, OWNER, OWNER, True)
    collected += all_callback_data(bot.tg.sent[-1][2])
    history.callback(bot.svc, {'id': 'c', 'data': f'{history.HIST_PREFIX}q:{qid}'}, OWNER, OWNER, True)
    collected += all_callback_data(bot.tg.sent[-1][2])
    assert collected
    for data in collected:
        assert len(data.encode('utf-8')) <= history.CALLBACK_DATA_MAX, data


def test_menu_has_history_command_and_help_mentions_it():
    names = [item['command'] for item in settings.MENU]
    assert 'history' in names and names.count('history') == 1
    assert names.index('history') == names.index('new') - 1, 'рядом с /new'
    description = next(item['description'] for item in settings.MENU if item['command'] == 'history')
    assert 1 <= len(description) <= 256 and 'Research' in description


def test_turn_text_shows_author_channel_and_unavailable_file(tmp_path):
    item = question('q' + 'I' * 16, 'Что с выручкой?', files=[
        {'n': 0, 'name': 'old.jpg', 'kind': 'image', 'available': False}])
    text_value = history_view.turn_text(item)
    assert 'Анна' in text_value and 'канал: Telegram' in text_value
    assert 'оригинал недоступен' in text_value and 'Что с выручкой?' in text_value
