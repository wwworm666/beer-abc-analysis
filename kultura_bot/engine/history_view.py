"""Текстовое представление архивной работы для Telegram (только этот модуль, без правок других).

Воркер истории берёт из канонической таблицы одну работу (вопрос сайта в виде `web.view`) и одну
карточку (график или отчёт) и отдаёт их человеку обычным Unicode-текстом: транспорт сам режет текст
на безопасные фрагменты. Поэтому здесь:

- нет модели, сети и обращения к базе — только разбор уже готовых словарей;
- HTML сайта (`*_html`, его делает `formatting.to_html`) переводится обратно в обычный текст;
- значения (числа рядов графика, ячейки таблиц, тексты разделов) не обрезаются.

Интерфейс:
    turn_text(q: dict) -> str        полный текст одного вопроса: имя, канал, вопрос, ответ,
                                     пометка недоступного оригинала файла;
    material_text(card: dict) -> str весь сохранённый материал карточки: chart.spec (категории и
                                     числовые ряды) либо report.view (summary, ВСЕ sections с
                                     текстами, таблицами, графиками, how, source).
"""
import html as _htmlmod
import re
from typing import Any, Dict, List, Optional

# ------------------------------------------------------------------ мелкие помощники

_NBSP = '\u00a0'


def _clean(value: Any) -> str:
    """Неразрывные пробелы сайта -> обычные, лишние пробелы в конце строк убраны."""
    return str(value if value is not None else '').replace(_NBSP, ' ')


def _join(parts: List[str]) -> str:
    """Непустые блоки через пустую строку (абзацы сохраняются)."""
    out = [part.strip('\n') for part in parts if str(part or '').strip()]
    return '\n\n'.join(out)


def _fmt_number(value: Any) -> str:
    """Число ряда/ячейки как человек: целое без «.0», дробное с точкой."""
    if value is None:
        return ''
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else repr(value)
    return _clean(value)


# ------------------------------------------------------------------ HTML -> обычный текст

_TAG_RE = re.compile(r'<[^>]+>')
_BLOCK_CLOSE_RE = re.compile(r'</(p|div|h[1-6]|li|ul|ol|blockquote|pre|table|tr)>', re.I)
_NEWLINE_TAGS = re.compile(r'<br\s*/?>', re.I)


def html_to_text(value: Any) -> str:
    """HTML страницы -> обычный Unicode-текст.

    Разметка сайта строится `formatting.to_html` и знает только свои теги: <b>, <i>, <code>, <a>,
    <blockquote>, <pre> (в нём — Markdown-таблицы), заголовки и списки. Текст внутри сохраняется,
    абзацы разделяются пустой строкой, ссылки остаются «подпись (адрес)».
    """
    text = _clean(value)
    if not text.strip():
        return ''
    # Таблица, завёрнутая в <pre>: строки как есть (это Markdown-исходник), без экранирования.
    def keep_pre(match):
        return '\n' + match.group(1).strip('\n') + '\n'

    text = re.sub(r'<pre>(.*?)</pre>', keep_pre, text, flags=re.S | re.I)
    # Ссылки: подпись + адрес текстом.
    text = re.sub(r'<a[^>]*href="([^"]*)"[^>]*>(.*?)</a>',
                  lambda m: _plain_inline(m.group(2)) + ' (' + _htmlmod.unescape(m.group(1)) + ')',
                  text, flags=re.S | re.I)
    text = _NEWLINE_TAGS.sub('\n', text)
    # Блочные границы -> переводы строк; остальное — просто снять теги.
    text = re.sub(r'</?(ul|ol)[^>]*>', '\n', text, flags=re.I)
    text = re.sub(r'<li[^>]*>', '• ', text, flags=re.I)
    text = re.sub(r'<(h[1-6]|p|div|blockquote|tr|th|td)[^>]*>', '\n', text, flags=re.I)
    text = _BLOCK_CLOSE_RE.sub('\n', text)
    text = _TAG_RE.sub('', text)          # <b>, <i>, <code> и прочее — только снимаем
    text = _htmlmod.unescape(text)
    text = re.sub(r'[ \t]+\n', '\n', text)
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()


def _plain_inline(value: Any) -> str:
    return _htmlmod.unescape(_TAG_RE.sub('', _clean(value))).strip()


# ------------------------------------------------------------------ card -> материал

