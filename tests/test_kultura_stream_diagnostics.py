import json
from types import SimpleNamespace

import pytest
import requests

from kultura_bot.engine import gateway, gateway_stream


def event(kind, **fields):
    return {'type': kind, **fields}


START = event('message_start', message={'content': [], 'usage': {'input_tokens': 3}})
STOP = event('message_stop')
BLOCK = event('content_block_start', index=0, content_block={'type': 'tool_use', 'id': 'id', 'input': {}, 'name': 'demo'})
SECRET = 'private-input-must-not-be-logged'


def response(events, *, interrupted=False):
    def lines():
        for item in events:
            yield b'data: ' + (item if isinstance(item, bytes) else json.dumps(item).encode())
            yield b''
        if interrupted:
            raise requests.ConnectionError(SECRET)
    return SimpleNamespace(iter_lines=lines)


@pytest.mark.parametrize('events,reason', [
    ([SECRET.encode()], 'event_json'),
    ([START, BLOCK, event('content_block_delta', index=0, delta={'type': SECRET})], 'delta_type'),
    ([START, BLOCK, event('content_block_delta', index=0, delta={'type': 'input_json_delta', 'partial_json': SECRET}),
      event('content_block_stop', index=0)], 'args_json'),
    ([START, event('message_delta', delta={'stop_reason': 'end_turn'}), STOP], 'missing_usage'),
    ([START, STOP], 'missing_stop_reason'),
    ([START], 'missing_stop'),
])
def test_stream_diagnostic_omits_raw_data(events, reason, caplog):
    with pytest.raises(gateway.IncompleteGatewayStream):
        gateway_stream.message(response(events))
    assert f'reason={reason} ' in caplog.text and SECRET not in caplog.text


def test_transport_diagnostic_omits_exception_text(caplog):
    with pytest.raises(gateway.IncompleteGatewayStream):
        gateway_stream.message(response([START], interrupted=True))
    assert 'reason=network_break ' in caplog.text and SECRET not in caplog.text


def test_empty_keepalive_and_unknown_events_do_not_change_a_complete_message():
    final = event('message_delta', delta={'stop_reason': 'end_turn'}, usage={'output_tokens': 1})
    msg = gateway_stream.message(response([b'', event('future_event'), START, final, STOP]))
    assert msg['stop_reason'] == 'end_turn' and msg['content'] == []
