"""Вопросы боту kultura.research со страницы сайта (решение владельца 2026-11-09).

## Что это

Владелец: «нужно дублировать функционал бота на сайт: страница, которая также позволяет задать
вопрос и получить либо краткий ответ, либо ресерч; весь бриф, все графики — всё сохраняется».
Страница /research (routes/research.py) — те же ответы, что в Telegram: обычный вопрос — короткий
ответ, Research — отчёт страницей; графики, «Как считается», кнопки следующего шага, строка цены.

## Как устроено (сайт к Claude не обращается)

Сайт стоит в России, API Anthropic оттуда недоступен (.claude/CLAUDE.md). Поэтому страница только
кладёт вопрос в очередь — таблица bot_web_questions в mcp.db, — а отвечает тот же сервер бота в
Амстердаме, что и в Telegram, тем же кодом (kultura_bot/engine/service.answer: те же инструкции,
инструменты сайта, агенты, пределы расхода):

    страница  POST /api/research/ask                     -> вопрос queued
    сервер    GET  /api/bot/web/next                     -> вопрос taken (берёт, когда есть свободное место)
    сервер    POST /api/bot/web/<id>/beat {progress}     -> running; в ответ — нажали ли «Остановить»
    сервер    POST /api/bot/web/<id>/card {tool, args}   -> график или отчёт ложится в вопрос (не в Telegram)
    сервер    POST /api/bot/web/<id>/finish {...}        -> done | error | stopped | budget
    страница  GET  /api/research/questions/<id>          раз в 2 секунды, пока вопрос не готов

Беседа (thread) — диалог бота: у сервера бота это чат «web:<id беседы>» (своя история, как у чата
Telegram; простой дольше DIALOG_IDLE_MINUTES — разговор начинается заново, а прошлые вопросы беседы
сервер получает отсюда кратко, history). В одной беседе вопросы идут по одному; у человека — не
больше ACTIVE_MAX вопросов в работе сразу. Сервер бота молчит дольше STALE_S — вопрос закрывается
ошибкой «сервер бота перестал отвечать» (перезапуск, обрыв связи).

## Что хранится — навсегда (решение владельца: «всё сохраняется»)

Вопрос, ответ (Markdown), «Как считается», кнопки следующего шага, пометки, расход и карточки:
график — описанием целиком (kultura_bot/charts/spec.normalize), отчёт — телом целиком
(reports.normalize_report). Поэтому старый ответ рисуется со всеми графиками и через год, хотя
у графиков и отчётов Telegram срок — 90 дней. Отчёт к тому же сохраняется в tg_reports — пока он
там (90 дней), у карточки есть отдельная страница /tg/report/<id> и ссылка для браузера.
Администраторы сайта и допущенные участники Telegram читают и продолжают общие беседы.
Остановка и расход привязаны к автору вопроса. Беседу может удалить её единственный автор
или владелец сайта.

Файлы к вопросу (картинки, PDF, Excel, CSV, текст) — kultura_bot/web_files.py: на диске сайта, список —
колонка files. Участник может получить оригинал, сервер бота берёт копию по своему ключу.

Кода сервера бота модуль не импортирует, кроме общих функций разметки (kultura_bot/engine/
formatting.py — их уже использует сайт для подписей и отчётов).
"""
import json
import re
import secrets
import time
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from core import msk_time
from core.mcp import db

MODES = ('answer', 'report')                       # answer — краткий ответ, report — Research (отчёт страницей)
ACTIVE = ('queued', 'taken', 'running')
FINAL = ('done', 'error', 'stopped', 'budget')
QUESTION_MAX = 8000                                # знаков вопроса (как у журнала бота)
ANSWER_MAX = 40000
HOW_MAX = 20000
NOTICE_MAX = 500
SHOWN_MAX = 2000                                   # текст ошибки, остановки, предела — что увидел человек
ERROR_MAX = 500
PROGRESS_MAX = 600
ASK_MAX = 6                                        # кнопок следующего шага у ответа
ASK_TEXT_MAX = 64
CAPTION_MAX = 4000                                 # Markdown подписи графика
CARD_HOW_MAX = 6000
CARDS_MAX = 12                                     # графиков и отчётов в одном ответе
ACTIVE_MAX = 3                                     # вопросов в работе у человека сразу
STALE_S = 5 * 60                                   # сервер бота не отзывался — вопрос закрывается ошибкой
THREADS_LIMIT = 60                                 # бесед в списке страницы
HISTORY_QUESTIONS = 6                              # прошлых вопросов беседы — серверу бота, если диалог начат заново
HISTORY_ANSWER_MAX = 3000
ID_RE = re.compile(r'[qt][A-Za-z0-9_-]{16}')       # q… — вопрос, t… — беседа (token_urlsafe(12))
CHART_TOOL = 'common_chart_send'
REPORT_TOOL = 'common_report_send'
GATEWAY_RECOVERY_DELAY_S = 60

STALE_TEXT = 'Сервер бота перестал отвечать (перезапуск или обрыв связи) — задайте вопрос ещё раз.'
STOPPED_TEXT = 'Остановлено.'
NO_ACCESS_TEXT = 'Доступ к Research отозван.'

SCHEMA = (
    '''CREATE TABLE IF NOT EXISTS bot_web_questions (
        id          TEXT PRIMARY KEY,
        thread_id   TEXT NOT NULL,
        user_id     INTEGER NOT NULL,
        login       TEXT NOT NULL,
        name        TEXT NOT NULL,
        question    TEXT NOT NULL,
        mode        TEXT NOT NULL,
        fast        INTEGER NOT NULL DEFAULT 0,
        status      TEXT NOT NULL,
        progress    TEXT NOT NULL DEFAULT '',
        answer      TEXT NOT NULL DEFAULT '',
        how         TEXT NOT NULL DEFAULT '',
        notice      TEXT NOT NULL DEFAULT '',
        ask         TEXT NOT NULL DEFAULT '[]',
        cards       TEXT NOT NULL DEFAULT '[]',
        shown       TEXT NOT NULL DEFAULT '',
        error       TEXT NOT NULL DEFAULT '',
        cost_usd    REAL NOT NULL DEFAULT 0,
        steps       INTEGER NOT NULL DEFAULT 0,
        fast_steps  INTEGER NOT NULL DEFAULT 0,
        asked_ts    INTEGER NOT NULL,
        taken_ts    INTEGER,
        beat_ts     INTEGER,
        finished_ts INTEGER,
        stop        INTEGER NOT NULL DEFAULT 0,
        files       TEXT NOT NULL DEFAULT '[]'
    )''',
    'CREATE INDEX IF NOT EXISTS idx_bot_web_user ON bot_web_questions(user_id, asked_ts)',
    'CREATE INDEX IF NOT EXISTS idx_bot_web_thread ON bot_web_questions(thread_id, asked_ts)',
    'CREATE INDEX IF NOT EXISTS idx_bot_web_status ON bot_web_questions(status, asked_ts)',
    '''CREATE TABLE IF NOT EXISTS research_events (
        event_key TEXT PRIMARY KEY, qid TEXT NOT NULL)''',
    '''CREATE TABLE IF NOT EXISTS research_selection (
        chat_id TEXT PRIMARY KEY, thread_id TEXT NOT NULL)''',
    '''CREATE TABLE IF NOT EXISTS research_sent (
        chat_id TEXT NOT NULL, message_id INTEGER NOT NULL, qid TEXT NOT NULL,
        PRIMARY KEY(chat_id, message_id))''',
    '''CREATE TABLE IF NOT EXISTS research_assets (
        kind TEXT NOT NULL, asset_id TEXT NOT NULL, qid TEXT NOT NULL, PRIMARY KEY(kind,asset_id))''',
    '''CREATE TABLE IF NOT EXISTS research_recovery (
        qid TEXT PRIMARY KEY, checkpoint TEXT NOT NULL, ready_ts INTEGER NOT NULL)''',
    'CREATE TABLE IF NOT EXISTS research_report_writing (qid TEXT PRIMARY KEY, source_finished_ts INTEGER)',
)

