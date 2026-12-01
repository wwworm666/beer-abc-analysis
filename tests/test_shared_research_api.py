import base64
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from kultura_bot import access, journal, web
from test_research_page import ADMIN, ANNA, ENGINE, PDF, REPORT, site_db, web_app  # noqa: F401


@pytest.fixture
def history(web_app, monkeypatch):
    actors = {'101': {'tg_user_id': '101', 'user_id': 2, 'login': ANNA['login'], 'display_name': ANNA['display_name']},
              '102': {'tg_user_id': '102', 'guest': True, 'user_id': None, 'login': '@guest', 'display_name': 'Гость'}}
    monkeypatch.setattr(access, 'actor_for', lambda tg: actors.get(str(tg)))
    monkeypatch.setattr(journal, '_site_owner_id', lambda: 1)

    def call(action, *, tg='102', chat=None, **body):
        return web_app.client.post('/api/bot/history/' + action, json=dict(
            body, tg_user_id=tg, chat_id=chat or tg), headers=ENGINE)

    return call, actors


def test_web_file_and_context_reach_telegram_and_answer_returns_to_same_thread(web_app, history):
    call, actors = history
    c = web_app.client
    raw = {'question': 'Проверка накладной', 'request_id': 'first-submit',
           'files': [{'name': 'пример.pdf', 'data': base64.b64encode(PDF).decode()}]}
    first = c.post('/api/research/ask', json=raw).get_json()['question']
    assert c.post('/api/research/ask', json=raw).get_json()['question']['id'] == first['id']
    assert web.claim()['id'] == first['id']
    web.finish(first['id'], {'status': 'done', 'answer': 'В таблице семь строк'})
    assert call('list', q='НАКЛАДНОЙ').get_json()['threads'][0]['id'] == first['thread_id']
    assert call('list', mine=True).get_json()['threads'] == []
    assert base64.b64decode(call('file', qid=first['id'], n=0).get_json()['file']['data']) == PDF
    assert call('select', thread_id=first['thread_id']).get_json()['ok']

    request = {'question': 'Поясни итог', 'event_id': 'm:9', 'message_id': 9}
    second = call('ask', **request).get_json()['question']
    assert call('ask', **request).get_json()['question']['id'] == second['id']
    assert second['thread_id'] == first['thread_id']
    assert call('list', mine=True).get_json()['threads'][0]['id'] == first['thread_id']
    assert web.claim() is None                 # старый обработчик ещё может опрашивать сайт при выпуске
    job = c.get('/api/bot/web/next?shared=1', headers=ENGINE).get_json()['job']
    assert job['actor'] == actors['102'] and job['delivery']['chat_id'] == '102'
    assert job['history'][0]['answer'] == 'В таблице семь строк'
    assert c.post(f'/api/research/questions/{second["id"]}/stop', json={}).status_code == 404
    third = c.post('/api/research/ask', json={'thread_id': first['thread_id'], 'question': 'Следующий ход'}).get_json()
    assert web.claim(shared=True) is None
    assert web.finish(second['id'], {'status': 'done', 'answer': 'Семь', 'message_ids': [120]})['ok']
    assert web.claim(shared=True)['id'] == third['question']['id']
    turns = c.get('/api/research/threads/' + first['thread_id']).get_json()['thread']['questions']
    assert [(t['name'], t['origin']) for t in turns] == [(ADMIN['display_name'], 'web'), ('Гость', 'telegram'),
                                                          (ADMIN['display_name'], 'web')]
    assert turns[1]['answer_text'] == 'Семь'
    assert call('thread', thread_id=first['thread_id'], limit=1).get_json()['thread']['has_more']
    del actors['102']
    for action, args in [('thread', {'thread_id': first['thread_id']}), ('file', {'qid': first['id'], 'n': 0})]:
        assert call(action, **args).status_code == 403


