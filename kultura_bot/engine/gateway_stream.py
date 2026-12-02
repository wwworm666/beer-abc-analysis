"""Read a complete Anthropic Messages event stream before exposing text or tool calls."""
import json

import requests

from kultura_bot.engine import gateway


def _events(response):
    data = []
    for line in response.iter_lines():
        if line.startswith(b'data:'):
            data.append(line[5:].lstrip(b' '))
        elif not line and data:
            yield json.loads(b'\n'.join(data))
            data.clear()
    if data:
        yield json.loads(b'\n'.join(data))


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
    raise gateway.IncompleteGatewayStream('ClaudeHub прервал поток сообщения.')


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
        raise ValueError('unsupported content delta')


def message(response):
    current = None
    open_blocks = {}
    final_usage = False
    try:
        for event in _events(response):
            kind = event['type']
            if kind == 'ping':
                continue
            if kind == 'error':
                _error(event, current is not None)
            if kind == 'message_start':
                if current is not None:
                    raise ValueError('duplicate start')
                current = event['message']
                if not isinstance(current['content'], list) or not isinstance(current['usage'], dict):
                    raise ValueError('invalid message')
                continue
            if current is None:
                raise ValueError('missing message start')
            blocks = current['content']
            if kind == 'content_block_start':
                index = event['index']
                if index != len(blocks):
                    raise ValueError('unexpected block index')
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
                        block['input'] = json.loads(''.join(parts))
                    if not block.get('id') or not block.get('name') or not isinstance(block.get('input'), dict):
                        raise ValueError('incomplete tool call')
            elif kind == 'message_delta':
                usage = event.get('usage') or {}
                current['usage'].update(usage)
                current.update(event['delta'])
                final_usage = final_usage or 'output_tokens' in usage
            elif kind == 'message_stop':
                if open_blocks or not current.get('stop_reason') or not final_usage:
                    raise ValueError('incomplete message')
                return current
    except gateway.TemporaryGatewayError:
        raise
    except (ValueError, KeyError, TypeError, IndexError, requests.RequestException) as exc:
        raise gateway.IncompleteGatewayStream('ClaudeHub вернул незавершённый поток сообщения.') from exc
    raise gateway.IncompleteGatewayStream('Поток ClaudeHub оборвался до завершения сообщения.')