TextFilter = Callable[[str], str]


class WebError(ValueError):
    """Вопрос или вызов не прошли проверку: текст — для человека (страница) или сервера бота."""


_migrated: set = set()                             # базы, для которых проверена схема архива


def _ensure() -> None:
    db.ensure_schema('bot_web_questions', SCHEMA)
    path = db.db_path()
    if path in _migrated:
        return
    with db.write() as conn:
        columns = {row['name'] for row in conn.execute('PRAGMA table_info(bot_web_questions)')}
        defaults = {'model': '', 'files': '[]', 'origin': 'web', 'tg_user_id': '', 'delivery': '{}',
                    'event_key': '', 'legacy_uid': '', 'unavailable_files': '[]'}
        for column, default in defaults.items():
            if column not in columns:
                conn.execute(f"ALTER TABLE bot_web_questions ADD COLUMN {column} TEXT NOT NULL DEFAULT '{default}'")
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_research_legacy_uid "
                     "ON bot_web_questions(legacy_uid) WHERE legacy_uid != ''")
        conn.execute('CREATE INDEX IF NOT EXISTS idx_research_tg_active ON bot_web_questions(tg_user_id, status)')
        # Keep the association on deletion so a saved direct URL cannot regain the legacy access rules.
        index_cards = """SELECT json_extract(c.value,'$.kind'),json_extract(c.value,'$.id'),{qid}
                         FROM {source}json_each(CASE WHEN json_valid({cards}) THEN {cards} ELSE '[]' END) c
                         WHERE c.type='object' AND json_extract(c.value,'$.kind') IN ('chart','report')
                         AND COALESCE(json_extract(c.value,'$.id'),'') != ''"""
        for event, operation in [('insert', 'INSERT'), ('update', 'UPDATE OF cards')]:
            conn.execute(f'''CREATE TRIGGER IF NOT EXISTS research_asset_{event} AFTER {operation}
                             ON bot_web_questions WHEN NEW.cards!='[]' BEGIN
                             INSERT OR IGNORE INTO research_assets
                             {index_cards.format(qid='NEW.id', source='', cards='NEW.cards')}; END''')
        conn.execute('INSERT OR IGNORE INTO research_assets ' +
                     index_cards.format(qid='q.id', source='bot_web_questions q, ', cards='q.cards'))
        from kultura_bot import history_import
        history_import.sync(conn)
    _migrated.add(path)


def new_id(prefix: str) -> str:
    return prefix + secrets.token_urlsafe(12)


def valid_id(value: Any, prefix: str) -> bool:
    return isinstance(value, str) and value[:1] == prefix and bool(ID_RE.fullmatch(value))


def chat_id(thread_id: str) -> str:
    """Чат сервера бота для беседы: свой диалог, как у чата Telegram."""
    return 'web:' + thread_id


def _iso(ts: Optional[float]) -> Optional[str]:
    if not ts:
        return None
    return datetime.fromtimestamp(ts, msk_time.MOSCOW_TZ).isoformat(timespec='seconds')


def _row(row) -> Dict[str, Any]:
    out = dict(row)
    for key in ('ask', 'cards', 'files', 'unavailable_files'):
        try:
            value = json.loads(out.get(key) or '[]')
        except ValueError:
            value = []
        out[key] = value if isinstance(value, list) else []
    out['delivery'] = json.loads(out.get('delivery') or '{}')
    return out


# ------------------------------------------------------------------ страница: вопрос, беседы

def _reader(viewer):
    """Resolve the current entitlement from the site account or pinned Telegram identity."""
    if isinstance(viewer, dict):
        if viewer.get('tg_user_id'):
            from kultura_bot import access
            return access.actor_for(viewer['tg_user_id'])
        viewer = viewer.get('id')
    return _is_admin(int(viewer)) if viewer else None


def _author_id(actor):
    return int(actor.get('user_id') or actor.get('id') or 0)


def _own_rows(actor):
    if _author_id(actor):
        return 'user_id = ?', _author_id(actor)
    return "user_id = 0 AND tg_user_id = ?", actor['tg_user_id']


def _is_author(actor, row):
    if _author_id(actor):
        return _author_id(actor) == row['user_id']
    return not row['user_id'] and bool(actor.get('tg_user_id')) and actor['tg_user_id'] == row['tg_user_id']


def _can_delete(actor, rows):
    from kultura_bot.journal import _site_owner_id
    return bool(rows) and (all(_is_author(actor, r) for r in rows) or
                           bool(_author_id(actor) and _author_id(actor) == _site_owner_id()))


def ask(user: Dict[str, Any], question: Any, *, mode: Any = 'answer', fast: Any = False,
        thread_id: Any = None, files: Any = None, model: Any = '', now: Optional[float] = None,
        request_id: str = '', delivery: Optional[dict] = None) -> Dict[str, Any]:
    """Register one turn. Re-delivery of the same transport event returns its original question."""
    from kultura_bot.engine import gateway
    actor = _reader(user)
    if not actor:
        raise WebError('Нет доступа к исследованиям')
    if request_id and (not isinstance(request_id, str) or not re.fullmatch(r'[A-Za-z0-9_:\-]{1,128}', request_id)):
        raise WebError('Неверный идентификатор отправки')
    origin = 'telegram' if delivery else 'web'
    scope = delivery['chat_id'] if delivery else _author_id(actor)
    event_key = f'{origin}:{scope}:{request_id}' if request_id else ''
    _ensure()
    if event_key:
        with db.read() as conn:
            existing = conn.execute('SELECT qid FROM research_events WHERE event_key=?', (event_key,)).fetchone()
        if existing:
            return _registered(actor, existing['qid'])
    if model and model not in gateway.MODELS:
        raise WebError('Неизвестная модель')
    if model:
        from kultura_bot import credentials
        if not credentials.claudehub_key():
            raise WebError('Ключ ClaudeHub не настроен')
    text = str(question if question is not None else '').strip()
    if not text:
        raise WebError('Напишите вопрос')
    if len(text) > QUESTION_MAX:
        raise WebError(f'Вопрос длиннее {QUESTION_MAX} знаков — сократите его')
    if mode not in MODES:
        raise WebError('mode — answer (ответ) или report (исследование)')
    if thread_id not in (None, '') and not valid_id(thread_id, 't'):
        raise WebError('Нет такой беседы')
    from kultura_bot import web_files
    try:
        prepared = web_files.prepare(files)
    except web_files.FileError as exc:
        raise WebError(str(exc)) from None
    now = time.time() if now is None else now
    qid = new_id('q')
    try:
        meta = web_files.store(qid, prepared)
    except web_files.FileError as exc:
        raise WebError(str(exc)) from None
    try:
        saved = _insert(actor, qid, text, mode, fast, thread_id, meta, now, model or '', delivery, event_key)
    except BaseException:
        web_files.delete(qid)                    # вопрос не записан — и файлам незачем лежать
        raise
    if saved != qid:
        web_files.delete(qid)
    return _registered(actor, saved)


