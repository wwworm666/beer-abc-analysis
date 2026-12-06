import copy

import pytest

from kultura_bot.charts import recovered, reports
from kultura_bot.engine import report_text


TABLE = '| Бар | Выручка, ₽ |\n|---|---:|\n| Север | 1 200,50 |\n| Юг | 800 |'


def record(*tables, how=report_text.SAVED_DATA_NOTE):
    raw = {'title': 'Тестовый отчёт', 'summary': 'Итоги сравнения', 'how': how, 'source': 'данные сайта',
           'sections': [{'heading': f'Раздел {i}', 'text': text} for i, text in enumerate(tables, 1)]}
    return {'id': 'example', 'created_at': '2026-10-10T12:00:00+03:00', 'body': reports.normalize_report(raw)}


@pytest.mark.parametrize('marker', [report_text.AUTO_NOTE, report_text.SAVED_DATA_NOTE])
def test_archived_and_new_reports_gain_charts_only_when_read(marker):
    archived = record(TABLE + '\n| **Итого** | 2 000,50 |', how='Источник.\n\n' + marker)
    original = copy.deepcopy(archived)
    view = reports.view(archived)
    section = view['sections'][0]
    chart = section['chart']
    assert chart['kind'] == 'rating' and chart['unit'] == '₽' and chart['data_at'] is None
    assert [c['label'] for c in chart['categories']] == ['Север', 'Юг']
    assert chart['series'][0]['data'] == [1200.5, 800] and not chart['additive']
    assert 'Итого' in section['html'] and view['data_at'] is None
    assert reports.view(archived, shared=True)['sections'] == view['sections']
    assert archived == original and reports.cover_chart(archived['body']) is None
    assert reports.view(record(TABLE, how='Обычный отчёт'))['sections'][0]['chart'] is None


def test_comparisons_keep_units_periods_and_signed_values():
    before_after = '| Вид | Доля до | Доля после |\n|---|---:|---:|\n| A | 0 | 30,5% |\n| B | 100% | 69,5% |'
    controls = '| Вид | Бар Δ% | Контроль Δ% |\n|---|---:|---:|\n| A | +6% | −3% |\n| B | −2% | 1% |'
    mixed = '| Метрика | До | После |\n|---|---:|---:|\n| Выручка | 55 ₽ | 66 ₽ |\n| Чеки | 8 | 7 |'
    dates = '| Дата | Изменение, л |\n|---|---:|\n| 2026-01-03 | -2 |\n| 2026-01-01 | 3,5 |'
    record_ = record(before_after, controls, mixed, dates)
    record_['body']['data_at'] = '2026-01-05T13:00:00+03:00'
    share, control, kpi, days = [s['chart'] for s in reports.view(record_)['sections']]
    assert share['kind'] == 'periods' and share['unit'] == '%'
    assert [s['data'] for s in share['series']] == [[0, 100], [30.5, 69.5]]
    assert [(s['name'], s['role'], s['data']) for s in control['series']] == [
        ('Контроль Δ%', 'base', [-3, 1]), ('Бар Δ%', 'current', [6, -2])]
    assert [c['label'] for c in kpi['categories']] == ['Выручка']
    assert kpi['unit'] == '₽' and [s['data'] for s in kpi['series']] == [[55], [66]]
    assert days['kind'] == 'days' and days['series'][0]['data'] == [3.5, -2]
    assert days['data_at'] == record_['body']['data_at']


@pytest.mark.parametrize('table', [
    TABLE.replace('800', 'около 800'), TABLE.replace('800', '—'), TABLE.replace('800', '800 л'),
    TABLE.replace('800', '800–900'), TABLE.replace('Юг', 'Север'), TABLE.replace('₽', 'без единицы'),
    '```md\n' + TABLE + '\n```', 'Доступен один подтверждённый итог.',
])
def test_uncertain_or_unusable_data_still_show_the_original_text(table):
    section = reports.view(record(table))['sections'][0]
    assert section['chart'] is None and section['html']


def test_one_chart_failure_keeps_the_text_and_other_charts(monkeypatch):
    first, second = TABLE.replace('1 200,50', '300'), TABLE
    original = recovered._chart

    def fail_one(headers, rows, heading, source):
        if heading == 'Раздел 1':
            raise RuntimeError('simulated chart failure')
        return original(headers, rows, heading, source)

    monkeypatch.setattr(recovered, '_chart', fail_one)
    a, b = reports.view(record(first, second))['sections']
    assert '300' in a['html'] and a['chart'] is None and b['chart']


def test_existing_charts_and_report_limits_are_respected():
    archived = record(*[TABLE] * (reports.CHARTS_MAX + 2))
    existing = reports.view(record(TABLE))['sections'][0]['chart']
    archived['body']['sections'][-1]['chart'] = existing
    charts = [s['chart'] for s in reports.view(archived)['sections']]
    assert sum(bool(c) for c in charts) == reports.CHARTS_MAX
    assert charts[-1] == existing and charts[-2] is None
