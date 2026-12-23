"""OpenAI Responses → контракт шагов существующего движка.

Модели — каталог settings.OPENAI_MODELS (GPT-6.3 Astra, GPT-6.2 Sol, GPT-6.1 Terra, GPT-6 Luna,
GPT-6 Astra): одинаковый протокол, свои цены и уровни рассуждения.

История остаётся append-only. В блоке provider_state версии 1 храним исходные
output items (reasoning, tool search, compaction, call IDs) для stateless Responses
и модель, которая их выдала (state_model): зашифрованные рассуждения другой модели не передаются.
Текст и tool_use рядом — представление для общего исполнителя/старого адаптера.
Старые Anthropic messages переводим без thinking signatures и серверного поиска.
Все функции исполняет только tools.execute: Responses не получает удалённый MCP.
"""
import json
import logging
import threading
from types import SimpleNamespace

from kultura_bot import settings
from kultura_bot.engine import claude

log = logging.getLogger('kultura-bot')

_clients = {}
_lock = threading.Lock()
# OpenAI отверг группы инструментов (400 со словом из GROUPS_REJECTED_WORDS) — до перезапуска службы
# отложенные функции идут без групп, как до 2026-12-23: дороже, но бот отвечает.
GROUPS_REJECTED_WORDS = ('namespace', 'tools[', "'tools", 'tools.')
_groups = {'off': ''}


def make_client(key, *, timeout=claude.REQUEST_TIMEOUT_S, max_retries=claude.MAX_RETRIES, base_url=None):
    from openai import OpenAI
    return OpenAI(api_key=key, timeout=timeout, max_retries=max_retries,
                  **({'base_url': base_url} if base_url else {}))


def client_for(key):
    with _lock:
        if key not in _clients:
            _clients.clear()
            _clients[key] = make_client(key)
        return _clients[key]


class ResponseError(RuntimeError):
    """Ошибка внутри потока/незавершённый ответ: никакие действия не исполняются."""


def label(model):
    """«GPT-6.2 Sol» для модели каталога; иначе — сам идентификатор."""
    entry = settings.OPENAI_MODELS.get(model or '')
    return entry['label'] if entry else str(model or 'модели')


def describe_error(exc, secrets=(), model=None):
    import openai
    if isinstance(exc, openai.APIStatusError):
        code = exc.status_code
        body = exc.body if isinstance(exc.body, dict) else {}
        nested = body.get('error') if isinstance(body.get('error'), dict) else {}
        error_code = body.get('code') or nested.get('code', '')
        if code == 401:
            kind, text = 'auth', 'OpenAI не принял ключ API. Замените ключ OpenAI на странице «Доступ агентов».'
        elif code == 402 or error_code in ('insufficient_quota', 'billing_hard_limit_reached'):
            kind, text = 'billing', 'Недостаточно средств или исчерпан лимит проекта OpenAI. Проверьте Billing.'
        elif code in (403, 404):
            kind, text = 'denied', (f'У проекта OpenAI нет доступа к {label(model or settings.OPENAI_MODEL)}. '
                                    'Проверьте доступ к модели или выберите другую.')
        elif code == 429:
            kind, text = 'rate', 'OpenAI ограничил частоту запросов. Повторите через минуту.'
        elif code >= 500:
            kind, text = 'server', 'Сбой на стороне OpenAI. Повторите через пару минут.'
        else:
            # Не включаем тело API: оно может содержать весь запрос и данные пользователя.
            kind, text = 'bad_request', f'OpenAI отклонил запрос ({code}). Действия этого шага не выполнены.'
    elif isinstance(exc, (openai.APIConnectionError, openai.APITimeoutError)):
        kind, text = 'offline', 'Нет связи с OpenAI. Повторите через минуту.'
    elif isinstance(exc, ResponseError):
        kind, text = 'server', str(exc)
    else:
        kind, text = 'other', f'{type(exc).__name__}: {exc}'
    return kind, claude.scrub(text, secrets)


def check_key(key, model):
    try:
        with make_client(key, timeout=claude.CHECK_TIMEOUT_S, max_retries=0) as client:
            return 'ok', client.models.retrieve(model).id
    except Exception as exc:
        return describe_error(exc, (key,))


