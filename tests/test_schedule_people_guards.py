# -*- coding: utf-8 -*-
"""
График сотрудников: защита людей и истории (2026-12-16, разбор страницы /schedule).

1. Две смены одного слота (две дневные или две вечерние) одному человеку в один день —
   POST и PUT смены отвечают 409. Раньше сервер принимал вторую смену, сетка рисовала
   одну, а «Покрытие точек» считало вторую точку закрытой. День + вечер — можно.
2. Сняли галочку «Активен» — ответ называет, сколько смен у человека впереди и когда
   ближайшая (строка остаётся в сетке в месяцах с его сменами).
3. Переименование в iiko переносится на заявки на выходной и пожелания (по employee_id),
   новые заявки и пожелания получают employee_id из реестра.
4. Журнал пишет московское время со смещением; старые записи без смещения (UTC в
   прод-контейнере) читаются как московские.

Данные — временная shifts.db; пользователь подменён. Запуск:
py -3 -m pytest -q tests/test_schedule_people_guards.py
"""

import sqlite3

import pytest
from flask import Flask

from core.shifts_manager import ShiftsManager, audit_ts_msk

DAY, EVENING = 1, 2          # роли чистой базы: «бармен», «второй бармен»
VARSH, VO, LIG = 1, 2, 4     # точки чистой базы


@pytest.fixture
def mgr(tmp_path):
    m = ShiftsManager(db_path=str(tmp_path / 'shifts.db'))
    m.sync_employees([('guid-ivan', 'Иван Петров'), ('guid-olga', 'Ольга Смирнова')])
    return m


@pytest.fixture
def client(mgr, monkeypatch):
    import core.auth_guard as guard
    import routes.schedule as sched

    monkeypatch.setattr(sched, 'shifts_mgr', mgr)
    user = {'login': 'owner', 'display_name': 'Владелец', 'is_admin': True}
    monkeypatch.setattr(guard, '_load_user', lambda: user)
    monkeypatch.setattr(sched, 'current_user', lambda: user)
    monkeypatch.setattr(sched, '_today_iso', lambda: '2026-12-16')

    app = Flask(__name__)
    app.config['SECRET_KEY'] = 'test'
    app.register_blueprint(sched.schedule_bp)
    return app.test_client()


def _post(client, **over):
    body = {'date': '2026-12-24', 'employee_name': 'Иван Петров', 'employee_id': 'guid-ivan',
            'location_id': VARSH, 'role_id': DAY}
    body.update(over)
    return client.post('/api/schedule/shift', json=body)


# ---------------------------------------------------------------- 1. две смены одного слота

def test_second_day_shift_same_day_is_409(client, mgr):
    first = _post(client)
    assert first.status_code == 200
    second = _post(client, location_id=LIG)
    assert second.status_code == 409
    body = second.get_json()
    assert 'Иван Петров уже в графике 24.12: дневная смена, Варш' in body['error']
    assert body['clash_shift_id'] == first.get_json()['id']
    assert len(mgr.get_shifts_for_month(2026, 12)) == 1, 'вторая смена не создана'


def test_day_and_evening_same_day_allowed(client, mgr):
    assert _post(client).status_code == 200
    assert _post(client, location_id=VO, role_id=EVENING, start_time='18:00').status_code == 200
    # вечер по времени старта (роль дневная, но с 18:00) — тоже вечерний слот
    third = _post(client, location_id=LIG, start_time='19:00')
    assert third.status_code == 409
    assert 'вечерняя смена, ВО' in third.get_json()['error']


def test_other_person_or_other_day_not_a_clash(client):
    assert _post(client).status_code == 200
    assert _post(client, employee_name='Ольга Смирнова', employee_id='guid-olga').status_code == 200
    assert _post(client, date='2026-12-25').status_code == 200


def test_legacy_shift_without_id_matched_by_name(client, mgr):
    mgr.create_shift('2026-12-24', 'Иван Петров', VARSH, DAY)   # старая смена без employee_id
    assert _post(client, location_id=LIG).status_code == 409