def _chart_spec_text(spec: Dict[str, Any]) -> str:
    """Весь сохранённый график: шапка, единицы, категории и каждый числовой ряд целиком."""
    if not isinstance(spec, dict):
        return ''
    blocks: List[str] = []
    title = _clean(spec.get('title')).strip()
    head = ['График' + (': ' + title if title else '')]
    for key in ('subtitle', 'note'):
        line = _clean(spec.get(key)).strip()
        if line:
            head.append(line)
    unit = _clean(spec.get('unit')).strip()
    if unit:
        head.append('Единица: ' + unit)
    data_at = _clean(spec.get('data_at')).strip()
    if data_at:
        head.append('Данные на: ' + data_at)
    source = _clean(spec.get('source')).strip()
    if source:
        head.append('Источник: ' + source)
    blocks.append('\n'.join(head))

    categories = spec.get('categories') if isinstance(spec.get('categories'), list) else []
    labels = []
    for cat in categories:
        if isinstance(cat, dict):
            label = _clean(cat.get('label')).strip()
            note = _clean(cat.get('note')).strip()
            labels.append(label + (' — ' + note if note else ''))
        else:
            labels.append(_clean(cat).strip())
    series = spec.get('series') if isinstance(spec.get('series'), list) else []
    numeric = []
    for s in series:
        if not isinstance(s, dict):
            continue
        name = _clean(s.get('name')).strip() or 'ряд'
        values = s.get('data') if isinstance(s.get('data'), list) else []
        numeric.append((name, [_fmt_number(v) for v in values]))

    if labels or numeric:
        width = max([len(x) for x in labels] + [len(name) for name, _ in numeric] + [0]) + 1
        rows: List[str] = []
        if labels:
            rows.append('Категории:')
            rows.extend('  ' + label for label in labels)
        for name, values in numeric:
            rows.append(name + ':')
            pairs = []
            for index, value in enumerate(values):
                category = labels[index] if index < len(labels) else '#' + str(index + 1)
                pairs.append('  ' + category.ljust(width) + value)
            rows.extend(pairs if pairs else ['  (нет значений)'])
        blocks.append('\n'.join(rows))
    return _join(blocks)


def _report_view_text(view: Dict[str, Any]) -> str:
    """Весь отчёт по нормализованному контракту reports.view: summary, ВСЕ sections (тексты, таблицы,
    графики, как считается), итоговое how и source."""
    if not isinstance(view, dict):
        return ''
    blocks: List[str] = []
    title = _clean(view.get('title')).strip()
    head = ['Отчёт' + (': ' + title if title else '')]
    data_at = _clean(view.get('data_at')).strip()
    created = _clean(view.get('created_at')).strip()
    if data_at:
        head.append('Данные на: ' + data_at)
    if created:
        head.append('Собран: ' + created)
    blocks.append('\n'.join(head))

    summary = html_to_text(view.get('summary_html'))
    if summary:
        blocks.append('Выжимка:\n' + summary)

    for n, section in enumerate(view.get('sections') or [], 1):
        if not isinstance(section, dict):
            continue
        piece: List[str] = []
        heading = _clean(section.get('heading')).strip()
        piece.append('Раздел %d%s' % (n, '. ' + heading if heading else ''))
        body = html_to_text(section.get('html'))
        if body:
            piece.append(body)
        table = section.get('table')
        if isinstance(table, dict):
            piece.append(_table_text(table))
        chart = section.get('chart')
        if isinstance(chart, dict):
            piece.append(_chart_spec_text(chart))
        how = html_to_text(section.get('how_html'))
        if how:
            piece.append('Как считается (раздел):\n' + how)
        blocks.append('\n'.join(piece))

    how_all = html_to_text(view.get('how_html'))
    if how_all:
        blocks.append('Как считается (весь отчёт):\n' + how_all)
    source = _clean(view.get('source')).strip()
    if source:
        blocks.append('Источник: ' + source)
    return _join(blocks)


def _table_text(table: Dict[str, Any]) -> str:
    """Таблица раздела: колонки и все строки ячеек (числа и текст без обрезания)."""
    columns = table.get('columns') if isinstance(table.get('columns'), list) else []
    labels = []
    for col in columns:
        if isinstance(col, dict):
            labels.append(_clean(col.get('label')).strip())
        else:
            labels.append(_clean(col).strip())
    lines = []
    if labels:
        lines.append('Таблица: ' + ' | '.join(labels))
    for row in table.get('rows') or []:
        cells = row if isinstance(row, list) else [row]
        lines.append(' | '.join(_fmt_number(cell) for cell in cells))
    note = _clean(table.get('note')).strip()
    if note:
        lines.append(note)
    return '\n'.join(lines)


