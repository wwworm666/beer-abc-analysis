"""Повтор шага ClaudeHub после уже выполненного MCP.

502 и HTTP 200 с error.message «Upstream response too slow. Please try again later.»
отправляют ту же историю ещё раз. Сам вызов MCP и расход подтверждённого ответа
при этом не удваиваются. 401, 402, обычная 400, ReadTimeout и ответ, в котором уже
есть usage или частичный успешный текст, не повторяются. На вопрос не больше двух
повторов: settings.GATEWAY_RETRY_DELAYS_S == (2, 8), в тесте задержки (0, 0).
Остановка и доставленный отчёт в явном режиме report обрывают шаг до следующего
запроса шлюза.
"""
import json
import threading
from types import SimpleNamespace

import pytest
import requests

from kultura_bot import settings
from kultura_bot.engine import agent, gateway, gateway_client, providers, tools
from test_kultura_bot import ctx_for, env, report_args, turn  # noqa: F401

MODEL = 'gpt-6-astra'
TOOL = 'common_whoami'
CALL_ID = 'call-mcp-1'
ENDPOINT = gateway.OPENAI_URL + '/chat/completions'
SLOW = 'Upstream response too slow. Please try again later.'
# Тариф шага в каталоге ниже. Кэш в этих ответах нулевой, поэтому в сумму не входит.
INPUT_USD_PER_M = 1
OUTPUT_USD_PER_M = 2
PROMPT_TOKENS = 100
COMPLETION_TOKENS = 10
POST_LIMIT = 6


def usd(prompt, completion):
    """Доллары шага: токены * тариф за миллион, как gateway_client.cost, округление до 6 знаков."""
    return round((prompt * INPUT_USD_PER_M + completion * OUTPUT_USD_PER_M) / 1_000_000, 6)


STEP_USD = usd(PROMPT_TOKENS, COMPLETION_TOKENS)
USAGE = {'prompt_tokens': PROMPT_TOKENS, 'completion_tokens': COMPLETION_TOKENS}


def http(status, payload=None, headers=None):
    body = {} if payload is None else payload
    return SimpleNamespace(status_code=status, headers=headers or {}, json=lambda: body)


def ok(payload):
    return http(200, payload)


def tool_payload(name=TOOL, call_id=CALL_ID, arguments=None):
    return {
        'choices': [{
            'message': {
                'role': 'assistant',
                'content': None,
                'tool_calls': [{'id': call_id, 'type': 'function', 'function': {
                    'name': name, 'arguments': json.dumps({} if arguments is None else arguments, ensure_ascii=False)}}],
            },
            'finish_reason': 'tool_calls',
        }],
        'usage': dict(USAGE),
    }


def text_payload(text, completion=COMPLETION_TOKENS):
    return {
        'choices': [{'message': {'role': 'assistant', 'content': text}, 'finish_reason': 'stop'}],
        'usage': {'prompt_tokens': PROMPT_TOKENS, 'completion_tokens': completion},
    }


def charges(store):
    row = store._rows('SELECT COALESCE(SUM(requests), 0) AS requests, COALESCE(SUM(cost_usd), 0) AS cost_usd FROM usage')[0]
    return int(row['requests']), float(row['cost_usd'])


def mcp_names(site):
    return [name for name, _args in site.calls]


def history_of(post):
    return post['json']['messages']


def bind_gateway(monkeypatch, replies, posts):
    """Подменить каталог и requests.post. Задержки повтора — нули, пауза 2.5 с между запросами не ждётся."""
    monkeypatch.setattr(settings, 'GATEWAY_RETRY_DELAYS_S', (0, 0))
    monkeypatch.setattr(gateway_client.time, 'sleep', lambda _delay: None)
    monkeypatch.setattr(gateway_client, '_last_request', 0.0)
    monkeypatch.setattr(gateway_client, 'catalogue', lambda: {'data': [{'id': MODEL, 'pricing': {
        'billing_mode': 'token',
        'price_input_per_1m_usd': INPUT_USD_PER_M,
        'price_output_per_1m_usd': OUTPUT_USD_PER_M,
        'price_cache_read_per_1m_usd': 0.1,
        'price_cache_write_per_1m_usd': 1,
    }}]})

    def post(url, **kwargs):
        if len(posts) >= POST_LIMIT:
            raise RuntimeError('шлюз вызван больше ' + str(POST_LIMIT) + ' раз')
        assert kwargs.get('timeout') == 600
        assert kwargs.get('allow_redirects') is False
        posts.append({'url': url, 'json': kwargs['json']})
        reply = replies[min(len(posts) - 1, len(replies) - 1)]
        if callable(reply):
            reply = reply()
        if isinstance(reply, BaseException):
            raise reply
        return reply

    monkeypatch.setattr(gateway_client.requests, 'post', post)
    selected = providers.selection({'provider': 'claudehub', 'model': MODEL})
    return providers.client_for('test-hub', selected)