def test_update_into_occupied_slot_is_409_and_shift_unchanged(client, mgr):
    day_id = _post(client).get_json()['id']
    eve_id = _post(client, location_id=VO, role_id=EVENING, start_time='18:00').get_json()['id']
    # вечернюю переделать в дневную — в этот день дневная уже есть
    res = client.put(f'/api/schedule/shift/{eve_id}', json={'role_id': DAY, 'start_time': ''})
    assert res.status_code == 409
    assert res.get_json()['clash_shift_id'] == day_id
    assert mgr.get_shift(eve_id)['role_id'] == EVENING
    # перенос дневной на другой день, где у него уже дневная, — тоже 409
    other = _post(client, date='2026-12-25').get_json()['id']
    res = client.put(f'/api/schedule/shift/{other}', json={'date': '2026-12-24'})
    assert res.status_code == 409
    assert mgr.get_shift(other)['date'] == '2026-12-25'


def test_update_without_slot_change_passes(client, mgr):
    day_id = _post(client).get_json()['id']
    _post(client, location_id=VO, role_id=EVENING, start_time='18:00')
    # перекраска кистью: та же смена, другая точка — не конфликт сама с собой
    assert client.put(f'/api/schedule/shift/{day_id}', json={'location_id': LIG}).status_code == 200
    assert client.put(f'/api/schedule/shift/{day_id}', json={'notes': 'ключи у Ольги'}).status_code == 200
    assert mgr.get_shift(day_id)['location_id'] == LIG


# ---------------------------------------------------------------- 2. снят с графика

def test_hiding_reports_upcoming_shifts(client, mgr):
    mgr.create_shift('2026-12-10', 'Иван Петров', VARSH, DAY, employee_id='guid-ivan')   # прошла
    mgr.create_shift('2026-12-16', 'Иван Петров', VARSH, DAY, employee_id='guid-ivan')   # сегодня
    mgr.create_shift('2027-01-05', 'Иван Петров', LIG, DAY, employee_id='guid-ivan')
    res = client.put('/api/schedule/employee/guid-ivan', json={'active': False})
    assert res.status_code == 200
    body = res.get_json()
    assert body['ok'] is True
    assert body['upcoming_shifts'] == 2, 'с сегодняшнего рабочего дня включительно'
    assert body['next_shift_date'] == '2026-12-16'
    # смены не удаляются
    assert len(mgr.get_shifts_for_month(2026, 12)) == 2


def test_showing_or_hiding_without_shifts(client):
    body = client.put('/api/schedule/employee/guid-olga', json={'active': 0}).get_json()
    assert body['upcoming_shifts'] == 0 and body['next_shift_date'] is None
    assert 'upcoming_shifts' not in client.put(
        '/api/schedule/employee/guid-olga', json={'active': True}).get_json()


# ---------------------------------------------------------------- 3. переименование

def _dayoff_rows(mgr):
    with sqlite3.connect(mgr.db_path) as conn:
        return conn.execute('SELECT employee_name, employee_id FROM day_off_requests '
                            'ORDER BY id').fetchall()


def _wish_rows(mgr):
    with sqlite3.connect(mgr.db_path) as conn:
        return conn.execute('SELECT employee_name, employee_id, text FROM wishes '
                            'ORDER BY employee_name').fetchall()


def test_new_dayoff_and_wish_get_employee_id(mgr):
    mgr.create_day_off_request('Иван Петров', '2026-12-20', '2026-12-20')
    mgr.save_wish('Иван Петров', 'без понедельников')
    mgr.create_day_off_request('Кто-то Новый', '2026-12-21', '2026-12-21')
    assert _dayoff_rows(mgr) == [('Иван Петров', 'guid-ivan'), ('Кто-то Новый', None)]
    assert _wish_rows(mgr) == [('Иван Петров', 'guid-ivan', 'без понедельников')]
    # правка текста не стирает id
    mgr.save_wish('Иван Петров', 'только вечера')
    assert _wish_rows(mgr) == [('Иван Петров', 'guid-ivan', 'только вечера')]