def material_text(card: Dict[str, Any]) -> str:
    """Весь сохранённый материал карточки (график или отчёт) обычным текстом.

    Принимает карточку как её отдаёт страница: {'kind': 'chart', 'spec': {...}} или
    {'kind': 'report', 'view': {...}} (контракт reports.view). Неизвестная карточка -> ''.
    """
    if not isinstance(card, dict):
        return ''
    kind = _clean(card.get('kind')).strip().lower()
    if kind == 'chart':
        spec = card.get('spec')
        caption = html_to_text(card.get('caption_html') or card.get('caption'))
        how = html_to_text(card.get('how_html'))
        body = _chart_spec_text(spec) if isinstance(spec, dict) else ''
        tail = [part for part in (body, ('Подпись: ' + caption) if caption else '',
                                  ('Как считается:\n' + how) if how else '') if part]
        return '\n\n'.join(tail)
    if kind == 'report':
        view = card.get('view')
        if isinstance(view, dict):
            return _report_view_text(view)
        body = card.get('body')          # карточка до view: собрать контракт самим
        if isinstance(body, dict):
            from kultura_bot.charts import reports
            record = {'id': card.get('id') or '', 'body': body, 'created_at': card.get('created_at') or ''}
            return _report_view_text(reports.view(record))
    return ''


# ------------------------------------------------------------------ question -> текст

def _file_lines(files: Optional[List[Any]]) -> List[str]:
    lines = []
    for item in files or []:
        if not isinstance(item, dict):
            continue
        name = _clean(item.get('name')).strip() or 'вложение'
        kind = _clean(item.get('kind')).strip()
        size = _fmt_number(item.get('size'))
        tag = ' '.join(part for part in (kind, (size + ' байт' if size else '')) if part)
        if item.get('available'):
            lines.append('Файл: ' + name + ((' (' + tag + ')') if tag else ''))
        else:
            lines.append('Файл: ' + name + ((' (' + tag + ')') if tag else '') +
                         ' — оригинал недоступен (не сохранён).')
    return lines


def turn_text(q: Dict[str, Any]) -> str:
    """Полный текст одной архивной работы: кто и где спросил, сам вопрос и что получилось.

    Ответ берётся как он есть у страницы: готовый answer_text, а пока работа идёт — shown/progress.
    Недоступные оригиналы файлов помечаются отдельной строкой. Ничего не обрезается.
    """
    if not isinstance(q, dict):
        return ''
    blocks: List[str] = []

    who = _clean(q.get('name')).strip() or _clean(q.get('login')).strip()
    origin = _clean(q.get('origin')).strip() or 'web'
    channel = 'Telegram' if origin == 'telegram' else 'сайт'
    header = []
    if who:
        header.append(who)
    header.append('канал: ' + channel)
    asked = _clean(q.get('asked_at')).strip()
    if asked:
        header.append('спросил(а): ' + asked)
    blocks.append('\n'.join(header))

    question = _clean(q.get('question')).strip()
    if question:
        blocks.append('Вопрос:\n' + question)

    status = _clean(q.get('status')).strip()
    answer = _clean(q.get('answer_text')).strip()
    shown = _clean(q.get('shown')).strip()
    progress = _clean(q.get('progress')).strip()
    body = answer or shown or progress
    if status and status not in ('done',) and not answer:
        label = {'stopped': 'Остановлено', 'error': 'Ошибка', 'budget': 'Лимит бюджета',
                 'taken': 'Принято', 'running': 'В работе'}.get(status, status)
        blocks.append(('Ответ (' + label + '):\n' + body) if body else ('Статус: ' + label))
    elif body:
        blocks.append('Ответ:\n' + body)

    materials = []
    for card in q.get('cards') or []:
        text = material_text(card)
        if text:
            materials.append(text)
    if materials:
        blocks.append('\n\n'.join(materials))

    notice = _clean(q.get('notice')).strip()
    if notice:
        blocks.append('Пометка: ' + notice)

    files = _file_lines(q.get('files'))
    if files:
        blocks.append('\n'.join(files))
    return _join(blocks)