# Группы отложенных инструментов (namespace), решение 2026-12-23 после вопроса «пять последних визитов
# гостя» за $5.89. По документации OpenAI (guides/tools-tool-search) отложенная функция без группы видна
# модели именем и описанием в КАЖДОМ запросе — у нас это ~250 описаний, десятки тысяч токенов, а
# function calling: «definitions count against the model's context limit and are billed as input
# tokens». У группы в начале видны только её имя и описание; функции подгружаются поиском (tool_search)
# целиком группой. OpenAI советует группы до 10 функций — у нас области имени, крупные (график смен,
# гости) больше: делить их по смыслу вручную значит следить за списком при каждом новом инструменте.
GROUP_MIN_TOOLS = 3            # область меньше — в общую группу раздела
# Разделы — как core/mcp/spec.DOMAINS (сверяет tests/test_kultura_astra.py); common — общие инструменты.
DOMAIN_TITLES = {
    'common': 'Общие',
    'content': 'Контент и отзывы',
    'stocks': 'Остатки, заказы, краны и меню',
    'analytics': 'Продажи, планы и гости',
    'staff': 'Сотрудники, график и зарплаты',
}


def _domain_area(name):
    parts = str(name).split('_')
    return parts[0], (parts[1] if len(parts) > 1 else '')


def group_names(names):
    """Имя инструмента -> имя его группы (namespace).

    Группа — раздел и область имени: analytics_guests_search -> analytics_guests. Единственное и
    множественное число области — одна группа (analytics_guest_card -> analytics_guests, если в
    разделе есть область guests). Область, где меньше GROUP_MIN_TOOLS инструментов, — в общую
    группу раздела (analytics_revenue -> analytics). Порядок и состав зависят только от имён."""
    names = list(names)
    areas = {}
    for name in names:
        domain, area = _domain_area(name)
        areas.setdefault(domain, set()).add(area)

    def area_key(name):
        domain, area = _domain_area(name)
        if area and area + 's' in areas[domain]:
            area += 's'
        return f'{domain}_{area}' if area else domain

    keys = {name: area_key(name) for name in names}
    sizes = {}
    for key in keys.values():
        sizes[key] = sizes.get(key, 0) + 1
    return {name: key if sizes[key] >= GROUP_MIN_TOOLS else _domain_area(name)[0]
            for name, key in keys.items()}


def group_description(group, titles):
    """Описание группы: раздел и названия её инструментов. Общее начало названий («Гости: …») —
    один раз: «Продажи, планы и гости. Гости: сводка маркетолога; рост базы; …»."""
    domain = _domain_area(group)[0]
    head = DOMAIN_TITLES.get(domain, domain)
    if group == domain:
        head += ', разное'
    titles = [str(t).strip() for t in titles if str(t or '').strip()]
    prefixes = {t.split(': ', 1)[0] for t in titles if ': ' in t}
    if len(titles) > 1 and len(prefixes) == 1 and all(': ' in t for t in titles):
        prefix = prefixes.pop()
        body = f'{prefix}: ' + '; '.join(t.split(': ', 1)[1] for t in titles)
    else:
        body = '; '.join(titles)
    return f'{head}. {body}' if body else head


def groups_off(reason=''):
    """Выключить группы до перезапуска (reason — причина для журнала службы) или узнать, выключены ли."""
    if reason and not _groups['off']:
        _groups['off'] = reason
        log.warning('[BOT] OpenAI отверг группы инструментов (%s): дальше — без групп', reason)
    return bool(_groups['off'])


def tool_defs(definitions, grouped=True):
    """Определения движка -> tools запроса Responses: поиск, видимые сразу функции, ask_agent и
    отложенные функции группами (namespace) в порядке каталога; grouped=False — без групп."""
    deferred = [t['name'] for t in definitions if t.get('defer_loading') and t.get('name')
                and t['name'] not in settings.HIDDEN_TOOLS]
    visible = {t.get('name') for t in definitions if not t.get('defer_loading')}
    # Группа не называется как функция, видимая сразу (common_whoami и т. п.): имя в tools — одно.
    groups_of = {name: group + '_group' if group in visible else group
                 for name, group in group_names(deferred).items()}
    result, groups, titles = [], {}, {}
    for tool in definitions:
        if str(tool.get('type', '')).startswith('tool_search_'):
            result.append({'type': 'tool_search', 'execution': 'server'})
            continue
        if tool['name'] in settings.HIDDEN_TOOLS:
            continue
        item = {'type': 'function', 'name': tool['name'], 'description': tool.get('description', ''),
                'parameters': tool['input_schema'], 'strict': False}
        if not tool.get('defer_loading'):
            result.append(item)
            continue
        item['defer_loading'] = True
        if not grouped:
            result.append(item)
            continue
        name = groups_of[tool['name']]
        if name not in groups:
            groups[name] = {'type': 'namespace', 'name': name, 'description': '', 'tools': []}
            titles[name] = []
            result.append(groups[name])
        groups[name]['tools'].append(item)
        titles[name].append(tool.get('title') or tool['name'])
    for name, group in groups.items():
        group['description'] = group_description(name, titles[name])
    return result


