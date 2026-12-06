"""Ответ модели (Markdown) -> сообщения Telegram (HTML).

Модель пишет привычный Markdown; Telegram понимает свой HTML (parse_mode=HTML):
<b>, <i>, <code>, <pre>, <a href>. Что переводится:

    ```…```              -> <pre>…</pre>   (моноширинно, у Telegram там «копировать»)
    `код`                -> <code>код</code>
    **жирный**           -> <b>жирный</b>
    *курсив*             -> <i>курсив</i>  (только внутри строки; «* пункт» — это список)
    ==маркер==           -> <b>маркер</b>  (выделение; в богатом сообщении — маркером, engine/rich.py)
    [текст](https://…)   -> <a href="https://…">текст</a>
    # Заголовок          -> <b>Заголовок</b>
    - пункт / * пункт    -> • пункт
    строки таблицы | … | -> <pre>…</pre>   (если модель забыла про ```)
    > строка             -> <blockquote>…</blockquote>             (подряд идущие — одна цитата)
    >> строка            -> <blockquote expandable>…</blockquote>  (свёрнутая цитата)

Цитата — блок цифр («Подпись · значение · %») или текст гостя: в отличие от ```,
пропорциональный шрифт и перенос по словам, на телефоне ничего не съезжает. Внутри
цитаты — строчная разметка и пункты; цитаты не вкладываются (Telegram не разрешает).

Всё остальное экранируется (&, <, >): текст модели не может сломать разметку.

Кнопки следующего шага (2026-11-06): строка только из «[[Текст]]» — не текст, а кнопки
(split_buttons): у обычного сообщения — ряд под ним (button_markup), у богатого — внутри.
Нажатие — новый вопрос с текстом кнопки ответом на это сообщение (engine/service.py, ASK_PREFIX).

Пробелы внутри чисел и между числом и единицей становятся неразрывными (nbsp): перенос
строки не отрывает «426 ₽» от «1» и «₽» от «24 тыс.». Код и таблицы в <pre> не трогаются.

Длинный ответ режется на части не длиннее LIMIT символов по абзацам, блок кода не
разрывается посередине без нужды (а если он сам длиннее части — режется по строкам и
закрывается/открывается заново); длинный абзац или цитата — по строкам, каждая строка
сохраняет свой знак цитаты. Telegram отказал в разметке — то же сообщение уходит
простым текстом (plain).

## «Как считается» (split_how)

Решение владельца 2026-10-24: пояснение расчёта не занимает места в ответе. Модель пишет
его последним блоком свёрнутой цитаты, первая строка — «Как считается»:

    >> Как считается
    >> % плана = факт / план × 100; …

split_how вырезает этот блок; сервер бота сохраняет его запиской на сайте и ставит
ссылку (with_link — в конец последней строки) или кнопку. Сайт не ответил — блок остаётся
в ответе свёрнутой цитатой.
"""
import html
import logging
import re
from typing import List

LIMIT = 3500           # Telegram принимает 4096 символов текста; запас на теги и переводы строк
TELEGRAM_MAX = 4096    # предел Telegram на одно сообщение

