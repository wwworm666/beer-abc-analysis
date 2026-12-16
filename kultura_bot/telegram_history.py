"""Site-side operations for the private Telegram history menu and the shared question queue."""
import base64
import re

from core.mcp import db
from kultura_bot import access, web


class HistoryDenied(ValueError):
    pass


def _event(value):
    if not isinstance(value, str) or not re.fullmatch(r'[mc]:[A-Za-z0-9_-]{1,100}', value):
        raise ValueError('Неверный номер сообщения или кнопки')
    return value


def _set_thread(chat, thread_id, event_id=''):
    # A Telegram /new can arrive more than once, even after the next question.
    from kultura_bot import history_import
    web._ensure()
    with db.write() as conn:
        if thread_id:
            thread_id = history_import.resolve(conn, thread_id)
            if not web.valid_id(thread_id, 't') or not conn.execute(
                    'SELECT 1 FROM bot_web_questions WHERE thread_id=? LIMIT 1', (thread_id,)).fetchone():
                raise ValueError('Беседа удалена')
            conn.execute('INSERT OR REPLACE INTO research_selection VALUES (?,?)', (chat, thread_id))
        else:
            if event_id:
                key = f'telegram:{chat}:{_event(event_id)}'
                if not conn.execute('INSERT OR IGNORE INTO research_events VALUES (?,?)', (key, 'new')).rowcount:
                    return
            conn.execute('DELETE FROM research_selection WHERE chat_id=?', (chat,))


def dispatch(action, data):
    tg = str(data.get('tg_user_id') or '')
    chat = str(data.get('chat_id') or '')
    if not re.fullmatch(r'[1-9][0-9]{0,19}', tg) or not re.fullmatch(r'-?[1-9][0-9]{0,19}', chat):
        raise ValueError('Нужны числовые идентификаторы Telegram')
    private = chat == tg
    if not private and (not chat.startswith('-') or action not in ('ask', 'new')):
        raise HistoryDenied('Общая история доступна в личной переписке с ботом')
    actor = access.actor_for(tg)
    if not actor:
        raise HistoryDenied('Доступ к Research отозван')
    if action == 'list':
        return web.thread_page(actor, data)
    if action == 'thread':
        found = web.thread(actor, data.get('thread_id'), offset=int(data.get('offset') or 0),
                           limit=int(data.get('limit') or 5))
        if not found:
            raise ValueError('Беседа или страница не найдена')
        return {'thread': found}
    if action == 'question':
        found = web.get(actor, data.get('qid'))
        if not found:
            raise ValueError('Вопрос удалён')
        return {'question': found}
    if action == 'select':
        if not web.valid_id(data.get('thread_id'), 't'):
            raise ValueError('Нет такой беседы')
        _set_thread(chat, data['thread_id'])
        return {'ok': True}
    if action == 'new':
        _set_thread(chat, None, data.get('event_id') or '')
        return {'ok': True}
    if action == 'stop':
        if not web.stop(actor, data.get('qid')):
            raise HistoryDenied('Остановить вопрос может его автор')
        return {'ok': True}
    if action == 'file':
        item = web.user_file(actor, data.get('qid'), int(data.get('n', -1)))
        if not item:
            raise ValueError('Оригинал файла недоступен')
        return {'file': {'name': item['name'], 'mime': item['mime'],
                         'data': base64.b64encode(item['data']).decode('ascii')}}
    if action != 'ask':
        raise ValueError('Неизвестное действие истории')
    event = _event(data.get('event_id'))
    source = data.get('source_kind') or 'message'
    if source not in ('message', 'button', 'menu'):
        raise ValueError('Неизвестный источник вопроса')
    mid = int(data.get('message_id') or 0)
    if mid <= 0 or (event.startswith('m:') and event != f'm:{mid}'):
        raise ValueError('Неверный номер сообщения')
    delivery = {'chat_id': chat, 'message_id': mid, 'chat_type': 'private' if private else 'group',
                'reply_to_message_id': int(data.get('reply_to_message_id') or 0), 'source_kind': source,
                'reply_hint': str(data.get('reply_hint') or '')[:web.QUESTION_MAX]}
    item = web.ask(actor, data.get('question'), mode=data.get('mode', 'answer'), fast=bool(data.get('fast')),
                   model=data.get('model') or '', effort=data.get('effort') or '',
                   request_id=event, delivery=delivery, files=data.get('files'))
    return {'question': {key: item[key] for key in ('id', 'thread_id', 'status')}}