def namespaces_of(tool_list):
    """Имя функции -> её группа в tools запроса (вызовы из истории Claude получают ту же группу)."""
    return {fn['name']: item['name'] for item in tool_list if item.get('type') == 'namespace'
            for fn in item.get('tools') or []}


def _input_block(block):
    kind = block.get('type')
    if kind == 'text':
        return {'type': 'input_text', 'text': block.get('text') or '(пустой ответ)'}
    source = block.get('source') or {}
    if kind in ('image', 'document'):
        if source.get('type') == 'base64':
            url = f'data:{source.get("media_type", "application/octet-stream")};base64,{source.get("data", "")}'
        elif source.get('type') == 'url':
            url = source['url']
        elif kind == 'document' and source.get('type') == 'text':
            return {'type': 'input_text', 'text': source.get('data') or '(пустой документ)'}
        else:
            raise ValueError('Неподдерживаемый формат вложения')
        if kind == 'image':
            return {'type': 'input_image', 'image_url': url}
        if source.get('type') == 'url':
            return {'type': 'input_file', 'file_url': url}
        return {'type': 'input_file', 'filename': 'attachment.pdf', 'file_data': url}
    return None


def input_items(messages, namespaces=None):
    """Сохранить порядок calls/results и opaque output; чужие подписи не отправлять.
    namespaces — имя функции -> группа (namespaces_of): вызов из истории Claude получает свою группу."""
    namespaces = namespaces or {}
    items = []
    for message in messages:
        role = message['role']
        blocks = message.get('content') or []
        if isinstance(blocks, str):
            blocks = [{'type': 'text', 'text': blocks}]
        state = next((b for b in blocks if b.get('type') == 'provider_state'
                      and b.get('provider') == 'openai'), None)
        if role == 'assistant' and state is not None:
            if state.get('version') != 1:
                raise ValueError('Неизвестная версия истории OpenAI')
            items.extend(state['output'])
            continue
        pending = []

        def flush():
            if pending:
                items.append({'role': role, 'content': list(pending)})
                pending.clear()

        for block in blocks:
            kind = block.get('type')
            if kind == 'tool_use':
                flush()
                call = {'type': 'function_call', 'call_id': block['id'], 'name': block['name'],
                        'arguments': json.dumps(block['input'], ensure_ascii=False)}
                if block['name'] in namespaces:
                    call['namespace'] = namespaces[block['name']]
                items.append(call)
            elif kind == 'tool_result':
                flush()
                content = block.get('content') or []
                if isinstance(content, str):
                    content = [{'type': 'text', 'text': content}]
                output = [part for b in content if (part := _input_block(b)) is not None]
                if block.get('is_error'):
                    output.insert(0, {'type': 'input_text', 'text': 'Ошибка инструмента:'})
                items.append({'type': 'function_call_output', 'call_id': block['tool_use_id'],
                              'output': output or [{'type': 'input_text', 'text': '(пустой ответ)'}]})
            elif role == 'assistant' and kind == 'text':
                pending.append({'type': 'output_text', 'text': block.get('text', ''), 'annotations': []})
            elif role == 'user':
                part = _input_block(block)
                if part is not None:
                    pending.append(part)
        flush()
    # API позволяет отбросить префикс до последней compaction, сохранив сам opaque item.
    last = max((i for i, item in enumerate(items) if item.get('type') == 'compaction'), default=0)
    return items[last:]