# ```язык\n…``` — строка языка только если за ней перевод строки: «```ls -la```» — это код «ls -la».
_FENCE_RE = re.compile(r'```(?:[^\n`]*\n)?(.*?)```', re.S)
_INLINE_CODE_RE = re.compile(r'`([^`\n]+)`')
_BOLD_RE = re.compile(r'\*\*(?=\S)(.+?)(?<=\S)\*\*')
_ITALIC_RE = re.compile(r'(?<![\w*])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![\w*])')
_LINK_RE = re.compile(r'\[([^\]\n]+)\]\((https?://[^)\s]+)\)')
_HEADING_RE = re.compile(r'^#{1,6}\s+(.+?)\s*#*\s*$')
_BULLET_RE = re.compile(r'^(\s*)[-*]\s+')
_TABLE_LINE_RE = re.compile(r'^\s*\|.*\|\s*$')
_TABLE_RULE_RE = re.compile(r'^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$')
_QUOTE_RE = re.compile(r'^\s*(>>?)(?: |$)')             # «> текст» или «>> текст» (пробел после знака;
#                                                          отступ слева — тоже цитата: модель копирует его из примеров)
_TAG_RE = re.compile(r'<[^>]+>')
_MARK_RE = re.compile(r'==(?=\S)(.+?)(?<=\S)==')
# Кнопки: строка только из «[[…]]» (через пробел, «·», «|» или запятую).
_BUTTON_RE = re.compile(r'\[\[\s*([^\[\]\n]{1,80}?)\s*\]\]')
_BUTTON_LINE_RE = re.compile(r'^\s*(?:\[\[[^\[\]\n]{1,80}\]\][\s·|,]*)+$')
ASK_PREFIX = 'ask:'          # callback_data кнопки следующего шага: «ask:» + текст вопроса
MENU_PREFIX = 'go:'          # кнопка вопроса из меню раздела (/sales …): новый вопрос, не продолжение
BUTTONS_MAX = 3
BUTTON_TEXT_MAX = 28         # «ask:» + 28 кириллических букв — 60 байт: предел callback_data — 64
CALLBACK_DATA_MAX = 64
# Неразрывный пробел (решение владельца 2026-10-25, макет отчёта): «1 426», «24 тыс. ₽», «16,4 %».
# Внутри числа — перед группой ровно из трёх цифр; после числа — перед единицей (₽, %, тыс., млн,
# млрд, руб, л, шт, ч); после «тыс.», «млн», «млрд» — перед ₽, руб, л, шт. Те же правила —
# в static/tg_chart/charts.js (fmt.nb) для текстов карточки и страницы отчёта.
NBSP = '\u00a0'
_NB_GROUP_RE = re.compile(r'(\d) (?=\d{3}(?!\d))')
_NB_UNIT_RE = re.compile(r'(\d) (?=(?:тыс\.|млн|млрд|₽|руб|%|л(?![а-яё])|шт|ч(?![а-яё])))')
_NB_SCALE_RE = re.compile(r'(тыс\.|млн|млрд) (?=(?:₽|руб|л(?![а-яё])|шт))')
# В узкой ячейке знак «≈» и начало сравнения «(было 12%)» переносятся вместе с числом.
_TABLE_VALUE_SPACE_RE = re.compile(r'([≈~≤≥]|\(\w{1,8}) (?=[+−–-]?\d)')
_HOW_HEAD_RE = re.compile(r'^[\s#*_«"]*как\s+считается[\s*_»"]*(?:[:.—–-][\s*_»"]*)?', re.I)


def safe_url(url: str) -> bool:
    """Ссылка http(s), которую браузер откроет там же, где она «написана»: без «user:pass@» и без
    знаков " < > \\ (https://beerkultura.ru:x@evil.example открывает evil.example)."""
    from urllib.parse import urlsplit
    if any(ch in url for ch in '"<>\\'):
        return False
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        return False
    return parts.scheme in ('http', 'https') and bool(host) and '@' not in parts.netloc


def nbsp(text: str) -> str:
    """Пробелы внутри чисел и между числом и единицей -> неразрывные (вид и длина те же)."""
    if not text or ' ' not in text:
        return text
    text = _NB_GROUP_RE.sub('\\1' + NBSP, text)
    text = _NB_UNIT_RE.sub('\\1' + NBSP, text)
    return _NB_SCALE_RE.sub('\\1' + NBSP, text)