def ask(env, client, ctx=None, with_agents=False):
    tool_list = tools.build_toolset(env.site.tools(), with_agents=with_agents).defs
    return turn(env, client, ctx=ctx or ctx_for(env), tool_list=tool_list)


def assert_replayed(posts, start):
    """Попытки одного шага после MCP: тот же URL, та же история, тот же id вызова."""
    assert posts[start]['url'] == ENDPOINT
    blob = json.dumps(history_of(posts[start]), ensure_ascii=False)
    assert CALL_ID in blob and TOOL in blob
    for item in posts[start:]:
        assert item['url'] == ENDPOINT
        assert history_of(item) == history_of(posts[start])
        assert item['json']['model'] == MODEL


def test_gateway_retry_delays_are_two_then_eight():
    assert settings.GATEWAY_RETRY_DELAYS_S == (2, 8)


def test_report_writing_does_not_execute_an_unexpected_tool(env, monkeypatch):
    posts = []
    client = bind_gateway(monkeypatch, [ok(tool_payload())], posts)
    with pytest.raises(gateway.GatewayError):
        turn(env, client, tool_list=[], text_only=True)
    assert len(posts) == 1 and 'tools' not in posts[0]['json'] and not mcp_names(env.site)
    assert charges(env.store) == (1, pytest.approx(STEP_USD))


@pytest.mark.parametrize('failure', [
    pytest.param(lambda: http(502), id='502'),
    pytest.param(lambda: ok({'error': {'message': SLOW}}), id='upstream-too-slow'),
])
def test_transient_failure_after_mcp_retries_same_history(env, monkeypatch, failure):
    posts = []
    client = bind_gateway(monkeypatch, [ok(tool_payload()), failure, ok(text_payload('Готово'))], posts)
    result = ask(env, client)
    assert result.text == 'Готово'
    assert len(posts) == 3
    assert CALL_ID not in json.dumps(history_of(posts[0]), ensure_ascii=False)
    assert_replayed(posts, 1)
    assert mcp_names(env.site) == [TOOL]
    assert charges(env.store) == (2, pytest.approx(STEP_USD * 2))
    assert result.cost_usd == pytest.approx(STEP_USD * 2)


def test_second_retry_keeps_history_and_charges_confirmed_answers_once(env, monkeypatch):
    posts = []
    client = bind_gateway(monkeypatch, [
        ok(tool_payload()), http(502), http(502), ok(text_payload('Готово')),
    ], posts)
    result = ask(env, client)
    assert result.text == 'Готово'
    assert len(posts) == 4
    assert_replayed(posts, 1)
    assert mcp_names(env.site) == [TOOL]
    assert charges(env.store) == (2, pytest.approx(STEP_USD * 2))
    assert result.cost_usd == pytest.approx(STEP_USD * 2)


def test_gateway_step_stops_after_two_retries(env, monkeypatch):
    posts = []
    client = bind_gateway(monkeypatch, [ok(tool_payload()), http(502)], posts)
    with pytest.raises(agent.InterruptedGatewayTurn, match='502'):
        ask(env, client)
    assert len(posts) == 4
    assert_replayed(posts, 1)
    assert mcp_names(env.site) == [TOOL]
    assert charges(env.store) == (1, pytest.approx(STEP_USD))


@pytest.mark.parametrize('code', [401, 402, 400])
def test_auth_billing_and_ordinary_400_are_not_retried(env, monkeypatch, code):
    body = {'error': {'message': SLOW}} if code == 400 else {'error': {'message': 'rejected'}}
    posts = []
    client = bind_gateway(monkeypatch, [ok(tool_payload()), http(code, body)], posts)
    with pytest.raises(gateway_client.GatewayError, match=f'HTTP {code}'):
        ask(env, client)
    assert len(posts) == 2
    assert mcp_names(env.site) == [TOOL]
    assert charges(env.store) == (1, pytest.approx(STEP_USD))


