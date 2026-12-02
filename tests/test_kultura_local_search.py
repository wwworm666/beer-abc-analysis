import json

import pytest

from kultura_bot.engine.local_search import (COMPACT_DESC_MAX, COMPACT_PAGE, COMPACT_RECENT_MAX, Catalogue,
                                             SEARCH, SEARCH_NAME)
from scripts.claudehub_roundtrip import run


def definition(name, description='Продажи', deferred=True):
    return {'name': name, 'description': description, 'input_schema': {
        'type': 'object', 'properties': {}, 'additionalProperties': False},
        'defer_loading': deferred}


def test_search_has_no_six_result_cutoff_and_preserves_discovered_tools():
    definitions = [definition('sales_' + str(i)) for i in range(12)] + [definition('stock', 'Остатки')]
    cat = Catalogue(definitions)
    assert cat.search('продаж')['count'] == 12
    assert cat.search('остат')['count'] == 1
    assert len(cat.chat_tools()) == 14  # thirteen functions plus discovery
    assert not cat.can_call('private_tool')
    assert all(t['type'] == 'function' and 'defer_loading' not in t['function'] for t in cat.chat_tools())
    sent = cat.chat_tools()
    sent[-1]['function']['parameters']['properties']['tampered'] = {}
    assert 'tampered' not in cat.chat_tools()[-1]['function']['parameters']['properties']
    assert 'tampered' not in definitions[-1]['input_schema']['properties']


def test_literal_search_empty_catalogue_and_hidden(monkeypatch):
    monkeypatch.setattr('kultura_bot.settings.HIDDEN_TOOLS', {'secret'})
    cat = Catalogue([definition('secret'), definition('visible')])
    assert cat.search('')['count'] == 1
    assert not cat.can_call('secret')
    assert Catalogue([]).search('anything')['count'] == 0
    with pytest.raises(ValueError):
        cat.search(None)


class Site:
    def __init__(self):
        self.calls = []

    def tools(self):
        return [{'name': 'common_bars_reference', 'description': 'Locations', 'inputSchema': {
            'type': 'object', 'properties': {}, 'additionalProperties': False}}]

    def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return {'content': [{'type': 'text', 'text': 'Test Bar'}]}


def transport(messages):
    def post(url, **kwargs):
        response = messages.pop(0)(kwargs['json'])
        class Response:
            def raise_for_status(self):
                pass

            def json(self):
                return response
        return Response()
    return post


def reply(name=None, args=None, call_id='1', text=None):
    msg = {'role': 'assistant', 'content': text}
    if name:
        msg['tool_calls'] = [{'id': call_id, 'type': 'function', 'function': {
            'name': name, 'arguments': json.dumps(args or {})}}]
    return {'choices': [{'message': msg, 'finish_reason': 'tool_calls' if name else 'stop'}]}


def test_discovery_mcp_result_and_final_answer():
    site = Site()
    def call_function(payload):
        assert any(t['function']['name'] == 'common_bars_reference' for t in payload['tools'])
        return reply('common_bars_reference', call_id='2')

    def final(payload):
        assert 'Test Bar' in payload['messages'][-1]['content']
        assert payload['messages'][-1]['tool_call_id'] == '2'
        return reply(text='Test Bar')

    result = run(site, 'fake', post=transport([
        lambda p: reply(SEARCH_NAME, {'query': 'Locations'}), call_function, final]))
    assert result['answer'] == 'Test Bar'
    assert site.calls == [('common_bars_reference', {})]


def test_text_without_mcp_is_not_success():
    with pytest.raises(RuntimeError, match='without successful MCP'):
        run(Site(), 'fake', post=transport([lambda p: reply(text='Invented Bar')]))


def test_unknown_function_never_reaches_mcp():
    site = Site()
    with pytest.raises(RuntimeError, match='not provided'):
        run(site, 'fake', post=transport([lambda p: reply('destroy_everything')]))
    assert not site.calls


@pytest.mark.parametrize('model', ['gpt-6-astra', 'gpt-6.1-sol', 'claude-opus-5-5', 'claude-fable-5-1'])
def test_comparison_uses_xhigh_and_captures_report_without_sending(monkeypatch, model):
    from scripts import claudehub_compare as compare
    calls = []
    native = model.startswith('claude-')
    def post(url, **kwargs):
        body = kwargs['json']
        assert kwargs['timeout'] == 600
        assert 'max_completion_tokens' not in body
        assert body.get('max_tokens') == (128000 if native else None)
        assert next(m['content'] for m in body['messages'] if m['role'] == 'user') == compare.QUESTION
        assert (body['output_config']['effort'] if native else body['reasoning_effort']) == 'xhigh'
        calls.append(body)
        if native:
            raw = {'stop_reason': 'tool_use' if len(calls) == 1 else 'end_turn',
                   'content': [{'type': 'tool_use', 'id': 'report1', 'name': 'common_report_send',
                                'input': {'report': {'title': 'Test'}}}] if len(calls) == 1 else []}
        else:
            raw = reply('common_report_send', {'report': {'title': 'Test'}}) if len(calls) == 1 else reply(text='')
        class Response:
            status_code = 200
            def json(self):
                return raw
        return Response()
    monkeypatch.setattr(compare.requests, 'post', post)
    catalogue = [{'name': 'common_report_send', 'description': 'план', 'inputSchema': {'type': 'object'}}]
    result = compare.evaluate(None, catalogue, 'fake', model, 'report',
                              lambda *a: pytest.fail('No MCP sends allowed'))
    assert result['status'] == 'completed'
    assert result['reports'] == [{'report': {'title': 'Test'}}]