def _registered(actor, qid):
    found = get(actor, qid)
    if not found:
        raise WebError('Вопрос уже удалён или доступ отозван')
    return found


def _telegram_thread(conn, delivery):
    chat = delivery['chat_id']
    parent = conn.execute('SELECT q.thread_id FROM research_sent m JOIN bot_web_questions q ON q.id=m.qid '
                          'WHERE m.chat_id=? AND m.message_id=?',
                          (chat, delivery.get('reply_to_message_id') or 0)).fetchone()
    selected = parent or conn.execute('SELECT thread_id FROM research_selection WHERE chat_id=?', (chat,)).fetchone()
    if not selected:
        return None
    tid = selected['thread_id']
    if not conn.execute('SELECT 1 FROM bot_web_questions WHERE thread_id=? LIMIT 1', (tid,)).fetchone():
        return None
    if delivery['chat_type'] != 'private':
        # A private continuation can join a group thread. Its contents must never be quoted back to the group.
        foreign = conn.execute("SELECT 1 FROM bot_web_questions WHERE thread_id=? AND "
                               "COALESCE(json_extract(delivery,'$.chat_id'),'') != ? LIMIT 1", (tid, chat)).fetchone()
        if foreign:
            return None
    return tid


def _insert(user, qid, text, mode, fast, thread_id, meta, now, model, delivery, event_key):
    from kultura_bot import history_import
    with db.write() as conn:
        if event_key:
            prior = conn.execute('SELECT qid FROM research_events WHERE event_key=?', (event_key,)).fetchone()
            if prior:
                return prior['qid']
        if delivery:
            thread_id = _telegram_thread(conn, delivery)
        if thread_id:
            thread_id = history_import.resolve(conn, thread_id)
            if not conn.execute('SELECT 1 FROM bot_web_questions WHERE thread_id=? LIMIT 1', (thread_id,)).fetchone():
                raise WebError('Нет такой беседы')
        else:
            thread_id = new_id('t')
        where, who = _own_rows(user)
        active = conn.execute(f'SELECT COUNT(*) FROM bot_web_questions WHERE {where} AND status IN '
                              f'({",".join("?" * len(ACTIVE))})', (who, *ACTIVE)).fetchone()[0]
        if active >= ACTIVE_MAX:
            raise WebError(f'Уже идут {active} вопроса — дождитесь ответа хотя бы на один')
        conn.execute('INSERT INTO bot_web_questions (id, thread_id, user_id, login, name, question, mode, fast, '
                     'status, asked_ts, files, model, origin, tg_user_id, delivery, event_key) '
                     'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                     (qid, thread_id, _author_id(user), str(user.get('login') or ''),
                      str(user.get('display_name') or user.get('login') or ''), text, mode, 1 if fast else 0,
                      'queued', int(now), json.dumps(meta, ensure_ascii=False, separators=(',', ':')), model,
                      'telegram' if delivery else 'web', str(user.get('tg_user_id') or ''),
                      json.dumps(delivery or {}, ensure_ascii=False), event_key))
        if event_key:
            conn.execute('INSERT INTO research_events VALUES (?,?)', (event_key, qid))
        if delivery:
            conn.execute('INSERT OR REPLACE INTO research_selection VALUES (?,?)', (delivery['chat_id'], thread_id))
        return qid


def get(user_id: int, qid: str) -> Optional[Dict[str, Any]]:
    """Вопрос из общего архива с действиями, доступными вошедшему участнику."""
    actor = _reader(user_id)
    if not actor or not valid_id(qid, 'q'):
        return None
    _ensure()
    expire_stale()
    with db.read() as conn:
        row = conn.execute('SELECT * FROM bot_web_questions WHERE id = ?', (qid,)).fetchone()
    return view(_row(row), actor) if row else None


def threads(user_id, limit: int = THREADS_LIMIT, *, offset=0, q='', mine=False) -> List[Dict[str, Any]]:
    """Общие беседы по последней активности. Фильтры выбирают беседы целиком."""
    actor = _reader(user_id)
    if not actor:
        return []
    _ensure()
    expire_stale()
    having, filters = [], []
    query = str(q or '').strip().casefold()[:250]
    if query:
        having.append("MAX(instr(research_fold(question || char(10) || answer || char(10) || name), ?) > 0) = 1")
        filters.append(query)
    if mine:
        where, who = _own_rows(actor)
        having.append(f'MAX(CASE WHEN {where} THEN 1 ELSE 0 END) = 1')
        filters.append(who)
    condition = ' HAVING ' + ' AND '.join(having) if having else ''
    with db.read() as conn:
        if query:
            conn.create_function('research_fold', 1, str.casefold)
        rows = conn.execute(
            f'''SELECT thread_id, MIN(asked_ts) AS started_ts, MAX(MAX(asked_ts,COALESCE(finished_ts,0))) AS last_ts,
                       COUNT(*) AS questions,
                       SUM(status IN ({",".join("?" * len(ACTIVE))})) AS active,
                       SUM(mode = 'report') AS reports, MAX(rowid) AS last_row
                FROM bot_web_questions GROUP BY thread_id {condition}
                ORDER BY last_ts DESC, last_row DESC LIMIT ? OFFSET ?''',
            (*ACTIVE, *filters, min(THREADS_LIMIT + 1, max(1, int(limit))), max(0, int(offset)))).fetchall()
        out = []
        for row in rows:
            first = conn.execute('SELECT question FROM bot_web_questions WHERE thread_id = ? ORDER BY asked_ts, '
                                 'rowid LIMIT 1', (row['thread_id'],)).fetchone()
            title = ' '.join(str(first['question'] if first else '').split())
            out.append({'id': row['thread_id'], 'title': title[:120], 'questions': int(row['questions']),
                        'reports': int(row['reports'] or 0), 'active': bool(row['active']),
                        'started_at': _iso(row['started_ts']), 'last_at': _iso(row['last_ts'])})
    return out


