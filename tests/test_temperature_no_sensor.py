"""
Бар без датчика температуры (решение 2026-12-12, открытие «Марата»).

За новым баром ещё не закреплён датчик Tuya. Это не «нет данных» и не тревога:
- core/tuya_temperature.venues_with_sensor — бары, за которыми есть устройство;
- /api/temperature/current (routes/temperature._ordered_bars) отдаёт такому бару
  error «датчика нет» и no_sensor=True, бару с датчиком без показаний — «нет данных»;
- ответ бота на /temp (core/open_check_telegram._live_temperature_text) пишет
  обычной строкой «<бар> — датчика нет», жирным — только проблемы.

Маппинг устройств подменяется через TUYA_DEVICE_MAP: датчик есть только у первого
бара таблицы, у остальных нет. В Tuya ничего не уходит.

Self-runnable: `py -3 tests/test_temperature_no_sensor.py` (совместимо с pytest).
"""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core import tuya_temperature as tuya  # noqa: E402
from core.open_check_bot import BAR_SHORT_NAMES  # noqa: E402
from core.open_check_telegram import _live_temperature_text  # noqa: E402
from core.venues_config import PHYSICAL_VENUES  # noqa: E402
from routes.temperature import _ordered_bars  # noqa: E402

FIRST, *OTHERS = list(PHYSICAL_VENUES)


def _only_first_has_sensor(monkeypatch):
    monkeypatch.setenv('TUYA_DEVICE_MAP', json.dumps({'dev-test-1': FIRST}))


def test_table_bars_without_devices_have_no_sensor(monkeypatch):
    monkeypatch.delenv('TUYA_DEVICE_MAP', raising=False)
    expected = {b['key'] for b in tuya.SITE_BARS if b['tuya_devices']}
    assert tuya.venues_with_sensor() == expected


def test_ordered_bars_marks_bar_without_sensor(monkeypatch):
    _only_first_has_sensor(monkeypatch)
    bars = {b['venue_key']: b for b in _ordered_bars({})}
    assert list(bars) == list(PHYSICAL_VENUES)
    assert bars[FIRST]['error'] == 'нет данных'
    assert bars[FIRST]['no_sensor'] is False
    for key in OTHERS:
        assert bars[key]['error'] == 'датчика нет'
        assert bars[key]['no_sensor'] is True
        assert bars[key]['temperature'] is None


def test_ordered_bars_keeps_real_readings(monkeypatch):
    _only_first_has_sensor(monkeypatch)
    reading = {'venue_key': FIRST, 'venue_name': 'x', 'temperature': 22.0, 'error': None}
    bars = {b['venue_key']: b for b in _ordered_bars({FIRST: reading})}
    assert bars[FIRST] is reading


def _bot_text(monkeypatch, data):
    _only_first_has_sensor(monkeypatch)
    monkeypatch.setattr(tuya, 'is_configured', lambda: True)
    monkeypatch.setattr(tuya, 'read_all', lambda: data)
    return _live_temperature_text()


def test_bot_reply_says_no_sensor_without_alarm(monkeypatch):
    text = _bot_text(monkeypatch, {FIRST: {'temperature': 22.4, 'humidity': 40, 'band': 'ok'}})
    lines = text.split('\n')
    first = BAR_SHORT_NAMES.get(FIRST, FIRST)
    assert f'{first} — 22.4 C, влажность 40%' in lines
    for key in OTHERS:
        short = BAR_SHORT_NAMES.get(key, key)
        assert f'{short} — датчика нет' in lines
        assert f'<b>{short} — датчика нет</b>' not in text
    assert 'Датчики не ответили' not in text


def test_bot_reply_flags_silent_sensor(monkeypatch):
    text = _bot_text(monkeypatch, {})
    first = BAR_SHORT_NAMES.get(FIRST, FIRST)
    assert f'<b>{first} — нет данных</b>' in text
    assert 'Датчики не ответили' in text


if __name__ == '__main__':
    import pytest
    sys.exit(pytest.main([__file__, '-q']))
