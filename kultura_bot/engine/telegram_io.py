"""Telegram для бота: приём (getUpdates), ответы, «печатает…», файлы из сообщений.

Сервер бота в Амстердаме ходит к api.telegram.org напрямую (обход блокировок, как у ботов
сайта в России, ему не нужен). Апдейты бот забирает сам (long polling): вебхук потребовал
бы открытого порта на сервере.

Токен в журнал не попадает: он есть в адресе запроса, поэтому в журнал пишутся только
метод и вид ошибки, а не текст исключения requests (в нём адрес целиком).

Ответ модели (Markdown) режется на части и переводится в HTML Telegram (formatting.py);
Telegram не принял разметку или часть вышла длиннее его предела (4096) — она уходит
простым текстом кусками. Telegram просит подождать (429) — бот ждёт retry_after (не
дольше 30 с) и шлёт ещё раз.

Богатое сообщение (2026-11-06, engine/rich.py): sendRichMessage с готовыми блоками; не
принято — вызывающий шлёт обычным (send_rich возвращает и причину). Черновик «бот работает»
— sendRichMessageDraft (только личка, живёт ~30 с, обновляется чаще); кнопка «Остановить»
у черновика присылает апдейт stopped_message_generation. Кнопки следующего шага и выбор вида
ответов — callback_query (answer_callback).

Профиль бота (2026-11-06, имя «kultura.research» с 2026-11-07): имя и описания — getMy*/setMy* (get_profile,
set_profile), фото — setMyProfilePhoto только новым файлом (attach://, multipart): JPEG или живая
аватарка — видео MPEG4 (с 2026-11-07).
"""
import json
import logging
import threading
import time
from typing import Any, Dict, List, Optional

import requests

from kultura_bot import settings
from kultura_bot.engine import formatting

log = logging.getLogger('kultura-bot')

API = 'https://api.telegram.org'
POLL_TIMEOUT = 25                    # long poll getUpdates, с
CONNECT_TIMEOUT_S = 10
FILE_TIMEOUT_S = 60
RETRY_AFTER_MAX_S = 30               # Telegram просит подождать (429) — ждём не дольше
PHOTO_TIMEOUT_S = 30                 # загрузка фото профиля
# Поле профиля -> (прочитать, поставить). Имя поля — и параметр метода, и поле ответа Bot API.
PROFILE_METHODS = {
    'name': ('getMyName', 'setMyName'),
    'short_description': ('getMyShortDescription', 'setMyShortDescription'),
    'description': ('getMyDescription', 'setMyDescription'),
}
HTTP_TIMEOUT = POLL_TIMEOUT + 10
ALLOWED_UPDATES = ['message', 'callback_query', 'stopped_message_generation', 'message_reaction']