def thread_page(viewer, query):
    limit = min(THREADS_LIMIT, max(1, int(query.get('limit') or THREADS_LIMIT)))
    offset = max(0, int(query.get('offset') or 0))
    mine = query.get('mine') in (True, 1, '1')
    rows = threads(viewer, limit + 1, offset=offset, q=query.get('q'), mine=mine)
    return {'threads': rows[:limit], 'has_more': len(rows) > limit, 'shared': True}


def thread(user_id, thread_id: str, *, offset=0, limit=None) -> Optional[Dict[str, Any]]:
    """Сайт открывает беседу целиком. В личке Telegram сначала видны последние вопросы."""
    from kultura_bot import history_import
    actor = _reader(user_id)
    if not actor or not valid_id(thread_id, 't'):
        return None
    _ensure()
    expire_stale()
    with db.read() as conn:
        thread_id = history_import.resolve(conn, thread_id)
        if limit is None:
            rows = conn.execute('SELECT * FROM bot_web_questions WHERE thread_id=? ORDER BY asked_ts,rowid',
                                (thread_id,)).fetchall()
            more = False
            authors = rows
        else:
            limit, offset = min(max(int(limit), 1), 20), max(0, int(offset))
            page = conn.execute('SELECT * FROM bot_web_questions WHERE thread_id=? '
                                'ORDER BY asked_ts DESC,rowid DESC LIMIT ? OFFSET ?',
                                (thread_id, limit + 1, offset)).fetchall()
            more, rows = len(page) > limit, list(reversed(page[:limit]))
            authors = conn.execute('SELECT DISTINCT user_id,tg_user_id FROM bot_web_questions WHERE thread_id=?',
                                   (thread_id,)).fetchall()
    if not rows:
        return None
    return {'id': thread_id, 'shared': True, 'questions': [view(_row(r), actor) for r in rows],
            'can_delete': _can_delete(actor, authors), 'has_more': more, 'next_offset': offset + len(rows)}