def request_params(params, grouped=True):
    instructions = '\n\n'.join(b['text'] for b in params['system'])
    # Каталог/fingerprint остаются прежними, меняется только провайдерная инструкция.
    instructions = instructions.replace(
        'tool_search_tool_regex: шаблон — регулярное выражение Python, регистр не важен, ищет по\n'
        'имени, описанию и параметрам.',
        'tool_search: инструменты собраны в группы (namespace) по разделу и области имени — '
        'analytics_guests (гости: поиск, карточка с визитами), staff_schedule (график смен), '
        'stocks_orders (заказы); в начале видны только группы с названиями инструментов. '
        'Загрузи поиском нужную группу — её функции станут доступны.' if grouped else
        'tool_search: находи нужные функции по их назначению и схеме поиска, предоставленной API.')
    instructions = instructions.replace(
        'tool_search_tool_regex (регулярное выражение\n  Python, регистр не важен; имена начинаются с раздела — смотри ниже)',
        'tool_search (используй схему поиска, предоставленную API; имена начинаются с раздела)')
    instructions = instructions.replace(
        'Ищи по корням русских слов и по разделу: «выручк|продаж», «смен|график», «остат»,\n'
        '«заказ», «кег|кран», «зарплат|kpi», «^staff_.*shift». Не нашлось — попробуй другие корни\n'
        'или шире; найденные инструменты остаются доступны до конца разговора.',
        'Ищи по задаче и разделу: продажи, смены, остатки, заказы, кеги, зарплата. '
        'Не нашлось — уточни назначение инструмента; найденные функции доступны дальше в разговоре.')
    exported = tool_defs(params['tools'], grouped=grouped)
    result = {
        'model': params['model'], 'instructions': instructions,
        'input': input_items(params['messages'], namespaces_of(exported)),
        'tools': exported,
        'reasoning': {'effort': params['output_config']['effort']},
        'max_output_tokens': params['max_tokens'], 'store': False,
        'include': ['reasoning.encrypted_content'],
        'context_management': [{'type': 'compaction', 'compact_threshold': settings.OPENAI_COMPACT_AT_TOKENS}],
    }
    if params.get('tool_choice', {}).get('type') == 'none':
        result['tool_choice'] = 'none'
    if params.get('speed') == 'fast':
        result['service_tier'] = 'fast'
    return result


def normalize(response, definitions=()):
    raw = response.model_dump(mode='json', exclude_none=True) if hasattr(response, 'model_dump') else response
    if raw.get('status') not in ('completed', 'incomplete'):
        raise ResponseError('OpenAI не завершил ответ. Действия этого шага не выполнены.')
    output = list(raw.get('output') or [])
    searches = [item for item in output if item.get('type') == 'tool_search_call'
                and item.get('execution') == 'client']
    if searches:
        raise ResponseError('OpenAI запросил клиентский поиск вместо настроенного серверного.')
    content = [{'type': 'provider_state', 'provider': 'openai', 'version': 1, 'output': output}]
    if raw.get('model'):
        content[0]['model'] = raw['model']
    calls, refused, truncated = False, False, False
    seen_calls = set()
    for item in output:
        if item['type'] == 'message':
            for block in item.get('content', []):
                if block['type'] == 'output_text':
                    content.append({'type': 'text', 'text': block['text']})
                elif block['type'] == 'refusal':
                    refused = True
                    content.append({'type': 'text', 'text': block.get('refusal', '')})
        elif item['type'] == 'function_call':
            if not item.get('call_id') or item['call_id'] in seen_calls:
                raise ResponseError('OpenAI вернул повторный или пустой идентификатор вызова. Действия не выполнены.')
            seen_calls.add(item['call_id'])
            truncated = truncated or item.get('status') == 'incomplete'
            calls = True
            try:
                arguments = json.loads(item['arguments'])
            except (ValueError, TypeError):
                arguments = None     # tools.execute вернёт ошибку, не вызовет сайт
            content.append({'type': 'tool_use', 'id': item['call_id'], 'name': item['name'], 'input': arguments})
    stop = 'refusal' if refused else ('tool_use' if calls else 'end_turn')
    if not calls and not refused and (any(item.get('type') == 'tool_search_output' for item in output)
            or (not any(b['type'] == 'text' for b in content)
                and any(item.get('type') == 'compaction' for item in output))):
        stop = 'pause_turn'
    if truncated:
        stop = 'max_tokens'
    if raw.get('status') == 'incomplete':
        reason = (raw.get('incomplete_details') or {}).get('reason')
        stop = 'max_tokens' if reason == 'max_output_tokens' else 'refusal'
    usage = raw.get('usage') or {}
    details = usage.get('input_tokens_details') or {}
    cached = int(details.get('cached_tokens') or 0)
    written = int(details.get('cache_write_tokens') or 0)
    total_in = int(usage.get('input_tokens') or 0)
    if total_in < cached + written:
        raise ResponseError('OpenAI вернул некорректный учёт токенов.')
    # Общий движок хранит НЕпересекающиеся категории, Responses — суммарный input.
    stats = SimpleNamespace(input_tokens=total_in - cached - written,
                            output_tokens=int(usage.get('output_tokens') or 0),
                            cache_read_input_tokens=cached, cache_creation_input_tokens=written,
                            speed='fast' if raw.get('service_tier') in ('fast', 'priority') else 'standard')
    return SimpleNamespace(content=content, stop_reason=stop, model=raw.get('model'), usage=stats)


