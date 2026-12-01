"""Меню и навигация по общей истории Research в Telegram (кнопки «hist:…», только личка).

Отдельный модуль, чтобы не раздувать Service: здесь нет модели, очереди и журнала — только чтение
архива и его оригиналов через Site.history (POST /api/bot/history/<action>). Права сайт проверяет при
каждом вызове, поэтому доступ здесь не кэшируется: отзыв виден на следующем же нажатии.

Контракт с Service:
    command(svc, chat_id, tg_user_id, private, query='')  — /history (или /start history): query —
        «new»/«новый» (выбор беседы сброшен), «мои» (только свои вопросы), иначе поиск по тексту,
        пусто — список бесед;
    callback(svc, query, chat_id, tg_user_id, private) -> bool — нажатие кнопки с префиксом «hist:»
        (query — объект callback_query Telegram или строка callback_data). True — нажатие наше.

Кнопки (callback_data до 64 байт, id беседы и вопроса — по 17 знаков):
    hist:page:<offset>:<mine 0|1>   список бесед; поиск — тот, что задан последним /history в этом чате
                                    (в store.meta, в кнопку он не влезает)
    hist:open:<thread>:<offset>     страница беседы: короткие вопросы кнопками
    hist:q:<qid>                    вопрос целиком (action question): привязан к qid, а не к месту на
                                    странице — новый ход в беседе не подменит открытый вопрос
    hist:file:<qid>:<n>             оригинал вложения документом
    hist:stop:<qid>                 остановить свой ход (кнопка — только при can_stop)
    hist:sel:<thread>               продолжить эту беседу
    hist:new                        новая беседа (event_id c:<callback_id> — повтор нажатия безопасен)

В группе /history не раскрывает историю: переводит человека в личку ссылкой t.me/<бот>?start=history.
Текст вопросов и материалов — engine/history_view.py (turn_text, material_text); длиннее
TEXT_INLINE_MAX — файлом .txt (send_plain резал бы его на части).
"""
import base64
from typing import Any, Dict, List, Optional

from kultura_bot import settings
from kultura_bot.engine import history_view
from kultura_bot.engine.site import SiteError

HIST_PREFIX = 'hist:'              # callback_data кнопок этого модуля
CALLBACK_DATA_MAX = 64             # предел Telegram, байт
PAGE = 5                           # бесед и вопросов на одной странице
TEXT_INLINE_MAX = 3500             # длиннее — полный текст файлом .txt
QUERY_MAX = 200                    # знаков поиска
SEARCH_META = 'history_search:'    # store.meta: последний поиск /history в чате
NEW_WORDS = ('new', 'новый', 'новая')
MINE_WORDS = ('мои', 'mine')

GROUP_LINK_TEXT = ('История Research — только в личной переписке со мной (чтобы чужие вопросы не '
                   'попали в группу). Откройте {link} и нажмите «Старт».')
HIST_EMPTY_TEXT = 'В общей истории пока пусто — задайте вопрос мне или на странице kultura.research.'
HIST_NOT_FOUND_TEXT = 'По запросу «{query}» бесед нет.'
HIST_NEW_TEXT = 'Готово: следующий вопрос начнёт новую беседу.'
HIST_SELECTED_TEXT = 'Готово: следующий вопрос продолжит эту беседу.'
HIST_STOPPED_TEXT = 'Останавливаю этот ход.'
HIST_DOWN_TEXT = 'Сайт сейчас не отвечает — попробуйте ещё раз через пару минут.'
HIST_MISSING_TEXT = 'Беседа не найдена: удалена или доступ отозван.'
HIST_FILE_NOTE = 'Текст длинный — целиком в файле.'
TITLE_MAX = 28
QUESTION_LINE_MAX = 200

BTN_LIST = 'К списку бесед'
BTN_NEW = 'Новая беседа'
BTN_MINE = 'Только мои'
BTN_ALL = 'Все беседы'
BTN_SELECT = 'Продолжить здесь'
BTN_BACK = 'Назад'
BTN_FORWARD = 'Дальше'
BTN_STOP = 'Остановить'
BTN_FILE = 'Файл: {name}'


# ------------------------------------------------------------------ мелкое

def _short(value: Any, limit: int = TITLE_MAX) -> str:
    title = ' '.join(str(value or '').split())
    return title[:limit - 1] + '…' if len(title) > limit else title


def _button(label: str, data: str) -> Dict[str, str]:
    if len(data.encode('utf-8')) > CALLBACK_DATA_MAX:
        raise ValueError(f'callback_data длиннее {CALLBACK_DATA_MAX} байт: {data[:20]}…')
    return {'text': label, 'callback_data': data}