def test_read_timeout_is_not_retried(env, monkeypatch):
    posts = []

    client = bind_gateway(monkeypatch, [ok(tool_payload()), requests.ReadTimeout('read timed out')], posts)
    with pytest.raises(requests.ReadTimeout, match='read timed out'):
        ask(env, client)
    assert len(posts) == 2
    assert mcp_names(env.site) == [TOOL]
    assert charges(env.store) == (1, pytest.approx(STEP_USD))


@pytest.mark.parametrize('reply', [
    pytest.param(ok({
        'error': {'message': SLOW},
        'usage': {'prompt_tokens': 100, 'completion_tokens': 4},
        'choices': [{'message': {'role': 'assistant', 'content': 'часть ответа'}, 'finish_reason': 'stop'}],
    }), id='200-error-with-usage'),
    pytest.param(http(502, {
        'usage': {'prompt_tokens': 80, 'completion_tokens': 2},
        'choices': [{'message': {'role': 'assistant', 'content': 'часть'}, 'finish_reason': 'length'}],
    }), id='502-with-usage'),
])
def test_usage_or_partial_content_is_not_retried(env, monkeypatch, reply):
    posts = []
    client = bind_gateway(monkeypatch, [ok(tool_payload()), reply, ok(text_payload('после повтора'))], posts)
    with pytest.raises((ValueError, gateway_client.GatewayError)):
        ask(env, client)
    assert len(posts) == 2
    assert mcp_names(env.site) == [TOOL]
    assert charges(env.store) == (1, pytest.approx(STEP_USD))


def test_partial_answer_with_usage_is_kept(env, monkeypatch):
    completion = 4
    posts = []
    client = bind_gateway(monkeypatch, [
        ok(tool_payload()), ok(text_payload('часть ответа', completion)), ok(text_payload('после повтора')),
    ], posts)
    result = ask(env, client)
    assert result.text == 'часть ответа'
    assert len(posts) == 2
    assert mcp_names(env.site) == [TOOL]
    assert charges(env.store) == (2, pytest.approx(STEP_USD + usd(PROMPT_TOKENS, completion)))


def test_stop_during_retry_after_sends_no_further_request(env, monkeypatch):
    ctx = ctx_for(env)
    posts = []
    waits = []

    class StopDuringWait(threading.Event):
        def wait(self, timeout=None):
            waits.append(timeout)
            self.set()
            return super().wait(0)

    ctx.stop = StopDuringWait()
    client = bind_gateway(monkeypatch, [ok(tool_payload()), http(503, headers={'Retry-After': '9'})], posts)
    with pytest.raises(agent.Stopped):
        ask(env, client, ctx=ctx)
    assert waits == [9]
    assert len(posts) == 2
    assert mcp_names(env.site) == [TOOL]
    assert charges(env.store) == (1, pytest.approx(STEP_USD))


@pytest.mark.parametrize('header,expected', [('61', agent.InterruptedGatewayTurn), ('invalid', gateway_client.GatewayError)])
def test_unusable_retry_after_never_replays_the_request(env, monkeypatch, header, expected):
    posts = []
    client = bind_gateway(monkeypatch, [ok(tool_payload()), http(504, headers={'Retry-After': header})], posts)
    with pytest.raises(expected, match='HTTP 504'):
        ask(env, client)
    assert len(posts) == 2 and mcp_names(env.site) == [TOOL]


def test_finished_report_in_report_mode_does_not_ask_gateway_again(env, monkeypatch):
    ctx = ctx_for(env)
    ctx.report_mode = True
    posts = []
    client = bind_gateway(monkeypatch, [
        ok(tool_payload(tools.REPORT_TOOL, 'report-1', report_args())),
        ok(text_payload('Лишний текст')),
    ], posts)
    result = ask(env, client, ctx=ctx, with_agents=True)
    assert len(posts) == 1
    assert posts[0]['url'] == ENDPOINT
    assert mcp_names(env.site) == [tools.REPORT_TOOL]
    assert result.text == ''
    assert charges(env.store) == (1, pytest.approx(STEP_USD))
    assert result.cost_usd == pytest.approx(STEP_USD)