def _inline(text: str, *, table_cell: bool = False) -> str:
    """Экранировать и перевести разметку внутри строки (код — первым: внутри него не трогаем)."""
    parts = _INLINE_CODE_RE.split(text)
    out = []
    for i, part in enumerate(parts):
        if i % 2 == 1:
            out.append(f'<code>{html.escape(part, quote=False)}</code>')
            continue
        links = []

        def keep_link(match):
            links.append((match.group(1), match.group(2)))
            return f'\x00{len(links) - 1}\x00'

        piece = nbsp(_LINK_RE.sub(keep_link, part))
        if table_cell:
            piece = _TABLE_VALUE_SPACE_RE.sub(r'\1' + NBSP, piece)
        piece = html.escape(piece, quote=False)
        piece = _BOLD_RE.sub(r'<b>\1</b>', piece)
        piece = _MARK_RE.sub(r'<b>\1</b>', piece)
        piece = _ITALIC_RE.sub(r'<i>\1</i>', piece)

        def put_link(match):
            label, url = links[int(match.group(1))]
            if not safe_url(url):
                # Ссылку, которую браузер откроет не там, где она «написана» (user@host, кавычки),
                # не делаем: остаются подпись и адрес текстом.
                return f'{html.escape(label, quote=False)} ({html.escape(url, quote=False)})'
            return f'<a href="{html.escape(url, quote=True)}">{html.escape(nbsp(label), quote=False)}</a>'

        out.append(re.sub(r'\x00(\d+)\x00', put_link, piece))
    return ''.join(out)


def _line(line: str) -> str:
    """Одна строка текста -> HTML: заголовок, пункт или строчная разметка."""
    heading = _HEADING_RE.match(line)
    if heading:
        return f'<b>{_inline(heading.group(1))}</b>'
    bullet = _BULLET_RE.match(line)
    if bullet:
        return f'{bullet.group(1)}• {_inline(line[bullet.end():])}'
    return _inline(line)


def quote_kind(line: str) -> str:
    """'>>' — строка свёрнутой цитаты, '>' — цитаты, '' — не цитата."""
    match = _QUOTE_RE.match(line)
    return match.group(1) if match else ''


def _unquote(line: str) -> str:
    match = _QUOTE_RE.match(line)
    return line[match.end():] if match else line


def _text_block(text: str) -> str:
    """Текст вне блоков кода -> HTML: заголовки, списки, таблицы, цитаты, строчная разметка."""
    lines = text.split('\n')
    out: List[str] = []
    table: List[str] = []
    quote: List[str] = []
    quote_type = ''

    def flush_table():
        if table:
            rows = [r for r in table if not _TABLE_RULE_RE.match(r)]
            out.append('<pre>' + html.escape('\n'.join(rows), quote=False) + '</pre>')
            table.clear()

    def flush_quote():
        nonlocal quote_type
        if quote:
            opener = '<blockquote expandable>' if quote_type == '>>' else '<blockquote>'
            body = '\n'.join(_line(q) for q in quote).strip('\n')
            out.append(f'{opener}{body}</blockquote>')
            quote.clear()
        quote_type = ''

    for line in lines:
        kind = quote_kind(line)
        if kind:
            if kind != quote_type:
                flush_table()
                flush_quote()
                quote_type = kind
            quote.append(_unquote(line))
            continue
        flush_quote()
        if _TABLE_LINE_RE.match(line) or (table and _TABLE_RULE_RE.match(line)):
            table.append(line.strip())
            continue
        flush_table()
        out.append(_line(line))
    flush_table()
    flush_quote()
    return '\n'.join(out)


def to_html(markdown: str) -> str:
    """Markdown модели -> HTML Telegram."""
    out = []
    pos = 0
    for match in _FENCE_RE.finditer(markdown):
        out.append(_text_block(markdown[pos:match.start()]))
        code = match.group(1).rstrip('\n')
        out.append('<pre>' + html.escape(code, quote=False) + '</pre>')
        pos = match.end()
    out.append(_text_block(markdown[pos:]))
    return re.sub(r'\n{3,}', '\n\n', ''.join(out)).strip()


def _pipe_cells(line: str) -> List[str]:
    parts = re.split(r'(?<!\\)\|', line.strip())
    if len(parts) < 2:
        return []
    if parts[0] == '':
        parts = parts[1:]
    if parts and parts[-1] == '':
        parts = parts[:-1]
    return [cell.strip().replace(r'\|', '|') for cell in parts]


