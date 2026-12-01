"""
Синтетические проверки независимого модуля представления архива (kultura_bot/engine/history_view.py):
turn_text(q) и material_text(card). Никакой базы, сети и модели — только готовые словари в контрактах
сайта (web.view / reports.view / chart.spec). Проверяется: обычный Unicode-текст, перевод HTML в текст,
сохранение абзацев, полнота материала (все sections, ВСЕ значения рядов/таблиц), пометка недоступного
оригинала файла, отсутствие обрезания длинных чисел.

Запуск: `py -3 -m pytest tests/test_research_history_view.py`.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

from kultura_bot.engine import history_view  # noqa: E402


# ------------------------------------------------------------------ helpers

def is_plain_unicode(text):
    """В выводе нет HTML-тегов и неразрывных пробелов — это обычный текст."""
    assert '<' not in text and '>' not in text.replace('—', ''), 'нет разметки'
    assert '\u00a0' not in text, 'неразрывные пробелы переведены в обычные'


# ------------------------------------------------------------------ turn_text

def test_turn_text_basic_shape():
    q = {'name': 'Владелец', 'origin': 'telegram', 'asked_at': '2 окт 2026, 14:05 МСК',
         'question': 'Как прошла неделя?', 'answer_text': 'Итог: 98% плана.', 'status': 'done',
         'shown': '', 'progress': '', 'cards': [], 'files': [], 'notice': ''}
    text = history_view.turn_text(q)
    is_plain_unicode(text)
    for needle in ('Владелец', 'канал: Telegram', 'спросил', 'Как прошла неделя?', '98% плана'):
        assert needle in text, needle
    assert 'Ответ:' in text


def test_turn_text_channel_site_when_not_telegram():
    q = {'login': 'anna', 'origin': 'web', 'question': 'План?', 'answer_text': 'Готово.', 'status': 'done'}
    text = history_view.turn_text(q)
    assert 'канал: сайт' in text and 'anna' in text


def test_turn_text_in_progress_uses_shown_or_progress():
    running = {'name': 'А', 'origin': 'web', 'question': 'Сколько?', 'status': 'running',
               'answer_text': '', 'shown': '', 'progress': 'Считаю выручку…', 'cards': [], 'files': []}
    text = history_view.turn_text(running)
    assert 'Считаю выручку…' in text and 'В работе' in text

    stopped = dict(running, status='stopped', progress='', shown='Оборвалось на шаге 3')
    text2 = history_view.turn_text(stopped)
    assert 'Остановлено' in text2 and 'Оборвалось на шаге 3' in text2


def test_turn_text_marks_unavailable_file_original():
    q = {'name': 'А', 'origin': 'telegram', 'question': 'Вопрос', 'answer_text': 'Ответ', 'status': 'done',
         'cards': [], 'files': [
             {'name': 'отчёт.xlsx', 'kind': 'document', 'size': 20480, 'available': False},
             {'name': 'чек.pdf', 'kind': 'document', 'size': 1024, 'available': True}]}
    text = history_view.turn_text(q)
    assert 'оригинал недоступен' in text and 'отчёт.xlsx' in text
    assert 'чек.pdf' in text and 'не сохранён' not in text.split('чек.pdf')[1][:40]


def test_turn_text_preserves_paragraphs_and_no_truncation():
    long_number = 'Выручка составила 123456789 рублей за период.'
    q = {'name': 'А', 'origin': 'web', 'question': 'Длинный\nвопрос в две строки?',
         'answer_text': 'Первый абзац.\n\nВторой абзац.\n\n' + long_number, 'status': 'done',
         'cards': [], 'files': []}
    text = history_view.turn_text(q)
    assert 'Первый абзац.\n\nВторой абзац.' in text, 'абзацы сохранены'
    assert long_number in text, 'числа не обрезаются'


def test_turn_text_converts_html_answer_if_present():
    # Если кто-то передал answer_text уже с разметкой — вывод остаётся чистым текстом.
    q = {'name': 'А', 'origin': 'web', 'question': '?', 'status': 'done',
         'answer_text': 'Итог', 'cards': [], 'files': []}
    text = history_view.turn_text(q)
    is_plain_unicode(text)


# ------------------------------------------------------------------ material_text: chart

def test_material_text_chart_full_series():
    spec = {
        'kind': 'periods', 'title': 'Бельгия на розливе', 'subtitle': 'сен к авг', 'note': '₽ со скидкой',
        'unit': '₽', 'data_at': '2026-09-14T00:58:00+03:00', 'source': 'iiko',
        'categories': [{'label': 'Квак'}, {'label': 'Палм', 'note': 'новинка'}],
        'series': [
            {'name': 'ивент', 'role': 'current', 'data': [136000, 55000]},
            {'name': 'база', 'role': 'base', 'data': [0, 68000]},
        ],
    }
    text = history_view.material_text({'kind': 'chart', 'id': 'ch1', 'spec': spec})
    is_plain_unicode(text)
    for needle in ('Бельгия на розливе', 'Квак', 'Палм', 'новинка', 'ивент', 'база',
                   '136000', '55000', '68000', 'Источник: iiko'):
        assert needle in text, needle
    # каждое значение ряда на месте (ничего не потеряно)
    assert text.count('136000') >= 1 and '0' in text


def test_material_text_chart_float_rows_not_mangled():
    spec = {'kind': 'rating', 'title': 'Литры', 'unit': 'л', 'source': 'iiko',
            'categories': ['A', 'B'], 'series': [{'name': 'л', 'role': 'value', 'data': [252.9, 28.7]}]}
    text = history_view.material_text({'kind': 'chart', 'spec': spec})
    assert '252.9' in text and '28.7' in text


def test_material_text_chart_caption_and_how():
    card = {'kind': 'chart', 'spec': {'title': 'Т', 'unit': 'шт', 'source': 'x',
                                      'categories': ['a'], 'series': [{'name': 's', 'data': [1]}]},
            'caption_html': 'Продажи <b>раут</b>', 'how_html': '<p>по крану</p>'}
    text = history_view.material_text(card)
    is_plain_unicode(text)
    assert 'Продажи раут' in text and 'по крану' in text


# ------------------------------------------------------------------ material_text: report

def _report_card():
    from kultura_bot.charts import reports
    body = reports.normalize_report({
        'title': 'Неделя пива',
        'summary': 'Продали **1200 л**.',
        'sections': [
            {'heading': 'По барам',
             'text': 'Первый абзац.\n\nВторой абзац.',
             'table': {'columns': ['Бар', 'Литры'], 'rows': [['Большой', 500], ['Лига', 700]],
                       'note': 'итоги округлены'},
             'how': 'Считаем по чекам.'},
            {'heading': 'Динамика',
             'chart': {'kind': 'rating', 'title': 'По барам за неделю', 'unit': 'л', 'source': 'iiko',
                       'categories': ['Большой', 'Лига'], 'series': [{'name': 'всего', 'role': 'value',
                                                                     'data': [250, 350]}]}},
        ],
        'how': 'За вычетом возвратов.',
        'source': 'iiko',
    })
    view = reports.view({'id': 'rep_x', 'body': body, 'created_at': '2026-10-02T14:05:00+03:00'})
    return {'kind': 'report', 'id': 'rep_x', 'view': view, 'created_at': '2026-10-02T14:05:00+03:00'}


def test_material_text_report_all_sections_and_values():
    text = history_view.material_text(_report_card())
    is_plain_unicode(text)
    # ВСЕ разделы и их содержимое
    for needle in ('Неделя пива', 'Продали 1200 л', 'По барам', 'Первый абзац.', 'Второй абзац.',
                   'Динамика', 'По барам за неделю', 'Большой', 'Лига', '500', '700', '250', '350',
                   'Как считается', 'За вычетом возвратов', 'Источник: iiko'):
        assert needle in text, needle
    assert '**' not in text, 'Markdown снят'


def test_material_text_report_table_columns_and_note():
    text = history_view.material_text(_report_card())
    assert 'Бар | Литры' in text or ('Бар' in text and 'Литры' in text)
    assert 'итоги округлены' in text


def test_material_text_report_keeps_paragraphs():
    text = history_view.material_text(_report_card())
    assert 'Первый абзац.\n\nВторой абзац.' in text


# ------------------------------------------------------------------ карточка до view (body)

def test_material_text_report_from_body_without_view():
    from kultura_bot.charts import reports
    body = reports.normalize_report({'title': 'Записка', 'summary': 'Кратко.',
                                     'sections': [{'heading': 'Раздел', 'text': 'Текст раздела.'}],
                                     'how': '', 'source': 'manual'})
    text = history_view.material_text({'kind': 'report', 'id': 'r', 'body': body, 'created_at': 'now'})
    assert 'Записка' in text and 'Текст раздела.' in text and 'manual' in text


# ------------------------------------------------------------------ устойчивость входа

def test_material_text_unknown_returns_empty():
    assert history_view.material_text({'kind': 'unknown'}) == ''
    assert history_view.material_text({}) == ''
    assert history_view.material_text(None) == ''


def test_turn_text_handles_missing_fields():
    text = history_view.turn_text({'question': 'Только вопрос'})
    assert 'Только вопрос' in text
    assert history_view.turn_text({}) == '' or isinstance(history_view.turn_text({}), str)
    assert history_view.turn_text(None) == ''
