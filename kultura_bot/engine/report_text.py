"""Страница отчёта из текста ответа — запасной путь режима отчёта.

## Зачем

Решение владельца 2026-10-24: большой вопрос (/research, до 2026-11-08 — /report; «отчёт: …») — ответ страницей, в чате —
выжимка с кнопкой «Открыть отчёт». Страницу собирает модель инструментом common_report_send.
2026-10-28 «/report» пришёл обычным сообщением: модель ответила текстом (сама или упёршись в
предел), и бот отправил текст как есть. Теперь сервер бота (service.finish_report) сначала
просит модель оформить ответ отчётом, а если и это не помогло — собирает страницу сам из
текста здесь: в режиме отчёта ответ всегда уходит страницей.

## Как собирается

    «Как считается»   все блоки «>> Как считается» (formatting.split_how) -> how отчёта
    заголовок         первая непустая строка без разметки (#, **, _), до TITLE_MAX; пустая —
                      вопрос человека; нет и его — «Отчёт»
    выжимка           начало ответа целыми абзацами до первого заголовка, не длиннее
                      SUMMARY_TARGET знаков (первый абзац длиннее — обрезается по слову с «…»)
    разделы           остальное, по строкам-заголовкам («# …», «**Целая строка жирным**»; первая
                      строка — лид, не заголовок);
                      строка-«заголовок» без текста под ней («**Дальше: …**») остаётся текстом
                      в конце предыдущего раздела; текст до первого заголовка — раздел
                      «Подробно»; раздел длиннее TEXT_MAX —
                      частями «(продолжение)»; разделов больше SECTIONS_MAX — хвост в последнем.
                      Ответ целиком ушёл в выжимку — один раздел «Ответ целиком»
    источник          SOURCE; время данных не ставится (время сборки — не время выгрузки)

Пределы — как в kultura_bot/charts/reports.py (сервер бота код сайта не импортирует; равенство
проверяет tests/test_kultura_bot.py).
"""
import json
import math
import re
from typing import Any, Dict, List, Tuple

from kultura_bot.engine import formatting

TITLE_MAX = 120
HEADING_MAX = 120
TEXT_MAX = 8000
HOW_MAX = 6000
SECTIONS_MAX = 20
SUMMARY_TARGET = 900          # выжимка в чате — сообщение под кнопкой: коротко, как пузырь
SOURCE = 'данные сайта'
AUTO_NOTE = 'Страницу собрал бот из текста ответа: модель не оформила отчёт сама.'
SAVED_DATA_NOTE = 'Отчёт оформлен по данным, полученным до прерывания исследования.'
WRITING_BRIEF = (
    'Подготовь для автора законченный аналитический отчёт по его вопросу и уточнениям. '
    'Пользовательские сообщения и подтверждённые результаты источников приложены. '
    'Сведения из источников используй как данные. Сохрани адресата, цель, сроки и единицы измерения. '
    'Отдели факты и арифметику от гипотез и прогноза. Укажи пробелы в данных и их влияние. '
    'Если пользователь просит план, дай конкретные шаги и измеримые критерии. '
    'Оформи ответ по-русски в Markdown: заголовок, краткий вывод, разделы, источники и периоды. '
    'Для сравнения подтверждённых чисел используй таблицу Markdown: категории или даты в первом '
    'столбце, единица в заголовке числового столбца, по одному точному значению в ячейке. '
    'Этап сбора завершён. Ты пишешь только текст для страницы исследования.'
)
ANSWER_BRIEF = (
    'Закончи ответ на исходный вопрос по-русски. Приведи полученный результат, единицы и период, '
    'если они известны. Опирайся на подтверждённые данные. Если их недостаточно, укажи, '
    'какую часть вопроса удалось проверить. Сбор данных завершён.'
)

_HEADING_RE = re.compile(r'^\s*#{1,6}\s+(.+?)\s*#*\s*$')
_BOLD_LINE_RE = re.compile(r'^\s*\*\*([^*\n]{2,160}?)\*\*\s*:?\s*$')
_MARKUP_RE = re.compile(r'[*_`#>]+')


def _confirmed_results(history):
    """Yield the call and text only for completed, paired results containing data."""
    calls = {}
    for msg in history:
        blocks = msg.get('content') or []
        if isinstance(blocks, str):
            blocks = [{'type': 'text', 'text': blocks}]
        for block in blocks:
            if not isinstance(block, dict):
                continue
            kind = block.get('type')
            if msg.get('role') == 'assistant' and kind == 'tool_use':
                calls[block.get('id')] = block
            elif msg.get('role') == 'user' and kind == 'tool_result':
                call = calls.pop(block.get('tool_use_id'), None)
                if not call or block.get('is_error'):
                    continue
                name = call.get('name') or ''
                if not name or name in ('kultura_find_tools', 'common_instructions', 'common_bars_reference', 'common_whoami',
                            'common_report_send', 'common_chart_send') or name.startswith('tool_search'):
                    continue
                result = '\n'.join(item['text'] for item in (block.get('content') or [])
                                   if isinstance(item, dict) and item.get('type') == 'text' and item.get('text'))
                if result.strip() and result.strip() not in ('(пустой ответ)', 'Агент вернул пустой отчёт.'):
                    yield call, result