def _column_class(rule, values, first):
    if rule.startswith(':'):
        return ' class="center"' if rule.endswith(':') else ''
    if rule.endswith(':'):
        return ' class="num"'
    # A numerical column can also contain missing values or comments after a number.
    bare = (v.strip('*_=` ') for v in values)
    present = [v for v in bare if v not in ('', '—', '–', '-')]
    numeric = sum(bool(re.match(r'^[≈~<>≤≥]?\s*[+−–-]?\s*\d', v)) for v in present)
    return ' class="num"' if not first and numeric > len(present) / 2 else ''


def _page_table(header, rules, rows):
    columns = [[] for _ in header]
    for row in rows:
        for column, cell in zip(columns, row):
            column.append(cell)
    classes = [_column_class(rule, columns[i], i == 0) for i, rule in enumerate(rules)]
    head = ''.join(f'<th scope="col"{cls}>{_inline(label)}</th>' for label, cls in zip(header, classes))
    body = []
    for row in rows:
        cells = ''.join(f'<td{cls}>{_inline(cell, table_cell=True)}</td>' for cell, cls in zip(row, classes))
        missing = len(header) - len(row)
        if missing:
            cells += f'<td colspan="{missing}"></td>'
        body.append(f'<tr>{cells}</tr>')
    return ('<div class="rep-tbl rep-md-table"><div class="tbl-wrap" tabindex="0"><table>'
            f'<thead><tr>{head}</tr></thead><tbody>{"".join(body)}</tbody></table></div></div>')


def to_page_html(markdown: str) -> str:
    """Render pipe tables in place on the website. Telegram messages use to_html."""
    if '|' not in markdown:
        return to_html(markdown)
    lines = markdown.splitlines(keepends=True)
    parts = []
    start = pos = 0
    fence = ''

    def append_prose(end):
        prose = to_html(''.join(lines[start:end]))
        if prose:
            parts.append(f'<div>{prose}</div>')

    while pos + 1 < len(lines):
        line = lines[pos].strip()
        marker = re.match(r'^(`{3,}|~{3,})', line)
        if marker:
            if not fence:
                # Inline code surrounded by backticks ends on the same line.
                if marker[1] not in line[marker.end():]:
                    fence = marker[1]
            elif line.startswith(fence) and not line.strip(fence[0]):
                fence = ''
        if fence or marker or not _TABLE_RULE_RE.fullmatch(lines[pos + 1]):
            pos += 1
            continue
        header, rules = _pipe_cells(line), _pipe_cells(lines[pos + 1])
        if not header or len(rules) != len(header):
            pos += 1
            continue
        end = pos + 2
        rows = []
        while end < len(lines):
            cells = _pipe_cells(lines[end])
            if not cells or len(cells) > len(header):
                break
            rows.append(cells)
            end += 1
        append_prose(pos)
        try:
            parts.append(_page_table(header, rules, rows))
        except Exception:
            # Keep the original cells and continue rendering the report if one table fails.
            logging.getLogger(__name__).exception('Could not format a report table')
            original = ''.join(lines[pos:end]).rstrip()
            parts.append(f'<pre>{html.escape(original, quote=False)}</pre>')
        start = pos = end
    if not parts:
        return to_html(markdown)
    append_prose(len(lines))
    return ''.join(parts)


def plain(markdown: str) -> str:
    """Запасной вариант без разметки: снять ```, звёздочки и знаки цитат, оставить текст как есть."""
    text = re.sub(r'```(?:[^\n`]*\n)?', '', markdown)
    text = text.replace('**', '')
    text = _MARK_RE.sub(r'\1', text)
    text = _LINK_RE.sub(r'\1: \2', text)
    text = '\n'.join(_unquote(line) for line in text.split('\n'))
    return nbsp(text.strip())


def ask_data(text: str) -> str:
    """callback_data кнопки следующего шага: «ask:» + текст, не длиннее 64 байт (не разрывая букву)."""
    data = ASK_PREFIX + (text or '')
    while len(data.encode('utf-8')) > CALLBACK_DATA_MAX:
        data = data[:-1]
    return data


