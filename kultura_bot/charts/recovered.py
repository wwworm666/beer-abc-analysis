"""Optional report charts from the numbers already printed in a recovery Markdown table."""
import logging
import re
from itertools import groupby

from kultura_bot.charts import spec
from kultura_bot.engine import report_text

log = logging.getLogger(__name__)

_UNIT = r'(?:тыс\.?\s+|млн\s+)?(?:₽|руб\.?)|п\.\s*п\.|%|шт\.?|порций|чеков|гостей|кг|мл|л'
_CELL = re.compile(r'([+−-]?(?:\d{1,3}(?:[ \u00a0\u202f]\d{3})+|\d+)(?:[.,]\d{1,3})?)\s*(' + _UNIT + r')?', re.I)
_HEADER_UNIT = re.compile(r'(?:^|[,(\[]\s*)(' + _UNIT + r')\s*[)\]]?$', re.I)
_TOTAL = re.compile(r'^(?:итого|всего)\b|^остальные\s+\d+\s+(?:дн|недел|месяц)|^[—–]\s', re.I)


def _table_lines(text):
    fence = ''
    for line in text.splitlines():
        line = line.strip()
        if line.startswith(('```', '~~~')):
            if not fence:
                fence = line[0]
            elif line[0] == fence:
                fence = ''
            yield ''
        else:
            yield line if not fence and line.startswith('|') and line.endswith('|') else ''


def _tables(text):
    for is_table, group in groupby(_table_lines(text), key=bool):
        if not is_table:
            continue
        rows = [[cell.strip().replace('**', '').replace(r'\|', '|')
                 for cell in re.split(r'(?<!\\)\|', line[1:-1])] for line in group]
        if (len(rows) >= 4 and len(rows[0]) >= 2 and
                all(len(row) == len(rows[0]) for row in rows) and
                all(re.fullmatch(r':?-{2,}:?', cell) for cell in rows[1])):
            yield rows[0], [row for row in rows[2:] if row[0] and not _TOTAL.match(row[0])]


def _unit(text):
    return re.sub(r'руб\.?$', '₽', ' '.join(text.lower().split())).replace('п. п.', 'п.п.')


def _measure(name, cells):
    """Keep the original scale. A bare zero can accompany values with explicit units."""
    header = _HEADER_UNIT.search(name)
    declared = _unit(header[1]) if header else ''
    values, units = [], set()
    for cell in cells:
        match = _CELL.fullmatch(cell)
        if not match:
            return None
        value = float(''.join(match[1].split()).replace('−', '-').replace(',', '.'))
        unit = _unit(match[2]) if match[2] else declared
        if unit or value:
            units.add(unit)
        values.append(value)
    if declared:
        units.add(declared)
    if len(units) == 1 and '' not in units:
        return units.pop(), values
    return None


def _periods(headers):
    """Return base and current columns only for explicitly labelled comparisons."""
    names = [name.upper().replace('∆', 'Δ') for name in headers[:2]]
    for base, current in [(0, 1), (1, 0)]:
        for before, after in [('ДО', 'ПОСЛЕ'), ('ПЛАН', 'ФАКТ')]:
            counterpart, count = re.subn(r'\b' + before + r'\b', after, names[base])
            if count and counterpart == names[current]:
                return base, current
        if names[base].startswith('КОНТРОЛЬ') and all(name.endswith('Δ%') for name in names):
            return base, current
    return None


def _chart(headers, rows, heading, source):
    if len(rows) < 2:
        return None
    labels = [row[0] for row in rows]
    fields = headers[1:]
    columns = list(zip(*(row[1:] for row in rows)))
    measures = [_measure(name, cells) for name, cells in zip(fields, columns)]
    pair = _periods(fields) if len(fields) >= 2 else None
    chart = {'title': heading, 'categories': labels, 'source': source, 'additive': False}
    if pair:
        base, current = pair
        baseline, observed = measures[base], measures[current]
        # A table of different KPIs down the page has no common unit on the vertical axis.
        # Compare its first named KPI across the two periods instead.
        if not (baseline and observed and baseline[0] == observed[0]) and fields[base].casefold() == 'до':
            first = _measure(labels[0], [columns[base][0], columns[current][0]])
            if first:
                unit, (before, after) = first
                baseline, observed = (unit, [before]), (unit, [after])
                chart['categories'] = labels[:1]
        if (baseline and observed and baseline[0] == observed[0] and
                len(chart['categories']) <= spec.CATEGORIES_MAX['periods']):
            return dict(chart, kind='periods', unit=baseline[0], subtitle=f'{fields[base]} / {fields[current]}',
                        series=[{'name': fields[base], 'role': 'base', 'data': baseline[1]},
                                {'name': fields[current], 'role': 'current', 'data': observed[1]}])
    # A descriptive column after the category (e.g. a second period or scope) is not an axis.
    if not _CELL.fullmatch(columns[0][0]):
        return None
    dated = all(re.fullmatch(r'\d{4}-\d{2}-\d{2}', label) for label in labels)
    for name, measure in zip(fields, measures):
        if measure and (dated or min(measure[1]) >= 0):
            values = measure[1]
            if dated:
                ordered = sorted(zip(labels, values))
                chart['categories'] = [label for label, _ in ordered]
                values = [value for _, value in ordered]
            return dict(chart, kind='days' if dated else 'rating', unit=measure[0], subtitle=name,
                        series=[{'name': name, 'role': 'value', 'data': values}])
    return None


def add_to_view(body, sections, limit):
    """Enrich rendered sections only. Saving, delivery and the archived evidence precede this step."""
    marker = (body.get('how') or '').rpartition('\n')[2]
    if marker not in (report_text.SAVED_DATA_NOTE, report_text.AUTO_NOTE):
        return
    remaining = limit - sum(bool(section['chart']) for section in sections)
    for raw, section in zip(body['sections'], sections):
        if remaining <= 0:
            break
        if section['chart']:
            continue
        try:
            for headers, rows in _tables(raw['text']):
                candidate = _chart(headers, rows, raw['heading'], body['source'])
                if candidate:
                    try:
                        chart = spec.normalize(dict(candidate, data_at=body.get('data_at')))
                    except spec.ChartSpecError:
                        continue
                    # The time the reader opened the archive is not the time the data were collected.
                    if not body.get('data_at'):
                        chart['data_at'] = None
                    section['chart'] = chart
                    remaining -= 1
                    break
        except Exception:
            # Visual enrichment must never take down the original report or the following sections.
            log.exception('Could not build an optional chart from a recovered report section')