def test_compact_search_pages_keep_full_call_schema_and_original_mode():
    defs = [definition('sales_' + str(i), 'x' * 400) for i in range(150)]
    cat = Catalogue(defs, compact=True)
    names, offset = [], 0
    while offset is not None:
        page = cat.search('', offset)
        assert page['count'] == len(defs) and len(page['matches']) <= COMPACT_PAGE
        assert all(len(m['description']) == COMPACT_DESC_MAX for m in page['matches'])
        names.extend(m['name'] for m in page['matches'])
        offset = page['next_offset']
    assert names == [d['name'] for d in defs]
    sent = {t['function']['name']: t['function'] for t in cat.chat_tools()}
    assert sent[names[-1]]['parameters'] == defs[-1]['input_schema']
    assert sent[names[-1]]['description'] == defs[-1]['description']
    assert '16' in sent[SEARCH_NAME]['description'] and '100' in SEARCH['description']
    original = Catalogue(defs).search('')
    assert len(original['matches']) == original['next_offset'] == 100
    assert original['matches'][0]['description'] == defs[0]['description']


def test_compact_priority_and_loaded_function_limits():
    defs = [definition('always', deferred=False)]
    defs.extend(definition('prefix_target_' + str(i)) for i in range(COMPACT_RECENT_MAX + 5))
    defs.append(definition('target'))
    cat = Catalogue(defs, compact=True)
    assert cat.search('target')['matches'][0]['name'] == 'target'
    cat.search('target', COMPACT_PAGE)
    cat.search('target', COMPACT_PAGE * 2)
    assert len(cat.chat_tools()) == 2 + COMPACT_RECENT_MAX  # finder, always, and most recent matches
    assert cat.can_call('always') and not cat.can_call('target')
    assert cat.search('target')['matches'][0]['name'] == 'target' and cat.can_call('target')
    oversized = Catalogue([definition('f' + str(i), deferred=False) for i in range(140)], compact=True)
    oversized.search('f139')
    assert len(oversized.chat_tools()) <= 128 and oversized.can_call('f139')


@pytest.mark.parametrize('offset', [0, 100])
def test_restore_discovery_preserves_signed_state_and_real_results(offset):
    names = ['f' + str(i) for i in range(150)]
    defs = [definition(n, 'x' * 400) for n in names] + [definition('real_tool')]
    old = Catalogue(defs).search('xxx', offset)
    use = {'type': 'tool_use', 'id': 'search', 'name': SEARCH_NAME, 'input': {'query': 'xxx', 'offset': offset}}
    result = {'type': 'tool_result', 'tool_use_id': 'search',
              'content': [{'type': 'text', 'text': json.dumps(old)}]}
    state = {'type': 'provider_state', 'content': [{'type': 'thinking', 'signature': 'signed'}]}
    other = {'type': 'tool_result', 'tool_use_id': 'real',
             'content': [{'type': 'text', 'text': json.dumps(old)}]}
    history = [{'role': 'assistant', 'content': [state, use, {'type': 'tool_use', 'id': 'real', 'name': 'real_tool'}]},
               {'role': 'user', 'content': [result, other]}]
    cat = Catalogue(defs, compact=True)
    restored = cat.restore(history)
    new = json.loads(restored[1]['content'][0]['content'][0]['text'])
    assert new['count'] == 150 and new['next_offset'] == offset + COMPACT_PAGE
    assert [m['name'] for m in new['matches']] == names[offset:offset + COMPACT_PAGE]
    assert all(len(m['description']) == COMPACT_DESC_MAX and cat.can_call(m['name']) for m in new['matches'])
    assert cat.can_call('real_tool') and restored[0] is history[0] and restored[1]['content'][1] is other
    assert history[1]['content'][0]['content'][0]['text'] == json.dumps(old)
    restricted = Catalogue([definition('allowed', 'xxx')], compact=True)
    filtered = restricted.restore(history)[1]['content'][0]
    assert [m['name'] for m in json.loads(filtered['content'][0]['text'])['matches']] == (['allowed'] if offset == 0 else [])