def test_personal_actions_and_group_boundary(web_app, history):
    call, _ = history
    c = web_app.client
    group = '-10055'
    one = call('ask', chat=group, message_id=1, event_id='m:1', question='Вопрос группы').get_json()['question']
    assert web.claim(shared=True)['delivery']['chat_id'] == group
    web.finish(one['id'], {'status': 'done', 'answer': 'Результат группы', 'message_ids': [12]})
    for action in ('list', 'thread', 'select', 'file'):
        assert call(action, chat=group, thread_id=one['thread_id']).status_code == 403
    assert call('list', chat='999').status_code == 403
    web.ask(ADMIN, 'Уточнение с сайта', thread_id=one['thread_id'])
    next_group = call('ask', chat=group, message_id=2, event_id='m:2', reply_to_message_id=12,
                      question='Ещё вопрос от группы').get_json()['question']
    assert next_group['thread_id'] != one['thread_id']
    assert call('stop', tg='101', qid=next_group['id']).status_code == 403
    assert call('stop', qid=next_group['id']).get_json()['ok']
    web_app.user['value'] = dict(ANNA)
    assert c.delete('/api/research/threads/' + one['thread_id']).status_code == 404
    web_app.user['value'] = dict(ADMIN)
    assert c.delete('/api/research/threads/' + one['thread_id']).get_json()['ok']
    assert call('ask', chat=group, message_id=1, event_id='m:1', question='Вопрос группы').status_code == 400


def test_concurrent_retries_register_one_question_and_one_copy_of_file(site_db):
    web.threads(ADMIN)
    barrier = Barrier(2)

    def submit():
        barrier.wait(timeout=5)
        return web.ask(ADMIN, 'Один запрос', files=[{'name': 'a.pdf', 'data': base64.b64encode(PDF).decode()}],
                       request_id='same-post')['id']

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [f.result(timeout=12) for f in [pool.submit(submit), pool.submit(submit)]]
    from pathlib import Path
    assert results[0] == results[1]
    assert [p.name for p in Path(site_db.files_dir).iterdir()] == [results[0]]
    assert web.claim()['id'] == results[0] and web.claim() is None


def test_native_report_visible_in_both_channels_after_telegram_delivery(web_app, history, monkeypatch):
    from kultura_bot import credentials
    from kultura_bot.charts import reports
    from test_tg_miniapp import TOKEN, init_data
    call, actors = history
    monkeypatch.setattr(credentials, 'bot_token', lambda: TOKEN)
    first = call('ask', message_id=6, event_id='m:6', question='Составь отчёт').get_json()['question']
    assert web.claim(shared=True)['id'] == first['id']
    body = reports.normalize_report(REPORT)
    report_id = reports.create(body, chat_id='102')['id']
    reports.mark_sent(report_id, 12)
    other = reports.create(body, chat_id='103')['id']
    web.finish(first['id'], {'status': 'done', 'telegram_cards': [
        {'tool': web.REPORT_TOOL, 'report_id': key, 'message_id': 12} for key in (report_id, other)]})
    details = call('thread', tg='101', thread_id=first['thread_id']).get_json()['thread']['questions'][0]
    assert [card['id'] for card in details['cards']] == [report_id]
    assert details['cards'][0]['view']['sections']
    assert web_app.client.get('/tg/report/' + report_id).status_code == 200
    header = {'Authorization': 'tma ' + init_data(user_id=101)}
    response = web_app.client.get('/api/tg/reports/' + report_id, headers=header)
    assert response.status_code == 200 and not response.get_json()['can_share']
    del actors['101']
    assert web_app.client.get('/api/tg/reports/' + report_id, headers=header).status_code == 403
    call('new', event_id='m:7')
    follow = call('ask', message_id=8, event_id='m:8', reply_to_message_id=12,
                  question='По этому отчёту').get_json()['question']
    assert follow['thread_id'] == first['thread_id']
    call('new', event_id='m:7')                    # повтор /new не сбрасывает уже выбранную беседу
    same = call('ask', message_id=9, event_id='m:9', question='Ещё уточнение').get_json()['question']
    assert same['thread_id'] == follow['thread_id']
    assert web.claim(shared=True)['id'] == follow['id']
    del actors['102']
    assert web.beat(follow['id'], 'Готовлю ответ')['stop']


def test_search_mine_and_paging_do_not_truncate_threads(web_app, history):
    call, _ = history
    ids = []
    for label in ('Один', 'Два', 'Три'):
        turn = web.ask(ADMIN, label)
        ids.append(turn['thread_id'])
        web.finish(turn['id'], {'status': 'done', 'answer': 'Общий итог'})
    assert call('select', thread_id=ids[1]).get_json()['ok']
    call('ask', message_id=9, event_id='m:9', question='Уточнение')
    first = call('list', q='ОБЩИЙ ИТОГ', limit=2).get_json()
    last = call('list', q='общий Итог', offset=2, limit=2).get_json()
    assert first['has_more'] and not last['has_more']
    assert {t['id'] for t in first['threads'] + last['threads']} == set(ids)
    assert [(t['id'], t['questions']) for t in call('list', mine=True).get_json()['threads']] == [(ids[1], 2)]
