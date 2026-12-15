"""Синтетическая выборка для report_text.evidence_messages. Сети и живых данных нет."""
import copy

from kultura_bot.engine import report_text


QUESTION = 'Как прошёл сентябрь по выручке?'
REPORT = 'Выручка сентября 1200.'
SECRET = 'sk-test-secret'
FIND_BODY = 'секрет каталога ' + SECRET
INSTRUCTION_BODY = 'секрет инструкции ' + SECRET
ERROR_BODY = 'секрет сбоя ' + SECRET
UNKNOWN_BODY = 'секрет неизвестного ' + SECRET
THINKING = 'secret-thinking ' + SECRET
SIGNATURE = 'signed-secret ' + SECRET


def _text(text):
    return {'type': 'text', 'text': text}


def _use(call_id, name, arguments):
    return {'type': 'tool_use', 'id': call_id, 'name': name, 'input': arguments}


def _result(call_id, text, *, is_error=False):
    block = {'type': 'tool_result', 'tool_use_id': call_id, 'content': [_text(text)]}
    if is_error:
        block['is_error'] = True
    return block


def _history():
    return [
        {'role': 'user', 'content': [_text(QUESTION)]},
        {'role': 'assistant', 'content': [
            {'type': 'thinking', 'thinking': THINKING, 'signature': SIGNATURE},
            _use('find-1', 'tool_search_tool_bm25', {'query': 'monthly'}),
        ]},
        {'role': 'user', 'content': [_result('find-1', FIND_BODY)]},
        {'role': 'assistant', 'content': [_use('ins-1', 'common_instructions', {'topic': 'reports'})]},
        {'role': 'user', 'content': [_result('ins-1', INSTRUCTION_BODY)]},
        {'role': 'assistant', 'content': [
            _use('bad-1', 'analytics_monthly_report', {'month': '2026-08'}),
        ]},
        {'role': 'user', 'content': [_result('bad-1', ERROR_BODY, is_error=True)]},
        {'role': 'user', 'content': [_result('unknown-1', UNKNOWN_BODY)]},
        {'role': 'assistant', 'content': [
            _use('rep-1', 'analytics_monthly_report', {'bar': 'Лиговский', 'month': '2026-09'}),
        ]},
        {'role': 'user', 'content': [
            _text('Уточнение: только литры.'),
            _result('rep-1', REPORT),
        ]},
    ]


def _joined(blocks):
    return '\n'.join(block['text'] for block in blocks)


def test_successful_report_keeps_question_name_arguments_and_text():
    history = _history()
    original = copy.deepcopy(history)
    blocks = report_text.evidence_messages(history)
    assert history == original
    assert blocks and all(set(block) == {'type', 'text'} and block['type'] == 'text' for block in blocks)
    text = _joined(blocks)
    assert QUESTION in text
    assert 'Уточнение: только литры.' in text
    assert 'analytics_monthly_report {"bar": "Лиговский", "month": "2026-09"}' in text
    assert REPORT in text
    for hidden in (FIND_BODY, INSTRUCTION_BODY, ERROR_BODY, UNKNOWN_BODY, THINKING, SIGNATURE,
                   'tool_search_tool_bm25', 'common_instructions', '2026-08'):
        assert hidden not in text


def test_no_business_result_returns_empty_without_mutating_history():
    samples = [
        [],
        [{'role': 'user', 'content': [_text(QUESTION)]}],
        [{'role': 'assistant', 'content': [_use('find-1', 'tool_search_tool_bm25', {'query': 'monthly'})]},
         {'role': 'user', 'content': [_result('find-1', FIND_BODY)]}],
        [{'role': 'assistant', 'content': [_use('bad-1', 'analytics_monthly_report', {'month': '2026-08'})]},
         {'role': 'user', 'content': [_result('bad-1', ERROR_BODY, is_error=True)]}],
        [{'role': 'user', 'content': [_result('unknown-1', UNKNOWN_BODY)]}],
        [{'role': 'assistant', 'content': [_use('rep-1', 'analytics_monthly_report', {'month': '2026-09'})]},
         {'role': 'user', 'content': [_result('rep-1', '')]}],
    ]
    for history in samples:
        original = copy.deepcopy(history)
        assert report_text.evidence_messages(history) == []
        assert history == original


def test_local_source_list_only_includes_successful_reads_and_public_dashboard_numbers():
    history = _history() + [
        {'role': 'assistant', 'content': [_use('dash', 'analytics_dashboard', {'bar': 'all'}),
                                          _use('meta', 'common_whoami', {})]},
        {'role': 'user', 'content': [_result('dash', '{"revenue":0,"checks":47,"averageCheck":120.50,'
                                             '"table_data":[{"login":"PRIVATE ROW"}]}'), _result('meta', SECRET)]}]
    titles = {'analytics_monthly_report': 'Отчёт за месяц'}
    safe = report_text.receipt_summary(history, titles)
    assert 'результатов по этому вопросу: 2' in safe and 'Отчёт за месяц' in safe
    assert 'выручка 0 ₽' in safe and 'чеков 47' in safe and 'средний чек 120,5 ₽' in safe
    assert all(hidden not in safe for hidden in [REPORT, SECRET, 'PRIVATE ROW', 'common_whoami', '2026-08'])
    assert report_text.receipt_summary(history[:3], titles) == ''
