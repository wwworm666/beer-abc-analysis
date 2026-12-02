"""Read a complete Anthropic Messages event stream before exposing text or tool calls."""
import json
import logging

import requests

from kultura_bot.engine import gateway

log = logging.getLogger(__name__)
EVENTS = {'message_start', 'message_delta', 'message_stop', 'content_block_start', 'content_block_delta',
          'content_block_stop', 'error', 'ping'}


def _incomplete(reason, event=''):
    # Both fields originate in this parser. Raw event data can contain private text and tool arguments.
    log.warning('[GATEWAY] incomplete stream reason=%s event=%s', reason, event if event in EVENTS else '')
    return gateway.IncompleteGatewayStream('ClaudeHub вернул незавершённый поток сообщения.')


def _events(response):
    data = []
    try:
        for line in response.iter_lines():
            if line.startswith(b'data:'):
                payload = line[5:].lstrip(b' ')
                if payload.strip():
                    data.append(payload)
            elif not line and data:
                yield json.loads(b'\n'.join(data))
                data.clear()
        if data:
            yield json.loads(b'\n'.join(data))
    except ValueError:
        raise _incomplete('event_json') from None
    except requests.RequestException:
        raise _incomplete('network_break') from None


def _error(event, started):
    error = event.get('error')
    kind = error.get('type') if isinstance(error, dict) else None
    if not started and not gateway.has_model_output(event):
        if kind in ('overloaded_error', 'timeout_error'):
            raise gateway.TemporaryGatewayError('ClaudeHub: временная перегрузка потока')
        try:
            gateway.validate_response(event)
        except gateway.TemporaryGatewayError:
            raise
        except ValueError:
            pass
    raise _incomplete('provider_error', 'error')


def _delta(block, delta, parts):
    kind, change = block['type'], delta['type']
    if kind == 'text' and change == 'text_delta':
        block['text'] += delta['text']
    elif kind == 'thinking' and change in ('thinking_delta', 'signature_delta'):
        field = 'thinking' if change == 'thinking_delta' else 'signature'
        block[field] = block.get(field, '') + delta[field]
    elif kind == 'tool_use' and change == 'input_json_delta':
        parts.append(delta['partial_json'])
    elif kind == 'text' and change == 'citations_delta':
        block.setdefault('citations', []).append(delta['citation'])
    else:
        reason = 'delta_type' if kind in ('text', 'thinking', 'tool_use') else 'block_type'
        raise _incomplete(reason, 'content_block_delta')


def message(response):
    current = None
    open_blocks = {}
    final_usage = False
    kind = ''
    try:
        for event in _events(response):
            if not isinstance(event, dict) or not isinstance(event.get('type'), str):
                raise _incomplete('event_shape')
            kind = event['type']
            if kind not in EVENTS or kind == 'ping':
                continue
            if kind == 'error':
                _error(event, current is not None)
            if kind == 'message_start':
                if current is not None:
                    raise _incomplete('duplicate_start', kind)
                current = event['message']
                if not isinstance(current['content'], list) or not isinstance(current['usage'], dict):
                    raise _incomplete('message_shape', kind)
                continue
            if current is None:
                raise _incomplete('missing_start', kind)
            blocks = current['content']
            if kind == 'content_block_start':
                index = event['index']
                if index != len(blocks):
                    raise _incomplete('block_index', kind)
                blocks.append(event['content_block'])
                open_blocks[index] = []
            elif kind == 'content_block_delta':
                index = event['index']
                _delta(blocks[index], event['delta'], open_blocks[index])
            elif kind == 'content_block_stop':
                index = event['index']
                parts = open_blocks.pop(index)
                block = blocks[index]
                if block['type'] == 'tool_use':
                    if any(parts):
                        try:
                            block['input'] = json.loads(''.join(parts))
                        except (TypeError, ValueError):
                            raise _incomplete('args_json', kind) from None
                    if not block.get('id') or not block.get('name') or not isinstance(block.get('input'), dict):
                        raise _incomplete('tool_shape', kind)
            elif kind == 'message_delta':
                usage = event.get('usage') or {}
                current['usage'].update(usage)
                current.update(event['delta'])
                final_usage = final_usage or 'output_tokens' in usage
            elif kind == 'message_stop':
                if open_blocks:
                    raise _incomplete('unclosed_blocks', kind)
                if not current.get('stop_reason'):
                    raise _incomplete('missing_stop_reason', kind)
                if not final_usage:
                    raise _incomplete('missing_usage', kind)
                return current
    except gateway.TemporaryGatewayError:
        raise
    except (ValueError, KeyError, TypeError, IndexError):
        raise _incomplete('event_shape', kind) from None
    raise _incomplete('missing_stop', kind)