def _answer(svc, callback_id: str, text_value: str = '') -> None:
    if callback_id:
        svc.tg.answer_callback(callback_id, text_value)


def _fail(svc, chat_id: str, callback_id: str, exc: SiteError) -> None:
    """Сбой сайта или отказ человеку: коротко, без подробностей соединения."""
    if exc.kind in ('offline', 'auth'):
        text_value = HIST_DOWN_TEXT
    elif exc.kind == 'denied':
        text_value = exc.text or 'Нет доступа к истории Research.'
    else:
        text_value = exc.text or HIST_DOWN_TEXT
    if callback_id:
        _answer(svc, callback_id, text_value)
    else:
        svc.tg.send_plain(chat_id, text_value)


def _history(svc, action: str, tg_user_id: str, chat_id: str, **body: Any) -> Dict[str, Any]:
    """Каждый вызов — свежая проверка прав на сайте."""
    return svc.site.history(action, dict(body, tg_user_id=str(tg_user_id), chat_id=str(chat_id)))


def _send_text(svc, chat_id: str, text_value: str, *, name: str, reply_markup=None) -> None:
    """Короткий текст — сообщением; длинный — целиком файлом .txt (UTF-8) и кнопки отдельной строкой."""
    if len(text_value) <= TEXT_INLINE_MAX:
        svc.tg.send_plain(chat_id, text_value, reply_markup=reply_markup)
        return
    sent = svc.tg.send_document(chat_id, text_value.encode('utf-8'), name, 'text/plain; charset=utf-8')
    note = HIST_FILE_NOTE if sent is not None else 'Telegram не принял файл. Откройте вопрос ещё раз.'
    svc.tg.send_plain(chat_id, note, reply_markup=reply_markup)


def _saved_search(svc, chat_id: str) -> str:
    store = getattr(svc, 'store', None)
    return str((store.get_meta(SEARCH_META + str(chat_id)) if store is not None else '') or '')


def _save_search(svc, chat_id: str, query: str) -> None:
    store = getattr(svc, 'store', None)
    if store is not None:
        store.set_meta(SEARCH_META + str(chat_id), query)


# ------------------------------------------------------------------ список бесед

def _list_text(threads: List[Dict[str, Any]], query: str) -> str:
    head = f'Беседы по запросу «{query}» (свежие сверху):' if query else 'Общая история Research (свежие сверху):'
    lines = [head, '']
    for n, item in enumerate(threads, 1):
        marks = ['вопросов: %d' % int(item.get('questions') or 0)]
        if item.get('reports'):
            marks.append('отчётов: %d' % int(item['reports']))
        if item.get('active'):
            marks.append('идёт ответ')
        lines.append(f'{n}. {_short(item.get("title"), 80) or "Без названия"} — {", ".join(marks)}')
    return '\n'.join(lines)


def _list_markup(threads: List[Dict[str, Any]], *, offset: int, has_more: bool, mine: bool) -> Dict[str, Any]:
    rows = [[_button(f'{n}. {_short(item.get("title")) or "Без названия"}', f'{HIST_PREFIX}open:{item["id"]}:0')]
            for n, item in enumerate(threads, 1)]
    nav = []
    if offset > 0:
        nav.append(_button(BTN_BACK, f'{HIST_PREFIX}page:{max(offset - PAGE, 0)}:{int(mine)}'))
    if has_more:
        nav.append(_button(BTN_FORWARD, f'{HIST_PREFIX}page:{offset + PAGE}:{int(mine)}'))
    if nav:
        rows.append(nav)
    rows.append([_button(BTN_ALL if mine else BTN_MINE, f'{HIST_PREFIX}page:0:{0 if mine else 1}'),
                 _button(BTN_NEW, f'{HIST_PREFIX}new')])
    return {'inline_keyboard': rows}


def show_list(svc, chat_id: str, tg_user_id: str, *, offset: int = 0, mine: bool = False,
              callback_id: str = '') -> None:
    """Страница бесед; поиск — сохранённый для этого чата (его задаёт /history <текст>)."""
    query = _saved_search(svc, chat_id)
    try:
        page = _history(svc, 'list', tg_user_id, chat_id, limit=PAGE, offset=max(offset, 0), mine=bool(mine),
                        **({'q': query} if query else {}))
    except SiteError as exc:
        _fail(svc, chat_id, callback_id, exc)
        return
    threads = [t for t in page.get('threads') or [] if isinstance(t, dict) and t.get('id')]
    if not threads:
        empty_text = HIST_NOT_FOUND_TEXT.format(query=query) if query else (
            'В вашей истории пока нет вопросов.' if mine else HIST_EMPTY_TEXT)
        svc.tg.send_plain(chat_id, empty_text, reply_markup=_list_markup([], offset=offset, has_more=False, mine=mine))
        _answer(svc, callback_id)
        return
    svc.tg.send_plain(chat_id, _list_text(threads, query),
                      reply_markup=_list_markup(threads, offset=offset, has_more=bool(page.get('has_more')),
                                                mine=mine))
    _answer(svc, callback_id)