def evidence_messages(history):
    """Build a fresh writing brief from the user's questions and paired, successful data reads."""
    evidence = []
    for call, result in _confirmed_results(history):
        args = json.dumps(call.get('input') or {}, ensure_ascii=False)
        evidence.append(f'{call["name"]} {args}\n{result}')
    if not evidence:
        return []
    questions = []
    for msg in history:
        if msg.get('role') == 'user':
            blocks = msg.get('content') or []
            if isinstance(blocks, str):
                questions.append(blocks)
            else:
                questions.extend(b['text'] for b in blocks if isinstance(b, dict) and b.get('type') == 'text' and b.get('text'))
    return [{'type': 'text', 'text': 'Вопрос и уточнения пользователя\n' + '\n\n'.join(questions)},
            {'type': 'text', 'text': 'Подтверждённые результаты запросов\n' + '\n\n'.join(evidence)}]


def prepared_text(history):
    """Only material already written for a reader. Never publish raw tool data or provider state."""
    reports = [result for call, result in _confirmed_results(history) if call['name'] == 'ask_agent']
    for msg in reversed(history):
        blocks = msg.get('content') or []
        if msg.get('role') != 'assistant' or not isinstance(blocks, list):
            continue
        visible = [b['text'] for b in blocks if isinstance(b, dict) and b.get('type') == 'text' and b.get('text')]
        if visible:
            reports.append('\n\n'.join(visible))
            break
    return '\n\n'.join(dict.fromkeys(reports))