def create_message(client, build):
    from openai import APIConnectionError, APIStatusError
    from kultura_bot.engine import agent
    switched = False          # этот шаг уже повторён без групп
    while True:
        source = build()
        grouped = not groups_off()
        params = request_params(source, grouped=grouped)
        fast = params.get('service_tier') == 'fast'
        try:
            sdk = client.with_options(max_retries=0) if fast else client
            with sdk.responses.stream(**params) as stream:
                return normalize(stream.get_final_response(), source['tools'])
        except (APIConnectionError, APIStatusError) as exc:
            status = getattr(exc, 'status_code', 0)
            text = str(exc).lower()
            rejected_fast = status in (400, 403) and any(word in text for word in ('service_tier', 'fast', 'priority'))
            if fast and (isinstance(exc, APIConnectionError) or status == 429 or status >= 500 or rejected_fast):
                agent.pause_fast_mode(type(exc).__name__)
                continue
            if grouped and status == 400 and any(word in text for word in GROUPS_REJECTED_WORDS):
                groups_off(f'HTTP 400: {type(exc).__name__}')
                switched = True
                continue
            if switched and status == 400:
                # Без групп запрос отвергнут так же — дело было не в группах: вернуть их.
                _groups['off'] = ''
                log.warning('[BOT] без групп OpenAI тоже ответил 400 — группы снова включены')
            raise


def catalog_model(model):
    """Модель каталога для имени из ответа: точное совпадение или самое длинное начало с дефисом
    (снимок «gpt-6.3-astra-2026-05-18» — это gpt-6.3-astra). Нет в каталоге — None: цена
    неизвестна, нулём не считается."""
    model = str(model or '')
    if model in settings.OPENAI_MODELS:
        return model
    names = [name for name in settings.OPENAI_MODELS if model.startswith(name + '-')]
    return max(names, key=len) if names else None


def state_model(state):
    """Модель, выдавшая сохранённые output items. Блоки до 2026-12-15 без поля — GPT-6 Astra:
    другой модели OpenAI бот тогда не вызывал."""
    return catalog_model(state.get('model')) or 'gpt-6-astra'


def dialog_model(messages):
    """Модель OpenAI последнего ответа диалога (None — ответов OpenAI в нём нет)."""
    for message in reversed(messages or []):
        if message.get('role') != 'assistant' or not isinstance(message.get('content'), list):
            continue
        for block in message['content']:
            if isinstance(block, dict) and block.get('type') == 'provider_state' and block.get('provider') == 'openai':
                return state_model(block)
    return None


def cost_usd(usage, speed=None, model=None):
    """Цена шага по прайсу модели (settings.OPENAI_MODELS, $ за 1 млн токенов):

    стоимость = (обычный_вход × input + кэш_чтение × cached + кэш_запись × cache_write) × L_in
              + выход × output × L_out,   L_in = 2, L_out = 1.5, если весь вход > 272 000 токенов
              (OPENAI_LONG_*), иначе 1; быстрый режим (service_tier fast) — всё × 2.
    Пример GPT-6.2 Sol: 10 000 входа + 1 000 выхода = (10 000 × 2 + 1 000 × 10) / 1e6 = $0.03."""
    name = catalog_model(model or settings.OPENAI_MODEL)
    if name is None:
        raise ValueError(f'Нет цены модели {model} в settings.OPENAI_MODELS')
    price = settings.OPENAI_MODELS[name]
    normal = usage.get('input_tokens', 0)
    cached = usage.get('cache_read_input_tokens', 0)
    written = usage.get('cache_creation_input_tokens', 0)
    long = normal + cached + written > settings.OPENAI_LONG_CONTEXT_TOKENS
    cost = ((normal * price['input'] + cached * price['cached'] + written * price['cache_write'])
            * (settings.OPENAI_LONG_INPUT_X if long else 1))
    cost += usage.get('output_tokens', 0) * price['output'] * (settings.OPENAI_LONG_OUTPUT_X if long else 1)
    return round(cost * (settings.FAST_PRICE_MULTIPLIER if speed == 'fast' else 1) / 1_000_000, 6)
