# -*- coding: utf-8 -*-
"""Тесты «Динамики регистраций» (§1, «Рост базы»): ряд по шагам и барам первой покупки.

Сети и прода не касаются: витрина создаётся во временном файле, ответ Orderia подставляется
структурой. Главное правило: шаги в сумме дают карточки «Роста базы» и «Сводки» — регистрации
периода, «Регистраций на точку» и некупивших из Orderia.
Запуск: py -3 -m pytest tests/test_guests_registrations.py -q
"""

import os
import sys
import tempfile
import unittest
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import guest_analytics as ga           # noqa: E402
from core import guest_sync                       # noqa: E402
from core.guest_store import GuestStore           # noqa: E402


def orderia_row(oid, card, phone, last_date):
    """Запись в формате ответа never.php (все значения — строки); last_date — дата регистрации."""
    return {'id': oid, 'cardnum': card, 'name': 'Иван', 'lastname': '', 'phone': phone,
            'balance': '20000', 'check_sum': '0', 'check_count': '0',
            'last_date': last_date + ' 20:00:00', 'telegram': '123', 'coeff_calc': '5',
            'dated': last_date + ' 23:00:00'}


# Купившие: (телефон, бар первой покупки, дата регистрации, дата первой покупки).
# Пустой бар — склад не указан, «Старый бар» — склад вне таблицы баров (закрытый бар).
BUYERS = [
    ('79000000001', 'bolshoy', '2026-04-28', '2026-05-02'),
    ('79000000002', 'bolshoy', '2026-05-04', '2026-05-04'),
    ('79000000003', 'bolshoy', '2026-05-05', '2026-05-05'),
    ('79000000004', 'bolshoy', '2026-05-12', '2026-05-12'),
    ('79000000005', 'ligovskiy', '2026-05-06', '2026-05-06'),
    ('79000000006', 'ligovskiy', '2026-05-20', '2026-05-20'),
    ('79000000007', 'varshavskaya', '2026-05-27', '2026-05-27'),
    ('79000000008', '', '2026-05-13', '2026-05-13'),
    ('79000000009', 'Старый бар', '2026-05-14', '2026-05-14'),
    ('79000000010', 'bolshoy', '2026-06-02', '2026-06-02'),
]
# Некупившие из Orderia: регистрации 8 и 21 мая, 3 июня.
NEVER = [('1', '3000001', '79100000001', '2026-05-08'),
         ('2', '3000002', '79100000002', '2026-05-21'),
         ('3', '3000003', '79100000003', '2026-06-03')]


class RegistrationsBase(unittest.TestCase):
    """Витрина: данные по 05.06.2026 (последний чек), срез Orderia выгружен сегодня."""

    def setUp(self):
        fd, self.db_path = tempfile.mkstemp(suffix='.db')
        os.close(fd)
        os.unlink(self.db_path)
        self.store = GuestStore(self.db_path)
        for i, (phone, bar, reg, first) in enumerate(BUYERS):
            last = '2026-06-05' if phone == '79000000010' else first
            self.add_guest(phone, str(2000 + i), bar, reg, first, last)
        self.store.replace_never_cards(guest_sync.transform_never_cards(
            [orderia_row(*row) for row in NEVER]))

    def tearDown(self):
        for suffix in ('', '-wal', '-shm', '.backup_v1'):
            try:
                os.unlink(self.db_path + suffix)
            except OSError:
                pass

    def add_guest(self, phone, card, bar, reg, first, last, source='iiko'):
        with self.store.conn() as conn:
            conn.execute(
                "INSERT INTO guests (guest_id, name, phone, card_number, registration_date, "
                "registration_source, first_order_date, first_order_store, last_visit_date, "
                "updated_at) VALUES (?, 'Гость', ?, ?, ?, ?, ?, ?, ?, '2026-01-01')",
                (phone, phone, card, reg, source, first, bar, last))
            for n, day in enumerate(sorted({first, last})):
                conn.execute(
                    "INSERT INTO receipts (open_date, store, order_num, guest_id, revenue, "
                    "discount, full_sum) VALUES (?, ?, ?, ?, 1000, 0, 1000)",
                    (day, bar, str(n), phone))
            conn.commit()

    def set_fetched_at(self, value):
        with self.store.conn() as conn:
            conn.execute("UPDATE never_sync SET fetched_at = ? WHERE id = 1", (value,))
            conn.commit()

    def ctx(self, date_from, date_to, venue=None):
        period = ga.period_from_range(date.fromisoformat(date_from), date.fromisoformat(date_to))
        return period, ga.build_meta(self.store, period, venue)

    def series(self, date_from, date_to, venue=None, step=None):
        period, meta = self.ctx(date_from, date_to, venue)
        return ga.registrations_series(self.store, period, meta, venue, step)


