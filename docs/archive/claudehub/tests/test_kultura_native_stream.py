"""Поток native ClaudeHub: один POST, без инструментов и без повтора внутри create_message.

Контракт: gateway_client.create_message(SimpleNamespace(key='test'), lambda: params, Catalogue([])).
Ответ подменён: Content-Type text/event-stream, тело в r.raw либо в _content.
"""
import io
import json
from types import SimpleNamespace

import pytest
import requests

from kultura_bot.engine import gateway, gateway_client
from kultura_bot.engine.local_search import Catalogue

PARAMS = {
    'model': 'claude-opus-5-5',
    'system': [],
    'messages': [],
    'output_config': {'effort': 'xhigh'},
}
USAGE = {
    'input_tokens': 11,
    'output_tokens': 1,
    'cache_read_input_tokens': 4,
    'cache_creation_input_tokens': 7,
}


def sse(*events):
    chunks = []
    for event in events:
        chunks.append('data: ' + json.dumps(event, ensure_ascii=False) + '\n\n')
    return ''.join(chunks).encode('utf-8')


def http_response(payload, mode):
    response = requests.Response()
    response.status_code = 200
    response.headers['Content-Type'] = 'text/event-stream'
    if mode == 'raw':
        response.raw = io.BytesIO(payload)
    else:
        response._content = payload
        response._content_consumed = True
    return response


def message_start():
    return {
        'type': 'message_start',
        'message': {
            'id': 'msg_keg', 'type': 'message', 'role': 'assistant', 'model': PARAMS['model'],
            'content': [], 'stop_reason': None, 'usage': dict(USAGE),
        },
    }


def block_start(index, block):
    return {'type': 'content_block_start', 'index': index, 'content_block': block}


def block_delta(index, delta):
    return {'type': 'content_block_delta', 'index': index, 'delta': delta}


def block_stop(index):
    return {'type': 'content_block_stop', 'index': index}


def message_delta():
    return {'type': 'message_delta', 'delta': {'stop_reason': 'tool_use'}, 'usage': {'output_tokens': 23}}


def message_stop():
    return {'type': 'message_stop'}


def complete_events():
    """Текст из двух дельт, JSON аргумента из двух дельт, thinking и signature."""
    return [
        {'type': 'ping'},
        message_start(),
        block_start(0, {'type': 'thinking', 'thinking': '', 'signature': ''}),
        block_delta(0, {'type': 'thinking_delta', 'thinking': 'сначала'}),
        block_delta(0, {'type': 'signature_delta', 'signature': 'sig-keg'}),
        block_stop(0),
        block_start(1, {'type': 'text', 'text': ''}),
        block_delta(1, {'type': 'text_delta', 'text': 'Кеги '}),
        block_delta(1, {'type': 'text_delta', 'text': 'нашлись'}),
        block_stop(1),
        block_start(2, {'type': 'tool_use', 'id': 'toolu_keg', 'name': 'common_whoami', 'input': {}}),
        block_delta(2, {'type': 'input_json_delta', 'partial_json': '{"bar":'}),
        block_delta(2, {'type': 'input_json_delta', 'partial_json': ' "Авиа"}'}),
        block_stop(2),
        message_delta(),
        message_stop(),
    ]


def call(monkeypatch, payload, mode):
    monkeypatch.setattr(gateway_client, '_last_request', 0.0)
    posts = []

    def post(url, **kwargs):
        posts.append({'url': url, 'json': kwargs['json'], 'stream': kwargs.get('stream')})
        return http_response(payload, mode)

    monkeypatch.setattr(gateway_client.requests, 'post', post)
    result = gateway_client.create_message(SimpleNamespace(key='test'), lambda: dict(PARAMS), Catalogue([]))
    return result, posts


def assert_one_native_post(posts):
    assert len(posts) == 1
    body = posts[0]['json']
    assert body['stream'] is True
    assert posts[0]['stream'] is True
    assert body['model'] == 'claude-opus-5-5'
    assert body['output_config']['effort'] == 'xhigh'