# ------------------------------------------------------------------ беседа

def _thread_text(questions: List[Dict[str, Any]]) -> str:
    lines = ['Беседа (вопросы по порядку):', '']
    for item in questions:
        who = str(item.get('name') or '').strip()
        where = 'Telegram' if item.get('origin') == 'telegram' else 'сайт'
        status = '' if item.get('status') == 'done' else f' [{item.get("status")}]'
        lines.append(f'• {who} ({where}){status}: {_short(item.get("question"), QUESTION_LINE_MAX)}')
    return '\n'.join(lines)


def _thread_markup(thread: Dict[str, Any], questions: List[Dict[str, Any]], offset: int) -> Dict[str, Any]:
    thread_id = thread['id']
    rows = []
    for item in questions:
        row = [_button(_short(item.get('question')) or 'Вопрос', f'{HIST_PREFIX}q:{item["id"]}')]
        if item.get('can_stop'):
            row.append(_button(BTN_STOP, f'{HIST_PREFIX}stop:{item["id"]}'))
        rows.append(row)
    nav = []
    if thread.get('has_more'):        # сайт отдаёт последние вопросы; дальше — более ранние
        nav.append(_button(BTN_BACK, f'{HIST_PREFIX}open:{thread_id}:{int(thread.get("next_offset") or 0)}'))
    if offset > 0:
        nav.append(_button(BTN_FORWARD, f'{HIST_PREFIX}open:{thread_id}:{max(offset - PAGE, 0)}'))
    if nav:
        rows.append(nav)
    rows.append([_button(BTN_SELECT, f'{HIST_PREFIX}sel:{thread_id}'), _button(BTN_LIST, f'{HIST_PREFIX}page:0:0')])
    return {'inline_keyboard': rows}


def open_thread(svc, chat_id: str, tg_user_id: str, thread_id: str, *, offset: int = 0,
                callback_id: str = '') -> None:
    """Страница беседы: короткие вопросы с автором и кнопки, полный текст — по кнопке вопроса."""
    try:
        page = _history(svc, 'thread', tg_user_id, chat_id, thread_id=thread_id, offset=max(offset, 0),
                        limit=PAGE)
    except SiteError as exc:
        _fail(svc, chat_id, callback_id, exc)
        return
    thread = page.get('thread') or {}
    questions = [q for q in thread.get('questions') or [] if isinstance(q, dict) and q.get('id')]
    if not questions or not thread.get('id'):
        svc.tg.send_plain(chat_id, HIST_MISSING_TEXT)
        _answer(svc, callback_id)
        return
    svc.tg.send_plain(chat_id, _thread_text(questions), reply_markup=_thread_markup(thread, questions, offset))
    _answer(svc, callback_id)


def show_question(svc, chat_id: str, tg_user_id: str, qid: str, callback_id: str = '') -> None:
    """Вопрос целиком по его id: ответ, графики и отчёты текстом, кнопки оригиналов и остановки."""
    try:
        item = _history(svc, 'question', tg_user_id, chat_id, qid=qid).get('question') or {}
    except SiteError as exc:
        _fail(svc, chat_id, callback_id, exc)
        return
    if not item.get('id'):
        _answer(svc, callback_id, 'Вопрос не найден')
        return
    rows = [[_button(_short(BTN_FILE.format(name=f.get('name') or 'вложение'), 60),
                     f'{HIST_PREFIX}file:{item["id"]}:{f["n"]}')]
            for f in item.get('files') or []
            if isinstance(f, dict) and f.get('available') and isinstance(f.get('n'), int)]
    if item.get('can_stop'):
        rows.append([_button(BTN_STOP, f'{HIST_PREFIX}stop:{item["id"]}')])
    if item.get('thread_id'):
        rows.append([_button(BTN_SELECT, f'{HIST_PREFIX}sel:{item["thread_id"]}'),
                     _button('К вопросам беседы', f'{HIST_PREFIX}open:{item["thread_id"]}:0')])
    _send_text(svc, chat_id, history_view.turn_text(item) or 'Вопрос без текста.', name=f'{item["id"]}.txt',
               reply_markup={'inline_keyboard': rows} if rows else None)
    _answer(svc, callback_id)