class TestRegistrationsSeries(RegistrationsBase):

    def test_month_by_weeks(self):
        """Май по неделям: крайняя неделя обрезана, числа шагов — по дате регистрации в iiko."""
        d = self.series('2026-05-01', '2026-05-31')
        self.assertTrue(d['available'])
        self.assertEqual(d['step'], 'week')
        self.assertEqual([r['p_start'] for r in d['series']],
                         ['2026-05-01', '2026-05-04', '2026-05-11', '2026-05-18', '2026-05-25'])
        self.assertEqual([r['clipped'] for r in d['series']], [True, False, False, False, False])
        self.assertEqual([r['state'] for r in d['series']], ['complete'] * 5)
        self.assertEqual([r['total'] for r in d['series']], [0, 3, 3, 1, 1])
        self.assertEqual(d['series'][1]['by_bar'], {'bolshoy': 2, 'ligovskiy': 1})
        self.assertEqual(d['series'][2]['by_bar'], {'bolshoy': 1, '': 1, 'Старый бар': 1})
        for r in d['series']:
            self.assertEqual(r['total'], sum(r['by_bar'].values()))
        # Некупившие: срез покрывает весь май — по шагам их даты регистрации в Orderia.
        self.assertEqual([r['never'] for r in d['series']], [0, 1, 0, 1, 0])
        self.assertEqual(d['totals'], {'by_bar': {'bolshoy': 3, 'ligovskiy': 2, 'varshavskaya': 1,
                                                  '': 1, 'Старый бар': 1},
                                       'total': 8, 'never': 2})
        self.assertTrue(d['orderia']['covered'])
        self.assertIsNone(d['orderia']['reason'])

    def test_totals_equal_cards(self):
        """Сумма шагов = «Регистрации за период» «Роста базы» и «Регистраций на точку» «Сводки»;
        с некупившими — честные регистрации карточки."""
        period, meta = self.ctx('2026-05-01', '2026-05-31')
        d = ga.registrations_series(self.store, period, meta)
        growth = ga.base_growth(self.store, period, meta)
        summary = ga.summary(self.store, period, meta)
        self.assertEqual(d['totals']['total'], growth['period']['registrations'])
        self.assertEqual(d['totals']['by_bar'],
                         {r['store']: r['count'] for r in summary['registrations_by_store']})
        o = growth['orderia']['period']
        self.assertEqual((d['totals']['total'], d['totals']['never']), (o['bought'], o['never']))
        self.assertEqual(d['totals']['total'] + d['totals']['never'], o['registered_total'])
        self.assertEqual(o['registered_total'], 10)

    def test_partial_and_future_steps(self):
        """Июнь при данных по 05.06: первая неделя идёт (считана по 05.06), остальные — future."""
        d = self.series('2026-06-01', '2026-06-30')
        self.assertEqual([r['state'] for r in d['series']],
                         ['partial', 'future', 'future', 'future', 'future'])
        first = d['series'][0]
        self.assertEqual((first['asof'], first['by_bar'], first['total'], first['never']),
                         ('2026-06-05', {'bolshoy': 1}, 1, 1))
        for r in d['series'][1:]:
            self.assertEqual((r['asof'], r['by_bar'], r['total'], r['never']),
                             (None, None, None, None))
        self.assertEqual(d['series'][-1]['p_start'], '2026-06-29')
        self.assertTrue(d['series'][-1]['clipped'])
        self.assertEqual(d['totals']['total'], 1)
        self.assertEqual(d['data_to'], '2026-06-05')

    def test_step_choice_and_allowed_steps(self):
        d = self.series('2026-05-01', '2026-05-31', step='day')
        self.assertEqual(d['step'], 'day')
        self.assertEqual(len(d['series']), 31)
        self.assertEqual(sum(r['total'] for r in d['series']), 8)
        self.assertEqual(d['series'][3]['by_bar'], {'bolshoy': 1})          # 4 мая
        # Месяц и год дают на мае одну точку — их нет; неделя — шаг по длине периода.
        self.assertEqual(d['steps_allowed'], ['day', 'week'])
        # Шаги до первой регистрации отброшены: полугодие начинается с апреля (регистрация 28.04).
        d = self.series('2026-01-01', '2026-06-30')
        self.assertEqual(d['step'], 'month')
        self.assertEqual(d['scope_from'], '2026-04-28')
        self.assertEqual([r['p_start'] for r in d['series']],
                         ['2026-04-01', '2026-05-01', '2026-06-01'])
        self.assertEqual([r['total'] for r in d['series']], [1, 8, 1])
        self.assertEqual(d['steps_allowed'], ['day', 'week', 'month'])

    def test_too_many_points_is_param_error(self):
        """Дни за год (с 28.04 по 31.12 — 248 точек) — ошибка с текстом для ответа 400."""
        with self.assertRaises(ga.ParamError):
            self.series('2026-01-01', '2026-12-31', step='day')
        self.assertNotIn('day', self.series('2026-01-01', '2026-12-31')['steps_allowed'])

    def test_never_only_when_whole_period_covered(self):
        """Часть периода вне среза — некупивших нет ни в одном шаге: столбики сравнимы."""
        d = self.series('2026-04-01', '2026-05-31', step='week')
        self.assertFalse(d['orderia']['covered'])
        self.assertEqual(d['orderia']['reason'], 'before_coverage')
        self.assertTrue(all(r['never'] is None for r in d['series']))
        self.assertIsNone(d['totals']['never'])
        self.assertEqual(d['totals']['total'], 9, 'купившие видны всегда')
        # Срез выгружен 20.05: по 19.05 — май целиком не покрыт.
        self.set_fetched_at('2026-05-20T08:10:00+03:00')
        d = self.series('2026-05-01', '2026-05-31')
        self.assertEqual(d['orderia']['reason'], 'after_snapshot')
        self.assertEqual(d['orderia']['snapshot_day'], '2026-05-19')
        self.assertTrue(all(r['never'] is None for r in d['series']))

    def test_bar_selected(self):
        """С баром — только он; некупивших нет (у них бара нет); итог = «Рост базы» бара."""
        period, meta = self.ctx('2026-05-01', '2026-05-31', 'ligovskiy')
        d = ga.registrations_series(self.store, period, meta, 'ligovskiy')
        self.assertEqual([b['key'] for b in d['bars']], ['ligovskiy'])
        self.assertIsNone(d['orderia'])
        self.assertEqual(d['scope_from'], '2026-05-06')
        self.assertEqual(d['series'][0]['p_start'], '2026-05-04', 'неделя до первой регистрации бара')
        self.assertEqual([r['by_bar'] for r in d['series']],
                         [{'ligovskiy': 1}, {}, {'ligovskiy': 1}, {}])
        self.assertTrue(all(r['never'] is None for r in d['series']))
        growth = ga.base_growth(self.store, period, meta, 'ligovskiy')
        self.assertEqual(d['totals']['total'], growth['period']['registrations'])

    def test_bars_list(self):
        """Бары — по таблице сайта; открытый позже периода без регистраций не входит;
        склады вне таблицы — в конце, пустой — «Без бара»."""
        d = self.series('2026-05-01', '2026-05-31')
        self.assertEqual([b['key'] for b in d['bars']],
                         ['bolshoy', 'ligovskiy', 'kremenchugskaya', 'varshavskaya', '',
                          'Старый бар'])
        names = {b['key']: b['name'] for b in d['bars']}
        self.assertEqual(names[''], 'Без бара')
        self.assertEqual(names['Старый бар'], 'Старый бар')
        self.assertEqual(names['bolshoy'], 'Большой пр. В.О')
        self.assertNotIn('marata', names, 'Марата открылась 11.12.2026')
        d = self.series('2026-12-01', '2026-12-31')
        self.assertIn('marata', [b['key'] for b in d['bars']])

    def test_fallback_source_has_no_series(self):
        """Источник без дат регистрации (регистрация = первая покупка): ряда нет."""
        for i in range(12):
            self.add_guest('7901000%04d' % i, str(9000 + i), 'bolshoy', '2026-05-03',
                           '2026-05-03', '2026-05-03', source='first_order')
        period, meta = self.ctx('2026-05-01', '2026-05-31')
        self.assertTrue(meta['fallback_mode'])
        d = ga.registrations_series(self.store, period, meta)
        self.assertFalse(d['available'])
        self.assertEqual(d['series'], [])
        self.assertIsNone(d['totals']['total'])


