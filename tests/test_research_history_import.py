"""
Повторяемый импорт Telegram-истории из журнала (kultura_bot/journal.py) в каноническую таблицу
bot_web_questions (kultura_bot/history_import.py: question_id(uid), sync(conn), mark_removed(conn,
thread_id=...)). Тесты идут только через внешние контракты сайта: журнал пишется настоящим приёмом
`journal.save`, история читается `web.get` / `web.thread` / `web.threads`; проверка id — настоящим
`web.valid_id`. Никаких обращений к внутренним таблицам или счётчикам конкретной реализации; база и
данные синтетические, без сети и модели.

Что проверяется:
- нет таблицы журнала — import ничего не меняет; повторный прогон не дублирует записи;
- импортируются только реально разрешённые вопросы Telegram; source=web, чат web:, «no access», пустой
  вопрос и запись с research_qid остаются за бортом;
- оба id (вопроса и беседы) полностью подходят web.valid_id;
- владение: достоверная привязка bot_links -> сайт-id, иначе опознавание по tg_user_id;
- беседа: два вопроса без reply из одной лички — две разные беседы; продолжение объединяется только по
  подтверждённому reply_to.message_id -> исходящему message_id того же чата; поздний предок связывается
  на следующем прогоне, адрес (id) уже показанной работы при этом не меняется.

Запуск: `py -3 -m pytest tests/test_research_history_import.py`.
"""
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

from core.mcp import db  # noqa: E402
from kultura_bot import history_import, journal, store as bot_store, web  # noqa: E402
from kultura_bot.charts.fixtures import BELGIUM  # noqa: E402

MSK = timezone(timedelta(hours=3))
ADMIN_ID = 1


# ------------------------------------------------------------------ построители

def _uid() -> str:
    return uuid.uuid4().hex


def _at(seconds_ago: float) -> str:
    return (datetime.now(MSK) - timedelta(seconds=seconds_ago)).isoformat(timespec='seconds')


def record(**extra):
    """Одна запись журнала целиком (то, что присылает сервер бота). По умолчанию — разрешённый ответ."""
    base = {'uid': _uid(), 'job_id': 1, 'asked_at': _at(60), 'finished_at': _at(30), 'chat_id': '555',
            'chat_type': 'private', 'tg_user_id': '555', 'login': 'owner', 'name': 'Владелец', 'mode': 'answer',
            'source': 'message', 'question': 'Как прошла неделя?', 'answer': 'Итог: 98% плана.', 'messages': [701],
            'status': 'done', 'error': '', 'cost_usd': 0.42, 'seconds': 30.0, 'steps': 4, 'tool_calls': 2,
            'calls': [], 'cards': [], 'format': 'rich', 'notes': [], 'model': 'claude-opus-5-5'}
    base.update(extra)
    return base


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    """Чистая база сайта + доступный администратор; sync вызывается явно, чтобы читать состояние до/после."""
    from kultura_bot import web_files

    db.set_db_path(str(tmp_path / 'mcp.db'))
    monkeypatch.setattr(web_files, '_DIR_OVERRIDE', str(tmp_path / 'research_files'))
    users = {ADMIN_ID: {'id': ADMIN_ID, 'login': 'owner', 'display_name': 'Владелец', 'is_admin': True,
                        'active': True}}
    monkeypatch.setattr(web, '_is_admin', lambda uid: dict(users[int(uid)]) if int(uid) in users else None)
    from kultura_bot import access
    # Читатель с id сайта -> актор; читатель по tg_user_id -> актор только при достоверной привязке bot_links.
    def actor_for(tg_user_id, username='', tg_name=''):
        link = bot_store.get_link(str(tg_user_id))
        if link and link.get('login') == 'owner':
            return {'tg_user_id': str(tg_user_id), 'user_id': ADMIN_ID, 'login': 'owner', 'display_name': 'Владелец'}
        return None
    monkeypatch.setattr(access, 'actor_for', actor_for)
    monkeypatch.setattr(web, '_expired_at', 0.0)
    bot_store._ensure()
    yield
    db.set_db_path(None)


def save(entry):
    """Записать запись журнала так же, как её принимает сайт (настоящий journal.save)."""
    result = journal.save([entry])
    assert not result['rejected'], result['rejected']
    return entry['uid']


def run_sync():
    with db.write() as conn:
        return history_import.sync(conn)


def row_of(uid):
    """Строка импортированной работы глазами страницы: web.get для подключённого администратора."""
    return web.get(ADMIN_ID, history_import.question_id(uid))


def thread_of(uid):
    found = row_of(uid)
    return found['thread_id'] if found else None


# ------------------------------------------------------------------ no-op и идемпотентность

def test_noop_without_journal_table():
    """Нет таблицы журнала — sync ничего не пишет: страница пуста, id ещё не занят."""
    run_sync()
    assert web.threads(ADMIN_ID) == []