def stop(user_id: int, qid: str, now: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """«Остановить»: вопрос в очереди — сразу закрыт; в работе — сервер бота узнает при следующем
    отчёте о ходе работы (раз в несколько секунд) и остановится, как в Telegram."""
    actor = _reader(user_id)
    if not actor or not valid_id(qid, 'q'):
        return None
    now = time.time() if now is None else now
    _ensure()
    with db.write() as conn:
        row = conn.execute('SELECT status,user_id,tg_user_id FROM bot_web_questions WHERE id = ?', (qid,)).fetchone()
        if row is None or not _is_author(actor, row):
            return None
        if row['status'] == 'queued':
            conn.execute("UPDATE bot_web_questions SET status = 'stopped', shown = ?, error = 'stopped', "
                         "finished_ts = ?, progress = '' WHERE id = ?", (STOPPED_TEXT, int(now), qid))
        elif row['status'] in ('taken', 'running'):
            conn.execute('UPDATE bot_web_questions SET stop = 1 WHERE id = ?', (qid,))
    return get(user_id, qid)


def asset_scope(kind, record):
    """Return whether this is an archived Research asset and its surviving author's row."""
    _ensure()
    with db.read() as conn:
        row = conn.execute('SELECT q.id,q.user_id,q.tg_user_id FROM research_assets a '
                           'LEFT JOIN bot_web_questions q ON q.id=a.qid WHERE a.kind=? AND a.asset_id=?',
                           (kind, record['id'])).fetchone()
        if row:
            return True, dict(row) if row['id'] else None
    return str(record.get('chat_id') or '').startswith('web:'), None


def delete_thread(user_id: int, thread_id: str) -> bool:
    """Удалить беседу целиком (кнопка на странице) — с файлами. Идущий в ней ответ сервер бота доведёт до
    конца, но сохранить его будет некуда."""
    actor = _reader(user_id)
    if not actor or not valid_id(thread_id, 't'):
        return False
    from kultura_bot import history_import, web_files
    _ensure()
    with db.write() as conn:
        thread_id = history_import.resolve(conn, thread_id)
        rows = conn.execute('SELECT id,user_id,tg_user_id FROM bot_web_questions WHERE thread_id=?',
                            (thread_id,)).fetchall()
        if not _can_delete(actor, rows):
            return False
        history_import.mark_removed(conn, thread_id=thread_id)
        ids = [r['id'] for r in rows]
        conn.execute('DELETE FROM research_sent WHERE qid IN (SELECT id FROM bot_web_questions WHERE thread_id=?)',
                     (thread_id,))
        conn.execute('DELETE FROM research_selection WHERE thread_id=?', (thread_id,))
        conn.execute('DELETE FROM research_recovery WHERE qid IN (SELECT id FROM bot_web_questions WHERE thread_id=?)',
                     (thread_id,))
        conn.execute('DELETE FROM research_report_writing WHERE qid IN (SELECT id FROM bot_web_questions WHERE thread_id=?)',
                     (thread_id,))
        gone = conn.execute('DELETE FROM bot_web_questions WHERE thread_id=?', (thread_id,)).rowcount > 0
    for qid in ids:
        web_files.delete(qid)
    return gone


def _file_entry(row: Optional[Dict[str, Any]], n: int) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    for entry in row['files']:
        if isinstance(entry, dict) and entry.get('n') == n:
            return entry
    return None


def user_file(user_id: int, qid: str, n: int) -> Optional[Dict[str, Any]]:
    """Оригинал файла для участника с действующим доступом к архиву."""
    if not _reader(user_id) or not valid_id(qid, 'q'):
        return None
    from kultura_bot import web_files
    _ensure()
    with db.read() as conn:
        row = conn.execute('SELECT id, files FROM bot_web_questions WHERE id = ?', (qid,)).fetchone()
    entry = _file_entry(_row(row) if row else None, int(n))
    if entry is None:
        return None
    try:
        data = web_files.read(qid, entry)
    except (OSError, web_files.FileError):
        return None
    return {'name': entry['name'], 'mime': entry['mime'], 'kind': entry['kind'], 'data': data}


def engine_file(qid: str, n: int) -> Optional[Dict[str, Any]]:
    """Файл вопроса серверу бота — пока вопрос в работе: копия для бота (уменьшенная картинка, текст
    таблицы) или сам файл. {mime, data} или None."""
    if not valid_id(qid, 'q'):
        return None
    from kultura_bot import web_files
    _ensure()
    with db.read() as conn:
        row = conn.execute("SELECT id, files FROM bot_web_questions WHERE id = ? AND status IN ('taken', 'running')",
                           (qid,)).fetchone()
    entry = _file_entry(_row(row) if row else None, int(n))
    if entry is None:
        return None
    try:
        data = web_files.read(qid, entry, for_bot=True)
    except (OSError, web_files.FileError):
        return None
    return {'mime': web_files.bot_mime(entry), 'data': data}


_expired_at = 0.0                                  # последняя проверка молчания — не чаще EXPIRE_EVERY_S
EXPIRE_EVERY_S = 10


def expire_stale(now: Optional[float] = None, force: bool = False) -> int:
    """Вопросы, по которым сервер бота молчит дольше STALE_S, — ошибкой: страница не ждёт вечно.
    Страница опрашивает вопрос раз в 2 секунды — проверка не чаще раза в EXPIRE_EVERY_S."""
    global _expired_at
    now = time.time() if now is None else now
    if not force and 0 <= now - _expired_at < EXPIRE_EVERY_S:
        return 0
    _expired_at = now
    _ensure()
    with db.write() as conn:
        return conn.execute("UPDATE bot_web_questions SET status = 'error', error = 'stale', shown = ?, "
                            "progress = '', finished_ts = ? WHERE status IN ('taken', 'running') AND "
                            "COALESCE(beat_ts, taken_ts, asked_ts) < ?",
                            (STALE_TEXT, int(now), int(now - STALE_S))).rowcount


# ------------------------------------------------------------------ вид для страницы

def cost_line(usd: float, steps: int, fast_steps: int = 0) -> str:
    """Та же строка цены, что в Telegram (kultura_bot/engine/service.cost_line)."""
    fast = f'; в быстром режиме — {fast_steps}, цена ×2' if fast_steps else ''
    return f'Ответ обошёлся в ${usd:.2f} (запросов к модели: {steps}{fast}).'


def _card_view(card: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    from kultura_bot.charts import reports
    from kultura_bot.engine import formatting
    if card.get('kind') == 'chart' and isinstance(card.get('spec'), dict):
        return {'kind': 'chart', 'id': card.get('id'), 'spec': card['spec'],
                'caption_html': formatting.to_page_html(card.get('caption') or ''),
                'how_html': formatting.to_page_html(card['how']) if card.get('how') else '',
                'ask': list(card.get('ask') or [])}
    if card.get('kind') == 'report' and isinstance(card.get('body'), dict):
        record = {'id': card.get('id') or '', 'body': card['body'], 'created_at': card.get('created_at') or ''}
        alive = bool(card.get('id')) and reports.get(card['id']) is not None
        return {'kind': 'report', 'id': card.get('id'), 'view': reports.view(record),
                'page': f'/tg/report/{card["id"]}' if alive else None, 'ask': list(card.get('ask') or [])}
    return None


def _file_views(row):
    from kultura_bot import web_files
    files = []
    for entry in row.get('files') or []:
        if not isinstance(entry, dict) or 'n' not in entry:
            continue
        available = web_files.has_original(row['id'], entry)
        files.append({'n': entry['n'], 'name': entry['name'], 'kind': entry['kind'], 'size': entry['size'],
                      'available': available, 'url': f'/api/research/files/{row["id"]}/{entry["n"]}' if available else None})
    for entry in row.get('unavailable_files') or []:
        if isinstance(entry, dict):
            files.append({'name': entry.get('name') or 'Архивное вложение', 'kind': entry.get('kind') or 'document',
                          'available': False, 'url': None})
    return files


def view(row: Dict[str, Any], actor=None) -> Dict[str, Any]:
    """Строка таблицы -> то, что рисует страница: Markdown переведён в HTML (только своя разметка)."""
    from kultura_bot.engine import formatting
    active = row['status'] in ACTIVE
    cards = [c for c in (_card_view(card) for card in row['cards']) if c is not None]
    done = row['status'] in FINAL
    return {
        'id': row['id'], 'thread_id': row['thread_id'], 'question': row['question'], 'model': row['model'], 'mode': row['mode'],
        'name': row['name'] or row['login'], 'origin': row.get('origin') or 'web',
        'can_stop': bool(actor and active and _is_author(actor, row)), 'answer_text': row['answer'],
        'fast': bool(row['fast']), 'status': row['status'], 'active': active,
        'asked_at': _iso(row['asked_ts']), 'finished_at': _iso(row.get('finished_ts')),
        'progress': row['progress'] if active else '', 'stopping': bool(row['stop']) and active,
        'answer_html': formatting.to_page_html(row['answer']) if row['answer'] else '',
        'how_html': formatting.to_page_html(row['how']) if row['how'] else '',
        'notice': row['notice'], 'ask': row['ask'], 'cards': cards, 'shown': row['shown'],
        'files': _file_views(row),
        'cost': ({'usd': round(float(row['cost_usd']), 4), 'steps': int(row['steps']),
                  'fast_steps': int(row['fast_steps']),
                  'line': cost_line(float(row['cost_usd']), int(row['steps']), int(row['fast_steps']))}
                 if done and int(row['steps']) else None),
    }


# ------------------------------------------------------------------ сервер бота

def _history(conn, thread_id: str, before_ts: int) -> List[Dict[str, Any]]:
    """Прошлые ответы беседы коротко — серверу бота, если его диалог начат заново (простой, новые
    инструкции): иначе продолжение беседы на сайте потеряло бы смысл."""
    rows = conn.execute("SELECT * FROM bot_web_questions WHERE thread_id = ? AND asked_ts <= ? AND status = 'done' "
                        'ORDER BY asked_ts DESC, rowid DESC LIMIT ?',
                        (thread_id, int(before_ts), HISTORY_QUESTIONS)).fetchall()
    from kultura_bot import web_files
    from kultura_bot.charts import reports as report_store
    out = []
    items = [_row(row) for row in reversed(rows)]
    for index, item in enumerate(items):
        answer = item['answer'][:HISTORY_ANSWER_MAX]
        cards = [c for c in item['cards'] if c.get('kind') == 'report' and isinstance(c.get('body'), dict)]
        charts = [c for c in item['cards'] if c.get('kind') == 'chart']
        entry = {'question': item['question'], 'mode': item['mode'], 'answer': answer,
                 'files': web_files.describe(item.get('files') or []),
                 'reports': [{'title': c['body'].get('title', ''),
                              'summary': str(c['body'].get('summary', ''))[:HISTORY_ANSWER_MAX]} for c in cards],
                 'charts': [{'title': str((c.get('spec') or {}).get('title') or ''),
                             'caption': str(c.get('caption') or '')[:1000]} for c in charts]}
        if cards and index == len(items) - 1:
            # Последний отчёт беседы — целиком текстом (как ответ на отчёт в Telegram): «добавь октябрь»
            # к нему — новая версия отчёта, а не сбор с нуля.
            last = cards[-1]
            text = report_store.report_context({'id': last.get('id') or '', 'body': last['body'],
                                                'created_at': last.get('created_at') or ''})
            entry['report_text'] = text[:report_store.REPLY_CONTEXT_MAX]
        out.append(entry)
    return out


def _is_admin(user_id: int) -> Optional[Dict[str, Any]]:
    from core.auth_manager import get_auth_manager
    try:
        user = get_auth_manager().get_by_id(int(user_id))
    except Exception:  # noqa: BLE001 — база пользователей недоступна: вопрос подождёт
        return None
    return user if user and user.get('active') and user.get('is_admin') else None


def _job_actor(row):
    if row['origin'] == 'telegram':
        from kultura_bot import access
        actor = access.actor_for(row['tg_user_id'])
        return actor if actor and _author_id(actor) == row['user_id'] else None
    user = _is_admin(row['user_id'])
    if user:
        return {'user_id': int(user['id']), 'login': user.get('login') or row['login'],
                'display_name': user.get('display_name') or user.get('login') or row['name']}
    return None


def claim(now: Optional[float] = None, *, shared: bool = False, recovery: bool = False,
          write_report: bool = False) -> Optional[Dict[str, Any]]:
    """Следующий вопрос серверу бота (самый старый, из беседы, где сейчас ничего не идёт) -> taken.
    Права спросившего — ещё раз: пока вопрос ждал, админство могли снять."""
    now = time.time() if now is None else now
    _ensure()
    expire_stale(now, force=True)
    for _attempt in range(5):
        with db.read() as conn:
            row = conn.execute(
                '''SELECT * FROM bot_web_questions q WHERE status = 'queued' AND stop = 0
                      AND (? OR origin='web') AND NOT EXISTS (
                        SELECT 1 FROM research_recovery k WHERE k.qid=q.id AND (k.ready_ts>? OR NOT ?))
                      AND NOT EXISTS (SELECT 1 FROM research_report_writing w WHERE w.qid=q.id AND NOT ?)
                      AND NOT EXISTS (
                        SELECT 1 FROM bot_web_questions r WHERE r.thread_id = q.thread_id
                        AND (r.status IN ('taken', 'running') OR
                             (r.status='queued' AND r.rowid<q.rowid)))
                    ORDER BY q.rowid LIMIT 1''', (shared, int(now), recovery, write_report)).fetchone()
        if row is None:
            return None
        actor = _job_actor(row)
        with db.write() as conn:
            if actor is None:
                conn.execute("UPDATE bot_web_questions SET status = 'error', error = 'no access', shown = ?, "
                             "finished_ts = ? WHERE id = ? AND status = 'queued'", (NO_ACCESS_TEXT, int(now), row['id']))
                continue
            taken = conn.execute("UPDATE bot_web_questions SET status = 'taken', taken_ts = ?, beat_ts = ? "
                                 "WHERE id = ? AND thread_id=? AND status = 'queued' AND stop = 0 AND NOT EXISTS "
                                 "(SELECT 1 FROM bot_web_questions r WHERE r.thread_id=bot_web_questions.thread_id "
                                 "AND (r.status IN ('taken','running') OR "
                                 "(r.status='queued' AND r.rowid<bot_web_questions.rowid)))",
                                 (int(now), int(now), row['id'], row['thread_id'])).rowcount
            if not taken:
                continue                                 # «Остановить» или другой поток успели раньше
            saved = _recovery(conn, row['id'])
            history = [] if saved else _history(conn, row['thread_id'], row['asked_ts'])
        return {
            'id': row['id'], 'thread_id': row['thread_id'], 'chat_id': chat_id(row['thread_id']),
            'question': row['question'], 'model': row['model'], 'mode': row['mode'], 'fast': bool(row['fast']),
            'asked_at': _iso(row['asked_ts']), 'asked_ts': int(row['asked_ts']),
            'actor': actor, 'origin': row['origin'], 'delivery': json.loads(row['delivery']),
            **({'recovery': {'checkpoint': saved['checkpoint'], 'cost_usd': row['cost_usd'], 'steps': row['steps'],
                             'fast_steps': row['fast_steps'],
                             **({'write_report': True} if saved['write_report'] else {}),
                             **({'source_finished_ts': saved['source_finished_ts'], 'reviewed_ts': saved['ready_ts']}
                                if saved['source_finished_ts'] else {})}} if saved else {}),
            'history': history,
            'files': [{'n': f['n'], 'name': f['name'], 'kind': f['kind'], 'mime': str(f.get('bot_mime') or f['mime']),
                       'size': int(f.get('bot_size') or f['size'])}
                      for f in _row(row).get('files') or [] if isinstance(f, dict) and 'n' in f],
        }
    return None


def _engine_row(conn, qid: str):
    if not valid_id(qid, 'q'):
        raise WebError('id вопроса — q и 16 знаков')
    row = conn.execute('SELECT * FROM bot_web_questions WHERE id = ?', (qid,)).fetchone()
    if row is None:
        raise WebError('Вопроса нет: беседу удалили')
    return row


def beat(qid: str, progress: Any, now: Optional[float] = None) -> Dict[str, Any]:
    """Сервер бота работает над вопросом: строка хода работы -> страница. Ответ: {stop} — нажали
    «Остановить» или вопрос уже закрыт (удалён, закрыт по молчанию) — дальше работать незачем."""
    now = time.time() if now is None else now
    _ensure()
    with db.read() as conn:
        author = conn.execute('SELECT origin,user_id,tg_user_id,login,name FROM bot_web_questions '
                              "WHERE id=? AND status IN ('taken','running')", (qid,)).fetchone()
    if not author:
        return {'stop': True, 'gone': True}
    allowed = _job_actor(author) is not None
    with db.write() as conn:
        try:
            row = _engine_row(conn, qid)
        except WebError:
            return {'stop': True, 'gone': True}
        if row['status'] not in ('taken', 'running'):
            return {'stop': True, 'gone': True}
        if not allowed:
            conn.execute("UPDATE bot_web_questions SET stop=1,beat_ts=?,progress='' WHERE id=?", (int(now), qid))
            return {'stop': True, 'gone': False}
        conn.execute("UPDATE bot_web_questions SET status = 'running', beat_ts = ?, progress = ? WHERE id = ?",
                     (int(now), str(progress or '')[:PROGRESS_MAX], qid))
        return {'stop': bool(row['stop']), 'gone': False}


def _ask_list(value: Any) -> List[str]:
    if not isinstance(value, list):
        return []
    out: List[str] = []
    for item in value:
        text = ' '.join(str(item or '').split())[:ASK_TEXT_MAX]
        if text and text not in out:
            out.append(text)
    return out[:ASK_MAX]


def _markdown(value: Any, limit: int, where: str) -> str:
    if value is None:
        return ''
    if not isinstance(value, str):
        raise WebError(f'{where} — текст')
    if len(value) > limit:
        raise WebError(f'{where} длиннее {limit} знаков')
    return value


def _tool_result(payload: Any, is_error: bool = False) -> Dict[str, Any]:
    """Ответ в виде ответа инструмента MCP — сервер бота отдаёт его модели как есть."""
    text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    return {'content': [{'type': 'text', 'text': text}], 'isError': bool(is_error)}


def add_card(qid: str, tool: str, args: Any, *, token_id: str = '', text_filter: Optional[TextFilter] = None,
             page_filter: Optional[TextFilter] = None, now: Optional[float] = None) -> Dict[str, Any]:
    """График (common_chart_send) или отчёт (common_report_send) вопроса с сайта: проверка — та же, что у
    отправки в Telegram (spec.normalize, reports.normalize_report), но в Telegram ничего не уходит —
    карточка ложится в вопрос и рисуется страницей. Вернуть ответ инструмента: ошибку проверки модель
    исправит, как в Telegram. Пределы картинки Telegram (подпись до 1024 знаков) здесь не действуют."""
    from kultura_bot import links, settings
    from kultura_bot.charts import reports, spec as chart_spec
    from kultura_bot.engine import formatting
    if tool not in (CHART_TOOL, REPORT_TOOL):
        raise WebError(f'tool — {CHART_TOOL} или {REPORT_TOOL}')
    if not isinstance(args, dict):
        raise WebError('args — объект JSON')
    now = time.time() if now is None else now
    _ensure()
    with db.read() as conn:
        row = _row(_engine_row(conn, qid))
    if row['status'] not in ('taken', 'running'):
        return _tool_result('Вопрос уже закрыт (остановлен или удалён) — отправлять некуда.', True)
    if len(row['cards']) >= CARDS_MAX:
        return _tool_result(f'Не больше {CARDS_MAX} графиков и отчётов в одном ответе.', True)
    created = _iso(now)
    try:
        if tool == CHART_TOOL:
            try:
                spec = chart_spec.normalize(args.get('chart'), text_filter=text_filter)
            except chart_spec.ChartSpecError as exc:
                return _tool_result(f'Описание графика: {exc}', True)
            caption = _markdown(args.get('caption'), CAPTION_MAX, 'caption')
            how = _markdown(args.get('how'), CARD_HOW_MAX, 'how')
            if text_filter is not None and caption:
                caption = text_filter(caption)
            if page_filter is not None and how:
                how = page_filter(how)
            caption, cut_how = formatting.split_how(caption)
            caption, ask = formatting.split_buttons(caption)
            how = '\n\n'.join(part for part in (how, cut_how) if part and part.strip())
            card = {'kind': 'chart', 'id': new_id('c'), 'spec': spec, 'caption': caption or spec['title'],
                    'how': how, 'ask': _ask_list(ask), 'created_at': created}
            result = {'chart_id': card['id'], 'format': 'web',
                      'shown': 'на странице вопроса на сайте (kultura.research): интерактивно, с подписью'}
        else:
            try:
                body = reports.normalize_report(args.get('report'), text_filter=text_filter, page_filter=page_filter)
            except reports.ReportError as exc:
                return _tool_result(f'Отчёт: {exc}', True)
            summary, cut_how = formatting.split_how(body['summary'])
            if cut_how:
                body['summary'] = summary or body['title']
                extra = page_filter(cut_how) if page_filter else cut_how
                body['how'] = '\n\n'.join(part for part in (body['how'], extra) if part and part.strip())
            summary, ask = formatting.split_buttons(body['summary'])
            if ask:
                body['summary'] = summary or body['title']
            try:
                record = reports.create(body, chat_id=chat_id(row['thread_id']), token_id=token_id,
                                        daily_limit=settings.REPORT_DAILY_LIMIT)
            except reports.ReportLimitError as exc:
                return _tool_result(f'Лимит: не больше {settings.REPORT_DAILY_LIMIT} записок и отчётов в сутки — '
                                    f'сегодня уже {exc.used}.', True)
            card = {'kind': 'report', 'id': record['id'], 'body': body, 'ask': _ask_list(ask), 'created_at': created}
            result = {'report_id': record['id'], 'url': links.site_page(record['id']), 'format': 'web',
                      'sections': len(body['sections']), 'shown': 'на странице вопроса на сайте (kultura.research)'}
    except WebError as exc:
        return _tool_result(str(exc), True)
    with db.write() as conn:
        fresh = conn.execute('SELECT cards FROM bot_web_questions WHERE id = ?', (qid,)).fetchone()
        if fresh is None:
            return _tool_result('Вопрос удалён — отправлять некуда.', True)
        cards = _row({'cards': fresh['cards'], 'ask': '[]'})['cards']
        cards.append(card)
        conn.execute('UPDATE bot_web_questions SET cards = ?, beat_ts = ? WHERE id = ?',
                     (json.dumps(cards, ensure_ascii=False, separators=(',', ':')), int(now), qid))
    return _tool_result(result)


def _number(value: Any, cast=float, high: float = 1e9):
    try:
        number = cast(value)
    except (TypeError, ValueError):
        return cast(0)
    if number != number:                          # NaN
        return cast(0)
    return cast(min(max(number, 0), high))


def telegram_cards(conn, chat, entries, *, historical=False):
    """Copy the delivered card, checking its actual destination inside the same DB transaction."""
    if not isinstance(entries, list):
        return []
    cards = []
    for entry in entries[:CARDS_MAX]:
        if not isinstance(entry, dict):
            continue
        if entry.get('tool') == REPORT_TOOL:
            kind, table, column, aid = 'report', 'tg_reports', 'body', entry.get('report_id')
        elif entry.get('tool') == CHART_TOOL:
            kind, table, column, aid = 'chart', 'tg_charts', 'spec', entry.get('chart_id')
        else:
            continue
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            continue
        where, params = ['chat_id=?'], [chat]
        if aid:
            where.append('id=?')
            params.append(aid)
        if historical:
            mid = entry.get('message_id')
            if type(mid) is not int or mid <= 0:
                continue
            where.extend(('message_id=?', 'expires_ts>?'))
            params.extend((mid, int(time.time())))
        elif not aid:
            continue
        if kind == 'report':
            where.append("kind='report'")
        records = conn.execute(f"SELECT id,{column},created_at,message_id FROM {table} "
                               f"WHERE {' AND '.join(where)} LIMIT 2", params).fetchall()
        if len(records) != 1:
            continue
        rec = records[0]
        cards.append({'kind': kind, 'id': rec['id'], column: json.loads(rec[column]), 'created_at': rec['created_at'],
                      'message_id': rec['message_id'], 'caption': str(entry.get('caption') or '')[:CAPTION_MAX]})
    return cards


def _recovery(conn, qid):
    return conn.execute('SELECT k.checkpoint,k.ready_ts,w.qid IS NOT NULL AS write_report,w.source_finished_ts '
                        'FROM research_recovery k '
                        'LEFT JOIN research_report_writing w ON w.qid=k.qid WHERE k.qid=?', (qid,)).fetchone()


def _queue_gateway_recovery(conn, row, checkpoint, ready_ts, *, write_report=False, source_finished_ts=None):
    if (row['origin'] != 'web' or row['stop'] or row['cards'] != '[]' or row['answer']
            or not isinstance(checkpoint, str) or not re.fullmatch('[a-f0-9]{64}', checkpoint)):
        return False
    if write_report:
        if row['mode'] != 'report' or not conn.execute('INSERT OR IGNORE INTO research_report_writing VALUES (?,?)',
                                                       (row['id'], source_finished_ts)).rowcount:
            return False
        conn.execute('INSERT INTO research_recovery VALUES (?,?,?) ON CONFLICT(qid) DO UPDATE SET '
                     'checkpoint=excluded.checkpoint, ready_ts=excluded.ready_ts', (row['id'], checkpoint, ready_ts))
        progress = 'Данные исследования сохранены. Бот оформляет отчёт по полученным результатам.'
    elif conn.execute('INSERT OR IGNORE INTO research_recovery VALUES (?,?,?)',
                      (row['id'], checkpoint, ready_ts)).rowcount:
        progress = 'Шлюз временно недоступен. Бот продолжит этот вопрос с сохранённого шага.'
    else:
        return False
    conn.execute("UPDATE bot_web_questions SET status='queued',taken_ts=NULL,beat_ts=NULL,finished_ts=NULL,"
                 "progress=?,shown='',error='' WHERE id=?",
                 (progress, row['id']))
    return True


def resume_failed_gateway_question(qid, checkpoint, *, finished_ts, write_report=False, retained_evidence=False):
    """Reconcile a pre-upgrade website failure with its locally verified worker checkpoint once."""
    from kultura_bot import settings
    _ensure()
    now = int(time.time())
    with db.write() as conn:
        row = _engine_row(conn, qid)
        errors = {f'server: ClaudeHub отклонил запрос: HTTP {code}' for code in (502, 503, 504)}
        if write_report:
            errors.update({'server: ClaudeHub вернул незавершённый поток сообщения.',
                           'server: Поток ClaudeHub оборвался до завершения сообщения.',
                           'server: ClaudeHub прервал поток сообщения.'})
        if (row['status'] != 'error' or row['finished_ts'] != finished_ts or row['mode'] != 'report'
                or finished_ts > now or (now - finished_ts >= settings.DIALOG_IDLE_MINUTES * 60
                                          and not (write_report and retained_evidence))
                or row['error'] not in errors
                or not row['steps'] or 'шаги сохранены' not in row['shown'].lower()):
            return False
        newer = conn.execute('SELECT 1 FROM bot_web_questions WHERE thread_id=? AND rowid>'
                             '(SELECT rowid FROM bot_web_questions WHERE id=?) LIMIT 1', (row['thread_id'], qid))
        return not newer.fetchone() and _queue_gateway_recovery(
            conn, row, checkpoint, now, write_report=write_report,
            source_finished_ts=finished_ts if write_report and retained_evidence else None)


def finish(qid: str, data: Any, now: Optional[float] = None) -> Dict[str, Any]:
    """Итог вопроса от сервера бота: ответ (Markdown), «Как считается», пометка, кнопки следующего шага,
    что увидел человек при ошибке, расход. Вопрос, закрытый по молчанию (stale), принимает итог —
    настоящий ответ важнее ошибки ожидания."""
    if not isinstance(data, dict):
        raise WebError('Итог — объект JSON')
    status = str(data.get('status') or '')
    if status not in FINAL:
        raise WebError(f'status — один из {list(FINAL)}')
    now = time.time() if now is None else now
    _ensure()
    with db.write() as conn:
        row = _engine_row(conn, qid)
        saved = _recovery(conn, qid)
        if saved and (data.get('recovery_attempt') != saved['checkpoint']
                      or bool(data.get('write_report')) != bool(saved['write_report'])):
            return {'ok': False, 'status': row['status']}  # delayed delivery from the original attempt
        if row['status'] in FINAL and row['error'] != 'stale':
            return {'ok': False, 'status': row['status']}
        writing = bool(data.get('report_checkpoint'))
        checkpoint = data.get('report_checkpoint') if writing else data.get('retry_checkpoint')
        ready = int(now) if writing else int(now) + GATEWAY_RECOVERY_DELAY_S
        if (status == 'error' and row['status'] in ('taken', 'running') and checkpoint
                and _queue_gateway_recovery(conn, row, checkpoint, ready, write_report=writing)):
            conn.execute('UPDATE bot_web_questions SET cost_usd=?,steps=?,fast_steps=? WHERE id=?',
                         (_number(data.get('cost_usd'), float, 10_000), _number(data.get('steps'), int, 100_000),
                          _number(data.get('fast_steps'), int, 100_000), qid))
            return {'ok': True, 'status': 'queued'}
        if row['origin'] == 'telegram':
            chat = json.loads(row['delivery'])['chat_id']
            cards = telegram_cards(conn, chat, data.get('telegram_cards'))
            if cards:
                conn.execute('UPDATE bot_web_questions SET cards=? WHERE id=?',
                             (json.dumps(cards, ensure_ascii=False), qid))
            reported = data.get('message_ids')
            mids = reported[:50] if isinstance(reported, list) else []
            for mid in mids + [card['message_id'] for card in cards]:
                if type(mid) is int and mid > 0:
                    conn.execute('INSERT OR IGNORE INTO research_sent VALUES (?,?,?)', (chat, mid, qid))
        conn.execute(
            'UPDATE bot_web_questions SET status = ?, answer = ?, how = ?, notice = ?, ask = ?, shown = ?, error = ?, '
            "cost_usd = ?, steps = ?, fast_steps = ?, finished_ts = ?, progress = '' WHERE id = ?",
            (status, str(data.get('answer') or '')[:ANSWER_MAX], str(data.get('how') or '')[:HOW_MAX],
             str(data.get('notice') or '')[:NOTICE_MAX],
             json.dumps(_ask_list(data.get('ask')), ensure_ascii=False),
             str(data.get('shown') or '')[:SHOWN_MAX], str(data.get('error') or '')[:ERROR_MAX],
             _number(data.get('cost_usd'), float, 10_000), _number(data.get('steps'), int, 100_000),
             _number(data.get('fast_steps'), int, 100_000), int(now), qid))
        from kultura_bot import history_import
        history_import.reconcile(conn)
    return {'ok': True, 'status': status}


def engine_state(now: Optional[float] = None) -> Dict[str, Any]:
    """Отвечает ли сейчас сервер бота — для строки над полем вопроса: на паузе, не на связи, нет ключа."""
    from kultura_bot import credentials, site_api, store
    now = time.time() if now is None else now
    if credentials.paused():
        return {'ok': False, 'text': 'Бот на паузе (страница «Доступ агентов»): вопрос подождёт в очереди.'}
    if not credentials.active_key():
        label = 'OpenAI' if credentials.provider() == 'openai' else 'Claude'
        return {'ok': False, 'text': f'Нет ключа {label} API (страница «Доступ агентов»): вопрос подождёт в очереди.'}
    status = store.get_status()
    at_ts = float(status.get('at_ts') or 0)
    if status.get('state') in (None, 'stopped') or not at_ts or now - at_ts > site_api.STALE_AFTER_S:
        return {'ok': False, 'text': 'Сервер бота не на связи: вопрос подождёт в очереди и уйдёт, когда он вернётся.'}
    return {'ok': True, 'text': ''}