class TestRegistrationsRoute(RegistrationsBase):
    """HTTP: шаг и бар доходят до расчёта, лишние точки — 400 с текстом."""

    def setUp(self):
        super().setUp()
        from flask import Flask
        import extensions
        import routes.guests as rg
        self.rg = rg
        self.saved_get_store = rg.get_store
        rg.get_store = lambda: self.store
        extensions.DASHBOARD_OLAP_CACHE.clear()
        app = Flask(__name__)
        app.register_blueprint(rg.guests_bp)
        self.client = app.test_client()

    def tearDown(self):
        self.rg.get_store = self.saved_get_store
        super().tearDown()

    def get(self, **params):
        return self.client.get('/api/guests/registrations', query_string=params)

    def test_route(self):
        r = self.get(date_from='2026-05-01', date_to='2026-05-31')
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        body = r.get_json()
        self.assertEqual(body['data']['step'], 'week')
        self.assertEqual(body['data']['totals']['total'], 8)
        self.assertEqual(body['meta']['p_start'], '2026-05-01')
        body = self.get(date_from='2026-05-01', date_to='2026-05-31', step='day').get_json()
        self.assertEqual(len(body['data']['series']), 31)
        body = self.get(date_from='2026-05-01', date_to='2026-05-31',
                        store='ligovskiy').get_json()
        self.assertEqual(body['meta']['venue'], 'ligovskiy')
        self.assertEqual(body['data']['totals']['total'], 2)

    def test_too_many_points_is_400(self):
        r = self.get(date_from='2026-01-01', date_to='2026-12-31', step='day')
        self.assertEqual(r.status_code, 400)
        self.assertIn('Слишком много точек', r.get_json()['error'])


if __name__ == '__main__':
    unittest.main()