def send_file(svc, chat_id: str, tg_user_id: str, qid: str, n: int, callback_id: str = '') -> None:
    """Оригинал вложения: сайт отдаёт его только при действующем доступе (проверка в этом вызове)."""
    try:
        found = _history(svc, 'file', tg_user_id, chat_id, qid=qid, n=n).get('file') or {}
    except SiteError as exc:
        _fail(svc, chat_id, callback_id, exc)
        return
    try:
        data = base64.b64decode(str(found.get('data') or ''), validate=True)
    except ValueError:
        data = b''
    if not data:
        _answer(svc, callback_id, 'Оригинал файла недоступен')
        return
    sent = svc.tg.send_document(chat_id, data, str(found.get('name') or 'file'), str(found.get('mime') or ''))
    _answer(svc, callback_id, 'Отправил файл' if sent is not None else 'Telegram не принял файл')


# ------------------------------------------------------------------ действия

def reset(svc, chat_id: str, tg_user_id: str, callback_id: str = '') -> None:
    """Новая беседа: выбор беседы на сайте сброшен. Повтор того же нажатия сайт узнаёт по event_id."""
    body = {'event_id': f'c:{callback_id}'} if callback_id else {}
    try:
        _history(svc, 'new', tg_user_id, chat_id, **body)
    except SiteError as exc:
        _fail(svc, chat_id, callback_id, exc)
        return
    svc.tg.send_plain(chat_id, HIST_NEW_TEXT)
    _answer(svc, callback_id)


def select(svc, chat_id: str, tg_user_id: str, thread_id: str, callback_id: str = '') -> None:
    try:
        _history(svc, 'select', tg_user_id, chat_id, thread_id=thread_id)
    except SiteError as exc:
        _fail(svc, chat_id, callback_id, exc)
        return
    svc.tg.send_plain(chat_id, HIST_SELECTED_TEXT)
    _answer(svc, callback_id)


def stop(svc, chat_id: str, tg_user_id: str, qid: str, callback_id: str = '') -> None:
    """Остановить ход может только его автор — это проверяет сайт (403 чужому)."""
    try:
        _history(svc, 'stop', tg_user_id, chat_id, qid=qid)
    except SiteError as exc:
        _fail(svc, chat_id, callback_id, exc)
        return
    _answer(svc, callback_id, HIST_STOPPED_TEXT)


# ------------------------------------------------------------------ входные точки

def command(svc, chat_id: str, tg_user_id: str, private: bool, query: str = '') -> None:
    """/history (и /start history): в группе — только безопасная ссылка в личку."""
    if not private:
        link = f'https://t.me/{svc.username or settings.BOT_USERNAME}?start=history'
        svc.tg.send_plain(chat_id, GROUP_LINK_TEXT.format(link=link))
        return
    query = ' '.join(str(query or '').split())[:QUERY_MAX]
    if query.casefold() in NEW_WORDS:
        reset(svc, chat_id, tg_user_id)
        return
    mine = query.casefold() in MINE_WORDS
    _save_search(svc, chat_id, '' if mine else query)
    show_list(svc, chat_id, tg_user_id, mine=mine)


def callback(svc, query, chat_id: str, tg_user_id: str, private: bool) -> bool:
    """Кнопки «hist:…». True — нажатие наше; чужие callback_data не трогаем."""
    if isinstance(query, dict):
        data, callback_id = str(query.get('data') or ''), str(query.get('id') or '')
    else:
        data, callback_id = str(query or ''), ''
    if not data.startswith(HIST_PREFIX):
        return False
    if not private:
        _answer(svc, callback_id, 'История Research — только в личной переписке с ботом')
        return True
    action, *args = data[len(HIST_PREFIX):].split(':')

    def number(position: int) -> Optional[int]:
        try:
            value = int(args[position])
        except (IndexError, ValueError):
            return None
        return value if value >= 0 else None

    first = args[0] if args else ''
    if action == 'page':
        show_list(svc, chat_id, tg_user_id, offset=number(0) or 0, mine=number(1) == 1, callback_id=callback_id)
    elif action == 'open' and first:
        open_thread(svc, chat_id, tg_user_id, first, offset=number(1) or 0, callback_id=callback_id)
    elif action == 'q' and first:
        show_question(svc, chat_id, tg_user_id, first, callback_id=callback_id)
    elif action == 'file' and first and number(1) is not None:
        send_file(svc, chat_id, tg_user_id, first, number(1), callback_id=callback_id)
    elif action == 'stop' and first:
        stop(svc, chat_id, tg_user_id, first, callback_id=callback_id)
    elif action == 'sel' and first:
        select(svc, chat_id, tg_user_id, first, callback_id=callback_id)
    elif action == 'new':
        reset(svc, chat_id, tg_user_id, callback_id=callback_id)
    else:
        _answer(svc, callback_id)
    return True