class TelegramIO:
    def __init__(self, token: str):
        self.token = token
        self._local = threading.local()      # requests.Session — своя у каждого потока

    def _session(self) -> requests.Session:
        session = getattr(self._local, 'session', None)
        if session is None:
            session = self._local.session = requests.Session()
        return session

    def call(self, method: str, payload: Optional[Dict[str, Any]] = None, timeout: int = 8):
        """Метод Bot API: ответ Telegram (dict) или None — нет связи."""
        try:
            resp = self._session().post(f'{API}/bot{self.token}/{method}', json=payload or {},
                                        timeout=(CONNECT_TIMEOUT_S, timeout))
        except requests.RequestException as exc:
            log.warning('[BOT] Telegram %s: нет связи (%s)', method, type(exc).__name__)
            return None
        try:
            data = resp.json()
        except ValueError:
            return {'ok': False, 'error_code': resp.status_code, 'description': f'HTTP {resp.status_code}'}
        return data if isinstance(data, dict) else {'ok': False, 'description': 'ответ не объект'}

    # ---------------------------------------------------------------- служебное

    def get_me(self) -> Optional[Dict[str, Any]]:
        return self.call('getMe')

    def delete_webhook(self) -> Optional[Dict[str, Any]]:
        # Без drop_pending_updates: накопленные вопросы бот прочтёт.
        return self.call('deleteWebhook', {'drop_pending_updates': False})

    def get_commands(self, scope: Optional[Dict[str, Any]] = None,
                     language_code: str = '') -> Optional[List[Dict[str, str]]]:
        """Меню команд, как его сейчас хранит Telegram: общее или своё у вида чатов, чата, языка
        (scope, language_code); [] — своего нет; None — не узнали."""
        data = self.call('getMyCommands', _scoped(scope, language_code))
        if not data or not data.get('ok') or not isinstance(data.get('result'), list):
            return None
        return [{'command': str(c.get('command') or ''), 'description': str(c.get('description') or '')}
                for c in data['result'] if isinstance(c, dict)]

    def delete_commands(self, scope: Optional[Dict[str, Any]] = None, language_code: str = '') -> str:
        """Удалить своё меню вида чатов, чата или языка — там будет общее. '' — получилось."""
        return _outcome(self.call('deleteMyCommands', _scoped(scope, language_code)))

    def get_menu_button(self, chat_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Кнопка «Меню» (общая или у личного чата): {type: default | commands | web_app, …}; None — не узнали."""
        data = self.call('getChatMenuButton', {'chat_id': chat_id} if chat_id else {})
        if not data or not data.get('ok') or not isinstance(data.get('result'), dict):
            return None
        return data['result']

    def reset_menu_button(self, chat_id: Optional[str] = None) -> str:
        """Кнопка «Меню» — список команд (вместо мини-приложения). '' — получилось."""
        payload: Dict[str, Any] = {'menu_button': {'type': 'commands'}}
        if chat_id:
            payload['chat_id'] = chat_id
        return _outcome(self.call('setChatMenuButton', payload))

    def set_commands(self, commands: Optional[List[Dict[str, str]]] = None) -> str:
        """Меню команд (settings.MENU): '' — получилось, иначе — что ответил Telegram."""
        return _outcome(self.call('setMyCommands', {'commands': menu_commands() if commands is None else commands}))

    # ---------------------------------------------------------------- профиль бота

    def get_profile(self, field: str) -> Optional[str]:
        """Имя или описание бота, как его сейчас показывает Telegram; None — не узнали."""
        data = self.call(PROFILE_METHODS[field][0])
        if not data or not data.get('ok'):
            return None
        return str((data.get('result') or {}).get(field) or '')

    def set_profile(self, field: str, value: str) -> str:
        """Поставить имя или описание: '' — получилось, иначе — что ответил Telegram."""
        return _outcome(self.call(PROFILE_METHODS[field][1], {field: value}, timeout=20))

    def set_profile_photo(self, data: bytes, *, animated: bool = False, main_frame_s: float = 0.0) -> str:
        """Фото профиля бота: '' — получилось, иначе — что ответил Telegram. Telegram берёт его
        только новым файлом (attach://, multipart): картинку — JPEG (type static), живую аватарку —
        видео MPEG4 (type animated; main_frame_s — кадр для мест, где видео не играет)."""
        if animated:
            photo = {'type': 'animated', 'animation': 'attach://avatar', 'main_frame_timestamp': float(main_frame_s)}
            upload = ('avatar.mp4', data, 'video/mp4')
        else:
            photo = {'type': 'static', 'photo': 'attach://avatar'}
            upload = ('avatar.jpg', data, 'image/jpeg')
        try:
            resp = self._session().post(
                f'{API}/bot{self.token}/setMyProfilePhoto',
                data={'photo': json.dumps(photo)}, files={'avatar': upload},
                timeout=(CONNECT_TIMEOUT_S, PHOTO_TIMEOUT_S))
        except requests.RequestException as exc:
            log.warning('[BOT] Telegram setMyProfilePhoto: нет связи (%s)', type(exc).__name__)
            return _outcome(None)
        try:
            data = resp.json()
        except ValueError:
            data = {'ok': False, 'description': f'HTTP {resp.status_code}'}
        return _outcome(data if isinstance(data, dict) else None)

    def get_updates(self, offset: Optional[int]) -> Optional[Dict[str, Any]]:
        payload: Dict[str, Any] = {'timeout': POLL_TIMEOUT, 'allowed_updates': ALLOWED_UPDATES}
        if offset is not None:
            payload['offset'] = offset
        return self.call('getUpdates', payload, timeout=HTTP_TIMEOUT)

    def typing(self, chat_id: str) -> None:
        self.call('sendChatAction', {'chat_id': chat_id, 'action': 'typing'}, timeout=5)

    # ---------------------------------------------------------------- ответы

    def _send(self, payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """sendMessage; Telegram просит подождать (429) — ждём (не дольше 30 с) и шлём ещё раз."""
        data = self.call('sendMessage', payload, timeout=20)
        if data and not data.get('ok') and data.get('error_code') == 429:
            wait = (data.get('parameters') or {}).get('retry_after') or 1
            time.sleep(min(float(wait), RETRY_AFTER_MAX_S))
            data = self.call('sendMessage', payload, timeout=20)
        return data

    def send_html(self, chat_id: str, text_html: str, *, fallback_text: str = '',
                  reply_to: Optional[int] = None,
                  reply_markup: Optional[Dict[str, Any]] = None) -> Optional[int]:
        """Одно сообщение HTML. Разметку не приняли или текст длиннее предела Telegram — простым
        текстом, кусками (кнопки — у первого куска). message_id первого ушедшего или None."""
        payload: Dict[str, Any] = {'chat_id': chat_id, 'text': text_html, 'parse_mode': 'HTML',
                                   'link_preview_options': {'is_disabled': True}}
        if reply_to:
            payload['reply_parameters'] = {'message_id': reply_to, 'allow_sending_without_reply': True}
        if reply_markup:
            payload['reply_markup'] = reply_markup
        data = self._send(payload) if len(text_html) <= formatting.TELEGRAM_MAX else \
            {'ok': False, 'description': 'message is too long'}
        if data and data.get('ok'):
            return (data.get('result') or {}).get('message_id')
        description = str((data or {}).get('description') or '').lower()
        if data and ('parse' in description or 'too long' in description):
            payload.pop('parse_mode', None)
            text = fallback_text or text_html
            first = None
            for start in range(0, len(text), formatting.TELEGRAM_MAX):
                payload['text'] = text[start:start + formatting.TELEGRAM_MAX]
                data = self._send(payload)
                if data and data.get('ok') and first is None:
                    first = (data.get('result') or {}).get('message_id')
                payload.pop('reply_parameters', None)          # ответом — только первый кусок
                payload.pop('reply_markup', None)              # кнопки — только у первого
            if first is not None:
                return first
        log.warning('[BOT] сообщение не ушло в чат %s: %s', chat_id, (data or {}).get('description'))
        return None

    def send_markdown(self, chat_id: str, markdown: str, *, reply_to: Optional[int] = None,
                      reply_markup: Optional[Dict[str, Any]] = None) -> List[int]:
        """Ответ модели: части по formatting.LIMIT, каждая — HTML; кнопки (reply_markup) — под
        последней частью. Вернуть message_id отправленных."""
        sent: List[int] = []
        parts = formatting.split(markdown)
        for n, part in enumerate(parts):
            message_id = self.send_html(chat_id, formatting.to_html(part), fallback_text=formatting.plain(part),
                                        reply_to=reply_to if n == 0 else None,
                                        reply_markup=reply_markup if n == len(parts) - 1 else None)
            if message_id is not None:
                sent.append(message_id)
        return sent

    def send_plain(self, chat_id: str, text: str, *, reply_to: Optional[int] = None,
                   reply_markup: Optional[Dict[str, Any]] = None) -> Optional[int]:
        import html
        return self.send_html(chat_id, html.escape(text, quote=False), fallback_text=text, reply_to=reply_to,
                              reply_markup=reply_markup)

    def send_document(self, chat_id: str, data: bytes, filename: str, mime: str = '', *,
                      caption: str = '', reply_to: Optional[int] = None) -> Optional[int]:
        """Файл документом (sendDocument, multipart): оригинал вложения или длинный текст истории .txt.
        message_id или None — не ушёл (сеть, отказ Telegram)."""
        payload: Dict[str, Any] = {'chat_id': str(chat_id)}
        if caption:
            payload['caption'] = caption[:1024]
        if reply_to:
            payload['reply_parameters'] = json.dumps({'message_id': reply_to, 'allow_sending_without_reply': True})
        upload = (filename or 'file', data, mime or 'application/octet-stream')
        try:
            resp = self._session().post(f'{API}/bot{self.token}/sendDocument', data=payload,
                                        files={'document': upload}, timeout=(CONNECT_TIMEOUT_S, FILE_TIMEOUT_S))
        except requests.RequestException as exc:
            log.warning('[BOT] Telegram sendDocument: нет связи (%s)', type(exc).__name__)
            return None
        try:
            answer = resp.json()
        except ValueError:
            answer = {'ok': False, 'description': f'HTTP {resp.status_code}'}
        if isinstance(answer, dict) and answer.get('ok'):
            return (answer.get('result') or {}).get('message_id')
        log.warning('[BOT] файл не ушёл в чат %s: %s', chat_id, _outcome(answer if isinstance(answer, dict) else None))
        return None

    # ---------------------------------------------------------------- богатые сообщения (engine/rich.py)

    def _call_429(self, method: str, payload: Dict[str, Any], timeout: int = 20) -> Optional[Dict[str, Any]]:
        data = self.call(method, payload, timeout=timeout)
        if data and not data.get('ok') and data.get('error_code') == 429:
            wait = (data.get('parameters') or {}).get('retry_after') or 1
            time.sleep(min(float(wait), RETRY_AFTER_MAX_S))
            data = self.call(method, payload, timeout=timeout)
        return data

    def send_rich(self, chat_id: str, rich_message: Dict[str, Any], *, reply_to: Optional[int] = None,
                  reply_markup: Optional[Dict[str, Any]] = None):
        """Богатое сообщение. Вернуть (message_id, причина отказа): (id, '') — ушло; (None, текст) —
        Telegram отказал (шлём обычным); (None, 'unknown') — ответа нет, сообщение могло дойти."""
        payload: Dict[str, Any] = {'chat_id': chat_id, 'rich_message': rich_message}
        if reply_to:
            payload['reply_parameters'] = {'message_id': reply_to, 'allow_sending_without_reply': True}
        if reply_markup:
            payload['reply_markup'] = reply_markup
        data = self._call_429('sendRichMessage', payload)
        if data is None:
            return None, 'unknown'
        if data.get('ok'):
            return (data.get('result') or {}).get('message_id'), ''
        reason = str(data.get('description') or data.get('error_code') or 'отказ')
        log.warning('[BOT] богатое сообщение не ушло в чат %s: %s', chat_id, reason)
        return None, reason

    def send_rich_draft(self, chat_id: str, draft_id: int, rich_message: Dict[str, Any], *,
                        can_stop: bool = False) -> bool:
        """Черновик (только личка): показать или обновить; True — принят."""
        payload: Dict[str, Any] = {'chat_id': int(chat_id), 'draft_id': int(draft_id), 'rich_message': rich_message}
        if can_stop:
            payload['can_stop'] = True
        data = self.call('sendRichMessageDraft', payload, timeout=8)
        return bool(data and data.get('ok'))

    def answer_callback(self, callback_id: str, text: str = '') -> None:
        payload: Dict[str, Any] = {'callback_query_id': callback_id}
        if text:
            payload['text'] = text[:200]
        self.call('answerCallbackQuery', payload, timeout=5)

    def edit_plain(self, chat_id: str, message_id: int, text: str) -> bool:
        """Заменить текст обычного сообщения (кнопки под ним уходят)."""
        import html
        data = self.call('editMessageText', {'chat_id': chat_id, 'message_id': message_id,
                                             'text': html.escape(text, quote=False), 'parse_mode': 'HTML',
                                             'link_preview_options': {'is_disabled': True}}, timeout=8)
        return bool(data and data.get('ok'))

    # ---------------------------------------------------------------- прогресс (engine/progress.py)

    def send_status(self, chat_id: str, text_html: str, *, reply_to: Optional[int] = None) -> Optional[int]:
        """Сообщение о прогрессе (HTML). message_id или None."""
        return self.send_html(chat_id, text_html, reply_to=reply_to)

    def edit_status(self, chat_id: str, message_id: int, text_html: str) -> bool:
        """Поправить сообщение о прогрессе. Telegram отказал (в том числе «не изменилось») — False."""
        data = self.call('editMessageText', {'chat_id': chat_id, 'message_id': message_id, 'text': text_html,
                                             'parse_mode': 'HTML', 'link_preview_options': {'is_disabled': True}},
                         timeout=8)
        return bool(data and data.get('ok'))

    def delete_message(self, chat_id: str, message_id: int) -> bool:
        data = self.call('deleteMessage', {'chat_id': chat_id, 'message_id': message_id}, timeout=8)
        return bool(data and data.get('ok'))

    # ---------------------------------------------------------------- файлы

    def download(self, file_id: str, max_bytes: int) -> Optional[bytes]:
        """Файл из сообщения (фото, документ): getFile + скачивание. None — не вышло или велик.

        Размер проверяется по мере чтения: больше max_bytes — None, файл целиком в память
        не берётся."""
        info = self.call('getFile', {'file_id': file_id}, timeout=15)
        if not info or not info.get('ok'):
            return None
        result = info.get('result') or {}
        size = result.get('file_size') or 0
        path = str(result.get('file_path') or '').lstrip('/')
        if not path or (size and size > max_bytes):
            return None
        try:
            with self._session().get(f'{API}/file/bot{self.token}/{path}', stream=True,
                                     timeout=(CONNECT_TIMEOUT_S, FILE_TIMEOUT_S)) as resp:
                if resp.status_code != 200:
                    return None
                data = bytearray()
                for chunk in resp.iter_content(64 * 1024):
                    data.extend(chunk)
                    if len(data) > max_bytes:
                        return None
                return bytes(data)
        except requests.RequestException as exc:
            log.warning('[BOT] файл из сообщения не скачался (%s)', type(exc).__name__)
            return None


def _outcome(data: Optional[Dict[str, Any]]) -> str:
    """Ответ Telegram на «поставь»: '' — получилось, иначе — коротко, что не так (без токена)."""
    if data is None:
        return 'нет связи с Telegram'
    if data.get('ok'):
        return ''
    return str(data.get('description') or data.get('error_code') or 'Telegram отказал')[:200]


def menu_commands() -> List[Dict[str, str]]:
    """Меню команд для setMyCommands — из settings.MENU, в том же порядке (2026-11-06). Быстрый ответ
    выключен (settings.FAST_MODE = False) — его команды в меню нет."""
    return [{'command': item['command'], 'description': item['description']} for item in settings.MENU
            if settings.FAST_MODE or item['command'] != settings.FAST_COMMAND]


def _scoped(scope: Optional[Dict[str, Any]], language_code: str) -> Dict[str, Any]:
    payload: Dict[str, Any] = {}
    if scope:
        payload['scope'] = scope
    if language_code:
        payload['language_code'] = language_code
    return payload
