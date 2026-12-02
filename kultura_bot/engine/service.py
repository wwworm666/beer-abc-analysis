"""Сервер бота в работе: настройки с сайта, опрос Telegram, очередь разговоров, ответы, отчёт.

## Запуск

python -m kultura_bot (main.py) на сервере в Амстердаме — systemd-служба kultura-bot
(kultura_bot/deploy/). Один процесс: опрос Telegram — в основном потоке, ответы — в пуле
потоков (settings.MAX_PARALLEL_DIALOGS). Остановка (выкладка, перезагрузка): начатые
ответы доводятся до конца, ждавшие очереди остаются в базе — после запуска их чаты
получают «повторите вопрос».

## Настройки — с сайта

Раз в CONFIG_EVERY_S сервер спрашивает сайт (GET /api/bot/config): токен Telegram, ключ
Anthropic, пауза, имя бота. Владелец меняет их на странице «Доступ агентов» — сервер
подхватывает без перезапуска. Сменился ключ Anthropic — сервер сразу проверяет его
(бесплатный список моделей), ошибка видна на странице. Сайт отверг ключ сервера (новая
команда установки или ключ отозван) — бот замолкает.

## Когда бот слушает Telegram

Есть токен и ключ, не пауза. До этого сообщения не забираются: если токеном пользуется
другая программа (старый бот), она работает как работала. Ключи появились — бот снимает
вебхук (без сброса очереди), ставит команды /new и /help и забирает сообщения сам
(getUpdates). Telegram отвечает 409 — токеном пользуется ещё одна программа: состояние
conflict на странице, пока её не остановят.

## Сообщение

1. Только личка и группы (в группе — если к боту обратились: @имя, ответ на его
   сообщение, команда /…@имя). Свои сообщения и сообщения ботов — мимо.
2. /start <код> — привязка Telegram к администратору сайта (сайт: POST /api/bot/link).
3. Кто пишет — спрашиваем сайт (GET /api/bot/actor/<id>?username=&name=, ответ помнится
   ACTOR_CACHE_S): привязанный активный администратор или человек из списка ников владельца
   (settings.TELEGRAM_USERNAMES, 2026-11-09: ник из сообщения нужен сайту, чтобы узнать его в
   первый раз; /start без кода — справка), иначе одна фраза «закрытый бот» (в личке, не чаще
   раза в REFUSAL_EVERY_S) и всё.
4. /new — новый диалог (в очереди чата); /help — что умеет бот; /research <вопрос> (прежнее
   имя — /report, settings.REPORT_ALIASES) или сообщение со слова из settings.REPORT_WORDS
   («отчёт: …», «исследуй …») — режим отчёта; /fast <вопрос> — этот вопрос в быстром режиме.
5. Вопрос (текст, фото, PDF) — в очередь чата: в одном чате по порядку, разных чатов
   одновременно — не больше settings.MAX_PARALLEL_DIALOGS. Вопрос записан сразу
   (queued): остановка сервера не потеряет его молча.

## Ответ

Права проверяются ещё раз (привязку могли снять, пока вопрос ждал). Диалог чата
продолжается, если с прошлого вопроса прошло меньше settings.DIALOG_IDLE_MINUTES,
инструкции и инструменты те же (отпечаток каталога) и история короче settings.DIALOG_MAX_CHARS;
иначе — новый, с пометкой в начале ответа. Пока модель думает, в чате «печатает…».
Графики модель отправляет сама (common_chart_send — их рисует и шлёт сайт). Ошибка
Anthropic — понятный текст в чат (claude.describe_error); дневной предел — «лимит на
сегодня».

## Вид ответа (решения владельца 2026-10-24, docs/kultura-bot.md «Как выглядит ответ»)

- обычный вопрос — один пузырь: текст модели или подпись к графику (её пишет модель в
  common_chart_send). Пустой текст после графика или отчёта — второго сообщения нет
  (только строка цены, пока она включена: settings.SHOW_COST);
- «Как считается» — блок «>> Как считается» в конце ответа (formatting.split_how): сервер
  вырезает его, сохраняет запиской на сайте (POST /api/bot/note) и ставит ссылку в конец
  ответа или кнопку под ним (kultura_bot/links.py). Сайт не ответил — блок остаётся
  свёрнутой цитатой;
- режим отчёта (/research, «отчёт: …») — предел settings.REPORT_BUDGET_USD и
  REPORT_MAX_TOOL_ROUNDS шагов, в служебной строке «режим: отчёт»: модель собирает страницу
  common_report_send, в чат уходит выжимка с кнопкой «Открыть отчёт».

## Богатые сообщения (решение владельца 2026-11-06, docs/kultura-bot.md «Богатые сообщения»)

Вид ответов выбирают в каждом чате командой /rich: бот присылает три примера в новом виде и
спрашивает кнопками, как они показались (выбор хранит сайт — по нему он шлёт и графики).
В чате с новым видом (chat_rich):
- ответ — одно богатое сообщение (engine/rich.py): заголовок, таблица, «Как считается»
  свёрнутым блоком прямо в сообщении (без записки на сайте), подвал, кнопки; служебная строка
  говорит модели «оформление: богатое сообщение» (prompts/bot.md). Telegram отказал — тот же
  ответ прежним видом; текст ответа — в своей базе (store.save_sent): у богатого сообщения в
  Telegram нет поля text, а ответ на него — продолжение той работы;
- в личке, пока бот работает, — черновик «Думаю…» с кнопкой «Остановить» (progress.Reporter);
  нажали — работа останавливается до следующего шага (agent.Stopped), диалог не пишется.

Кнопки следующего шага («[[По дням]]» в ответе, formatting.split_buttons) — в обоих видах;
нажатие — новый вопрос с текстом кнопки ответом на то сообщение (callback «ask:…»).

## Отчёт сайту

Состояние (starting, waiting, paused, running, conflict, error, stopped, последняя ошибка
Claude) и расход с прошлого отчёта уходят сайту при изменении и раз в HEARTBEAT_S
(POST /api/bot/report). Страница считает сервер «не отвечающим», если отчёта нет дольше
трёх минут. Отчёт не дошёл — расход копится до следующего.
"""
import base64
import dataclasses
import hashlib
import json
import logging
import os
import re
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any, Dict, List, Optional

from kultura_bot import links, rich_demo, settings
from kultura_bot.engine import agent, claude, config, formatting, gateway, journal, progress, providers, report_text, rich, tools
from kultura_bot.engine.site import SiteError
from kultura_bot.engine.store import is_telegram_chat, msk_day, msk_now
from kultura_bot.engine import telegram_io
from kultura_bot.engine.telegram_io import TelegramIO

log = logging.getLogger('kultura-bot')

CONFIG_EVERY_S = 30              # как часто спрашивать сайт о токене, ключе и паузе
IDLE_RECHECK_S = 30              # нет ключей или пауза — проверять настройки раз в 30 с
CONFLICT_RETRY_S = 15            # токеном пользуется другая программа — пробовать снова
HEARTBEAT_S = 60                 # отчёт сайту не реже раза в минуту
ACTOR_CACHE_S = 60               # ответ сайта «кто пишет» помнится минуту
FORMAT_CACHE_S = 60              # вид ответов в чате (/rich) помнится минуту
PRESS_DEDUP_S = 15               # двойное нажатие кнопки следующего шага — один вопрос
DEMO_DRAFT_ID = 1                # черновик «Готовлю примеры…» команды /rich
FLUSH_RETRY_S = 60               # журнал: сайт не принял записи — следующая попытка не раньше
JOURNAL_BATCH = 20               # журнал: записей в одном запросе к сайту
REFUSAL_EVERY_S = 3600           # незнакомцу «закрытый бот» — не чаще раза в час
INTERRUPTED_MAX_AGE_S = 1800     # сообщить об оборванном ответе, если вопрос моложе 30 минут
PHOTO_MIME = 'image/jpeg'        # Telegram пережимает фото в JPEG
IMAGE_MAX_BYTES = 3_750_000      # Claude API: картинка до 5 МБ в base64 = 3,75 МБ файла
DOCUMENT_MIMES = {'application/pdf': 'document', 'image/jpeg': 'image', 'image/png': 'image',
                  'image/webp': 'image', 'image/gif': 'image'}
BUSINESS_DAY_SHIFT = timedelta(hours=6)    # рабочие сутки бара длятся до 06:00 МСК (core/msk_time.py)

def menu_section(command: Optional[str]) -> Optional[Dict[str, Any]]:
    """Раздел меню с готовыми вопросами (settings.MENU) по команде: /sales, /stock, /staff, /content."""
    for item in settings.MENU:
        if item.get('questions') and item['command'] == command:
            return item
    return None


def _lower_first(text: str) -> str:
    return text[:1].lower() + text[1:]


def _help_text() -> str:
    """/help и /start: разделы меню — из settings.MENU, чтобы справка не отставала от меню."""
    sections = '\n'.join(f'/{item["command"]} — {_lower_first(item["description"])}'
                         for item in settings.MENU if item.get('questions'))
    fast = (f'/{settings.FAST_COMMAND} вопрос — быстрый ответ, если поддерживается выбранным подключением. Цена зависит от провайдера. '
            'Без команды — обычная скорость.\n') if settings.FAST_MODE else ''
    return ('Я kultura.research — помощник сети «Культура» для анализа: отвечаю по данным сайта kultura.os. '
            'Пишите вопрос обычными '
            'словами, можно приложить фото или PDF.\n\n'
            f'{sections}\n'
            'Команда раздела присылает готовые вопросы кнопками; с текстом («/sales Кременчугская за '
            'октябрь») — сразу ответ.\n\n'
            f'/{settings.REPORT_COMMAND} вопрос — отчёт: полный разбор на странице (графики, таблицы), в чат — '
            'выжимка с кнопкой «Открыть отчёт». Так же — «Отчёт: вопрос».\n'
            f'{fast}'
            '/model — выбрать модель для следующих вопросов.\n'
            '/new — начать новый диалог: прошлый разговор я забуду.\n\n'
            'Графики приходят с кнопкой «Открыть интерактивно», пояснение расчёта — «Как считается». '
            'Вернуться к прошлой работе — ответьте на моё сообщение с отчётом или графиком («Ответить»).\n\n'
            '/rich — вид ответов: таблицы и «Как считается» прямо в сообщении или прежний.\n\n'
            'Вопросы и ответы сохраняются в журнале на сайте (все вопросы видит владелец сайта). Ответ не помог — '
            'поставьте под ним реакцию с пальцем вниз: так видно, где бот ошибается.')


HELP_TEXT = _help_text()
# Команда раздела без текста (2026-11-06, меню): готовые вопросы кнопками под этим сообщением.
MENU_TEXT = '{title}. Выберите вопрос или напишите свой — про любой бар и период.'
REPORT_EMPTY_TEXT = f'Напишите вопрос для отчёта: «/{settings.REPORT_COMMAND} как прошёл сентябрь по барам».'
# Быстрый режим — только по команде (2026-11-08, settings.FAST_MODE): «/fast» без вопроса и
# «/fast вопрос», когда команда выключена.
FAST_EMPTY_TEXT = ('Напишите вопрос для быстрого ответа: «/fast выручка вчера по барам». Быстрый режим — та же '
                   'модель, отвечает быстрее, но вдвое дороже; без команды — обычная скорость.')
FAST_OFF_NOTICE = 'Быстрый режим выключен в настройках бота — ответ на обычной скорости.'
FAST_OFF_TEXT = 'Быстрый режим выключен в настройках бота — пишите вопрос обычным сообщением.'
# Ответ на сообщение бота (2026-10-29, продолжение работы): текст обычного сообщения — не длиннее.
REPLY_QUOTE_MAX = 4000
# Режим отчёта, а модель ответила текстом (2026-10-28): одна просьба оформить ответ страницей.
REPORT_NUDGE = ('Это режим отчёта: ответ должен уйти страницей, а не сообщением. Отправь его сейчас инструментом '
                'common_report_send (title, summary, sections, how) с тем, что уже есть; данные заново не '
                'запрашивай. После отправки ничего не пиши.')
# Как кончился режим отчёта без страницы с первого раза — в журнал вопросов (jobs.error).
REPORT_PATHS = {'nudge': 'страница после просьбы', 'auto': 'страница собрана из текста',
                'unknown': 'статус отправки неизвестен', 'empty': 'нет текста для страницы'}
WEEKDAYS = ('пн', 'вт', 'ср', 'чт', 'пт', 'сб', 'вс')
MONTHS = ('янв', 'фев', 'мар', 'апр', 'мая', 'июн', 'июл', 'авг', 'сен', 'окт', 'ноя', 'дек')
UNSUPPORTED_TEXT = 'Пока понимаю текст, фото и PDF. Напишите вопрос словами.'
# Профиль бота в Telegram (2026-11-06, sync_profile): как поле называть в журнале и на странице.
PROFILE_LABELS = {'name': 'имя', 'short_description': 'описание в профиле',
                  'description': 'описание в пустом чате', 'avatar': 'аватарка', 'menu': 'меню'}
# Старые меню (2026-11-07, «скорость, лог» в меню у владельца): Telegram хранит свои списки команд
# у вида чатов, отдельного чата и языка и показывает их вместо общего. Сервер бота удаляет такие
# списки — проверяет общие виды чатов и языки ниже и все чаты, где уже работал.
MENU_LANGS = ('', 'ru', 'en')
MENU_SCOPES = ('all_private_chats', 'all_group_chats', 'all_chat_administrators')
PROFILE_RETRY_S = 3600           # профиль не встал (нет связи, отказ) — ещё попытка через час, не ждать перезапуска
BUDGET_RESET_META = 'user_budget_reset'   # meta: какое значение settings.USER_BUDGET_RESET_AT уже применено
UNSUPPORTED_FILE_TEXT = ('Этот файл я не читаю: понимаю фото, картинки (JPEG, PNG, WebP, GIF) и PDF. '
                         'Отвечаю по тексту сообщения.')
NEW_DIALOG_TEXT = 'Начинаю новый диалог.'
INTERRUPTED_TEXT = 'Ответ на прошлый вопрос прервался: сервер перезапускался. Повторите вопрос, пожалуйста.'
RESTARTING_TEXT = 'Сервер перезапускается — повторите вопрос через минуту.'
STOPPED_TEXT = 'Остановил. Уточните вопрос — отвечу заново.'
RESUME_QUESTION = ('Продолжи тот же вопрос с сохранённого шага. '
                   'Используй уже полученные результаты и заверши запрос пользователя.')
