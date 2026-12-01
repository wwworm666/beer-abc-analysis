"""Import completed Telegram questions once, within the archive writer's transaction.

The journal records the Telegram chat and the outgoing message IDs for each answer.
Only a reply to one of those messages establishes continuity between historical turns.
"""
import base64
import hashlib
import json
from datetime import datetime

from kultura_bot import web


SCHEMA = (
    '''CREATE TABLE IF NOT EXISTS research_imports (
        uid TEXT PRIMARY KEY, qid TEXT NOT NULL UNIQUE, chat TEXT NOT NULL, reply_mid INTEGER NOT NULL,
        linked INTEGER NOT NULL DEFAULT 0, removed INTEGER NOT NULL DEFAULT 0)''',
    '''CREATE INDEX IF NOT EXISTS research_import_pending ON research_imports(chat,reply_mid)
       WHERE reply_mid>0 AND linked=0 AND removed=0''',
    '''CREATE TABLE IF NOT EXISTS research_thread_alias (
        alias TEXT PRIMARY KEY, thread_id TEXT NOT NULL)''',
)


def _stable_id(prefix, uid):
    digest = hashlib.sha256(f'research:{prefix}:{uid}'.encode()).digest()[:12]
    return prefix + base64.urlsafe_b64encode(digest).decode('ascii')


def question_id(uid):
    return _stable_id('q', uid)


def resolve(conn, thread_id):
    row = conn.execute('SELECT thread_id FROM research_thread_alias WHERE alias=?', (thread_id,)).fetchone()
    return row[0] if row else thread_id


def mark_removed(conn, *, thread_id):
    # Keep the UID after deletion: a retry from the old outbox must never restore the conversation.
    conn.execute('UPDATE research_imports SET removed=1 WHERE qid IN '
                 '(SELECT id FROM bot_web_questions WHERE thread_id=?)', (thread_id,))


def reconcile(conn):
    edges = conn.execute('''SELECT i.uid, i.qid AS child, s.qid AS parent FROM research_imports i
        JOIN research_sent s ON s.chat_id=i.chat AND s.message_id=i.reply_mid
        WHERE i.reply_mid>0 AND i.linked=0 AND i.removed=0''').fetchall()
    linked = 0
    for edge in edges:
        pair = conn.execute('''SELECT c.thread_id AS child, p.thread_id AS parent FROM bot_web_questions c
            JOIN bot_web_questions p ON p.id=? WHERE c.id=?''', (edge['parent'], edge['child'])).fetchone()
        if not pair:
            continue
        old, keep = pair['child'], pair['parent']
        if old != keep:
            busy = conn.execute("SELECT 1 FROM bot_web_questions WHERE thread_id IN (?,?) "
                                "AND status IN ('queued','taken','running') LIMIT 1", (old, keep)).fetchone()
            if busy:
                continue
            conn.execute('UPDATE bot_web_questions SET thread_id=? WHERE thread_id=?', (keep, old))
            conn.execute('UPDATE research_selection SET thread_id=? WHERE thread_id=?', (keep, old))
            conn.execute('UPDATE research_thread_alias SET thread_id=? WHERE thread_id=?', (keep, old))
            conn.execute('INSERT INTO research_thread_alias(alias,thread_id) VALUES (?,?)', (old, keep))
        conn.execute('UPDATE research_imports SET linked=1 WHERE uid=?', (edge['uid'],))
        linked += 1
    return linked


def _has_table(conn, name):
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone())


def _positive_id(value):
    return value if type(value) is int and 0 < value < 2**63 else 0


def _finished_at(payload, row):
    try:
        stamp = datetime.fromisoformat(str(payload.get('finished_at', '')).replace('Z', '+00:00'))
        if stamp.tzinfo:
            return max(row['asked_ts'], int(stamp.timestamp()))
    except (ValueError, OverflowError, OSError):
        pass
    return row['asked_ts'] + int(row['seconds'])