def menu_data(text: str) -> str:
    """callback_data кнопки меню раздела: «go:» + вопрос, не длиннее 64 байт."""
    data = MENU_PREFIX + (text or '')
    while len(data.encode('utf-8')) > CALLBACK_DATA_MAX:
        data = data[:-1]
    return data


def split_buttons(markdown: str):
    """Строки из «[[Текст]]» -> (ответ без них, тексты кнопок). Кнопок не больше BUTTONS_MAX, текст —
    до BUTTON_TEXT_MAX знаков (длиннее — по слову), повторы — один раз."""
    lines = (markdown or '').split('\n')
    keep, found = [], []
    for line in lines:
        if line.strip() and _BUTTON_LINE_RE.match(line):
            for raw in _BUTTON_RE.findall(line):
                label = ' '.join(raw.split())
                if len(label) > BUTTON_TEXT_MAX:
                    label = label[:BUTTON_TEXT_MAX].rsplit(' ', 1)[0] or label[:BUTTON_TEXT_MAX]
                if label and label not in found:
                    found.append(label)
            continue
        keep.append(line)
    if not found:
        return (markdown or ''), []
    text = re.sub(r'\n{3,}', '\n\n', '\n'.join(keep)).strip()
    return text, found[:BUTTONS_MAX]


def ask_buttons(texts) -> list:
    """Кнопки следующего шага: [{text, callback_data}] (общие у обычного и богатого сообщения)."""
    return [{'text': t, 'callback_data': ask_data(t)} for t in texts or []]


def button_markup(texts, markup=None):
    """Кнопки следующего шага рядом под обычным сообщением; markup — уже стоящие кнопки (они выше)."""
    rows = [list(row) for row in ((markup or {}).get('inline_keyboard') or [])]
    if texts:
        rows.append(ask_buttons(texts))
    return {'inline_keyboard': rows} if rows else None


def visible_len(text_html: str) -> int:
    """Длина HTML Telegram так, как её считает Telegram: после разбора сущностей (без тегов) и в
    единицах UTF-16 — символ вне BMP (эмодзи из текста гостя) считается за два."""
    text = html.unescape(_TAG_RE.sub('', text_html or ''))
    return len(text.encode('utf-16-le')) // 2


def split_how(markdown: str):
    """Вырезать из ответа блоки «Как считается» (свёрнутые цитаты «>> Как считается …»).

    Вернуть (ответ без блоков, их текст в Markdown без знаков цитаты и строк-заголовков; если
    блоков несколько — например, бот передал отчёты двух агентов, — тексты через пустую
    строку). Блоков нет — (ответ как есть, '')."""
    lines = (markdown or '').split('\n')
    blocks = []                                   # (начало, конец) подряд идущих строк «>>»
    start = None
    for i, line in enumerate(lines + ['']):
        if i < len(lines) and quote_kind(line) == '>>':
            if start is None:
                start = i
        elif start is not None:
            blocks.append((start, i))
            start = None
    bodies, cut = [], set()
    for begin, end in blocks:
        first = _unquote(lines[begin]).strip()
        head = _HOW_HEAD_RE.match(first)
        if not head:
            continue
        body = [_unquote(line) for line in lines[begin + 1:end]]
        rest = first[head.end():].strip()
        if rest:
            body.insert(0, rest)
        text = '\n'.join(body).strip()
        if text:
            bodies.append(text)
        cut.update(range(begin, end))
    if not cut:
        return (markdown or '').strip(), ''
    visible = '\n'.join(line for i, line in enumerate(lines) if i not in cut)
    return re.sub(r'\n{3,}', '\n\n', visible).strip(), '\n\n'.join(bodies)