@pytest.mark.parametrize('mode', ['raw', 'content'])
def test_native_stream_sums_text_tool_json_and_usage(monkeypatch, mode):
    result, posts = call(monkeypatch, sse(*complete_events()), mode)
    assert_one_native_post(posts)
    assert result.stop_reason == 'tool_use'
    assert result.model == 'claude-opus-5-5'
    assert result.usage.input_tokens == 11
    assert result.usage.cache_read_input_tokens == 4
    assert result.usage.cache_creation_input_tokens == 7
    assert result.usage.output_tokens == 23
    state = result.content[0]
    assert state['type'] == 'provider_state' and state['provider'] == 'claudehub'
    assert state['model'] == 'claude-opus-5-5'
    thinking = next(block for block in state['content'] if block['type'] == 'thinking')
    assert thinking['thinking'] == 'сначала' and thinking['signature'] == 'sig-keg'
    assert [block['text'] for block in result.content if block['type'] == 'text'] == ['Кеги нашлись']
    assert [block for block in result.content if block['type'] == 'tool_use'] == [
        {'type': 'tool_use', 'id': 'toolu_keg', 'name': 'common_whoami', 'input': {'bar': 'Авиа'}},
    ]


@pytest.mark.parametrize('mode', ['raw', 'content'])
@pytest.mark.parametrize('events', [
    pytest.param([message_start()], id='after-start'),
    pytest.param([
        message_start(),
        block_start(0, {'type': 'tool_use', 'id': 'toolu_keg', 'name': 'common_whoami', 'input': {}}),
        block_delta(0, {'type': 'input_json_delta', 'partial_json': '{"bar":'}),
    ], id='after-json'),
    pytest.param([
        message_start(),
        block_start(0, {'type': 'tool_use', 'id': 'toolu_keg', 'name': 'common_whoami', 'input': {}}),
        block_delta(0, {'type': 'input_json_delta', 'partial_json': '{'}),
        block_delta(0, {'type': 'input_json_delta', 'partial_json': 'нет'}),
        block_stop(0),
    ], id='bad-json'),
    pytest.param([*complete_events()[:-1]], id='no-message-stop'),
])
def test_broken_native_stream_is_gateway_error_without_retry(monkeypatch, mode, events):
    posts = []

    def post(url, **kwargs):
        posts.append(kwargs)
        return http_response(sse(*events), mode)

    monkeypatch.setattr(gateway_client, '_last_request', 0.0)
    monkeypatch.setattr(gateway_client.requests, 'post', post)
    with pytest.raises(gateway.GatewayError) as caught:
        gateway_client.create_message(SimpleNamespace(key='test'), lambda: dict(PARAMS), Catalogue([]))
    assert not isinstance(caught.value, gateway.TemporaryGatewayError)
    assert len(posts) == 1
    assert posts[0]['stream'] is True
    assert posts[0]['json']['stream'] is True
    assert posts[0]['json']['output_config']['effort'] == 'xhigh'


@pytest.mark.parametrize('mode', ['raw', 'content'])
def test_overload_before_message_start_is_temporary(monkeypatch, mode):
    payload = sse({'type': 'error', 'error': {'type': 'overloaded_error', 'message': 'Overloaded'}})
    posts = []

    def post(url, **kwargs):
        posts.append(kwargs)
        return http_response(payload, mode)

    monkeypatch.setattr(gateway_client, '_last_request', 0.0)
    monkeypatch.setattr(gateway_client.requests, 'post', post)
    with pytest.raises(gateway.TemporaryGatewayError):
        gateway_client.create_message(SimpleNamespace(key='test'), lambda: dict(PARAMS), Catalogue([]))
    assert len(posts) == 1
    assert posts[0]['json']['stream'] is True and posts[0]['stream'] is True