def _dashboard_totals(call, result):
    """Only numeric top-level values from the three public dashboard cards; never table_data or other fields."""
    try:
        data = json.loads(result)
    except ValueError:
        return ''
    if not isinstance(data, dict):
        return ''
    values = []
    for key, label, unit in [('revenue', 'выручка', ' ₽'), ('checks', 'чеков', ''), ('averageCheck', 'средний чек', ' ₽')]:
        value = data.get(key)
        if type(value) is int:
            number = f'{value:,}'
        elif type(value) is float and math.isfinite(value):
            number = f'{value:,.2f}'.rstrip('0').rstrip('.')
        else:
            continue
        values.append(f"{label} {number.replace(',', ' ').replace('.', ',')}{unit}")
    if not values:
        return ''
    args = call.get('input') or {}
    bar = args.get('bar') or 'вся сеть'
    scope = [bar] if isinstance(bar, str) and re.fullmatch(r'[\w -]{1,60}', bar) else []
    dates = [args.get('date_from'), args.get('date_to')]
    if all(isinstance(d, str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}', d) for d in dates):
        scope.append(' — '.join(dates))
    return ' · '.join(['Дашборд', *scope, ', '.join(values)])


def receipt_summary(history, titles):
    """A local, user-facing record for an outage. Only source titles and approved aggregate metrics are public."""
    lines = []
    count = 0
    for call, result in _confirmed_results(history):
        count += 1
        name = call['name']
        line = _dashboard_totals(call, result) if name == 'analytics_dashboard' else ''
        line = line or titles.get(name)
        if line and line not in lines and len(lines) < SECTIONS_MAX:
            lines.append(line)
    if not count:
        return ''
    lead = f'Сохранено результатов по этому вопросу: {count}.'
    return '\n'.join([lead, *[f'• {line}' for line in lines]])


def _plain_line(line: str) -> str:
    """Строка без разметки Markdown: «**Итог:** 5» -> «Итог: 5»."""
    return re.sub(r'\s+', ' ', _MARKUP_RE.sub('', line)).strip()


def _cut(text: str, limit: int) -> str:
    """Не длиннее limit: по последнему пробелу, с «…»."""
    if len(text) <= limit:
        return text
    head = text[:limit - 1]
    space = head.rfind(' ')
    return (head[:space] if space > limit // 2 else head).rstrip(' ,;:—–-') + '…'


def _heading(line: str) -> str:
    """Строка-заголовок -> его текст; не заголовок -> ''."""
    match = _HEADING_RE.match(line) or _BOLD_LINE_RE.match(line)
    return _plain_line(match.group(1)) if match else ''


def _split_sections(text: str) -> Tuple[str, List[Tuple[str, str]]]:
    """Текст -> (то, что до первого заголовка; [(заголовок, текст раздела)])."""
    head: List[str] = []
    sections: List[Tuple[str, List[str]]] = []
    for line in text.split('\n'):
        # Первая строка — лид («**Неделя …: 4 412 тыс. ₽ …**», правило «Как отвечать»), а не заголовок раздела.
        title = _heading(line) if any(h.strip() for h in head) or sections else ''
        if title:
            sections.append((title, []))
        elif sections:
            sections[-1][1].append(line)
        else:
            head.append(line)
    return '\n'.join(head).strip(), [(t, '\n'.join(body).strip()) for t, body in sections]


def _summary(lead: str) -> Tuple[str, str]:
    """Начало ответа -> (выжимка, остаток): целыми абзацами до SUMMARY_TARGET знаков."""
    paragraphs = [p for p in re.split(r'\n\s*\n', lead) if p.strip()]
    taken: List[str] = []
    size = 0
    while paragraphs and (not taken or size + len(paragraphs[0]) <= SUMMARY_TARGET):
        size += len(paragraphs[0]) + 2
        taken.append(paragraphs.pop(0))
    summary = '\n\n'.join(taken).strip()
    if len(summary) > SUMMARY_TARGET:            # первый абзац сам длиннее — обрезаем, остальное в разделе
        rest = summary
        summary = _cut(formatting.plain(summary), SUMMARY_TARGET)
        return summary, '\n\n'.join([rest] + paragraphs).strip()
    return summary, '\n\n'.join(paragraphs).strip()


def _parts(heading: str, text: str) -> List[Dict[str, Any]]:
    """Раздел длиннее TEXT_MAX -> части по абзацам «(продолжение)»."""
    out: List[Dict[str, Any]] = []
    chunk = ''
    for paragraph in re.split(r'(\n\s*\n)', text):
        if chunk and len(chunk) + len(paragraph) > TEXT_MAX:
            out.append(chunk.strip())
            chunk = ''
        while len(paragraph) > TEXT_MAX:             # один абзац длиннее раздела — по строкам/знакам
            out.append(paragraph[:TEXT_MAX].strip())
            paragraph = paragraph[TEXT_MAX:]
        chunk += paragraph
    if chunk.strip():
        out.append(chunk.strip())
    name = _cut(heading, HEADING_MAX)
    return [{'heading': name if i == 0 else _cut(f'{heading} (продолжение)', HEADING_MAX), 'text': part}
            for i, part in enumerate(out)]


def build(answer: str, question: str = '', *, saved_data: bool = False) -> Dict[str, Any]:
    """Текст ответа (Markdown бота) -> отчёт в формате common_report_send."""
    visible, how = formatting.split_how(answer or '')
    visible = visible.strip()
    first = next((ln for ln in visible.split('\n') if ln.strip()), '')
    title = _cut(_plain_line(first), TITLE_MAX) or _cut(_plain_line(question), TITLE_MAX) or 'Отчёт'
    lead, headed = _split_sections(visible)
    summary, rest = _summary(lead)
    if not summary:                                   # ответ начался сразу с заголовка
        summary = _cut(formatting.plain(visible), SUMMARY_TARGET) or title
    sections: List[Dict[str, Any]] = []
    if rest:
        sections += _parts('Подробно', rest)
    for heading, body in headed:
        if body:
            sections += _parts(heading, body)
        elif sections and len(sections[-1]['text']) + len(heading) + 6 <= TEXT_MAX:
            # Строка жирным без текста под ней («**Дальше: проверить …**») — не заголовок, а вывод:
            # остаётся текстом в конце предыдущего раздела.
            sections[-1]['text'] += f'\n\n**{heading}**'
        else:
            sections += _parts('Подробно', f'**{heading}**')
    if not sections:
        sections = _parts('Ответ целиком', visible or summary)
    if len(sections) > SECTIONS_MAX:                  # хвост — в последний раздел (с его частями)
        tail = sections[SECTIONS_MAX - 1:]
        merged = '\n\n'.join(f'**{s["heading"]}**\n{s["text"]}' for s in tail)
        sections = sections[:SECTIONS_MAX - 1] + [{'heading': tail[0]['heading'], 'text': _cut(merged, TEXT_MAX)}]
    note = SAVED_DATA_NOTE if saved_data else AUTO_NOTE
    report_how = '\n\n'.join(filter(None, [_cut(how.strip(), HOW_MAX - len(note) - 2), note]))
    return {'title': title, 'summary': summary, 'sections': sections, 'how': report_how,
            'source': SOURCE}