def test_repeatable_no_duplicates_and_stable_ids():
    """Повторный прогон: одна работа остаётся одной, её id и беседа не меняются, дублей нет."""
    uid = save(record(question='Первый вопрос'))
    run_sync()
    first = row_of(uid)
    assert first is not None and first['origin'] == 'telegram'
    assert web.valid_id(first['id'], 'q') and web.valid_id(first['thread_id'], 't'), 'оба id проходят valid_id'

    run_sync()
    again = row_of(uid)
    assert again['id'] == first['id'] and again['thread_id'] == first['thread_id']
    threads = web.threads(ADMIN_ID)
    matching = [t for t in threads if t['id'] == first['thread_id']]
    assert len(matching) == 1 and matching[0]['questions'] == 1, 'нет второй копии той же работы'


# ------------------------------------------------------------------ отбор источников

def test_only_permitted_telegram_questions_are_imported():
    """source=web, чат web:, «no access», пустой вопрос и research_qid не появляются на странице."""
    good = save(record())
    web_source = save(record(source='web', chat_id='web:t' + 'x' * 16))
    web_chat = save(record(chat_id='web:t' + 'y' * 16))
    refused = save(record(status='error', error='no access', answer='', messages=[901]))
    empty = save(record(question='   '))
    resumed = save(record(research_qid='q' + 'z' * 16))
    run_sync()

    assert row_of(good) is not None
    for skipped in (web_source, web_chat, refused, empty, resumed):
        assert row_of(skipped) is None, 'неподходящая запись не импортирована'


# ------------------------------------------------------------------ владение

def test_owner_from_credible_link_else_tg_identity():
    """Достоверная привязка bot_links (тот же логин) -> сайт-id; иначе запись вне сайта-аккаунта, а по tg."""
    bot_store.save_link('555', ADMIN_ID, 'owner', 'Владелец')
    linked = save(record(login='owner'))
    wrong = save(record(login='other'))          # привязка ведёт к другому логину — недостоверно
    stranger = save(record(tg_user_id='999', login='ghost', name='Гость'))
    run_sync()

    assert row_of(wrong) is not None and row_of(stranger) is not None
    mine = {t['id'] for t in web.threads(ADMIN_ID, mine=True)}
    assert mine == {thread_of(linked)}, 'сайт считает моими только записи с подтверждённой привязкой'


# ------------------------------------------------------------------ беседа: корни и отсутствие склейки

def test_unrelated_questions_in_one_private_chat_are_separate_threads():
    """Два независимых вопроса одной лички (без reply) — две разные беседы: chat_id сам не склеивает."""
    a = save(record(question='Про выручку', messages=[701]))
    b = save(record(question='Про персонал', messages=[702]))
    run_sync()
    assert thread_of(a) != thread_of(b)
    assert row_of(a)['thread_id'] != row_of(b)['thread_id']
    listing = {t['id'] for t in web.threads(ADMIN_ID)}
    assert thread_of(a) in listing and thread_of(b) in listing


def test_reply_joins_thread_only_via_confirmed_message():
    """Продолжение встаёт в беседу предка, только когда его reply_to совпал с исходящим сообщением предка."""
    parent = save(record(question='Неделя', messages=[701]))
    child = save(record(question='По дням', reply_to={'message_id': 701}, messages=[702]))
    run_sync()
    assert thread_of(child) == thread_of(parent)
    conversation = web.thread(ADMIN_ID, thread_of(parent))
    questions = [q['question'] for q in conversation['questions']]
    assert 'Неделя' in questions and 'По дням' in questions


def test_reply_not_confirmed_does_not_join():
    """Reply на сообщение, которое не принадлежит импортированной работе этого чата, связи не даёт."""
    parent = save(record(question='Неделя', messages=[701]))
    orphan = save(record(question='Ответ не туда', reply_to={'message_id': 999}, messages=[750]))
    run_sync()
    assert thread_of(orphan) != thread_of(parent)


def test_confirmation_is_per_pair_chat_and_message():
    """Тот же номер сообщения в другом чате — не подтверждение: нужна пара (чат, исходящее сообщение)."""
    group_root = save(record(chat_id='-100', question='В группе', messages=[701]))
    follower = save(record(chat_id='-100', question='Продолжение', reply_to={'message_id': 701}, messages=[702]))
    private_same_mid = save(record(chat_id='555', question='В личке тем же id', messages=[701]))
    run_sync()
    assert thread_of(follower) == thread_of(group_root), 'тот же чат и сообщение — связывает'
    assert thread_of(private_same_mid) != thread_of(group_root), 'другой чат с тем же id — нет'


# ------------------------------------------------------------------ поздний порядок прихода