def truncate_utf16(text: str, limit: int) -> str:
    """Обрезать до limit единиц UTF-16 (так считает Telegram), не разрывая символ."""
    if len(text.encode('utf-16-le')) // 2 <= limit:
        return text
    out, used = [], 0
    for ch in text:
        size = 2 if ord(ch) > 0xFFFF else 1
        if used + size > limit:
            break
        out.append(ch)
        used += size
    return ''.join(out)


def with_link(markdown: str, text: str, url: str) -> str:
    """Дописать ссылку [text](url) в конец последней строки ответа (ни строки места), а если
    ответ кончается кодом, таблицей или цитатой — отдельной строкой."""
    body = (markdown or '').rstrip()
    link = f'[{text}]({url})'
    if not body:
        return link
    last = body.split('\n')[-1]
    if body.endswith('```') or quote_kind(last) or _TABLE_LINE_RE.match(last) or _HEADING_RE.match(last):
        return f'{body}\n{link}'
    joiner = ' ' if last.rstrip('*_ ').endswith(('.', '!', '?', '…', ':')) else ' · '
    return f'{body}{joiner}{link}'


def _split_code(block: str, limit: int) -> List[str]:
    """Блок ``` длиннее части — по строкам, каждая часть снова в ```; строка длиннее части
    режется на куски (иначе часть вышла бы за предел Telegram и не ушла)."""
    match = re.match(r'(```(?:[^\n`]*\n)?)(.*?)(```)\s*$', block, re.S)
    opener, body = (match.group(1), match.group(2)) if match else ('```\n', block)
    if not opener.endswith('\n'):
        opener += '\n'
    width = max(1, limit - len(opener) - 4)
    lines: List[str] = []
    for line in body.rstrip('\n').split('\n'):
        lines += [line[i:i + width] for i in range(0, len(line), width)] or ['']
    chunks, current = [], ''
    for line in lines:
        candidate = current + line + '\n'
        if current and len(opener) + len(candidate) + 3 > limit:
            chunks.append(opener + current + '```')
            current = line + '\n'
        else:
            current = candidate
    if current:
        chunks.append(opener + current + '```')
    return chunks


def _split_lines(piece: str, limit: int) -> List[str]:
    """Абзац или цитата длиннее части — по строкам (строка цитаты сохраняет свой знак «>»);
    строка длиннее части — кусками."""
    chunks: List[str] = []
    current = ''
    for line in piece.split('\n'):
        prefix = '>> ' if quote_kind(line) == '>>' else '> ' if quote_kind(line) else ''
        step = limit - len(prefix)
        pieces = [line] if len(line) <= limit else \
            [line[:limit]] + [prefix + line[i:i + step] for i in range(limit, len(line), step)]
        for sub in pieces:
            candidate = f'{current}\n{sub}' if current else sub
            if len(candidate) <= limit:
                current = candidate
            else:
                if current:
                    chunks.append(current)
                current = sub
    if current:
        chunks.append(current)
    return chunks


def split(markdown: str, limit: int = LIMIT) -> List[str]:
    """Разрезать Markdown на части не длиннее limit: по абзацам, блоки кода целиком."""
    markdown = (markdown or '').strip()
    if len(markdown) <= limit:
        return [markdown] if markdown else []
    pieces: List[str] = []
    pos = 0
    for match in re.finditer(r'```.*?```', markdown, re.S):
        pieces += [p for p in re.split(r'\n{2,}', markdown[pos:match.start()]) if p.strip()]
        pieces.append(match.group(0))
        pos = match.end()
    pieces += [p for p in re.split(r'\n{2,}', markdown[pos:]) if p.strip()]

    parts: List[str] = []
    current = ''
    for piece in pieces:
        if len(piece) > limit:
            subpieces = _split_code(piece, limit) if piece.startswith('```') else _split_lines(piece, limit)
        else:
            subpieces = [piece]
        for sub in subpieces:
            candidate = f'{current}\n\n{sub}' if current else sub
            if len(candidate) <= limit:
                current = candidate
            else:
                if current:
                    parts.append(current)
                current = sub
    if current:
        parts.append(current)
    return parts