def test_rename_in_iiko_moves_dayoffs_and_wishes(mgr):
    mgr.create_day_off_request('Иван Петров', '2026-12-20', '2026-12-21')
    mgr.save_wish('Иван Петров', 'без понедельников')
    report = mgr.sync_employees([('guid-ivan', 'Иван Петров-Сидоров'),
                                 ('guid-olga', 'Ольга Смирнова')])
    assert _dayoff_rows(mgr) == [('Иван Петров-Сидоров', 'guid-ivan')]
    assert _wish_rows(mgr) == [('Иван Петров-Сидоров', 'guid-ivan', 'без понедельников')]
    assert report['dayoff_wish_names_refreshed'] == 2
    # повторный синк ничего не меняет
    assert mgr.sync_employees([('guid-ivan', 'Иван Петров-Сидоров'),
                               ('guid-olga', 'Ольга Смирнова')])['dayoff_wish_names_refreshed'] == 0


def test_rename_reaches_old_rows_without_id(mgr):
    # строки до 2026-12-16 — без employee_id: id им даёт реестр, где имя ещё старое
    with sqlite3.connect(mgr.db_path) as conn:
        conn.execute("INSERT INTO day_off_requests (employee_name, date_from, date_to) "
                     "VALUES ('Ольга Смирнова', '2026-12-22', '2026-12-22')")
        conn.execute("INSERT INTO wishes (employee_name, text) VALUES ('Ольга Смирнова', 'утро')")
    mgr.sync_employees([('guid-ivan', 'Иван Петров'), ('guid-olga', 'Ольга Кузнецова')])
    assert _dayoff_rows(mgr) == [('Ольга Кузнецова', 'guid-olga')]
    assert _wish_rows(mgr) == [('Ольга Кузнецова', 'guid-olga', 'утро')]


def test_rename_wish_clash_does_not_break_sync(mgr):
    mgr.save_wish('Иван Петров', 'старое')
    with sqlite3.connect(mgr.db_path) as conn:   # под новым именем пожелание уже есть
        conn.execute("INSERT INTO wishes (employee_name, text) VALUES ('Иван Сидоров', 'новое')")
    report = mgr.sync_employees([('guid-ivan', 'Иван Сидоров'), ('guid-olga', 'Ольга Смирнова')])
    assert report['names_refreshed'] == 0
    names = [r[0] for r in _wish_rows(mgr)]
    assert 'Иван Сидоров' in names, 'синхронизация не упала на ключе пожеланий'


# ---------------------------------------------------------------- 4. время журнала

def test_audit_written_in_moscow_time(mgr):
    mgr.log_audit('shift_create', 'проба', entity_date='2026-12-16')
    ts = mgr.get_audit(2026, 12)[0]['ts']
    assert ts.endswith('+03:00'), ts


def test_legacy_naive_audit_ts_read_as_utc(mgr):
    with sqlite3.connect(mgr.db_path) as conn:
        conn.execute("INSERT INTO schedule_audit (ts, action, entity_date, summary) "
                     "VALUES ('2026-12-16T22:10:05.123456', 'fact_set', '2026-12-16', 'старое')")
    ts = mgr.get_audit(2026, 12)[0]['ts']
    assert ts == '2026-12-17T01:10:05+03:00', 'UTC 22:10 = 01:10 МСК следующего дня'
    assert mgr.get_audit()[0]['ts'] == ts, 'без месяца — так же'


def test_audit_ts_msk_edge_cases():
    assert audit_ts_msk('2026-12-16T17:32:05+03:00') == '2026-12-16T17:32:05+03:00'
    assert audit_ts_msk('2026-12-16 14:32:05') == '2026-12-16T17:32:05+03:00'
    assert audit_ts_msk(None) is None
    assert audit_ts_msk('') == ''
    assert audit_ts_msk('не время') == 'не время'