def _legacy_files(payload):
    files = []
    for item in payload.get('files') or []:
        if isinstance(item, dict):
            kind = str(item.get('kind') or 'document')
            files.append({'kind': kind, 'name': str(item.get('name') or
                          ('Фото из Telegram' if kind == 'image' else 'Документ из Telegram'))[:200]})
    return files


def _copy(conn, row, has_links):
    payload = json.loads(row['payload'])
    actor, chat = row['tg_user_id'], row['chat_id']
    if (payload.get('research_qid') or not actor.isdecimal() or not row['login'] or not row['question'].strip()
            or str(payload.get('error') or '').strip().casefold().startswith(('no access', 'refusal'))):
        return False
    uid, qid = row['uid'], question_id(row['uid'])
    reply = payload.get('reply_to') or {}
    mid = _positive_id(reply.get('message_id')) if isinstance(reply, dict) else 0
    existing = conn.execute('SELECT removed FROM research_imports WHERE uid=?', (uid,)).fetchone()
    if existing and existing['removed']:
        return False
    if not existing:
        owner = None
        if has_links:
            owner = conn.execute('SELECT user_id FROM bot_links WHERE tg_user_id=? AND login=? COLLATE NOCASE',
                                 (actor, row['login'])).fetchone()
        delivery = {'chat_id': chat, 'chat_type': 'group' if chat.startswith('-') else 'private'}
        cards = web.telegram_cards(conn, chat, payload.get('cards'), historical=True)
        finished = _finished_at(payload, row)
        conn.execute('''INSERT INTO bot_web_questions
            (id,thread_id,user_id,tg_user_id,login,name,question,mode,fast,asked_ts,finished_ts,
             status,answer,shown,error,cost_usd,steps,fast_steps,origin,delivery,legacy_uid,model,cards,unavailable_files)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'telegram',?,?,?,?,?)''',
            (qid, _stable_id('t', uid), owner[0] if owner else 0, actor, row['login'], row['name'] or row['login'],
             row['question'], row['mode'], int(bool(payload.get('fast'))), row['asked_ts'], finished,
             row['status'], row['answer'], row['answer'][:web.SHOWN_MAX] if row['status'] != 'done' else '',
             str(payload.get('error') or '')[:web.ERROR_MAX], row['cost_usd'], row['steps'],
             web._number(payload.get('fast_steps'), int, 100000), json.dumps(delivery), uid,
             str(payload.get('model') or '')[:100], json.dumps(cards, ensure_ascii=False),
             json.dumps(_legacy_files(payload), ensure_ascii=False)))
        conn.execute('INSERT INTO research_imports(uid,qid,chat,reply_mid) VALUES (?,?,?,?)', (uid, qid, chat, mid))
    elif mid:
        conn.execute('UPDATE research_imports SET reply_mid=? WHERE uid=? AND reply_mid=0', (mid, uid))
    conn.execute('INSERT OR IGNORE INTO research_sent(chat_id,message_id,qid) '
                 'SELECT chat_id,message_id,? FROM bot_journal_messages WHERE uid=? AND chat_id=?',
                 (qid, uid, chat))
    return not existing


def sync(conn, uids=None):
    """First run consumes existing journal UIDs. Subsequent deliveries only inspect their own batch."""
    for statement in SCHEMA:
        conn.execute(statement)
    stats = {'inserted': 0, 'linked': 0}
    if not _has_table(conn, 'bot_journal'):
        return stats
    sql = "SELECT j.* FROM bot_journal j WHERE j.source!='web' AND j.chat_id NOT LIKE 'web:%'"
    if uids is None:
        sql += ' AND NOT EXISTS (SELECT 1 FROM research_imports i WHERE i.uid=j.uid)'
        params = ()
    elif uids:
        sql += f" AND j.uid IN ({','.join('?' for _ in uids)})"
        params = tuple(uids)
    else:
        return stats
    has_links = _has_table(conn, 'bot_links')
    for row in conn.execute(sql + ' ORDER BY j.asked_ts,j.rowid', params):
        if _copy(conn, row, has_links):
            stats['inserted'] += 1
    stats['linked'] = reconcile(conn)
    return stats