GATEWAY_CHECKPOINT = {'role': 'assistant', 'content': [{'type': 'text', 'text': (
    'Шлюз временно не дал завершить ответ. Предыдущие вызовы инструментов уже выполнены. '
    'При продолжении используй их сохранённые результаты, не повторяй выполненные действия.')}]}
STOPPING_TEXT = 'Останавливаю: доделаю текущий шаг и дальше не пойду.'
RICH_OFF_TEXT = 'Новый вид ответов выключен в настройках бота (RICH_MESSAGES в kultura_bot/settings.py).'
RICH_ON_DONE = ('Готово: ответы в этом чате — в новом виде (таблицы, «Как считается» раскрывающимся блоком, график и '
                'текст одним сообщением). Вернуть прежний — /rich.')
RICH_OFF_DONE = 'Оставил прежний вид ответов в этом чате. Посмотреть новый ещё раз — /rich.'
SITE_DOWN_TEXT = 'Сайт сейчас не отвечает, без него я не вижу данных. Повторите вопрос через пару минут.'
NO_ACCESS_TEXT = 'Нет доступа: бот отвечает только администраторам сайта.'
# Вопросы со страницы сайта (2026-11-09, kultura_bot/web.py): беседа — чат «web:<id>», вопрос — q<id>.
WEB_CHAT_RE = re.compile(r'web:t[A-Za-z0-9_-]{16}')
WEB_QUESTION_RE = re.compile(r'q[A-Za-z0-9_-]{16}')
WEB_HISTORY_MAX = 60000                 # знаков прошлых ответов беседы, если диалог начат заново
WEB_RETRY_S = 30                        # сайт не ответил на «есть вопрос?» — следующая попытка через столько
# Пометки над ответом, когда бот начал разговор заново посреди переписки (2026-10-29: говорят, что
# это значит для человека и как продолжить; пауза дольше DIALOG_IDLE_MINUTES — без пометки).
FINGERPRINT_NOTICE = ('Бот обновился и не помнит переписку до этого вопроса. Продолжить прошлую работу — '
                      'ответьте на её сообщение.')
LONG_DIALOG_NOTICE = ('Переписка стала слишком длинной: бот начал её заново и не помнит сообщения до этого '
                      'вопроса. Продолжить прошлую работу — ответьте на её сообщение.')


def cost_line(spend: agent.Spend) -> str:
    """Последняя строка ответа: во что он обошёлся (бот и агенты вместе); упёрся в предел на
    вопрос — так и сказано."""
    fast = f'; в быстром режиме — {spend.fast_steps}, цена ×2' if spend.fast_steps else ''
    line = f'Ответ обошёлся в ${spend.usd:.2f} (запросов к модели: {spend.steps}{fast})'
    limit = spend.budget()
    if limit and spend.usd >= limit:
        line += f' — остановился на пределе ${limit:.2f} на вопрос'
    return f'*{line}.*'


def _day(d) -> str:
    return f'{WEEKDAYS[d.weekday()]} {d.day} {MONTHS[d.month - 1]}'


def _span(a, b) -> str:
    """«16–22 окт» или «28 сен – 4 окт» и ISO-границы в скобках: модель копирует, а не считает."""
    if a == b:
        text = f'{b.day} {MONTHS[b.month - 1]}'
    elif (a.year, a.month) == (b.year, b.month):
        text = f'{a.day}–{b.day} {MONTHS[b.month - 1]}'
    else:
        text = f'{a.day} {MONTHS[a.month - 1]} – {b.day} {MONTHS[b.month - 1]}'
    return f'{text} ({a.isoformat()}..{b.isoformat()})'


def calendar_text(now) -> str:
    """Даты для служебной строки: дни недели и окна «вчера», «последние 7 дней», месяцы.

    Модель дат не вычисляет (день недели «из памяти» — частая ошибка): подписи и границы
    окон она копирует отсюда. Рабочие сутки бара — до 06:00 МСК, поэтому «вчера» и окна
    считаются от рабочего дня, а не от календарной даты."""
    from datetime import timedelta as _td
    business = (now - BUSINESS_DAY_SHIFT).date()
    yesterday = business - _td(days=1)
    month_start = business.replace(day=1)
    prev_end = month_start - _td(days=1)
    parts = [f'рабочий день бара {_day(business)} ({business.isoformat()})',
             f'вчера {_day(yesterday)} ({yesterday.isoformat()})',
             f'последние 7 дней {_span(business - _td(days=7), yesterday)}',
             f'предыдущие 7 дней {_span(business - _td(days=14), business - _td(days=8))}']
    if business.day > 1:
        parts.append(f'этот месяц до вчера {_span(month_start, yesterday)}')
    parts.append(f'прошлый месяц {_span(prev_end.replace(day=1), prev_end)}')
    return ' · '.join(parts)


def refusal_text() -> str:
    return ('Это закрытый бот сети «Культура». Если вы администратор сайта, подключите Telegram на странице '
            f'{settings.ADMIN_PAGE_URL}, раздел «Бот».')



def menu_markup(section: Dict[str, Any]) -> Dict[str, Any]:
    """Кнопки меню раздела: по одной в ряд (тексты длинные), нажатие — этот вопрос боту."""
    return {'inline_keyboard': [[{'text': q, 'callback_data': formatting.menu_data(q)}]
                                for q in section.get('questions') or ()]}

def tg_name_of(author: Optional[Dict[str, Any]]) -> str:
    """Имя человека из поля from сообщения: имя и фамилия, иначе ник."""
    author = author or {}
    return ' '.join(filter(None, [author.get('first_name'), author.get('last_name')])) or \
        str(author.get('username') or '')


def person_key(actor: Optional[Dict[str, Any]]) -> str:
    """Кто спросил — для дневного предела на человека (USER_DAILY_BUDGET_USD): администратор сайта
    (user:<id>), чем бы он ни спрашивал — Telegram или страница сайта (2026-11-09: иначе два пути дали бы
    вдвое больший предел). Нет id администратора (человек по нику Telegram) — id Telegram."""
    actor = actor or {}
    if actor.get('user_id') not in (None, ''):
        return f'user:{actor["user_id"]}'
    return str(actor.get('tg_user_id') or '')