def test_late_parent_links_next_run_and_keeps_child_address():
    """Ребёнок пришёл раньше предка: сначала своя беседа; после прихода предка — общая, id ребёнка тот же."""
    child = save(record(question='По дням', asked_at=_at(10), reply_to={'message_id': 701}, messages=[702]))
    run_sync()
    child_first = row_of(child)
    assert child_first is not None and web.valid_id(child_first['id'], 'q')
    child_addr = child_first['thread_id']

    parent = save(record(question='Неделя', asked_at=_at(60), messages=[701]))
    run_sync()
    parent_row = row_of(parent)
    child_after = row_of(child)
    assert child_after['id'] == child_first['id'], 'адрес (id) показанной работы не изменился'
    assert parent_row is not None and child_after['thread_id'] == parent_row['thread_id'], 'связь достроена'
    assert len(web.thread(ADMIN_ID, child_addr)['questions']) == 2


def test_backfilled_archives_merge_into_existing_threads():
    """Догрузка старых записей между прогонами: архивный корень и его продолжение — одна беседа,
    несвязанный свежий вопрос остаётся отдельной."""
    fresh = save(record(question='Свежий', asked_at=_at(5), messages=[800]))
    run_sync()
    old_root = save(record(question='Старый корень', asked_at=_at(86400), messages=[701]))
    old_child = save(record(question='Его продолжение', asked_at=_at(86000), reply_to={'message_id': 701},
                            messages=[702]))
    run_sync()
    assert thread_of(old_root) == thread_of(old_child)
    assert thread_of(fresh) != thread_of(old_root)


# ------------------------------------------------------------------ карточки и файлы

def test_card_restored_only_for_confirmed_object():
    """График возвращается в cards, только если живая запись ссылается на исходный чат своим сообщением."""
    from kultura_bot.charts import spec as chart_spec
    created = chart_spec.create(dict(BELGIUM), chat_id='555', now=datetime.now(MSK))
    with chart_spec.db.write() as live:
        live.execute('UPDATE tg_charts SET message_id = ?, sent = 1 WHERE id = ?', (701, created['id']))
    uid = save(record(messages=[701], cards=[
        {'tool': 'common_chart_send', 'message_id': 701, 'chart_id': created['id'], 'title': 'Бельгия'}]))
    run_sync()
    cards = row_of(uid)['cards']
    assert any(c.get('kind') == 'chart' for c in cards), 'подтверждённый график восстановлен'


def test_unconfirmed_card_is_not_restored():
    """Карточка без живой ссылки на чат (нет записи / истёк срок) в cards не попадает."""
    uid = save(record(messages=[701], cards=[
        {'tool': 'common_chart_send', 'message_id': 701, 'chart_id': 'c' + 'n' * 16, 'title': 'Нет графика'}]))
    run_sync()
    assert row_of(uid)['cards'] == []


def test_missing_file_originals_reported_as_unavailable():
    """Файлы Telegram: оригиналов нет — недоступные источники, скачиваемых файлов у вопроса нет."""
    uid = save(record(files=[{'kind': 'image', 'mime': 'image/jpeg'}, {'kind': 'document', 'mime': 'application/pdf'}]))
    run_sync()
    found = row_of(uid)
    available = [f for f in found['files'] if f.get('available')]
    unavailable = [f for f in found['files'] if not f.get('available')]
    assert available == [], 'оригиналов нет — скачивать нечего'
    assert len(unavailable) == 2, 'источники показаны как недоступные'


# ------------------------------------------------------------------ намеренное удаление

def test_intentional_delete_is_not_restored():
    """Удалили беседу: mark_removed(thread_id) помечает её удалённой, затем строки уходят; повторный
    прогон не возвращает ни саму работу, ни продолжение."""
    bot_store.save_link('555', ADMIN_ID, 'owner', 'Владелец')      # владелец = администратор сайта
    root = save(record(question='Корень ветки', login='owner', messages=[701]))
    child = save(record(question='Продолжение', login='owner', reply_to={'message_id': 701}, messages=[702]))
    run_sync()
    tid = thread_of(root)
    assert tid and thread_of(child) == tid

    assert web.delete_thread(ADMIN_ID, tid)
    run_sync()
    assert row_of(root) is None and row_of(child) is None, 'удалённая ветка не восстановилась'


def test_live_delivery_imports_without_manual_sync():
    """Настоящий приём журнала (journal.save) сам догоняет каноническую таблицу: импорт без явного sync."""
    entry = record(question='Живая доставка', messages=[701])
    save(entry)                                              # journal.save -> history_import.sync([uid])
    found = row_of(entry['uid'])
    assert found is not None, 'разрешённый TG-вопрос появился на странице сразу после приёма'
    assert web.valid_id(found['id'], 'q') and web.valid_id(found['thread_id'], 't')