def checkpoint_digest(messages):
    encoded = json.dumps(messages, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


def checkpoint_question_start(messages):
    """Find the human question behind this checkpoint, across automatic continuations of that question."""
    for i in range(len(messages) - 1, -1, -1):
        message = messages[i]
        if message.get('role') != 'user':
            continue
        blocks = message.get('content') or []
        if isinstance(blocks, str):
            return i
        if any(b.get('type') == 'tool_result' for b in blocks):
            continue
        if i and messages[i - 1] == GATEWAY_CHECKPOINT and any(
                b.get('text', '').endswith(RESUME_QUESTION) for b in blocks):
            continue
        return i
    return len(messages)


def checkpoint_model(messages):
    return next((block.get('model') for msg in reversed(messages) if msg.get('role') == 'assistant'
                 for block in msg.get('content') or () if isinstance(block, dict)
                 and block.get('type') == 'provider_state' and block.get('provider') == 'claudehub'), None)


WEB_FILE_KINDS = ('image', 'pdf', 'table', 'text')
WEB_IMAGE_MIMES = ('image/jpeg', 'image/png', 'image/webp', 'image/gif')


def web_files_line(files: Any) -> str:
    """«[Приложены файлы: Накладная.pdf (PDF), фото.jpg (картинка)]» — к тексту вопроса с сайта: у картинки
    и PDF в запросе нет имени, а человек называет файлы по имени."""
    titles = {'image': 'картинка', 'pdf': 'PDF', 'table': 'таблица', 'text': 'текст'}
    names = [f'{f.get("name")} ({titles.get(f.get("kind"), "файл")})' for f in files or [] if isinstance(f, dict)]
    return f'\n\n[Приложены файлы: {", ".join(names)}]' if names else ''


def web_history_block(history: Any) -> str:
    """Прошлые вопросы и ответы беседы на сайте (kultura_bot/web._history) -> блок перед вопросом — тот же
    вид, что ответ на сообщение бота в Telegram (prompts/bot.md, «Продолжение работы»)."""
    if not isinstance(history, list) or not history:
        return ''
    parts: List[str] = []
    for item in history:
        if not isinstance(item, dict):
            continue
        mode = ' (Research — отчёт страницей)' if item.get('mode') == 'report' else ''
        lines = [f'Вопрос{mode}: {str(item.get("question") or "").strip()}']
        if item.get('files'):
            lines.append(f'К вопросу были приложены файлы: {item["files"]}')
        if item.get('answer'):
            lines.append(f'Ответ:\n{str(item["answer"]).strip()}')
        for chart in item.get('charts') or []:
            lines.append(f'График «{chart.get("title") or ""}»: {str(chart.get("caption") or "").strip()}')
        if item.get('report_text'):
            lines.append(f'Отчёт целиком:\n{item["report_text"]}')
        else:
            for report in item.get('reports') or []:
                lines.append(f'Отчёт «{report.get("title") or ""}»: {str(report.get("summary") or "").strip()}')
        parts.append('\n'.join(lines))
    text = '\n\n'.join(parts)
    if len(text) > WEB_HISTORY_MAX:
        text = '…\n' + text[-WEB_HISTORY_MAX:]
    return (f'[Ответ на сообщение бота — продолжение беседы на странице сайта: прошлые вопросы и ответы этой '
            f'беседы между строками <<< и >>>.]\n<<<\n{text}\n>>>\n')


class TelegramOut:
    """Куда уходит ответ: чат Telegram — как было до страницы сайта."""
    web_question = ''

    def __init__(self, svc: 'Service', chat_id: str, job: Dict[str, Any]):
        self.svc = svc
        self.chat_id = chat_id
        self.job = job
        message = job.get('message') or {}
        self.reply_to = job.get('reply_to') or (message.get('message_id') if job.get('chat_type') != 'private'
                                                else None)

    def say(self, text: str) -> None:
        """Ошибка или пометка человеку."""
        self.svc.tg.send_plain(self.chat_id, text, reply_to=self.reply_to)

    def stopped(self, stop_notice: Dict[str, Any]) -> None:
        notice_id = stop_notice.get('notice')
        if not (notice_id and self.svc.tg.edit_plain(self.chat_id, notice_id, STOPPED_TEXT)):
            self.svc.tg.send_plain(self.chat_id, STOPPED_TEXT, reply_to=self.reply_to)

    def reporter(self, tracker: 'progress.Tracker', *, mode: str, job_id: int, rich_view: bool,
                 stop: threading.Event):
        draft = rich_view and self.job.get('chat_type') == 'private'   # черновики Telegram — только в личке
        return progress.Reporter(self.svc.tg, self.chat_id, tracker, after_s=settings.PROGRESS_AFTER_S.get(mode, 10),
                                 every_s=settings.PROGRESS_EDIT_EVERY_S, reply_to=self.reply_to,
                                 enabled=settings.PROGRESS, draft_id=job_id if draft else None,
                                 draft_every_s=settings.RICH_DRAFT_EVERY_S, make_draft=rich.draft,
                                 stopped=stop.is_set).start()

    def deliver(self, answer: str, *, ctx: tools.ToolContext, spend: agent.Spend, notice: str = '',
                rich_view: bool = False) -> None:
        self.svc.deliver(self.chat_id, answer, ctx=ctx, spend=spend, notice=notice, reply_to=self.reply_to,
                         rich_view=rich_view)

    def done(self, status: str, error: str, shown: str, spend: Optional[agent.Spend] = None) -> None:
        """Ответ уже в чате — больше ничего."""


class WebOut:
    """Куда уходит ответ: вопрос со страницы сайта (2026-11-09, kultura_bot/web.py). Telegram не трогается:
    ход работы — на страницу (progress.WebReporter), графики и отчёт — в вопрос (tools: web_question), итог —
    одним вызовом в конце (done): ответ, «Как считается», кнопки следующего шага, расход или текст ошибки."""

    def __init__(self, svc: 'Service', job: Dict[str, Any]):
        self.svc = svc
        self.web_question = job['web_id']
        self.recovery = job.get('recovery') or {}
        self.payload: Dict[str, Any] = {}
        self.said: List[str] = []

    def say(self, text: str) -> None:
        self.said.append(text)

    def stopped(self, stop_notice: Dict[str, Any]) -> None:
        self.said.append(STOPPED_TEXT)

    def reporter(self, tracker: 'progress.Tracker', *, stop: threading.Event, **_kwargs):
        return progress.WebReporter(self.svc.site, self.web_question, tracker, halt=stop,
                                    every_s=settings.WEB_BEAT_EVERY_S).start()

    def deliver(self, answer: str, *, ctx: tools.ToolContext, spend: agent.Spend, notice: str = '',
                rich_view: bool = False) -> None:
        """Как Telegram-ответ (Service.deliver), но целиком: «Как считается» — отдельным полем (на странице —
        свёрнуто), кнопки «[[…]]» — списком, строку цены страница пишет сама."""
        visible, how = formatting.split_how(answer or '')
        if ctx.report_mode and ctx.reports_sent:
            # Режим отчёта: ответ — страница; текст модели после неё («Отчёт отправлен») не нужен.
            visible, how = '', ''
        visible, ask = formatting.split_buttons(visible)
        if not visible.strip() and not how and not (ctx.charts_sent or ctx.reports_sent):
            visible = 'Готово.'
        ctx.delivered = {'format': 'web', 'message_ids': []}
        self.payload = {'answer': visible, 'how': how, 'notice': notice, 'ask': ask}

    def done(self, status: str, error: str, shown: str, spend: Optional[agent.Spend] = None) -> None:
        body = dict(self.payload, status=status, error=error,
                    shown=shown or ('\n'.join(self.said) if status != 'done' else ''),
                    cost_usd=round(float(getattr(spend, 'usd', 0.0) or 0.0), 6),
                    steps=int(getattr(spend, 'steps', 0) or 0), fast_steps=int(getattr(spend, 'fast_steps', 0) or 0))
        if self.recovery:
            body['recovery_attempt'] = self.recovery['checkpoint']
            if self.recovery.get('write_report'):
                body['write_report'] = True
            body['cost_usd'] = max(body['cost_usd'], self.recovery['cost_usd'])
            body['steps'] = max(body['steps'], self.recovery['steps'])
            body['fast_steps'] = max(body['fast_steps'], self.recovery['fast_steps'])
        if status == 'done' and self.said:
            body['notice'] = ' '.join([body.get('notice') or ''] + self.said).strip()
        self.svc.web_finish(self.web_question, body)


class SharedTelegramOut(WebOut):
    """Keep the canonical answer and deliver Telegram output to the originating physical chat."""
    def __init__(self, svc, job):
        super().__init__(svc, job)
        self.native = TelegramOut(svc, job['delivery']['chat_id'], job)
        self.author = job['actor']
        self.ctx = None

    def allowed(self):
        try:
            current = self.svc.actor(self.author['tg_user_id'], fresh=True)
        except SiteError:
            return False
        return bool(current and person_key(current) == person_key(self.author))

    def reporter(self, tracker, **options):
        self.archive_progress = super().reporter(tracker, **options)
        self.telegram_progress = self.native.reporter(tracker, **options)
        return self

    def stop(self):
        try:
            self.telegram_progress.stop()
        finally:
            self.archive_progress.stop()

    def say(self, text):
        super().say(text)
        if self.allowed():
            self.native.say(text)

    def stopped(self, stop_notice):
        super().stopped(stop_notice)
        if self.allowed():
            self.native.stopped(stop_notice)

    def deliver(self, answer, *, ctx, spend, notice='', rich_view=False):
        super().deliver(answer, ctx=ctx, spend=spend, notice=notice)
        ctx.delivered = {}
        if self.allowed():
            self.native.deliver(answer, ctx=ctx, spend=spend, notice=notice, rich_view=rich_view)

    def done(self, status, error, shown, spend=None):
        if self.ctx:
            self.payload.update(telegram_cards=self.ctx.cards, message_ids=self.ctx.delivered.get('message_ids', []))
        super().done(status, error, shown, spend)


class RetryIntake(Exception):
    """Keep this Telegram update unacknowledged until the site confirms its event ID."""


class Service:
    def __init__(self, site, store, io_factory=TelegramIO, client_factory=None, check_key=None):
        self.site = site
        self.store = store
        self.io_factory = io_factory
        self.client_factory = client_factory
        self.check_key = check_key
        self.model_selection = providers.selection()
        self._checked_model = None
        self.tg: Optional[TelegramIO] = None
        self.token = ''
        self.key = ''
        self.config: Optional[Dict[str, Any]] = None
        self.config_at = 0.0
        self.bot_id: Optional[int] = None
        self.username = settings.BOT_USERNAME
        self.offset: Optional[int] = None
        self.executor = ThreadPoolExecutor(max_workers=max(1, settings.MAX_PARALLEL_DIALOGS),
                                           thread_name_prefix='kultura-bot-chat')
        self.queues: Dict[str, deque] = {}
        self.busy: set = set()
        self.lock = threading.Lock()
        self.stopping = threading.Event()
        self.status: Dict[str, str] = {'state': 'starting', 'detail': 'сервер бота запускается', 'claude_error': '',
                                       'profile': ''}
        self.status_lock = threading.Lock()
        self.profile_at = 0.0                      # последняя сверка профиля в Telegram (sync_profile)
        self.reported_at = 0.0
        self.usage_pending: Dict[tuple, Dict[str, Any]] = {}
        self.usage_lock = threading.Lock()
        self.catalog: Optional[tools.Catalog] = None
        self.catalog_at = 0.0
        self.catalog_lock = threading.Lock()
        self.actor_cache: Dict[str, tuple] = {}
        self.format_cache: Dict[str, tuple] = {}         # chat_id -> (когда, слать ли богатые сообщения)
        self.running: Dict[str, tuple] = {}              # chat_id -> (job_id = id черновика, Event «Остановить», {notice})
        self.pressed: Dict[tuple, float] = {}            # (chat_id, message_id, data) -> когда нажали
        self.journal_lock = threading.Lock()             # журнал: отправка на сайт — одна за раз
        self.journal_retry_at = 0.0                      # журнал: сайт не принял — ждём до этой секунды
        self.refused_at: Dict[str, float] = {}
        self._interrupted_checked = False
        self.web_thread: Optional[threading.Thread] = None   # вопросы со страницы сайта (web_loop)

    # ---------------------------------------------------------------- состояние и отчёт

    def _secrets(self) -> tuple:
        """Что не должно попасть в текст ошибки для чата и страницы."""
        cfg = self.config or {}
        return (self.token, self.key, getattr(self.site, 'key', ''),
                cfg.get('openai_key', ''), cfg.get('anthropic_key', ''), cfg.get('claudehub_key', ''))

    def set_status(self, state: str, detail: str = '', *, claude_error: Optional[str] = None) -> None:
        with self.status_lock:
            before = dict(self.status)
            self.status['state'], self.status['detail'] = state, detail
            if claude_error is not None:
                self.status['claude_error'] = claude_error
            changed = self.status != before
        if changed:
            log.info('[BOT] состояние: %s — %s', state, detail)
            self.report(force=True)

    def add_usage(self, model: str, usage: Dict[str, int], cost: float) -> None:
        """Расход шага модели — в отчёт сайту (своя база пишется в agent.run_turn)."""
        key = (msk_day(), model or '')
        with self.usage_lock:
            item = self.usage_pending.setdefault(key, {'day': key[0], 'model': key[1], 'requests': 0,
                                                       'input_tokens': 0, 'output_tokens': 0, 'cache_read': 0,
                                                       'cache_write': 0, 'cost_usd': 0.0})
            item['requests'] += 1
            item['input_tokens'] += int(usage.get('input_tokens', 0))
            item['output_tokens'] += int(usage.get('output_tokens', 0))
            item['cache_read'] += int(usage.get('cache_read_input_tokens', 0))
            item['cache_write'] += int(usage.get('cache_creation_input_tokens', 0))
            item['cost_usd'] += float(cost)

    def report(self, force: bool = False) -> None:
        self.flush_journal()
        now = time.time()
        if not force and now - self.reported_at < HEARTBEAT_S:
            return
        with self.usage_lock:
            pending, self.usage_pending = self.usage_pending, {}
        with self.status_lock:
            # version — коммит кода (config.code_version, читается каждый раз): страница видит, обновился ли бот
            status = dict(self.status, bot=self.username, version=config.code_version(),
                          eta=self.store.eta_accuracy(providers.timing_profile('report', self.model_selection)))      # точность «осталось» у отчётов
        try:
            self.site.report({'status': status, 'usage': list(pending.values())})
            self.reported_at = now
        except SiteError as exc:
            log.warning('[BOT] отчёт сайту не ушёл: %s', exc.text)
            with self.usage_lock:                      # расход не теряем — уйдёт со следующим отчётом
                for key, item in pending.items():
                    merged = self.usage_pending.setdefault(key, dict(item, requests=0, input_tokens=0,
                                                                     output_tokens=0, cache_read=0, cache_write=0,
                                                                     cost_usd=0.0))
                    for field_name in ('requests', 'input_tokens', 'output_tokens', 'cache_read', 'cache_write',
                                       'cost_usd'):
                        merged[field_name] += item[field_name]

    # ---------------------------------------------------------------- настройки с сайта

    def refresh_config(self, force: bool = False) -> bool:
        """Настройки со страницы. False — их нет (сайт не ответил при запуске или отверг ключ)."""
        now = time.time()
        if not force and self.config is not None and now - self.config_at < CONFIG_EVERY_S:
            return True
        try:
            data = self.site.config()
        except SiteError as exc:
            self.config_at = now
            if exc.kind == 'auth':
                self.config = None                     # ключ сервера отозван — молчим
            if self.config is None:
                self.set_status('error', exc.text)
                return False
            log.warning('[BOT] настройки с сайта не обновились: %s', exc.text)
            return True
        self.config, self.config_at = data, now
        return True

    def ready(self) -> bool:
        """Есть токен и ключ, не пауза. Сменился токен — новый клиент Telegram, ключ — проверка."""
        if not self.refresh_config():
            return False
        telegram = self.config.get('telegram') or {}
        token = str(telegram.get('token') or '')
        selected = providers.selection(self.config)
        key = providers.api_key(self.config, selected)
        if not token:
            self.set_status('waiting', 'нет токена бота: вставьте его на странице «Доступ агентов»')
            return False
        if not key:
            self.key = ''
            self.model_selection = selected
            label = {'openai': 'OpenAI', 'claudehub': 'ClaudeHub'}.get(selected.provider, 'Claude')
            self.set_status('waiting', f'нет ключа {label} API: вставьте его на странице «Доступ агентов»')
            return False
        if self.config.get('paused'):
            self.set_status('paused', 'бот на паузе')
            return False
        if key != self.key or (key, selected) != self._checked_model:
            self.key = key
            self.model_selection = selected
            self._checked_model = (key, selected)
            kind, text = self.check_key(key) if self.check_key else providers.check_key(key, selected)
            self.set_status(self.status['state'], self.status['detail'],
                            claude_error='' if kind in ('ok', 'offline', 'rate', 'overloaded', 'server') else text)
        if token != self.token:
            self.token = token
            self.tg = self.io_factory(token)
            self.offset = None
            result = (self.tg.get_me() or {}).get('result') or {}
            self.bot_id = result.get('id')
            self.username = result.get('username') or telegram.get('username') or self.username
            self.tg.delete_webhook()
            self._sync_profile_safe()
        elif self.status.get('profile') and time.time() - self.profile_at >= PROFILE_RETRY_S:
            self._sync_profile_safe()
        self.set_status('running', 'бот слушает Telegram')
        if not self._interrupted_checked:
            self._interrupted_checked = True
            chats = {job['chat_id'] for job in self.store.take_interrupted_jobs(INTERRUPTED_MAX_AGE_S)}
            for chat_id in sorted(chats):
                if is_telegram_chat(chat_id):      # прерванный вопрос с сайта закрывает сам сайт (web.STALE_S)
                    self.tg.send_plain(chat_id, INTERRUPTED_TEXT)
        return True

    # ---------------------------------------------------------------- профиль в Telegram

    def sync_profile(self) -> Dict[str, str]:
        """Имя, описания и аватарка из settings (BOT_*) — в Telegram, если там другие (решение владельца
        2026-11-07: имя «kultura.research»). Раз за запуск и при смене токена (ready). Не вышло — в журнал и в
        отчёт сайту (status.profile: строка на «Доступ агентов»); бот отвечает дальше, через час
        (PROFILE_RETRY_S, ready) — ещё попытка. Вернуть по полю: 'same' | 'set' | 'skip' | что не так."""
        result: Dict[str, str] = {}
        if not settings.PROFILE_SYNC:
            return result
        for field, value in (('name', settings.BOT_NAME), ('short_description', settings.BOT_SHORT_DESCRIPTION),
                             ('description', settings.BOT_DESCRIPTION)):
            value = str(value or '').strip()
            if not value:
                result[field] = 'skip'
                continue
            current = self.tg.get_profile(field)
            if current is None:
                result[field] = 'Telegram не ответил'
            elif current == value:
                result[field] = 'same'
            else:
                result[field] = self.tg.set_profile(field, value) or 'set'
        result['avatar'] = self._sync_avatar()
        result['menu'] = self._sync_menu()
        changed = [PROFILE_LABELS[k] for k, v in result.items() if v == 'set']
        problems = [f'{PROFILE_LABELS[k]} — {v}' for k, v in result.items() if v not in ('same', 'set', 'skip')]
        if changed:
            log.info('[BOT] профиль в Telegram обновлён: %s', ', '.join(changed))
        if problems:
            log.warning('[BOT] профиль в Telegram не обновился: %s', '; '.join(problems))
        with self.status_lock:
            self.status['profile'] = ('не обновился: ' + '; '.join(problems))[:300] if problems else ''
        return result

    def _sync_profile_safe(self) -> None:
        self.profile_at = time.time()
        try:
            self.sync_profile()
        except Exception as exc:  # noqa: BLE001 — имя и аватарка не должны мешать отвечать
            log.exception('[BOT] профиль в Telegram: сбой')
            with self.status_lock:                     # видно на странице, через час — ещё попытка
                self.status['profile'] = f'не обновился: сбой {type(exc).__name__}'

    def _bot_key(self) -> str:
        """Чей это профиль в своей базе: id бота (без токена)."""
        return str(self.bot_id or self.token.split(':', 1)[0])

    def _sync_menu(self) -> str:
        """Меню команд (settings.MENU) — в Telegram, если там другое; старые меню — удалить (раз на
        версию меню: отметка в store.meta, чтобы не проверять десятки списков при каждом запуске)."""
        wanted = telegram_io.menu_commands()
        current = self.tg.get_commands()
        if current is None:
            return 'Telegram не ответил'
        outcome = 'same'
        if current != wanted:
            error = self.tg.set_commands(wanted)
            if error:
                return error
            outcome = 'set'
        key = f'menu_cleared:{self._bot_key()}'
        digest = hashlib.sha256(json.dumps(wanted, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()
        if self.store.get_meta(key) == digest:
            return outcome
        removed, problem = self._clear_old_menus()
        if problem:
            return problem
        self.store.set_meta(key, digest)
        return 'set' if removed else outcome

    def _clear_old_menus(self):
        """Меню, которые Telegram показывает вместо общего: свои списки команд у лички, групп,
        администраторов групп, отдельных чатов и языков (MENU_LANGS), кнопка «Меню» с мини-приложением.
        Их могла поставить прежняя программа бота. Удалить — у всех одно меню из settings.MENU.
        Вернуть (сколько убрано, что не так — '' если Telegram ответил на всё)."""
        targets = [(None, lang) for lang in MENU_LANGS if lang]
        targets += [({'type': kind}, lang) for kind in MENU_SCOPES for lang in MENU_LANGS]
        chats = self.store.known_chats()
        for chat_id in chats:
            targets += [({'type': 'chat', 'chat_id': chat_id}, lang) for lang in MENU_LANGS]
            if chat_id.startswith('-'):
                targets += [({'type': 'chat_administrators', 'chat_id': chat_id}, lang) for lang in MENU_LANGS]
        removed, problem = 0, ''
        for scope, lang in targets:
            found = self.tg.get_commands(scope, lang)
            if found is None:
                problem = problem or 'Telegram не ответил'
            elif found:
                error = self.tg.delete_commands(scope, lang)
                if error:
                    problem = problem or error
                else:
                    removed += 1
                    log.info('[BOT] удалено старое меню (%s, язык %s): %s', (scope or {}).get('type', 'default'),
                             lang or 'любой', ', '.join('/' + c['command'] for c in found))
        for chat_id in [None] + [c for c in chats if not c.startswith('-')]:
            button = self.tg.get_menu_button(chat_id)
            if button is None:
                problem = problem or 'Telegram не ответил'
            elif button.get('type') not in ('default', 'commands'):
                error = self.tg.reset_menu_button(chat_id)
                if error:
                    problem = problem or error
                else:
                    removed += 1
                    log.info('[BOT] кнопка «Меню» (%s) снова открывает команды', chat_id or 'общая')
        return removed, problem

    def _sync_avatar(self) -> str:
        """Аватарка settings.BOT_AVATAR — когда поменялся файл. Telegram не отдаёт фото профиля так, чтобы
        его можно было сравнить с файлом, поэтому сервер бота помнит хеш файла, который уже поставил
        (store.meta, по id бота): тот же файл второй раз не грузится, новый — грузится."""
        name = str(settings.BOT_AVATAR or '').strip()
        if not name:
            return 'skip'
        path = os.path.join(os.path.dirname(os.path.abspath(settings.__file__)), name)
        try:
            with open(path, 'rb') as f:
                data = f.read()
        except OSError:
            return f'нет файла kultura_bot/{name}'
        digest = hashlib.sha256(data).hexdigest()
        key = f'avatar_sha256:{self._bot_key()}'
        if self.store.get_meta(key) == digest:
            return 'same'
        animated = name.lower().endswith('.mp4')        # живая аватарка — видео профиля Telegram
        error = self.tg.set_profile_photo(data, animated=animated, main_frame_s=settings.BOT_AVATAR_MAIN_FRAME_S)
        if error:
            return error
        self.store.set_meta(key, digest)
        return 'set'

    # ---------------------------------------------------------------- цикл опроса

    def apply_budget_reset(self) -> int:
        """Сброс дневного предела на человека (settings.USER_BUDGET_RESET_AT, 2026-11-09): расход всех людей за
        сутки этого момента — в ноль, один раз на значение (store.meta). Сутки уже прошли — ничего не трогает.
        Вернуть, сколько записей расхода обнулено."""
        marker = str(getattr(settings, 'USER_BUDGET_RESET_AT', '') or '').strip()
        if not marker or self.store.get_meta(BUDGET_RESET_META) == marker:
            return 0
        removed = self.store.reset_user_usage(marker[:10]) if marker[:10] == msk_day() else 0
        self.store.set_meta(BUDGET_RESET_META, marker)
        log.info('[BOT] сброс дневного предела на человека (%s): обнулено записей — %d', marker, removed)
        return removed

    def run_forever(self) -> None:
        self.set_status('starting', 'сервер бота запускается')
        try:
            self.apply_budget_reset()
        except Exception:  # noqa: BLE001 — сброс предела не должен мешать запуску
            log.exception('[BOT] сброс дневного предела не удался')
        if settings.WEB_QUESTIONS and self.web_thread is None:
            self.web_thread = threading.Thread(target=self.web_loop, name='kultura-bot-web', daemon=True)
            self.web_thread.start()
        while not self.stopping.is_set():
            try:
                if self.ready():
                    self.poll_once()
                else:
                    self.stopping.wait(IDLE_RECHECK_S)
                self.report()
            except Exception as exc:  # noqa: BLE001 — цикл опроса не должен умирать
                log.exception('[BOT] сбой цикла опроса')
                self.set_status('error', claude.scrub(f'{type(exc).__name__}: {exc}', self._secrets()))
                self.stopping.wait(10)
        log.info('[BOT] остановка: дожидаюсь начатых ответов')
        self.executor.shutdown(wait=True, cancel_futures=True)
        self.set_status('stopped', 'сервер бота остановлен')

    def stop(self) -> None:
        self.stopping.set()

    # ---------------------------------------------------------------- вопросы со страницы сайта

    def web_ready(self) -> bool:
        """Можно брать вопросы с сайта: настройки получены, ключ Claude есть, бот не на паузе."""
        return bool(self.config is not None and self.key and not self.config.get('paused')
                    and providers.api_key(self.config, providers.selection(self.config)))

    def web_loop(self) -> None:
        """Вопросы со страницы сайта /research (2026-11-09, kultura_bot/web.py): раз в WEB_POLL_S спросить
        сайт, есть ли новый, — когда есть свободное место (MAX_PARALLEL_DIALOGS, общее с Telegram). Взятый
        вопрос встаёт в очередь своей беседы и идёт тем же путём, что сообщение Telegram (answer)."""
        retry_results_at = 0.0
        while not self.stopping.is_set():
            took = False
            try:
                if self.config is not None and time.monotonic() >= retry_results_at:
                    retry_results_at = time.monotonic() + 30
                    self.flush_research_results()
                if self.web_ready():
                    took = self.take_web_job()
            except SiteError as exc:
                log.warning('[BOT] вопросы с сайта: %s', exc.text)
                self.stopping.wait(WEB_RETRY_S)        # сайт не ответил — не стучаться каждые 3 секунды
            except Exception:  # noqa: BLE001 — цикл не должен умирать
                log.exception('[BOT] вопросы с сайта: сбой')
                self.stopping.wait(WEB_RETRY_S)
            if not took:
                self.stopping.wait(settings.WEB_POLL_S)

    def take_web_job(self) -> bool:
        """Взять один вопрос с сайта, если есть место. True — взяли (сразу проверить ещё)."""
        with self.lock:
            if len(self.busy) >= max(1, settings.MAX_PARALLEL_DIALOGS):
                return False
        found = self.site.web_next(shared=True) if (self.config or {}).get('shared_history') else self.site.web_next()
        if not found:
            return False
        job = self.web_job(found)
        if job is None:
            log.warning('[BOT] не разобрано задание Research %s', found.get('id'))
            if isinstance(found.get('id'), str) and WEB_QUESTION_RE.fullmatch(found['id']):
                self.web_finish(found['id'], {'status': 'error', 'error': 'bad job', 'shown': 'Вопрос не разобран.'})
            return True
        self.enqueue(job['chat_id'], job)
        return True

    @staticmethod
    def web_job(found: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Вопрос с сайта -> задание очереди, как сообщение Telegram (kind='web')."""
        qid, chat_id = found.get('id'), found.get('chat_id')
        actor = found.get('actor') if isinstance(found.get('actor'), dict) else None
        native = found.get('origin') == 'telegram'
        if not (isinstance(qid, str) and WEB_QUESTION_RE.fullmatch(qid) and isinstance(chat_id, str)
                and WEB_CHAT_RE.fullmatch(chat_id) and actor and (native or actor.get('user_id') not in (None, ''))
                and isinstance(found.get('question'), str)):
            return None
        files = [{'n': int(f['n']), 'name': str(f.get('name') or 'файл')[:120], 'kind': f.get('kind'),
                  'mime': str(f.get('mime') or ''), 'size': int(f.get('size') or 0)}
                 for f in found.get('files') or []
                 if isinstance(f, dict) and isinstance(f.get('n'), int) and f.get('kind') in WEB_FILE_KINDS]
        job = {
            'kind': 'web', 'web_id': qid, 'chat_id': chat_id, 'message': {}, 'chat_type': 'web', 'source': 'web',
            'text': found['question'], 'model': found.get('model') or '', 'mode': 'report' if found.get('mode') == 'report' else 'answer',
            'fast': bool(found.get('fast')), 'history': found.get('history') or [], 'files': files,
            'asked_ts': float(found.get('asked_ts') or time.time()),
            'actor': {'tg_user_id': '', 'user_id': actor.get('user_id'), 'login': str(actor.get('login') or ''),
                      'display_name': str(actor.get('display_name') or actor.get('login') or '')},
        }
        if native:
            dest = found.get('delivery') or {}
            tg, chat = str(actor.get('tg_user_id') or ''), str(dest.get('chat_id') or '')
            if not (tg.isdecimal() and (chat == tg or re.fullmatch(r'-[1-9]\d*', chat))
                    and isinstance(dest.get('message_id'), int) and dest['message_id'] > 0):
                return None
            private = chat == tg
            source = dest.get('source_kind') or 'message'
            job.update(delivery=dest, chat_type='private' if private else 'group', source=source,
                       message={'message_id': dest['message_id'], 'from': {'id': int(tg)}},
                       reply_to=dest['message_id'] if source == 'button' or not private else None)
            job['actor'] = dict(actor)
        elif found.get('recovery'):
            job['recovery'] = found['recovery']
        return job

    def web_finish(self, qid: str, body: Dict[str, Any]) -> bool:
        """Итог вопроса — на сайт; сайт не ответил — ещё попытки (ответ уже стоил денег)."""
        self.store.save_research_result(qid, body)
        for delay in (0, 2, 5, 15):
            if delay:
                time.sleep(delay)
            try:
                self.site.web_finish(qid, body)
                self.store.drop_research_result(qid, body)
                return True
            except SiteError as exc:
                log.warning('[BOT] итог вопроса с сайта %s не принят: %s', qid, exc.text)
                if exc.status == 400:
                    self.store.drop_research_result(qid, body)
                    return False                       # сайт отверг итог — повтор не поможет
        return False

    def flush_research_results(self):
        """Publish saved answers after an outage or restart without re-running the model or Telegram delivery."""
        for qid, body in self.store.pending_research_results(time.time() - 30):
            try:
                self.site.web_finish(qid, body)
            except SiteError as exc:
                if exc.status != 400:
                    break
                log.warning('[BOT] сайт отклонил сохранённый итог %s: %s', qid, exc.text)
            self.store.drop_research_result(qid, body)

    def poll_once(self) -> None:
        data = self.tg.get_updates(self.offset)
        if data is None:
            self.set_status('error', 'нет связи с Telegram — повторяю')
            self.stopping.wait(5)
            return
        if not data.get('ok'):
            code, description = data.get('error_code'), str(data.get('description') or '')
            if code == 409 and 'webhook' in description.lower():
                self.tg.delete_webhook()
            elif code == 409:
                self.set_status('conflict', 'токеном бота пользуется другая программа (старый бот?) — остановите '
                                            'её или выпустите новый токен в @BotFather; пока она работает, '
                                            'Telegram отдаёт сообщения то ей, то сюда')
                self.stopping.wait(CONFLICT_RETRY_S)
            elif code == 401:
                self.set_status('error', 'Telegram не принимает токен бота — вставьте новый на странице «Доступ '
                                         'агентов»')
                self.stopping.wait(IDLE_RECHECK_S)
            else:
                self.set_status('error', f'Telegram: {description or code}')
                self.stopping.wait(5)
            return
        self.set_status('running', 'бот слушает Telegram')
        for update in data.get('result') or []:
            try:
                self.handle_update(update)
            except RetryIntake:
                self.stopping.wait(3)
                break
            except Exception:  # noqa: BLE001 — одно кривое сообщение не останавливает бота
                log.exception('[BOT] сообщение %s не обработано', update.get('update_id'))
            self.offset = update['update_id'] + 1

    # ---------------------------------------------------------------- кто пишет

    def actor(self, tg_user_id: str, fresh: bool = False, author: Optional[Dict[str, Any]] = None
              ) -> Optional[Dict[str, Any]]:
        """Кто пишет (спрашиваем сайт): привязанный активный администратор, человек из списка ников
        (settings.TELEGRAM_USERNAMES) или None. SiteError — наверх.

        author — поле from сообщения: ник и имя нужны сайту, чтобы впервые узнать человека по нику."""
        now = time.time()
        cached = self.actor_cache.get(tg_user_id)
        if cached is not None and not fresh and now - cached[0] < ACTOR_CACHE_S:
            return cached[1]
        author = author or {}
        actor = self.site.actor(tg_user_id, username=str(author.get('username') or ''), name=tg_name_of(author))
        if len(self.actor_cache) > 5000:           # не копим память на спамерах
            self.actor_cache.clear()
        self.actor_cache[tg_user_id] = (now, actor)
        return actor

    def chat_rich(self, chat_id: str, fresh: bool = False) -> bool:
        """Слать ли в чат богатые сообщения: выбор чата на сайте (/rich), помнится FORMAT_CACHE_S.
        Сайт не ответил — прежний вид (надёжнее)."""
        if not settings.RICH_MESSAGES:
            return False
        now = time.time()
        cached = self.format_cache.get(chat_id)
        if cached is not None and not fresh and now - cached[0] < FORMAT_CACHE_S:
            return cached[1]
        try:
            value = bool(self.site.chat_format(chat_id).get('rich'))
        except SiteError as exc:
            log.warning('[BOT] вид ответов чата не узнал: %s', exc.text)
            return cached[1] if cached is not None else False
        if len(self.format_cache) > 5000:
            self.format_cache.clear()
        self.format_cache[chat_id] = (now, value)
        return value

    def refusal_due(self, tg_user_id: str, now: Optional[float] = None) -> bool:
        """Пора ли ответить незнакомцу «закрытый бот» (не чаще раза в REFUSAL_EVERY_S)."""
        now = time.time() if now is None else now
        last = self.refused_at.get(tg_user_id)
        if last is not None and now - last < REFUSAL_EVERY_S:
            return False
        if len(self.refused_at) > 5000:
            self.refused_at.clear()
        self.refused_at[tg_user_id] = now
        return True

    # ---------------------------------------------------------------- сообщение

    def _addressed(self, message: Dict[str, Any], text: str) -> bool:
        """В группе: к боту обратились — @имя, ответ на его сообщение, команда /…@имя."""
        name = '@' + (self.username or '').lower()
        if name != '@' and name in text.lower():
            return True
        return self._from_bot(message.get('reply_to_message'))

    def _from_bot(self, msg: Optional[Dict[str, Any]]) -> bool:
        """Сообщение написал этот бот."""
        author = (msg or {}).get('from') or {}
        if self.bot_id:
            return author.get('id') == self.bot_id
        # getMe при запуске не ответил — узнаём бота по имени
        name = '@' + (self.username or '').lower()
        return bool(author.get('is_bot') and name != '@' and '@' + (author.get('username') or '').lower() == name)

    def reply_block(self, chat_id: str, message: Dict[str, Any]) -> str:
        """Ответ на сообщение бота (Reply в Telegram) — продолжение той работы (2026-10-29).

        Отчёт или график этого чата сайт отдаёт целиком текстом (GET /api/bot/replied: выводы,
        разделы, таблицы и описания графиков); иначе — текст самого сообщения. Блок идёт перед
        вопросом, между строками «<<<» и «>>>» (prompts/bot.md, «Продолжение работы»)."""
        replied = message.get('reply_to_message') or {}
        if not replied or not self._from_bot(replied):
            return ''
        quoted = str(replied.get('text') or replied.get('caption') or '').strip()
        if not quoted and replied.get('message_id'):
            # Богатое сообщение: текста в Telegram нет — ответ из своей базы, иначе текст блоков.
            quoted = self.store.get_sent(chat_id, replied['message_id']) or \
                rich.plain_text((replied.get('rich_message') or {}).get('blocks') or [])
        found = None
        if replied.get('message_id'):
            try:
                found = self.site.replied(chat_id, replied['message_id'])
            except SiteError as exc:
                log.warning('[BOT] не узнал, на что ответили: %s', exc.text)
        if found and found.get('kind') == 'report':
            log.info('[BOT] ответ на отчёт %s', found.get('id'))
            return (f'[Ответ на отчёт «{found.get("title") or ""}» — продолжение той работы. Отчёт целиком — '
                    f'между строками <<< и >>>.]\n<<<\n{found["text"]}\n>>>\n')
        if found and found.get('kind') == 'chart':
            log.info('[BOT] ответ на график %s', found.get('id'))
            caption = f'Подпись к графику (ответ бота):\n{quoted[:REPLY_QUOTE_MAX]}\n\n' if quoted else ''
            return (f'[Ответ на график «{found.get("title") or ""}» — продолжение той работы. Подпись и описание '
                    f'графика — между строками <<< и >>>.]\n<<<\n{caption}{found["text"]}\n>>>\n')
        if quoted:
            return (f'[Ответ на сообщение бота — его текст между строками <<< и >>>.]\n<<<\n'
                    f'{quoted[:REPLY_QUOTE_MAX]}\n>>>\n')
        return ''

    def _strip_mention(self, text: str) -> str:
        """Убрать @имя бота и знаки, которые остаются после обращения: «@бот, отчёт: …» -> «отчёт: …»."""
        if not self.username:
            return text
        text = re.sub(r'@' + re.escape(self.username) + r'\b', '', text, flags=re.I)
        return re.sub(r'^[\s,.:;!—–-]+', '', text).strip()

    @staticmethod
    def _command(text: str):
        """('/new@bot аргументы') -> ('new', 'аргументы'); не команда -> (None, текст).
        Аргументы — после любого пробела, в том числе перевода строки («/research\nвопрос»)."""
        if not text.startswith('/'):
            return None, text
        parts = text.split(None, 1)
        rest = parts[1].strip() if len(parts) > 1 else ''
        return parts[0][1:].split('@', 1)[0].lower(), rest

    def handle_update(self, update: Dict[str, Any]) -> None:
        if update.get('callback_query'):
            self.handle_callback(update['callback_query'])
            return
        if update.get('stopped_message_generation'):
            self.handle_stop(update['stopped_message_generation'])
            return
        if update.get('message_reaction'):
            self.handle_reaction(update['message_reaction'])
            return
        message = update.get('message')
        if not message:
            return
        chat = message.get('chat') or {}
        chat_type = chat.get('type')
        chat_id = str(chat.get('id'))
        author = message.get('from') or {}
        if author.get('is_bot') or not author.get('id'):
            return
        tg_user_id = str(author['id'])
        text = (message.get('text') or message.get('caption') or '').strip()
        shared = bool((self.config or {}).get('shared_history'))
        if chat_type in ('group', 'supergroup'):
            history_command = shared and text.split(maxsplit=1)[:1] == ['/history']
            if not settings.ANSWER_IN_GROUPS or not (history_command or self._addressed(message, text)):
                return
            text = self._strip_mention(text)
        elif chat_type != 'private':
            return
        command, rest = self._command(text)
        tg_name = tg_name_of(author)

        try:
            if command == 'start' and rest and rest != 'history' and chat_type == 'private':
                answer = self.site.link(rest, tg_user_id, tg_name)
                self.actor_cache.pop(tg_user_id, None)
                self.tg.send_plain(chat_id, str(answer.get('text') or ''))
                return
            actor = self.actor(tg_user_id, author=author)
        except SiteError as exc:
            log.warning('[BOT] сайт не ответил на вопрос о доступе: %s', exc.text)
            if shared and exc.kind == 'offline':
                raise RetryIntake from exc
            self.tg.send_plain(chat_id, SITE_DOWN_TEXT)
            return
        if command == 'start' and rest == 'history':
            command, rest = 'history', ''
        if command == 'start':
            if actor:
                self.tg.send_plain(chat_id, HELP_TEXT)
            elif chat_type == 'private':
                self.tg.send_plain(chat_id, refusal_text())
            return
        if actor is None:
            if chat_type == 'private' and self.refusal_due(tg_user_id):
                self.tg.send_plain(chat_id, refusal_text())
            return
        if command == 'history':
            if shared:
                from kultura_bot.engine import history
                history.command(self, chat_id, tg_user_id, chat_type == 'private', rest)
            else:
                self.tg.send_plain(chat_id, 'Общая история станет доступна после обновления сайта.')
            return
        if command == 'model':
            self.model_menu(chat_id, tg_user_id)
            return
        if command == 'new':
            if shared:
                body = {'chat_id': chat_id, 'tg_user_id': tg_user_id, 'event_id': f'm:{message["message_id"]}'}
                if self._register('new', body):
                    self.tg.send_plain(chat_id, NEW_DIALOG_TEXT)
                return
            # Через очередь чата: ответ, который ещё пишется, иначе сохранил бы старый диалог обратно.
            self.enqueue(chat_id, {'kind': 'new', 'message': message, 'actor': actor, 'text': '',
                                   'chat_type': chat_type})
            return
        if command == 'help':
            self.tg.send_plain(chat_id, HELP_TEXT)
            return
        if command == 'rich':
            choice = rest.strip().lower()
            if choice in ('on', 'вкл', 'включить', 'off', 'выкл', 'выключить'):
                self.set_format(chat_id, 'rich' if choice in ('on', 'вкл', 'включить') else 'plain', tg_user_id)
                return
            # Через очередь чата: примеры — несколько сообщений и запрос к сайту (картинка графика).
            self.enqueue(chat_id, {'kind': 'rich', 'message': message, 'actor': actor, 'text': '',
                                   'chat_type': chat_type})
            return
        document = message.get('document') or {}
        has_file = bool(message.get('photo') or document.get('mime_type') in DOCUMENT_MIMES or (shared and document))
        section = menu_section(command)
        if section and not rest and not has_file:
            # Меню раздела: готовые вопросы кнопками, без запроса к модели.
            self.tg.send_plain(chat_id, MENU_TEXT.format(title=section['description']),
                               reply_to=message.get('message_id') if chat_type != 'private' else None,
                               reply_markup=menu_markup(section))
            return
        if section:                                    # «/sales Кременчугская за октябрь» — сразу вопрос
            text = f'{section["description"]}: {rest}' if rest else section['description']
        mode, fast = 'answer', False
        report_commands = (settings.REPORT_COMMAND,) + tuple(settings.REPORT_ALIASES)
        if command == settings.FAST_COMMAND:
            # Быстрый режим — только этот вопрос (2026-11-08): «/fast вопрос», «/fast отчёт: …»,
            # «/fast /research вопрос», подписью к фото или PDF; следующий вопрос — снова на
            # обычной скорости.
            fast = True
            inner, inner_rest = self._command(rest)
            command, rest = (inner, inner_rest) if inner in report_commands else (None, rest)
            text = rest
            if not text and not has_file:
                self.tg.send_plain(chat_id, FAST_EMPTY_TEXT if settings.FAST_MODE else FAST_OFF_TEXT)
                return
        if command in report_commands:                # /research; /report — прежнее имя
            mode, text = 'report', rest
            if not text and not has_file:             # «/report» подписью к PDF — отчёт по файлу
                self.tg.send_plain(chat_id, REPORT_EMPTY_TEXT)
                return
        elif text.lower().startswith(tuple(w.lower() for w in settings.REPORT_WORDS)):
            mode = 'report'
        if not text and not has_file:
            self.tg.send_plain(chat_id, UNSUPPORTED_TEXT)
            return
        self.submit_question(chat_id, {'message': message, 'actor': actor, 'text': text, 'chat_type': chat_type,
                                      'mode': mode, 'fast': fast}, f'm:{message.get("message_id")}')

    def _register(self, action, body):
        registration = json.dumps([body['chat_id'], body.get('event_id')]) if action == 'ask' else ''
        if registration:
            self.store.set_meta('research:unconfirmed', registration)
        try:
            result = self.site.history(action, body)
            if registration and not WEB_QUESTION_RE.fullmatch(str((result.get('question') or {}).get('id') or '')):
                raise RetryIntake
        except SiteError as exc:
            if exc.kind in ('offline', 'auth') or exc.status >= 500 or exc.status == 429:
                log.warning('[BOT] сайт не подтвердил регистрацию Telegram, повтор по тому же номеру')
                raise RetryIntake from exc
            self.tg.send_plain(body['chat_id'], 'Доступ к Research отозван.' if exc.kind == 'denied' else exc.text)
            result = None
        if registration:
            self.store.set_meta('research:unconfirmed', '')
        return result

    def submit_question(self, chat_id, job, event_id):
        if (not (self.config or {}).get('shared_history') and
                self.store.get_meta('research:unconfirmed') != json.dumps([chat_id, event_id])):
            self.enqueue(chat_id, job)
            return
        from kultura_bot.engine import gateway
        tg = str(job['actor']['tg_user_id'])
        message = job['message']
        reply = message.get('reply_to_message') or {}
        body = {'tg_user_id': tg, 'chat_id': chat_id, 'event_id': event_id, 'message_id': message['message_id'],
                'source_kind': job.get('source') or 'message', 'mode': job['mode'], 'fast': bool(job.get('fast')),
                'question': job['text'] or 'Разбери приложенный файл.',
                'reply_to_message_id': reply.get('message_id') or 0}
        if reply and self._from_bot(reply):
            body['reply_hint'] = self.reply_block(chat_id, message)
        chosen = self.store.get_meta('model:' + tg)
        if chosen in gateway.MODELS:
            body['model'] = chosen
        uploads = []
        if message.get('photo'):
            uploads.append((max(message['photo'], key=lambda p: p.get('file_size') or 0), 'photo.jpg'))
        if message.get('document'):
            doc = message['document']
            uploads.append((doc, str(doc.get('file_name') or ('file.pdf' if doc.get('mime_type') == 'application/pdf'
                                                              else 'file'))))
        if uploads:
            body['files'] = []
            for item, name in uploads:
                data = self.tg.download(item['file_id'], settings.WEB_FILE_MAX_BYTES)
                if not data:
                    self.tg.send_plain(chat_id, 'Файл не удалось сохранить. Приложите его ещё раз.')
                    return
                body['files'].append({'name': name, 'data': base64.b64encode(data).decode('ascii')})
        self._register('ask', body)

    # ---------------------------------------------------------------- очередь

    def enqueue(self, chat_id: str, job: Dict[str, Any]) -> None:
        if job.get('kind') != 'web':
            from kultura_bot.engine import gateway
            chosen = self.store.get_meta('model:' + str(job.get('actor', {}).get('tg_user_id') or ''))
            if chosen in gateway.MODELS:
                job.setdefault('model', chosen)
        job.setdefault('asked_ts', time.time())          # журнал: когда пришёл вопрос (ждал ли очереди)
        if job.get('kind') not in ('new', 'rich'):
            # Вопрос записан сразу ('queued'): остановка, пока он ждёт очереди, не потеряет его
            # молча — после запуска чат получит «повторите вопрос» (store.take_interrupted_jobs).
            job['job_id'] = self.store.start_job(chat_id, job['actor']['tg_user_id'], status='queued')
        with self.lock:
            self.queues.setdefault(chat_id, deque()).append(job)
            if chat_id in self.busy:
                return
            self.busy.add(chat_id)
        try:
            self.executor.submit(self._drain, chat_id)
        except RuntimeError:
            # Сервер останавливается: начатые ответы доводятся до конца, новых не берём.
            # Вопрос не теряем молча — просим повторить.
            with self.lock:
                self.busy.discard(chat_id)
                dropped = list(self.queues.pop(chat_id, None) or [])
            for item in dropped:
                if item.get('job_id'):
                    self.store.finish_job(item['job_id'], 'error', 'restarting')
                if item.get('kind') == 'web':
                    self.web_finish(item['web_id'], {'status': 'error', 'error': 'restarting', 'shown': RESTARTING_TEXT})
            if is_telegram_chat(chat_id):
                self.tg.send_plain(chat_id, RESTARTING_TEXT)

    def _drain(self, chat_id: str) -> None:
        while True:
            with self.lock:
                queue = self.queues.get(chat_id)
                if not queue or self.stopping.is_set():
                    # остановка: ждавшие очереди остаются 'queued' — после запуска «повторите вопрос»
                    self.busy.discard(chat_id)
                    self.queues.pop(chat_id, None)
                    return
                job = queue.popleft()
            try:
                self.run_job(chat_id, job)
            except Exception:  # noqa: BLE001
                log.exception('[BOT] ответ в чат %s упал', chat_id)

    def run_job(self, chat_id: str, job: Dict[str, Any]) -> None:
        """Задание из очереди чата: /new или вопрос."""
        if job.get('kind') == 'new':
            self.store.delete_dialog(chat_id)
            self.tg.send_plain(chat_id, NEW_DIALOG_TEXT)
            return
        if job.get('kind') == 'rich':
            self.rich_demo(chat_id)
            return
        self.answer(chat_id, job)

    # ---------------------------------------------------------------- вид ответов (/rich)

    def _demo_message(self, markdown: str, labels) -> Dict[str, Any]:
        visible, how = formatting.split_how(markdown)
        return rich.message(visible, how=how, button_rows=rich_demo.demo_buttons(labels))

    def rich_demo(self, chat_id: str) -> None:
        """/rich: три примера в новом виде (третий с графиком шлёт сайт) и вопрос кнопками."""
        if not settings.RICH_MESSAGES:
            self.tg.send_plain(chat_id, RICH_OFF_TEXT)
            return
        if not links.is_group(chat_id):
            self.tg.send_rich_draft(chat_id, DEMO_DRAFT_ID, rich.draft('Готовлю примеры…'))
        message_id, reason = self.tg.send_rich(chat_id, self._demo_message(rich_demo.WEEK, rich_demo.WEEK_BUTTONS))
        if message_id is None:
            if reason != 'unknown':
                self.tg.send_plain(chat_id, f'Telegram не принял новый вид ответов ({reason}). Оставляю прежний.')
            return
        try:
            self.site.rich_demo(chat_id)
        except SiteError as exc:
            self.tg.send_plain(chat_id, f'Пример с графиком не пришёл: {exc.text}')
        self.tg.send_rich(chat_id, self._demo_message(rich_demo.PEOPLE, rich_demo.PEOPLE_BUTTONS))
        now_rich = self.chat_rich(chat_id, fresh=True)
        current = '\n\nСейчас в этом чате — ' + ('новый вид.' if now_rich else 'прежний вид.')
        self.tg.send_plain(chat_id, rich_demo.QUESTION + current, reply_markup={'inline_keyboard': [[
            {'text': rich_demo.CHOICE_RICH, 'callback_data': 'fmt:rich'},
            {'text': rich_demo.CHOICE_PLAIN, 'callback_data': 'fmt:plain'}]]})

    def set_format(self, chat_id: str, fmt: str, tg_user_id: str, *, edit_message_id: Optional[int] = None,
                   callback_id: str = '') -> None:
        """Выбор вида ответов (кнопка под примерами или «/rich on|off») -> сайт; ответ в чат."""
        try:
            data = self.site.set_chat_format(chat_id, fmt, tg_user_id)
        except SiteError as exc:
            log.warning('[BOT] вид ответов не сохранился: %s', exc.text)
            if callback_id:
                self.tg.answer_callback(callback_id, 'Сайт не ответил — нажмите ещё раз через минуту')
            else:
                self.tg.send_plain(chat_id, SITE_DOWN_TEXT)
            return
        enabled = bool(data.get('rich'))
        self.format_cache[chat_id] = (time.time(), enabled)
        text = RICH_ON_DONE if fmt == 'rich' else RICH_OFF_DONE
        if fmt == 'rich' and not enabled:
            text = RICH_OFF_TEXT
        if callback_id:
            self.tg.answer_callback(callback_id, 'Включил новый вид' if enabled else 'Оставил прежний вид')
        if edit_message_id is not None and self.tg.edit_plain(chat_id, edit_message_id, text):
            return
        self.tg.send_plain(chat_id, text)

    def model_menu(self, chat_id, tg_user_id):
        from kultura_bot.engine import gateway
        if not (self.config or {}).get('claudehub_key') and not gateway.api_key():
            self.tg.send_plain(chat_id, 'Выбор моделей пока не подключён: добавьте ключ ClaudeHub в настройках бота.')
            return
        selected = self.store.get_meta('model:' + str(tg_user_id))
        label = gateway.LABELS.get(selected or self.model_selection.model, 'по настройке сервиса')
        buttons = [[{'text': item['label'], 'callback_data': 'model:' + item['id']}] for item in gateway.choices()]
        self.tg.send_plain(chat_id, 'Модель для ваших следующих вопросов: ' + label,
                           reply_markup={'inline_keyboard': buttons})

    # ---------------------------------------------------------------- кнопки и «Остановить»

    def handle_callback(self, query: Dict[str, Any]) -> None:
        """Нажатие кнопки под сообщением бота: выбор вида, подсказка примера, вопрос следующего шага."""
        callback_id = str(query.get('id') or '')
        data = str(query.get('data') or '')
        author = query.get('from') or {}
        message = query.get('message') or {}
        chat = message.get('chat') or {}
        chat_id = str(chat.get('id') or '')
        if not callback_id or author.get('is_bot') or not author.get('id') or not chat_id:
            return
        if data.startswith(rich_demo.DEMO_PREFIX):
            label = data[len(rich_demo.DEMO_PREFIX):]
            self.tg.answer_callback(callback_id, rich_demo.DEMO_HINTS.get(
                label, 'Это пример: в настоящем ответе кнопка задаст боту этот вопрос.'))
            return
        if chat.get('type') in ('group', 'supergroup') and not settings.ANSWER_IN_GROUPS:
            self.tg.answer_callback(callback_id)
            return
        tg_user_id = str(author['id'])
        try:
            actor = self.actor(tg_user_id, author=author)
        except SiteError as exc:
            log.warning('[BOT] сайт не ответил на вопрос о доступе: %s', exc.text)
            self.tg.answer_callback(callback_id, 'Сайт не отвечает — нажмите ещё раз через пару минут')
            return
        if actor is None:
            self.tg.answer_callback(callback_id, 'Это закрытый бот сети «Культура»')
            return
        if data.startswith('hist:') and (self.config or {}).get('shared_history'):
            from kultura_bot.engine import history
            history.callback(self, query, chat_id, tg_user_id, chat.get('type') == 'private')
            return
        if data.startswith('model:'):
            from kultura_bot.engine import gateway
            chosen = data[len('model:'):]
            if chosen not in gateway.MODELS:
                self.tg.answer_callback(callback_id, 'Неизвестная модель')
                return
            if not (self.config or {}).get('claudehub_key') and not gateway.api_key():
                self.tg.answer_callback(callback_id, 'Ключ ClaudeHub не настроен')
                return
            self.store.set_meta('model:' + str(tg_user_id), chosen)
            self.tg.answer_callback(callback_id, 'Для новых вопросов: ' + gateway.LABELS[chosen])
            self.model_menu(chat_id, tg_user_id)
            return
        if data in ('fmt:rich', 'fmt:plain'):
            self.set_format(chat_id, data[4:], tg_user_id, edit_message_id=message.get('message_id'),
                            callback_id=callback_id)
            return
        if data.startswith(formatting.MENU_PREFIX):     # вопрос из меню раздела — новый вопрос
            question, continues = data[len(formatting.MENU_PREFIX):].strip(), False
        elif data.startswith(formatting.ASK_PREFIX):    # кнопка следующего шага — продолжение работы
            question, continues = data[len(formatting.ASK_PREFIX):].strip(), True
        else:
            self.tg.answer_callback(callback_id)
            return
        key = (chat_id, tg_user_id, message.get('message_id'), data)
        now = time.time()
        if not question or now - self.pressed.get(key, 0.0) < PRESS_DEDUP_S:
            self.tg.answer_callback(callback_id)
            return
        if len(self.pressed) > 5000:
            self.pressed.clear()
        self.tg.answer_callback(callback_id, f'Спрашиваю: «{question}»')
        asked = {'chat': chat, 'from': author, 'text': question, 'message_id': message.get('message_id')}
        if continues:
            # Как будто человек ответил (Reply) на это сообщение текстом кнопки: продолжение той работы.
            asked['reply_to_message'] = message
        # Меню — как будто вопрос написали: в личке ответ отдельным сообщением, в группе — ответом на меню.
        reply_to = message.get('message_id') if continues or chat.get('type') != 'private' else None
        self.submit_question(chat_id, {'message': asked, 'actor': actor, 'text': question, 'chat_type': chat.get('type'),
                                       'mode': 'answer', 'reply_to': reply_to, 'source': 'button' if continues else 'menu'},
                             'c:' + callback_id)
        self.pressed[key] = now

    def handle_stop(self, update: Dict[str, Any]) -> None:
        """Нажали «Остановить» у черновика: остановить работу этого чата (если черновик — её)."""
        chat_id = str((update.get('chat') or {}).get('id') or '')
        draft_id = update.get('draft_id')
        with self.lock:
            running = self.running.get(chat_id)
            if running is None:
                running = next((r for r in self.running.values() if r[0] == draft_id
                                and r[2].get('telegram_author') == chat_id), None)
        if running is None or running[0] != draft_id or running[1].is_set():
            return
        if running[2].get('research_qid'):
            sender = str((update.get('from') or {}).get('id') or chat_id)
            if sender != chat_id or not self._register('stop', {'tg_user_id': sender, 'chat_id': chat_id,
                                                                'qid': running[2]['research_qid']}):
                return
        log.info('[BOT] чат %s: нажали «Остановить»', chat_id)
        running[1].set()
        # Сразу видно, что нажатие дошло: идущий шаг модели может длиться до минуты. Потом это
        # сообщение станет «Остановил» (answer).
        running[2]['notice'] = self.tg.send_plain(chat_id, STOPPING_TEXT)

    def handle_reaction(self, update: Dict[str, Any]) -> None:
        """Реакция человека на сообщение бота -> оценка записи журнала (сайт найдёт её по сообщению)."""
        if not settings.JOURNAL:
            return
        chat_id = str((update.get('chat') or {}).get('id') or '')
        user = update.get('user') or {}
        message_id = update.get('message_id')
        if not chat_id or not user.get('id') or user.get('is_bot') or not isinstance(message_id, int):
            return
        reactions = []
        for item in update.get('new_reaction') or []:
            if not isinstance(item, dict):
                continue
            if item.get('type') == 'emoji' and item.get('emoji'):
                reactions.append(str(item['emoji'])[:16])
            elif item.get('type') == 'custom_emoji':
                reactions.append('custom')
            elif item.get('type') == 'paid':
                reactions.append('paid')
        try:
            self.site.journal_feedback(chat_id, message_id, str(user['id']), reactions)
        except SiteError as exc:
            log.warning('[BOT] реакция не дошла до журнала: %s', exc.text)

    # ---------------------------------------------------------------- журнал вопросов и ответов

    def _journal(self, entry: Dict[str, Any], **kwargs: Any) -> None:
        """Запись о работе — в свою базу и сразу на сайт; ничего здесь не роняет ответ."""
        if not settings.JOURNAL:
            return
        try:
            record = journal.finish(entry, **kwargs)
            dropped = self.store.outbox_add(record)
            if dropped:
                log.warning('[BOT] журнал: сайт давно не принимает записи — %s старых выброшено', dropped)
        except Exception:  # noqa: BLE001
            log.exception('[BOT] журнал: запись не собралась')
            return
        self.flush_journal(force=True)

    def flush_journal(self, force: bool = False) -> None:
        """Отправить сайту ждущие записи журнала пачками. Сайт не ответил — снова не раньше FLUSH_RETRY_S
        (force — после свежей записи: попробовать сразу)."""
        if not settings.JOURNAL or (not force and time.time() < self.journal_retry_at):
            return
        if not self.journal_lock.acquire(blocking=False):
            return
        try:
            for _ in range(10):                        # не больше 200 записей за раз
                batch = self.store.outbox_batch(JOURNAL_BATCH)
                if not batch:
                    return
                try:
                    answer = self.site.journal(batch)
                except Exception as exc:  # noqa: BLE001 — журнал не роняет ни ответ, ни опрос Telegram
                    self.journal_retry_at = time.time() + FLUSH_RETRY_S
                    reason = exc.text if isinstance(exc, SiteError) else f'{type(exc).__name__}: {exc}'
                    log.warning('[BOT] журнал: сайт не принял записи (%s), ждут: %s', reason,
                                self.store.outbox_count())
                    return
                rejected = [r for r in answer.get('rejected') or [] if isinstance(r, dict)]
                for item in rejected:
                    log.warning('[BOT] журнал: сайт отверг запись %s: %s', item.get('uid'), item.get('error'))
                done = list(answer.get('saved') or []) + [r.get('uid') for r in rejected]
                if not done:
                    self.journal_retry_at = time.time() + FLUSH_RETRY_S
                    return
                self.store.outbox_drop(done)
            self.journal_retry_at = 0.0
        finally:
            self.journal_lock.release()

    # ---------------------------------------------------------------- ответ

    def _tool_typical(self) -> Dict[str, float]:
        """«Обычно до N с» для каждого инструмента с историей (progress.typical_seconds)."""
        out: Dict[str, float] = {}
        try:
            for name, samples in self.store.tool_durations().items():
                typical = progress.typical_seconds(samples)
                if typical is not None:
                    out[name] = typical
        except Exception:  # noqa: BLE001 — без истории прогресс просто без «обычно до»
            log.exception('[BOT] не прочёл длительности инструментов')
        return out

    def _save_stats(self, job_id: int, tracker: 'progress.Tracker') -> None:
        """Удачная работа — в историю оценки «сколько осталось» (job_stats, tool_stats)."""
        try:
            self.store.add_job_stats(job_id, tracker.stats_mode, tracker.elapsed(), steps=int(tracker.spend.steps),
                                     tool_calls=tracker.tool_calls, cost_usd=float(tracker.spend.usd),
                                     shown_eta=tracker.shown_eta, shown_at=tracker.shown_at, tools=tracker.tool_times)
        except Exception:  # noqa: BLE001 — учёт не роняет ответ
            log.exception('[BOT] не записал время работы')

    @staticmethod
    def _limit(kind: str) -> int:
        """Предел файла: settings.INPUT_FILE_MAX_BYTES, картинке — не больше предела Claude API."""
        limit = settings.INPUT_FILE_MAX_BYTES
        return min(limit, IMAGE_MAX_BYTES) if kind == 'image' else limit

    def _web_files(self, job: Dict[str, Any], out: Any) -> List[Dict[str, Any]]:
        """Файлы вопроса с сайта -> блоки для Claude, как фото и PDF из Telegram: картинка — image, PDF —
        document, таблица и текст — text (сайт уже перевёл их в текст). Не скачался — пометка человеку."""
        blocks: List[Dict[str, Any]] = []
        for item in job.get('files') or []:
            kind = item.get('kind')
            limit = self._limit('image') if kind == 'image' else settings.WEB_FILE_MAX_BYTES
            try:
                data = self.site.web_file(job['web_id'], item['n'], limit)
            except SiteError as exc:
                log.warning('[BOT] файл %s вопроса %s не скачался: %s', item['n'], job['web_id'], exc.text)
                out.say(f'Файл «{item["name"]}» не скачался — отвечаю без него.')
                continue
            if kind == 'image' and item.get('mime') in WEB_IMAGE_MIMES:
                blocks.append({'type': 'image', 'source': {'type': 'base64', 'media_type': item['mime'],
                                                           'data': base64.b64encode(data).decode('ascii')}})
            elif kind == 'pdf':
                blocks.append({'type': 'document', 'source': {'type': 'base64', 'media_type': 'application/pdf',
                                                              'data': base64.b64encode(data).decode('ascii')}})
            elif kind in ('table', 'text'):
                blocks.append({'type': 'text', 'text': data.decode('utf-8', errors='replace')})
        return blocks

    def _files(self, message: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Фото и PDF из сообщения -> блоки image/document для Claude (base64)."""
        found = []
        if message.get('photo'):
            biggest = max(message['photo'], key=lambda p: p.get('file_size') or 0)
            found.append(('image', PHOTO_MIME, biggest['file_id']))
        document = message.get('document') or {}
        kind = DOCUMENT_MIMES.get(document.get('mime_type'))
        if kind:
            found.append((kind, document['mime_type'], document['file_id']))
        blocks: List[Dict[str, Any]] = []
        for kind, mime, file_id in found:
            data = self.tg.download(file_id, self._limit(kind))
            if data:
                blocks.append({'type': kind, 'source': {'type': 'base64', 'media_type': mime,
                                                        'data': base64.b64encode(data).decode('ascii')}})
        return blocks

    @staticmethod
    def header(actor: Dict[str, Any], mode: str = 'answer', limit: Optional[float] = None, rich_view: bool = False,
               web: bool = False) -> str:
        now = msk_now()
        limit = settings.REPORT_BUDGET_USD if limit is None else limit
        report = f' · режим: отчёт — страница common_report_send, предел ${limit:.2f}' if mode == 'report' else ''
        view = ' · оформление: богатое сообщение' if rich_view else ''
        # Вопрос со страницы сайта (2026-11-09): ответ, графики и отчёт показывает страница, а не Telegram.
        where = ' · спрашивают со страницы сайта kultura.research: графики и отчёт — на ней' if web else ''
        return (f'[{WEEKDAYS[now.weekday()]} {now.strftime("%d.%m.%Y %H:%M")} МСК · {calendar_text(now)}{report}{view}'
                f'{where} · пишет {actor["display_name"]} ({actor["login"]})]')

    def how_link(self, chat_id: str, visible: str, how: str):
        """«Как считается» -> записка на сайте и ссылка или кнопка. Вернуть (текст, reply_markup).

        Сайт не ответил — блок возвращается в ответ свёрнутой цитатой (ничего не теряется)."""
        try:
            note_id = self.site.note(chat_id, how)
        except SiteError as exc:
            log.warning('[BOT] записка «Как считается» не сохранилась: %s', exc.text)
            quoted = '\n'.join('>> ' + line if line.strip() else '>>' for line in
                               [links.HOW_TEXT] + how.split('\n'))
            return (f'{visible}\n\n{quoted}' if visible else quoted), None
        target = links.how_target(chat_id, note_id, self.username)
        if 'link' in target:
            return formatting.with_link(visible, links.HOW_TEXT, target['link']), None
        return visible, {'inline_keyboard': [[target['button']]]}

    def get_catalog(self) -> tools.Catalog:
        """Правила и инструменты с сайта (обновляются раз в settings.CATALOG_TTL_S)."""
        with self.catalog_lock:
            if self.catalog is not None and time.time() - self.catalog_at < settings.CATALOG_TTL_S:
                return self.catalog
            try:
                self.catalog = tools.load_catalog(self.site)
                self.catalog_at = time.time()
            except SiteError as exc:
                if self.catalog is None:
                    raise
                log.warning('[BOT] каталог не обновился, отвечаю по прежнему: %s', exc.text)
                self.catalog_at = time.time() - settings.CATALOG_TTL_S + 60     # ещё раз через минуту
            return self.catalog

    def deliver(self, chat_id: str, answer: str, *, ctx: tools.ToolContext, spend: agent.Spend,
                notice: str = '', reply_to: Optional[int] = None, rich_view: bool = False) -> None:
        """Ответ модели -> Telegram: «Как считается» за ссылкой, строка цены, уведомление, кнопки.

        График или отчёт уже ушли подписью-ответом, а текста нет — второго сообщения нет
        (кроме уведомления и строки цены, пока она включена). rich_view — богатым сообщением
        (deliver_rich); Telegram отказал — прежним видом."""
        visible, how = formatting.split_how(answer or '')
        if ctx.report_mode and ctx.reports_sent:
            # Режим отчёта: ответ — страница; текст модели после неё («Отчёт отправлен») не нужен.
            if visible.strip():
                log.info('[BOT] отчёт ушёл страницей, текст после него не отправлен: %s', visible[:200])
            visible, how = '', ''
        visible, ask = formatting.split_buttons(visible)
        if rich_view and self.deliver_rich(chat_id, visible, how, ask, ctx=ctx, spend=spend, notice=notice,
                                           reply_to=reply_to):
            return
        ctx.delivered = {'format': 'plain', 'message_ids': []}
        markup = None
        if how:
            visible, markup = self.how_link(chat_id, visible, how)
        sent_card = bool(ctx.charts_sent or ctx.reports_sent)
        text = visible or ('' if sent_card or markup else 'Готово.')
        if notice and text:
            # Пометка — над ответом; у ответа-карточки (отчёт, график) текста нет: под картинкой, рядом
            # со строкой цены, она только путала (2026-10-29) — её нет.
            text = f'*{notice}*\n\n{text}'
        limit = spend.budget()
        if settings.SHOW_COST or (limit and spend.usd >= limit):
            text = f'{text}\n\n{cost_line(spend)}' if text else cost_line(spend)
        markup = formatting.button_markup(ask, markup)
        if text or markup:
            ids = self.tg.send_markdown(chat_id, text or links.HOW_TEXT, reply_to=reply_to, reply_markup=markup)
            ctx.delivered['message_ids'] = [i for i in ids or [] if isinstance(i, int)]

    def deliver_rich(self, chat_id: str, visible: str, how: str, ask: List[str], *, ctx: tools.ToolContext,
                     spend: agent.Spend, notice: str = '', reply_to: Optional[int] = None) -> bool:
        """Ответ одним богатым сообщением: «Как считается» — свёрнутым блоком внутри, строка цены — подвалом,
        кнопки — внутри. True — ушло (или могло уйти: Telegram не ответил — второй раз не шлём); False —
        Telegram отказал или ответ велик: вызывающий шлёт прежним видом."""
        sent_card = bool(ctx.charts_sent or ctx.reports_sent)
        text = visible or ('' if sent_card or how else 'Готово.')
        if notice and text:
            text = f'*{notice}*\n\n{text}'
        limit = spend.budget()
        if settings.SHOW_COST or (limit and spend.usd >= limit):
            text = f'{text}\n\n{cost_line(spend)}' if text else cost_line(spend)
        if not text and not how and not ask:
            return True
        try:
            message = rich.message(text, how=how, button_rows=formatting.ask_buttons(ask))
        except rich.RichError as exc:
            log.info('[BOT] ответ не собрался богатым сообщением (%s) — прежним видом', exc)
            return False
        message_id, reason = self.tg.send_rich(chat_id, message, reply_to=reply_to)
        if message_id is None:
            if reason == 'unknown':
                ctx.delivered = {'format': 'rich', 'message_ids': []}
            return reason == 'unknown'
        ctx.delivered = {'format': 'rich', 'message_ids': [message_id]}
        try:
            stored = text + (f'\n\nКак считается:\n{how}' if how else '')
            self.store.save_sent(chat_id, message_id, stored)
        except Exception:  # noqa: BLE001 — ответ уже в чате; без записи только продолжение будет по блокам
            log.exception('[BOT] не записал текст ответа')
        return True

    def finish_report(self, client, persona, ctx: tools.ToolContext, result: agent.TurnResult,
                      question: str, *, saved_data: bool = False):
        """Режим отчёта, а страница не ушла (модель ответила текстом сама или упёршись в предел).

        Сначала одна просьба оформить ответ страницей (REPORT_NUDGE: REPORT_FINISH_ROUNDS шагов, можно
        только common_report_send — данные уже собраны). Не помогло — страницу из текста ответа
        собирает сам бот (report_text.build) тем же инструментом: ни одного запроса к Claude, поэтому
        и при исчерпанном дневном пределе. Вернуть (итог хода, как кончилось):
            'nudge'    страницу отправила модель после просьбы
            'auto'     страницу собрал бот из текста
            'unknown'  отправка «статус неизвестен» (Telegram не ответил, страница могла дойти) —
                       повторять нельзя, текст модели уходит как есть
            'empty'    текста нет (отказ модели) — собирать не из чего
            иначе      причина, почему страница не собралась (текст уходит сообщением)"""
        if ctx.report_unknown:
            return result, 'unknown'
        if (not ctx.report_only and 'refusal' not in result.notes and not (ctx.spend and ctx.spend.at_limit())
                and self._daily_budget_left(ctx.user)):
            ctx.report_only = True
            log.warning('[BOT] отчёт: модель ответила текстом — прошу оформить его страницей')
            try:
                retry = agent.run_turn(client, system_text=persona.system, tool_list=persona.toolset.defs,
                                       history=result.messages, user_content=[{'type': 'text', 'text': REPORT_NUDGE}],
                                       ctx=ctx, store=self.store, max_rounds=settings.REPORT_FINISH_ROUNDS,
                                       on_usage=self.add_usage, fast=ctx.fast)
            except agent.Stopped:
                raise
            except Exception as exc:  # noqa: BLE001 — и дневной предел: готовый ответ не теряем, страница — из текста
                log.warning('[BOT] отчёт: просьба оформить страницей не удалась: %s', exc)
            else:
                text = retry.text if ctx.reports_sent else max(result.text, retry.text, key=len)
                result = dataclasses.replace(retry, text=text, notes=result.notes + retry.notes,
                                             cost_usd=result.cost_usd + retry.cost_usd)
            if ctx.reports_sent:
                return result, 'nudge'
            if ctx.report_unknown:
                return result, 'unknown'
        if 'refusal' in result.notes or not result.text.strip():
            return result, 'empty'
        log.warning('[BOT] отчёт: модель не отправила страницу — собираю её из текста ответа')
        block = {'id': 'auto_report', 'name': tools.REPORT_TOOL,
                 'input': {'report': report_text.build(result.text, question, saved_data=saved_data)}}
        outcome = tools.execute(block, ctx)
        if ctx.report_unknown:
            return result, 'unknown'
        if outcome.get('is_error'):
            reason = ' '.join(str(b.get('text') or '') for b in outcome.get('content') or [] if isinstance(b, dict))
            log.warning('[BOT] отчёт: страница из текста не собралась: %s', reason)
            return result, reason.strip()[:300] or 'сайт не ответил'
        return dataclasses.replace(result, text=''), 'auto'

    def question_limit(self, report_mode: bool, user: str = '', already_spent: float = 0.0) -> float:
        """Предел расхода на этот вопрос: обычный или отчёта, но не больше остатка дня этого человека
        (USER_DAILY_BUDGET_USD) и всех (DAILY_BUDGET_USD, если задан) минус DAILY_RESERVE_USD — вопрос
        завершается ответом (страницей) раньше дневной остановки."""
        limit = settings.REPORT_BUDGET_USD if report_mode else settings.QUESTION_BUDGET_USD
        rests = []
        if settings.DAILY_BUDGET_USD:
            rests.append(settings.DAILY_BUDGET_USD - self.store.spent_on())
        if settings.USER_DAILY_BUDGET_USD and user:
            rests.append(settings.USER_DAILY_BUDGET_USD - self.store.spent_by(user))
        for rest in rests:
            # Остаток дня не меньше цента: 0 значил бы «без предела».
            left = already_spent + max(rest - settings.DAILY_RESERVE_USD, 0.01)
            limit = min(limit, left) if limit else left
        return limit

    def _daily_budget_left(self, user: str = '') -> bool:
        """Дневной предел (человека и общий) ещё не исчерпан (просьба — это запрос к Claude)."""
        try:
            agent.check_budget(self.store, user)
        except agent.BudgetExceeded:
            return False
        return True

    def write_from_evidence(self, client, ctx, evidence, conversation):
        """One text-only task on the selected model. Retain the original tool receipts for follow-ups."""
        ctx.report_only = ctx.report_mode
        brief = report_text.WRITING_BRIEF if ctx.report_mode else report_text.ANSWER_BRIEF
        result = agent.run_turn(client, system_text=brief, tool_list=[], history=[], user_content=evidence,
                                ctx=ctx, store=self.store, on_usage=self.add_usage, text_only=True)
        agent.check_stop(ctx)
        result.messages = [*conversation, {'role': 'assistant', 'content': [{'type': 'text', 'text': result.text}]}]
        return result

    def finish_budget_interruption(self, client, ctx, failure, current):
        """Finalize the work already paid for. A failure of the writer must preserve the original checkpoint."""
        agent.check_stop(ctx)
        evidence = report_text.evidence_messages(current)
        long_wait = getattr(failure.cause, 'retry_after', 0) > settings.GATEWAY_MAX_RETRY_WAIT_S
        if evidence and not long_wait and self._daily_budget_left(ctx.user):
            try:
                written = self.write_from_evidence(client, ctx, evidence, failure.messages)
            except agent.Stopped:
                raise
            except Exception as exc:
                log.warning('[BOT] не удалось дописать ответ из сохранённых данных (%s)', type(exc).__name__)
            else:
                written.notes.append('question_budget')
                return written
        agent.check_stop(ctx)
        draft = report_text.prepared_text(current)
        sources = report_text.receipt_summary(current, getattr(ctx.progress, 'titles', {}))
        if not draft and not sources:
            raise failure
        ctx.report_only = ctx.report_mode
        text = '\n\n'.join(filter(None, [
            'Частичный результат. Итоговый вывод по вопросу составить не удалось.', draft, sources,
            'Чтобы продолжить по сохранённым данным, напишите «Продолжи» в этой беседе.']))
        return agent.TurnResult(text=text, messages=[*failure.messages, GATEWAY_CHECKPOINT],
                                notes=['question_budget', 'partial'])

    def answer(self, chat_id: str, job: Dict[str, Any]) -> None:
        """Вопрос -> ответ. Куда — решает out: чат Telegram (TelegramOut) или вопрос со страницы сайта
        (WebOut, 2026-11-09): разговор, инструменты, агенты, пределы и журнал — одни и те же."""
        # Одно чтение конфигурации: смена ключа/модели в ready не меняет этот вопрос.
        config_snapshot = dict(self.config or {})
        if job.get('model'):
            config_snapshot.update(provider='claudehub', model=job['model'], effort='xhigh', agent_effort='xhigh')
        selected = providers.selection(config_snapshot) if config_snapshot else self.model_selection
        key = providers.api_key(config_snapshot, selected) if config_snapshot else self.key
        question_secrets = self._secrets() + (key,)
        archived = job.get('kind') == 'web'
        native = archived and bool(job.get('delivery'))
        web = archived and not native
        destination = job['delivery']['chat_id'] if native else chat_id
        if native:
            out = SharedTelegramOut(self, job)
        elif web:
            out = WebOut(self, job)
        else:
            out = TelegramOut(self, chat_id, job)
        message = job.get('message') or {}
        job_id = job.get('job_id') or self.store.start_job(chat_id, job['actor'].get('tg_user_id') or '')
        self.store.run_job(job_id)
        entry = journal.start(job, destination, job_id)
        if archived:
            entry['research_qid'] = job['web_id']
        entry.update(provider=selected.provider, model=selected.model)
        started_ts = time.time()
        try:
            # Права — ещё раз: пока вопрос ждал очереди, привязку могли снять, а админство — отозвать
            # (вопрос с сайта сайт проверил, когда отдавал его серверу).
            actor = job['actor'] if web else self.actor(job['actor']['tg_user_id'], fresh=True)
            if native and person_key(actor) != person_key(job['actor']):
                actor = None
            catalog = self.get_catalog()
        except SiteError as exc:
            log.warning('[BOT] сайт не ответил перед ответом: %s', exc.text)
            out.say(SITE_DOWN_TEXT)
            self.store.finish_job(job_id, 'error', f'site: {exc.text}')
            out.done('error', f'site: {exc.text}', SITE_DOWN_TEXT)
            self._journal(entry, status='error', error=f'site: {exc.text}', shown=SITE_DOWN_TEXT,
                          started_ts=started_ts)
            return
        if actor is None:
            self.store.finish_job(job_id, 'error', 'no access')
            out.done('error', 'no access', NO_ACCESS_TEXT)
            self._journal(entry, status='error', error='no access', started_ts=started_ts)
            return
        entry.update(login=str(actor.get('login') or ''), name=str(actor.get('display_name') or ''))
        status, error, shown, result = 'done', '', '', None
        report_mode = job.get('mode') == 'report'
        mode = 'report' if report_mode else 'answer'
        asker = person_key(actor) or person_key(job['actor'])
        recovery = job.get('recovery') or {}
        writing = bool(recovery.get('write_report'))
        limit = self.question_limit(report_mode, asker, already_spent=recovery.get('cost_usd', 0.0))
        spend = agent.Spend(limit=limit, usd=recovery.get('cost_usd', 0.0), steps=recovery.get('steps', 0),
                            fast_steps=recovery.get('fast_steps', 0))
        rich_view = False if web else self.chat_rich(destination)
        stop = threading.Event()                   # «Остановить»: у черновика Telegram или на странице сайта
        fast = bool(job.get('fast')) and settings.FAST_MODE and selected.provider != 'claudehub'      # «/fast …» — этот вопрос и его агенты
        ctx = tools.ToolContext(site=self.site, chat_id=destination, allowed=catalog.bot.toolset.names, spend=spend,
                                report_mode=report_mode, stop=stop, user=asker, fast=fast,
                                web_question=job['web_id'] if web else '')
        stop_notice: Dict[str, Any] = {}
        if native:
            out.ctx = ctx
            ctx.allow_delivery = out.allowed
            stop_notice.update(telegram_author=job['actor']['tg_user_id'], research_qid=job['web_id'])
        with self.lock:
            self.running[chat_id] = (job_id, stop, stop_notice)
        # Прогресс (engine/progress.py): в Telegram — «печатает…», а дольше PROGRESS_AFTER_S — сообщение
        # «что делаю, сколько осталось», убирается, когда ушёл ответ; на сайте — те же строки на странице.
        stats_mode = providers.timing_profile(mode, selected, fast)
        tracker = progress.Tracker(mode, spend, limit=limit, durations=self.store.recent_durations(stats_mode),
                                   tool_typical=self._tool_typical(), titles=catalog.titles,
                                   is_finishing=lambda: ctx.report_only)
        tracker.stats_mode = stats_mode
        tracker.use_default_history = selected.provider not in ('openai', 'claudehub')
        ctx.progress = tracker
        reporter = out.reporter(tracker, mode=mode, job_id=job_id, rich_view=rich_view, stop=stop)
        try:
            header = self.header(actor, mode, limit, rich_view=rich_view, web=web)
            reply = (job['delivery'].get('reply_hint') or '') if native else ''
            if not archived:
                reply = self.reply_block(chat_id, message)
            user_content = [{'type': 'text', 'text': f'{header}\n{reply}{job["text"] or "(без текста)"}'
                                                     f'{web_files_line(job.get("files")) if archived else ""}'}]
            if archived:
                if not recovery:
                    user_content += self._web_files(job, out)
            else:
                files = self._files(message)
                document = message.get('document') or {}
                if document and document.get('mime_type') not in DOCUMENT_MIMES:
                    out.say(UNSUPPORTED_FILE_TEXT)
                elif (message.get('photo') or document) and not files:
                    out.say(f'Файл не скачался или слишком большой (картинка — до '
                            f'{self._limit("image") / 1e6:.1f} МБ, PDF — до '
                            f'{self._limit("document") / 1e6:.0f} МБ) — отвечаю без него.')
                user_content += files

            persona = catalog.bot
            # An operator may have matched a still-retained document to this exact finished
            # question after the normal idle interval. Read it before normal cache maintenance.
            reviewed = writing and recovery.get('source_finished_ts')
            retained = self.store.get_dialog(chat_id) if reviewed else None
            if archived and retained is None:
                self.store.prune_dialogs('web:', settings.DIALOG_IDLE_MINUTES * 60)
            dialog = retained or self.store.get_dialog(chat_id)
            notice = ''
            recent_review = False
            if recovery:
                recent_review = (retained is not None and abs(retained['last_ts'] - reviewed) <= 5
                                 and 0 <= time.time() - recovery['reviewed_ts'] < settings.DIALOG_IDLE_MINUTES * 60)
                if (selected.provider != 'claudehub' or not dialog or dialog['fingerprint'] != persona.fingerprint
                        or dialog['messages'][-1:] != [GATEWAY_CHECKPOINT]
                        or checkpoint_digest(dialog['messages']) != recovery['checkpoint']
                        or (job.get('model') or checkpoint_model(dialog['messages'])) != selected.model
                        or (time.time() - dialog['last_ts'] > settings.DIALOG_IDLE_MINUTES * 60 and not recent_review)):
                    raise ValueError('Сохранённый шаг этой беседы уже недоступен. Продолжение остановлено.')
                if spend.at_limit() and not writing:
                    raise agent.BudgetExceeded('Лимит расходов этого вопроса уже исчерпан.')
                user_content = [{'type': 'text', 'text': f'{header}\n{RESUME_QUESTION}'}]
            if dialog is not None:
                # Only the explicit continuation of a saved gateway failure can reuse a large
                # history that was already sent on this question. New topics keep the usual cap.
                resume_checkpoint = (selected.provider == 'claudehub'
                                     and (recovery or (job.get('text') or '').strip().casefold() == 'продолжи')
                                     and dialog['messages'][-1:] == [GATEWAY_CHECKPOINT])
                idle = time.time() - dialog['last_ts'] > settings.DIALOG_IDLE_MINUTES * 60
                if idle and not recent_review:
                    dialog = None                      # молча: прошлую работу продолжают ответом на неё
                elif dialog['fingerprint'] != persona.fingerprint:
                    notice, dialog = FINGERPRINT_NOTICE, None
                elif (selected.provider != 'openai' and not resume_checkpoint and
                      len(str(dialog['messages'])) > settings.DIALOG_MAX_CHARS):
                    notice, dialog = LONG_DIALOG_NOTICE, None
            if archived and dialog is None and job.get('history'):
                # Беседа на сайте продолжается, а диалог начат заново (простой, новые инструкции): прошлые
                # вопросы и ответы беседы — блоком перед вопросом, как ответ на сообщение бота в Telegram.
                reply = web_history_block(job['history']) + reply
                user_content[0]['text'] = f'{header}\n{reply}{job["text"] or "(без текста)"}{web_files_line(job.get("files"))}'
            if reply:
                notice = ''                            # ответ на сообщение бота — та работа и так перед вопросом
            if job.get('fast') and not fast:
                notice = f'{notice} {FAST_OFF_NOTICE}'.strip()
            history = dialog['messages'] if dialog else []
            started_at = dialog['started_at'] if dialog else msk_now().isoformat(timespec='seconds')
            turns = dialog['turns'] if dialog else 0

            if not key:
                raise ValueError('Ключ выбранного подключения не настроен')
            client = self.client_factory(key) if self.client_factory else providers.client_for(key, selected)
            agent_header = self.header(actor)          # агенту — без «режим: отчёт»: страницу собирает бот

            def run_agent(name: str, task: str) -> str:
                tracker.agent_start(config.load_agents()[name].title)
                try:
                    return agent.run_agent(client, catalog.agents[name], task, parent=ctx, store=self.store,
                                           header=agent_header, on_usage=self.add_usage)
                finally:
                    tracker.agent_done()
            if writing:
                evidence = report_text.evidence_messages(history[checkpoint_question_start(history):])
                if not web or not report_mode or not evidence:
                    raise ValueError('В сохранённых шагах нет данных для оформления отчёта.')
                result = self.write_from_evidence(client, ctx, evidence, history[:-1])
            else:
                ctx.run_agent = run_agent
                try:
                    result = agent.run_turn(client, system_text=persona.system, tool_list=persona.toolset.defs,
                                            history=history, user_content=user_content, ctx=ctx, store=self.store,
                                            max_rounds=settings.REPORT_MAX_TOOL_ROUNDS if report_mode else None,
                                            on_usage=self.add_usage, fast=ctx.fast)
                except agent.InterruptedGatewayTurn as exc:
                    if not spend.at_limit():
                        raise
                    agent.check_stop(ctx)
                    if ctx.reports_sent or ctx.charts_sent:
                        result = agent.TurnResult(text='', messages=exc.messages, notes=['question_budget'])
                    else:
                        start = checkpoint_question_start(history) if recovery else len(history)
                        current = [m for m in exc.messages[start:] if m != GATEWAY_CHECKPOINT]
                        result = self.finish_budget_interruption(client, ctx, exc, current)
                        writing = report_mode
            if report_mode and not ctx.reports_sent:
                result, path = self.finish_report(client, persona, ctx, result, job['text'], saved_data=writing)
                error = 'report: ' + REPORT_PATHS.get(path, path)
                if path not in REPORT_PATHS:
                    notice = f'{notice} ' if notice else ''
                    notice += f'Страницу отчёта собрать не удалось ({path}) — ответ ниже сообщением.'
            self.store.save_dialog(chat_id, persona.fingerprint, started_at, result.messages, turns + 1)
            out.deliver(result.text, ctx=ctx, spend=spend, notice=notice, rich_view=rich_view)
            if self.status['claude_error']:             # Claude снова отвечает — ошибку со страницы убрать
                self.set_status(self.status['state'], self.status['detail'], claude_error='')
        except agent.Stopped:
            # «Остановить»: диалог не пишется — следующий вопрос продолжает разговор до этого.
            status, error, shown = 'error', 'stopped', STOPPED_TEXT
            out.stopped(stop_notice)
        except agent.InterruptedGatewayTurn as exc:
            status, error = 'error', f'server: {exc}'
            if isinstance(exc.cause, agent.BudgetExceeded):
                error, shown = 'budget', str(exc)
            else:
                shown = str(exc).rstrip('.') + '. Шлюз временно недоступен.'
            try:
                checkpoint = [*exc.messages, GATEWAY_CHECKPOINT]
                self.store.save_dialog(chat_id, persona.fingerprint, started_at, checkpoint, turns + 1)
            except Exception:
                log.exception('[BOT] не удалось сохранить ход прерванного вопроса')
            else:
                if (web and not writing and (job.get('model') or checkpoint_model(checkpoint)) == selected.model
                        and not ctx.cards and not stop.is_set() and (not limit or spend.usd < limit)):
                    temporary = isinstance(exc.cause, gateway.TemporaryGatewayError)
                    if temporary and exc.cause.retry_after <= settings.GATEWAY_MAX_RETRY_WAIT_S and not recovery:
                        out.payload['retry_checkpoint'] = checkpoint_digest(checkpoint)
                    elif (report_mode and (not temporary or exc.cause.retry_after <= settings.GATEWAY_MAX_RETRY_WAIT_S)
                          and report_text.evidence_messages(checkpoint)):
                        out.payload['report_checkpoint'] = checkpoint_digest(checkpoint)
                shown += ' Выполненные шаги сохранены.'
                if error != 'budget':
                    if report_mode and web:
                        followup = 'В режиме «Исследование» напишите «Продолжи» в этой беседе.'
                    elif report_mode:
                        followup = 'Напишите «/research Продолжи» в этом чате.'
                    else:
                        followup = 'Напишите «Продолжи» в этой беседе.'
                    shown += f' На продолжение есть {settings.DIALOG_IDLE_MINUTES} мин. ' + followup
            log.warning('[BOT] вопрос прерван: %s', exc)
            out.say(shown)
        except agent.BudgetExceeded as exc:
            status, error, shown = 'error', 'budget', str(exc)
            out.say(shown)
        except Exception as exc:  # noqa: BLE001 — любая беда -> понятный ответ в чат
            kind, text = providers.describe_error(exc, selected, secrets=question_secrets)
            status, error = 'error', f'{kind}: {text}'
            log.warning('[BOT] ответ не получился (%s): %s', kind, text)
            if kind == 'bad_request' and selected.provider == 'anthropic':
                self.store.delete_dialog(chat_id)        # битая история не должна ломать следующие вопросы
                text += ' Диалог начат заново — повторите вопрос.'
            elif kind == 'other':
                log.exception('[BOT] сбой ответа')
                text = f'Не получилось ответить: {text}'
            shown = text
            out.say(text)
            if kind in ('auth', 'denied', 'billing', 'offline'):
                # Опрос Telegram идёт и пишет «работает» — ошибка Claude держится отдельным полем,
                # пока следующий ответ не получится.
                self.set_status(self.status['state'], self.status['detail'], claude_error=text)
        finally:
            with self.lock:
                if (self.running.get(chat_id) or (None,))[0] == job_id:
                    self.running.pop(chat_id, None)
            reporter.stop()                            # ответ уже в чате — сообщение о прогрессе убрать
            if status == 'done':
                self._save_stats(job_id, tracker)
            self.store.finish_job(job_id, status, error)
            outcome = {'budget': 'budget', 'stopped': 'stopped'}.get(error, status)
            out.done(outcome, '' if outcome in ('budget', 'stopped') else error, shown, spend=spend)
            attempt_spend = (dataclasses.replace(spend, usd=spend.usd-recovery['cost_usd'],
                             steps=spend.steps-recovery['steps'], fast_steps=spend.fast_steps-recovery['fast_steps'])
                             if recovery else spend)
            self._journal(entry, status=outcome, error='' if outcome in ('budget', 'stopped') else error,
                          shown=shown, ctx=ctx, tracker=tracker, spend=attempt_spend, result=result,
                          started_ts=started_ts)
