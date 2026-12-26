# -*- coding: utf-8 -*-
"""Тесты вкладки «Отток» (§17, core/guest_analytics.churn_all) и LTV на дату (§8).

Определения — докстринг churn_all и docs/guests.md (§17). Сети и прода не касаются:
витрина во временном файле. Запуск: py -3 -m pytest tests/test_guests_churn.py -q

Основная витрина (все чеки в Большом; чеки марта по 1 500 ₽, остальные по 1 000 ₽;
последний день с чеками — 20.05.2026, его задаёт гость H):

    гость  визиты                    март 2026 при X = 30
    A      10.02, 05.03              остался
    B      15.02                     ушёл (1 визит)
    C      01.01, 20.03              вернулся (на 28.02 пауза 58 дней)
    D      10.03, 25.03              новый, вернулся
    E      01.12.2025, 15.01         мёртв на начало и на конец — ни в одной графе
    F      05.01, 15.01, 29.01       жив на начало ровно на границе (пауза 30), ушёл
    G      28.03                     новый, не вернулся
    H      20.05                     задаёт последний день с чеками

С 2026-10-30 — ущерб от оттока, «Стали ходить реже» (своя витрина SLOWING) и подсказка к
порогу (паузы перед повторными визитами); ожидаемые числа сверены ручным расчётом.

С 2026-11-01 период — любой отрезок дат (общая полоса сайта, ?date_from=&date_to=), а ряд —
выбранный период по шагам (series_step, range_steps): март по умолчанию — по неделям, крайние
недели обрезаны границами месяца. Кварталов нет: прежний «квартал» — свой отрезок дат.
"""

import os
import sys
import tempfile
import unittest
from datetime import date, timedelta
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import guest_analytics as ga           # noqa: E402
from core.guest_store import GuestStore           # noqa: E402
from core.venues_config import PHYSICAL_VENUES   # noqa: E402


def _visits(dates, bar='bolshoy'):
    """Чеки гостя: даты -> [(день, бар, выручка)]; март по 1 500 ₽, остальное по 1 000 ₽."""
    return [(d, bar, 1500.0 if d.startswith('2026-03') else 1000.0) for d in dates]


MAIN = {
    'A': _visits(['2026-02-10', '2026-03-05']),
    'B': _visits(['2026-02-15']),
    'C': _visits(['2026-01-01', '2026-03-20']),
    'D': _visits(['2026-03-10', '2026-03-25']),
    'E': _visits(['2025-12-01', '2026-01-15']),
    'F': _visits(['2026-01-05', '2026-01-15', '2026-01-29']),
    'G': _visits(['2026-03-28']),
    'H': _visits(['2026-05-20']),
}


class ChurnBase(unittest.TestCase):
    GUESTS = MAIN

    def setUp(self):
        fd, self.db_path = tempfile.mkstemp(suffix='.db')
        os.close(fd)
        os.unlink(self.db_path)
        self.store = GuestStore(self.db_path)
        with self.store.conn() as conn:
            for n, (key, visits) in enumerate(sorted(self.GUESTS.items())):
                gid = '7900' + str(n)
                first, last = min(visits), max(visits)
                conn.execute(
                    "INSERT INTO guests (guest_id, name, phone, card_number, "
                    "registration_date, registration_source, first_order_date, "
                    "first_order_store, last_visit_date, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, 'iiko', ?, ?, ?, '2026-01-01')",
                    (gid, key, gid, 'c' + gid, first[0], first[0], first[1], last[0]))
                for k, (day, bar, revenue) in enumerate(visits):
                    conn.execute(
                        "INSERT INTO receipts (open_date, store, order_num, guest_id, "
                        "revenue, discount, full_sum) VALUES (?, ?, ?, ?, ?, 0, ?)",
                        (day, bar, str(k), gid, revenue, revenue))
            conn.commit()

    def tearDown(self):
        for suffix in ('', '-wal', '-shm', '.backup_v1'):
            try:
                os.unlink(self.db_path + suffix)
            except OSError:
                pass

    def ctx(self, period_type='month', anchor='2026-03-15', venue=None, rng=None):
        """rng=('YYYY-MM-DD', 'YYYY-MM-DD') — свой отрезок дат, как из общей полосы сайта."""
        if rng:
            period = ga.period_from_range(date.fromisoformat(rng[0]), date.fromisoformat(rng[1]))
        else:
            period = ga.resolve_period(period_type, anchor)
        return period, ga.build_meta(self.store, period, venue)

    def churn(self, dead_days=30, period_type='month', anchor='2026-03-15', venue=None,
              step=None, rng=None):
        period, meta = self.ctx(period_type, anchor, venue, rng)
        return ga.churn(self.store, period, meta, dead_days, step, venue)


class TestMainNumbers(ChurnBase):
    def test_march_x30(self):
        d = self.churn(30)
        p = d['period']
        self.assertEqual(d['dead_days'], 30)
        self.assertEqual(d['data_to'], '2026-05-20')
        self.assertEqual((p['state'], p['asof']), ('complete', '2026-03-31'))
        self.assertEqual(
            (p['start_alive'], p['died'], p['reactivated'], p['bounced'], p['new'],
             p['new_died'], p['end_alive']),
            (3, 2, 1, 0, 2, 0, 4), 'A, B, F на начало; ушли B и F; вернулся C; новые D и G')
        self.assertEqual(p['churn_pct'], 66.7)
        self.assertEqual((p['newbie_no_return'], p['newbie_no_return_pct']), (1, 50.0),
                         'G не вернулся, D вернулся через 15 дней')
        self.assertEqual(p['newbie_matures_on'], '2026-04-30', '31.03 + 30')

    def test_march_leavers(self):
        buckets = {b['segment']: b for b in self.churn(30)['leavers']['buckets']}
        self.assertEqual(self.churn(30)['leavers']['total'], 2)
        self.assertEqual((buckets['1']['count'], buckets['1']['avg_ltv']), (1, 1000), 'B')
        self.assertEqual((buckets['2-3']['count'], buckets['2-3']['avg_ltv']), (1, 3000), 'F')
        self.assertEqual((buckets['4-8']['count'], buckets['4-8']['avg_ltv']), (0, None))
        self.assertEqual(buckets['1']['share_pct'], 50.0)

    def test_march_damage(self):
        """Ущерб = выручка ушедших за год по их последний визит; в месяц — / 12."""
        d = self.churn(30)
        p, leavers = d['period'], d['leavers']
        self.assertEqual((p['damage_year'], p['damage_month']), (4000, 333),
                         'B — 1 000 ₽, F — 3 000 ₽; 4 000 / 12 = 333,3')
        self.assertEqual((leavers['damage_year'], leavers['damage_month']), (4000, 333),
                         'итог «Кто уходит» = плитка')
        self.assertEqual([b['damage_month'] for b in leavers['buckets']], [83, 250, 0, 0],
                         '1 000 / 12 и 3 000 / 12; пустые группы — 0 ₽')

    def test_return_gaps(self):
        """Паузы перед повторными визитами за год по 31.03: 10, 14, 15, 23, 45, 78 дней."""
        gaps = self.churn(30)['return_gaps']
        self.assertEqual((gaps['window_from'], gaps['window_to'], gaps['returns']),
                         ('2025-04-01', '2026-03-31', 6))
        self.assertEqual([(r['days'], r['pct']) for r in gaps['later_than']],
                         [(30, 33.3), (60, 16.7), (90, 0.0), (180, 0.0)],
                         'длиннее 30 — E (45) и C (78); длиннее 60 — только C')
        self.assertEqual([(p['pct'], p['days']) for p in gaps['percentiles']],
                         [(50, 15), (90, 78)], 'ближайший ранг: 3-е и 6-е из 6')
        self.assertEqual(self.churn(90)['return_gaps'], gaps, 'от порога не зависит')

    def test_march_x60_differs_and_is_not_mature(self):
        p = self.churn(60)['period']
        self.assertEqual((p['start_alive'], p['died'], p['end_alive']), (5, 2, 5),
                         'при 60 днях живы на начало ещё C и E, ушли E и F')
        self.assertEqual(p['churn_pct'], 40.0)
        self.assertIsNone(p['newbie_no_return_pct'], '31.03 + 60 = 30.05 — позже 20.05')
        self.assertEqual(p['newbie_matures_on'], '2026-05-30')

    def test_long_period_new_guests_can_leave_in_the_same_period(self):
        """Свой отрезок 01.01–31.03 (прежний «I квартал»)."""
        p = self.churn(30, rng=('2026-01-01', '2026-03-31'))['period']
        self.assertEqual(
            (p['start_alive'], p['died'], p['new'], p['new_died'], p['end_alive']),
            (1, 1, 6, 2, 4), 'E жив на 31.12 (пауза ровно 30) и ушёл; B и F новые и ушли')
        self.assertEqual(p['churn_pct'], 100.0, 'отток — только от живых на начало')
        self.assertEqual((p['newbie_no_return'], p['newbie_no_return_pct']), (3, 50.0),
                         'B, C (вернулся через 78 дней) и G')

    def test_partial_and_future_periods(self):
        may = self.churn(30, 'month', '2026-05-15')['period']
        self.assertEqual((may['state'], may['asof']), ('partial', '2026-05-20'))
        self.assertIsNone(may['newbie_no_return_pct'])
        self.assertEqual(may['newbie_matures_on'], '2026-06-30')
        june_full = self.churn(30, 'month', '2026-06-15')
        june = june_full['period']
        self.assertEqual(june['state'], 'future')
        for key in ('start_alive', 'died', 'new', 'end_alive', 'churn_pct', 'asof',
                    'damage_month', 'damage_year', 'slowing', 'slowing_base', 'slowing_pct'):
            self.assertIsNone(june[key], key + ': у будущего периода нет чисел, а не нули')
        self.assertIsNone(june_full['return_gaps'], 'у будущего периода нет и подсказки')

    def test_zero_base_gives_none_not_zero(self):
        p = self.churn(30, 'month', '2025-12-15')['period']
        self.assertEqual((p['start_alive'], p['new']), (0, 1))
        self.assertIsNone(p['churn_pct'], '0 живых на начало — прочерк, а не 0%')

    def test_series_is_the_chosen_period_by_steps(self):
        """Март — по неделям (до 92 дней); 01.03 — воскресенье, 30–31.03 — начало недели."""
        d = self.churn(30)
        self.assertEqual(d['step'], 'week')
        series = d['series']
        self.assertEqual([(r['p_start'], r['p_end'], r['clipped']) for r in series], [
            ('2026-03-01', '2026-03-01', True), ('2026-03-02', '2026-03-08', False),
            ('2026-03-09', '2026-03-15', False), ('2026-03-16', '2026-03-22', False),
            ('2026-03-23', '2026-03-29', False), ('2026-03-30', '2026-03-31', True)],
            'крайние недели обрезаны границами месяца — и помечены')
        self.assertEqual(series[0]['start_alive'], d['period']['start_alive'],
                         'начало первой точки = начало периода')
        self.assertEqual(series[-1]['end_alive'], d['period']['end_alive'],
                         'конец последней точки = конец периода')
        self.assertEqual(sum(r['new'] for r in series), d['period']['new'],
                         'новые по точкам в сумме = плитка «Новые»')

    def test_series_order_and_trim(self):
        series = self.churn(30, rng=('2025-10-01', '2026-03-31'), step='month')['series']
        self.assertEqual([r['p_start'] for r in series],
                         ['2025-12-01', '2026-01-01', '2026-02-01', '2026-03-01'],
                         'от старых к новым, раньше первого чека витрины — ничего')

    def test_previous_period_for_comparison(self):
        """prev — прошлый такой же период у месяца, у своего отрезка — той же длины перед ним."""
        self.assertEqual((self.churn(30)['prev']['p_start'], self.churn(30)['prev']['p_end']),
                         ('2026-02-01', '2026-02-28'))
        prev = self.churn(30, rng=('2026-03-10', '2026-03-31'))['prev']
        self.assertEqual((prev['p_start'], prev['p_end']), ('2026-02-16', '2026-03-09'),
                         '22 дня перед 10.03')
        self.assertEqual(prev['end_alive'],
                         self.churn(30, rng=('2026-03-10', '2026-03-31'))['period']['start_alive'],
                         'конец прошлого = начало выбранного')


class TestInvariants(ChurnBase):
    def test_balance_holds_in_every_row(self):
        cases = (dict(period_type='week', anchor='2026-03-15'),
                 dict(period_type='month', anchor='2026-05-15'),
                 dict(period_type='year', anchor='2026-05-15'),
                 dict(rng=('2026-01-01', '2026-05-31')),
                 dict(rng=('2026-01-20', '2026-04-10'), step='day'))
        for dead_days in ga.CHURN_DEAD_DAYS_CHOICES:
            for case in cases:
                d = self.churn(dead_days, **case)
                for row in d['series'] + [d['period'], d['prev']]:
                    if row['state'] == 'future':
                        continue
                    self.assertEqual(row['end_alive'],
                                     row['start_alive'] + row['new'] + row['reactivated']
                                     - row['died'] - row['new_died'],
                                     (dead_days, case, row))

    def test_end_of_period_is_start_of_next(self):
        # Дни — 120 точек (потолок SERIES_STEPS_MAX), недели и месяцы — вся история витрины.
        ranges = {'day': ('2026-01-10', '2026-05-09'), 'week': ('2025-12-01', '2026-05-31'),
                  'month': ('2025-12-01', '2026-05-31')}
        for dead_days in ga.CHURN_DEAD_DAYS_CHOICES:
            for step, rng in ranges.items():
                for venue in (None, 'bolshoy'):
                    rows = [r for r in self.churn(dead_days, venue=venue, step=step,
                                                  rng=rng)['series']
                            if r['state'] == 'complete']
                    for prev, nxt in zip(rows, rows[1:]):
                        self.assertEqual(prev['end_alive'], nxt['start_alive'],
                                         (dead_days, step, venue, nxt['p_start']))

    def test_x30_alive_is_active_and_new_is_first_orders(self):
        # И для закрытого месяца, и для неполного (май, срез 20.05): дата среза одна на все
        # вкладки — последний полный день данных (2026-10-29).
        for anchor in ('2026-03-15', '2026-05-15'):
            period, meta = self.ctx('month', anchor)
            active = {s['segment']: s['count']
                      for s in ga.activity(self.store, period, meta)['segments']}['active']
            p = self.churn(30, 'month', anchor)['period']
            self.assertEqual(p['asof'], meta['asof'], anchor)
            self.assertEqual(p['end_alive'], active, anchor + ': при X = 30 живые = Активные')
            growth = ga.base_growth(self.store, period, meta)
            self.assertEqual(p['new'], growth['period']['first_orders'],
                             anchor + ': «Новые гости» на «Оттоке» и «Росте базы» — одно число')

    def test_base_size_and_ltv_guests_are_on_the_cut_off_date(self):
        period, meta = self.ctx()
        base = ga.base_growth(self.store, period, meta)['lifetime']['base_size']
        self.assertEqual(base, 7, 'H пришёл 20.05 — после среза марта')
        self.assertEqual(base, ga.ltv(self.store, period, meta)['lifetime']['guests'])


class TestRetentionComplement(ChurnBase):
    """«Не вернулись после первого визита» = 100% − «Возвраты через X дней» (2026-10-29).

    Одно окно и одно правило созревания: где «Возвраты» показывают прочерк, там его
    показывает и «Отток», а там, где обе доли есть, в сумме они дают 100%.
    """

    def test_both_tabs_agree_for_every_window(self):
        for anchor, end in (('2026-03-15', '2026-03-31'), ('2026-05-15', '2026-05-31')):
            period, meta = self.ctx('month', anchor)
            cohorts = {c['cohort']: c
                       for c in ga.cohort_retention(self.store, period, meta)['cohorts']}
            for x in ga.CHURN_DEAD_DAYS_CHOICES:
                for row in self.churn(x, rng=('2025-12-01', end), step='month')['series']:
                    cohort = cohorts.get(row['p_start'][:7])
                    if cohort is None:
                        self.assertFalse(row['new'], (anchor, x, row['p_start']))
                        continue
                    back = cohort['returned_pct'][str(x)]
                    gone = row['newbie_no_return_pct']
                    self.assertEqual(back is None, gone is None, (anchor, x, row['p_start']))
                    if back is not None:
                        self.assertAlmostEqual(back + gone, 100.0, delta=0.1,
                                               msg=(anchor, x, row['p_start']))


class TestLostEquivalence(ChurnBase):
    GUESTS = dict(MAIN, K=_visits(['2025-06-01']))

    def test_x180_dead_is_lost(self):
        period, meta = self.ctx()
        lost = {s['segment']: s['count']
                for s in ga.activity(self.store, period, meta)['segments']}['lost']
        p = self.churn(180)['period']
        customers = 8   # A-G и K: первый визит не позже 31.03
        self.assertEqual(customers - p['end_alive'], lost)
        self.assertEqual(lost, 1, 'K: последний визит 01.06.2025')


class TestBoundaries(ChurnBase):
    GUESTS = {
        'R30': _visits(['2026-03-01', '2026-03-31']),   # возврат через 30 дней
        'R31': _visits(['2026-03-01', '2026-04-01']),   # возврат через 31 день
        'S30': _visits(['2026-01-29']),                 # на 28.02 пауза 30
        'S31': _visits(['2026-01-28']),                 # на 28.02 пауза 31
        'RG': _visits(['2025-03-01', '2025-04-01']),    # возврат в первый день окна пауз
        'RH': _visits(['2025-03-02', '2025-03-31']),    # возврат за день до окна
        'Z': _visits(['2026-06-30']),
    }

    def test_return_gap_window_and_strict_threshold(self):
        """Окно пауз — 365 дней по срез; «позже порога» — строго больше: 30 при X = 30 — вовремя."""
        gaps = self.churn(30)['return_gaps']
        self.assertEqual(gaps['window_from'], '2025-04-01')
        self.assertEqual(gaps['returns'], 2, 'R30 (30 дней) и RG (31); RH — до окна, R31 — после среза')
        self.assertEqual([(r['days'], r['pct']) for r in gaps['later_than']][:2],
                         [(30, 50.0), (60, 0.0)])
        self.assertEqual([p['days'] for p in gaps['percentiles']], [30, 31])

    def test_newbie_window_equals_retention_window(self):
        """Окно «не вернулись» — X дней, как «Возвраты через X дней» (решение 2026-10-29)."""
        p = self.churn(30, anchor='2026-03-15')['period']
        self.assertEqual((p['new'], p['newbie_no_return']), (2, 1),
                         'через 30 дней — вернулся, через 31 — уже нет')
        period, meta = self.ctx()
        march = {c['cohort']: c for c in ga.cohort_retention(self.store, period, meta)['cohorts']}
        self.assertEqual(march['2026-03']['returned_pct']['30'] + p['newbie_no_return_pct'], 100.0)

    def test_start_gap_x_is_alive_x_plus_one_is_dead(self):
        p = self.churn(30)['period']
        self.assertEqual((p['start_alive'], p['died']), (1, 1), 'жив только S30, и он ушёл')


class TestDamageWindow(ChurnBase):
    """Окно ущерба — 365 дней по последний визит ушедшего, а не по дату среза."""
    GUESTS = {
        'L': _visits(['2025-03-01', '2025-03-02', '2026-03-01']),
        'Z': _visits(['2026-05-20']),
    }

    def test_window_ends_at_last_visit(self):
        p = self.churn(30, anchor='2026-04-15')['period']
        self.assertEqual(p['died'], 1, 'L жив на 31.03 (пауза 30) и мёртв на 30.04')
        self.assertEqual(p['damage_year'], 2500,
                         '02.03.2025 (ровно за 364 дня) + 01.03.2026; 01.03.2025 — вне окна; '
                         'окно по дату среза дало бы 1 500')
        self.assertEqual(p['damage_month'], 208, '2 500 / 12 = 208,3')


# «Стали ходить реже»: срез 31.03.2026 — последние 90 дней 01.01–31.03, прошлые 03.10–31.12.
SLOWING = {
    'S1': _visits(['2025-10-10', '2025-11-01', '2025-11-20', '2025-12-15',
                   '2026-01-20', '2026-03-25']),                    # 4 -> 2: реже, пауза 6
    'S2': _visits(['2025-10-10', '2025-11-01', '2025-11-20', '2025-12-15',
                   '2026-01-10', '2026-02-10', '2026-03-20']),      # 4 -> 3: не вдвое
    'S3': _visits(['2025-10-20', '2025-11-20', '2026-03-01']),      # 2 -> 1: ходил реже раза в месяц
    'S4': _visits(['2025-10-10', '2025-11-10', '2025-12-10']),      # 3 -> 0: перестал ходить
    'S5': _visits(['2025-10-05', '2025-11-05', '2025-12-05', '2026-01-15']),  # 3 -> 1, пауза 75
    'BND': _visits(['2025-10-02', '2025-10-03', '2025-11-15', '2025-12-31',
                    '2026-01-01']),                                 # края окон: 3 -> 1, пауза 89
    'BND2': _visits(['2025-10-02', '2025-10-03', '2025-12-31', '2026-01-01']),  # 02.10 вне окна: 2 -> 1
    'Z': _visits(['2026-05-20']),
}


class TestSlowing(ChurnBase):
    GUESTS = SLOWING

    def test_counts_by_threshold(self):
        expected = {30: (1, 2, 50.0), 60: (1, 2, 50.0), 90: (3, 4, 75.0), 180: (3, 4, 75.0)}
        for dead_days, counts in expected.items():
            p = self.churn(dead_days)['period']
            self.assertEqual((p['slowing'], p['slowing_base'], p['slowing_pct']), counts,
                             dead_days)

    def test_window_edges(self):
        """03.10 и 31.12 — прошлое окно, 01.01 — последнее, 02.10 — вне окон (BND2 не в базе)."""
        period, meta = self.ctx()
        names = [g['name'] for g in ga.churn_guests(self.store, period, meta, 'slowing', 90)['guests']]
        self.assertIn('BND', names)
        self.assertNotIn('BND2', names)

    def test_list_matches_counter_and_is_sorted_by_revenue(self):
        period, meta = self.ctx()
        for dead_days in ga.CHURN_DEAD_DAYS_CHOICES:
            listed = ga.churn_guests(self.store, period, meta, 'slowing', dead_days)
            self.assertEqual(listed['total'], self.churn(dead_days)['period']['slowing'],
                             'список и плитка — одно правило')
        listed = ga.churn_guests(self.store, period, meta, 'slowing', 90)
        self.assertEqual((listed['asof'], listed['dead_days']), ('2026-03-31', 90))
        rows = [(g['name'], g['visits_prev'], g['visits_recent'], g['recency_days'],
                 g['last_visit'], g['revenue_12m']) for g in listed['guests']]
        self.assertEqual(rows, [
            ('S1', 4, 2, 6, '2026-03-25', 6500),
            ('BND', 3, 1, 89, '2026-01-01', 5000),
            ('S5', 3, 1, 75, '2026-01-15', 4000),
        ], 'по убыванию выручки за 12 мес; 02.10.2025 у BND — в окне выручки, но не в окне визитов')
        self.assertTrue(listed['guests'][0]['phone'], 'телефон для обзвона')

    def test_future_period_list_is_empty(self):
        period, meta = self.ctx(anchor='2026-06-15')
        listed = ga.churn_guests(self.store, period, meta, 'slowing', 30)
        self.assertEqual((listed['asof'], listed['total'], listed['guests']), (None, 0, []))


class TestSlowingVenue(ChurnBase):
    """Бар как отдельное заведение: в сети гость стал ходить реже, в каждом баре — нет."""
    GUESTS = {
        'SV': [(d, 'bolshoy', 1000.0) for d in ('2025-10-10', '2025-11-01', '2025-11-20',
                                                 '2025-12-15')] +
              [(d, 'ligovskiy', 1000.0) for d in ('2026-01-20', '2026-03-25')],
        'Z': [('2026-05-20', 'bolshoy', 1000.0)],
    }

    def test_bar_rules(self):
        self.assertEqual(self.churn(30)['period']['slowing'], 1, 'в сети 4 -> 2')
        self.assertEqual(self.churn(30, venue='bolshoy')['period']['slowing'], 0,
                         'в Большом 4 -> 0: перестал ходить, а не стал реже')
        self.assertEqual(self.churn(30, venue='ligovskiy')['period']['slowing'], 0,
                         'в Лиговском раньше не ходил')
        period, meta = self.ctx(venue='ligovskiy')
        self.assertEqual(
            ga.churn_guests(self.store, period, meta, 'slowing', 30, 'ligovskiy')['total'], 0)


class TestVenue(ChurnBase):
    GUESTS = {
        'V': [('2026-02-20', 'bolshoy', 1000.0), ('2026-03-15', 'ligovskiy', 1000.0)],
        'W': [('2026-02-01', 'bolshoy', 1000.0)],
        'Z': [('2026-05-20', 'ligovskiy', 1000.0)],
    }

    def test_bar_as_separate_venue(self):
        net = self.churn(30)['period']
        bol = self.churn(30, venue='bolshoy')['period']
        lig = self.churn(30, venue='ligovskiy')['period']
        self.assertEqual((net['start_alive'], net['died'], net['end_alive']), (2, 1, 1),
                         'в сети V остался (был в Лиговском 15.03), W ушёл')
        self.assertEqual((bol['start_alive'], bol['died'], bol['end_alive']), (2, 2, 0),
                         'из Большого ушли оба')
        self.assertEqual((lig['new'], lig['end_alive']), (1, 1), 'в Лиговском V — новый')

    def test_bar_without_late_checks_still_loses_guests(self):
        """Срез — последний полный день сети, а не последний чек бара (Большой: 20.02)."""
        bol = self.churn(30, venue='bolshoy')['period']
        self.assertEqual((bol['state'], bol['asof']), ('complete', '2026-03-31'))

    def test_venue_series_starts_with_first_check_of_the_bar(self):
        lig = self.churn(30, venue='ligovskiy', rng=('2026-01-01', '2026-03-31'),
                         step='month')['series']
        self.assertEqual(lig[0]['p_start'], '2026-03-01', 'первый чек Лиговского — 15.03')


class TestDataTo(ChurnBase):
    def test_partial_day_is_not_data(self):
        """Дневной пересинк приносит неполный сегодняшний день — его в срез не берём."""
        with mock.patch('core.msk_time.business_today', return_value=date(2026, 5, 20)):
            d = self.churn(30, 'month', '2026-05-15')
        self.assertEqual(d['data_to'], '2026-05-19')
        self.assertEqual((d['period']['asof'], d['period']['new']), ('2026-05-19', 0),
                         'H пришёл 20.05 — этот день ещё не закончен')

    def test_meta_without_receipts(self):
        self.assertIsNone(ga.data_to({'coverage_to': None}))

    def test_page_opens_on_the_last_full_day(self):
        """Период при открытии страницы — где последний полный день, а не «сегодня»."""
        with mock.patch('core.msk_time.business_today', return_value=date(2026, 6, 1)):
            self.assertEqual(ga.last_full_day(self.store), '2026-05-20',
                             '1 июня: последний чек 20.05 — страница откроет май, а не пустой июнь')
        with mock.patch('core.msk_time.business_today', return_value=date(2026, 5, 20)):
            self.assertEqual(ga.last_full_day(self.store), '2026-05-19',
                             'неполный сегодняшний день не считается')


class TestEmptyStore(ChurnBase):
    GUESTS = {}

    def test_empty_store_does_not_crash(self):
        d = self.churn(30)
        self.assertEqual((d['series'], d['period'], d['data_to']), ([], None, None))
        self.assertEqual(d['leavers']['total'], 0)
        self.assertIsNone(d['return_gaps'])
        period, meta = self.ctx()
        for group in ga.CHURN_GUEST_GROUPS:
            self.assertFalse(ga.churn_guests(self.store, period, meta, group)['total'], group)
        self.assertIsNone(ga.last_full_day(self.store), 'без чеков страница откроет сегодня')


class TestLtvOnDate(ChurnBase):
    """LTV на дату (§8): суммы по чекам не позже среза, LTV = средний чек × чеков на гостя."""

    def ltv(self, anchor='2026-03-15', period_type='month', venue=None, step=None, rng=None):
        period, meta = self.ctx(period_type, anchor, venue, rng)
        return ga.ltv(self.store, period, meta, venue, step)

    def test_march_numbers_and_structure(self):
        d = self.ltv()
        self.assertEqual(d['asof'], '2026-03-31')
        life = d['lifetime']
        self.assertEqual((life['guests'], life['revenue'], life['avg_ltv']), (7, 15500, 2214),
                         'A-G; H пришёл 20.05 — после среза')
        self.assertEqual((life['checks'], life['avg_check'], life['checks_per_guest']),
                         (13, 1192, 1.86))
        # Произведение показанных сомножителей расходится с LTV на рубли — оговорка в UI.
        self.assertEqual(round(life['avg_check'] * life['checks_per_guest']), 2217)

    def test_series_and_decomposition(self):
        rows = {r['p_start'][:7]: r
                for r in self.ltv(rng=('2025-12-01', '2026-03-31'), step='month')['series']}
        feb, mar = rows['2026-02'], rows['2026-03']
        self.assertEqual((feb['ltv'], feb['avg_check'], feb['checks_per_guest']), (1600, 1000, 1.6))
        self.assertEqual((mar['delta'], mar['check_effect'], mar['frequency_effect']),
                         (614, 332, 282), 'чек вырос с 1 000 до 1 192, частота — с 1,60 до 1,86')
        self.assertEqual((feb['delta'], feb['check_effect'], feb['frequency_effect']),
                         (-400, 0, -400), 'новые A и B разбавили частоту')
        self.assertIsNone(rows['2025-12']['delta'], 'у первой точки ряда нет предыдущей')
        for row in rows.values():
            if row['delta'] is not None:
                self.assertEqual(row['check_effect'] + row['frequency_effect'], row['delta'])

    def test_past_period_ignores_later_receipts(self):
        before = self.ltv()
        with self.store.conn() as conn:
            conn.execute("INSERT INTO receipts (open_date, store, order_num, guest_id, revenue, "
                         "discount, full_sum) VALUES ('2026-04-10', 'bolshoy', '9', '79000', "
                         "5000, 0, 5000)")
            conn.commit()
        after = self.ltv()
        self.assertEqual(after['lifetime'], before['lifetime'],
                         'чек 10.04 не должен менять LTV на 31.03')
        self.assertEqual(after['by_venue'], before['by_venue'])

    def test_series_by_weeks_of_the_month(self):
        """Ряд — выбранный месяц по неделям; последняя точка — LTV на дату среза плиток."""
        d = self.ltv()
        self.assertEqual(d['step'], 'week')
        self.assertEqual([r['p_start'] for r in d['series']][:2], ['2026-03-01', '2026-03-02'])
        self.assertEqual(d['series'][-1]['ltv'], d['lifetime']['avg_ltv'])

    def test_partial_and_future_rows(self):
        rows = {r['p_start'][:7]: r
                for r in self.ltv(rng=('2026-04-01', '2026-06-30'), step='month')['series']}
        self.assertEqual((rows['2026-05']['state'], rows['2026-05']['asof']),
                         ('partial', '2026-05-20'))
        self.assertEqual(rows['2026-06']['state'], 'future')
        self.assertIsNone(rows['2026-06']['ltv'])
        self.assertEqual(self.ltv('2026-06-15')['asof'], '2026-05-20',
                         'будущий период: LTV на последний полный день данных')

    def test_bar_and_summary(self):
        net, bol = self.ltv(), self.ltv(venue='bolshoy')
        self.assertEqual(bol['lifetime'], net['lifetime'], 'все чеки витрины — в Большом')
        self.assertEqual(bol['by_venue'], [], 'сравнение баров — только для всей сети')
        self.assertTrue(net['by_venue'])
        period, meta = self.ctx()
        summary = ga.summary(self.store, period, meta)
        self.assertEqual((summary['avg_ltv'], summary['avg_ltv_asof']), (2214, '2026-03-31'))


class TestCohortTotalsOnDate(ChurnBase):
    """§2 и §6 по дату среза (2026-10-27): чек после среза не меняет прошлый период."""

    def snapshot(self, anchor='2026-03-15'):
        period, meta = self.ctx('month', anchor)
        life = {c['cohort']: c
                for c in ga.lifecycle_cohorts(self.store, period, meta)['cohorts']}
        rev = {c['cohort']: c
               for c in ga.cohort_revenue(self.store, period, meta)['cohorts']}
        return life, rev

    def test_later_receipt_does_not_change_past_cohorts(self):
        life, rev = self.snapshot()
        self.assertEqual(life['2026-02']['order2_pct'], 50.0, 'к 31.03 два чека у A, один у B')
        self.assertEqual((rev['2026-02']['revenue'], rev['2026-02']['ltv']), (3500, 1750))
        with self.store.conn() as conn:   # B возвращается 10.04 — после среза марта
            conn.execute("INSERT INTO receipts (open_date, store, order_num, guest_id, revenue, "
                         "discount, full_sum) VALUES ('2026-04-10', 'bolshoy', '9', '79001', "
                         "5000, 0, 5000)")
            conn.commit()
        life, rev = self.snapshot()
        self.assertEqual(life['2026-02']['order2_pct'], 50.0)
        self.assertEqual(rev['2026-02']['revenue'], 3500)
        life_may, rev_may = self.snapshot('2026-05-15')
        self.assertEqual(life_may['2026-02']['order2_pct'], 100.0, 'срез мая чек 10.04 видит')
        self.assertEqual(rev_may['2026-02']['revenue'], 8500)


class TestLtvEmptyStore(ChurnBase):
    GUESTS = {}

    def test_empty_store(self):
        period, meta = self.ctx()
        d = ga.ltv(self.store, period, meta)
        self.assertEqual((d['asof'], d['series'], d['lifetime']['guests']), (None, [], 0))
        self.assertIsNone(d['lifetime']['avg_check'])
        self.assertIsNone(d['lifetime']['avg_ltv'], 'без гостей среднего нет — не 0 ₽')


class TestParams(unittest.TestCase):
    def test_dead_days(self):
        self.assertEqual(ga.parse_dead_days('90'), 90)
        self.assertEqual(ga.parse_dead_days(60), 60)
        for bad in (None, '', '45', 'abc', '30.5', '-30'):
            self.assertEqual(ga.parse_dead_days(bad), ga.CHURN_DEAD_DAYS_DEFAULT, bad)

    def test_series_step_by_length(self):
        """Шаг по умолчанию: до 7 дней — дни, до 92 — недели, до 5 лет — месяцы, дальше годы."""
        def step(start, end, raw=None):
            return ga.series_step(ga.period_from_range(date.fromisoformat(start),
                                                       date.fromisoformat(end)), raw)
        self.assertEqual(step('2026-03-02', '2026-03-08'), 'day')
        self.assertEqual(step('2026-03-02', '2026-03-09'), 'week', '8 дней')
        self.assertEqual(step('2026-01-01', '2026-04-02'), 'week', '92 дня')
        self.assertEqual(step('2026-01-01', '2026-04-03'), 'month', '93 дня')
        self.assertEqual(step('2021-01-01', '2026-01-01'), 'month', '1 827 дней — пять лет')
        self.assertEqual(step('2021-01-01', '2026-01-02'), 'year')
        self.assertEqual(step('2026-01-01', '2026-12-31', 'week'), 'week', 'шаг из запроса')
        for bad in ('quarter', 'x', '', None):
            self.assertEqual(step('2026-03-01', '2026-03-31', bad), 'week', bad)

    def test_too_many_steps_is_a_request_error(self):
        """Ровно SERIES_STEPS_MAX точек — можно, на одну больше — ParamError (ответ 400)."""
        start = date(2026, 1, 1)
        edge = ga.period_from_range(start, start + timedelta(days=ga.SERIES_STEPS_MAX - 1))
        self.assertEqual(len(ga.range_steps(edge, 'day')), ga.SERIES_STEPS_MAX)
        over = ga.period_from_range(start, start + timedelta(days=ga.SERIES_STEPS_MAX))
        with self.assertRaises(ga.ParamError) as caught:
            ga.range_steps(over, 'day')
        self.assertIn('Слишком много точек', str(caught.exception))
        self.assertTrue(issubclass(ga.ParamError, ValueError))


class RouteMixin:
    """Flask test client с маршрутами «Маркетинга» на временной витрине теста (кэш очищен)."""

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


class TestCohortMonths(RouteMixin, ChurnBase):
    """Когорты, «Возвраты» и тренд товаров — по месяцам выбранного периода (ответ владельца Р8)."""

    def test_months_of_the_period(self):
        period, meta = self.ctx(rng=('2026-01-10', '2026-03-31'))
        self.assertEqual(ga.cohort_months(period, meta), ['2026-03', '2026-02', '2026-01'])

    def test_one_month_falls_back_to_twelve(self):
        """Таблица из одной когорты ничего не сравнивает — последние 12 месяцев."""
        period, meta = self.ctx()
        months = ga.cohort_months(period, meta)
        self.assertEqual((len(months), months[0], months[-1]), (12, '2026-03', '2025-04'))

    def test_months_stop_at_the_cut_off(self):
        """Срез — последний полный день данных (20.05): месяцы после него — не когорты."""
        period, meta = self.ctx(rng=('2026-04-01', '2026-12-31'))
        self.assertEqual(ga.cohort_months(period, meta), ['2026-05', '2026-04'])

    def test_route_shows_only_months_of_the_period(self):
        response = self.client.get('/api/guests/retention', query_string={
            'date_from': '2026-01-01', 'date_to': '2026-02-28'})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        cohorts = [c['cohort'] for c in response.get_json()['data']['cohorts']]
        self.assertEqual(cohorts, ['2026-02', '2026-01'], 'C и F — январь, A и B — февраль')


class TestChurnRoute(RouteMixin, ChurnBase):
    def get(self, **params):
        query = dict({'period_type': 'month', 'anchor': '2026-03-15'}, **params)
        response = self.client.get('/api/guests/churn', query_string=query)
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        return response.get_json()['data']

    def test_threshold_is_echoed_and_cache_keeps_thresholds_apart(self):
        x30 = self.get()
        x60 = self.get(dead_days='60')
        self.assertEqual((x30['dead_days'], x30['period']['churn_pct']), (30, 66.7))
        self.assertEqual((x60['dead_days'], x60['period']['churn_pct']), (60, 40.0),
                         'один расчёт на все пороги в кэше — отдаётся запрошенный')
        self.assertEqual(x60['choices'], list(ga.CHURN_DEAD_DAYS_CHOICES))

    def test_bad_params_fall_back(self):
        d = self.get(dead_days='45', step='quarter')
        self.assertEqual(d['dead_days'], 30)
        self.assertEqual((d['step'], len(d['series'])), ('week', 6),
                         'неизвестный шаг — по длине периода: март по неделям')

    def test_heavy_calculations_run_one_at_a_time(self):
        """Шесть запросов вкладки разом не делят GIL: расчёт идёт под замком процесса."""
        seen = []
        real_all, real_guests = ga.churn_all, ga.churn_guests

        def spy_all(*args):
            seen.append(('churn_all', self.rg._CHURN_CALC_LOCK.locked()))
            return real_all(*args)

        def spy_guests(*args):
            seen.append(('churn_guests', self.rg._CHURN_CALC_LOCK.locked()))
            return real_guests(*args)

        with mock.patch.object(ga, 'churn_all', spy_all), \
                mock.patch.object(ga, 'churn_guests', spy_guests):
            self.get(step='month')
            response = self.client.get('/api/guests/churn-guests', query_string={
                'period_type': 'month', 'anchor': '2026-03-15', 'group': 'left'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(seen, [('churn_all', True), ('churn_guests', True)])
        self.assertFalse(self.rg._CHURN_CALC_LOCK.locked(), 'замок отпущен после расчёта')

    def range_get(self, path='/api/guests/churn', **params):
        """Запрос со своим отрезком дат — как страница с общей полосой (без period_type)."""
        response = self.client.get(path, query_string=params)
        return response.status_code, response.get_json()

    def test_custom_range_is_the_chart(self):
        """Свой отрезок 01.10.2025–31.03.2026: плитки — весь отрезок, график — он же по шагам."""
        status, body = self.range_get(date_from='2025-10-01', date_to='2026-03-31')
        self.assertEqual(status, 200, body)
        d = body['data']
        self.assertEqual((body['meta']['p_start'], body['meta']['p_end']),
                         ('2025-10-01', '2026-03-31'))
        self.assertEqual((d['period']['p_start'], d['period']['p_end']), ('2025-10-01', '2026-03-31'))
        self.assertEqual((d['prev']['p_start'], d['prev']['p_end']), ('2025-04-02', '2025-09-30'),
                         'прошлый — 182 дня перед выбранным')
        self.assertEqual(d['step'], 'month', '182 дня — по месяцам')
        self.assertEqual([r['p_start'] for r in d['series']],
                         ['2025-12-01', '2026-01-01', '2026-02-01', '2026-03-01'],
                         'месяцы до первого чека витрины (01.12.2025) отброшены')
        status, body = self.range_get(date_from='2025-10-01', date_to='2026-03-31', step='week')
        weeks = body['data']['series']
        self.assertEqual((weeks[0]['p_start'], weeks[-1]['p_start'], weeks[-1]['p_end'], len(weeks)),
                         ('2025-12-01', '2026-03-30', '2026-03-31', 18),
                         'недели с понедельника 01.12.2025; последняя обрезана 31.03')
        self.assertTrue(weeks[-1]['clipped'])

    def test_range_errors_are_400(self):
        status, body = self.range_get(date_from='2026-03-31', date_to='2026-03-01')
        self.assertEqual(status, 400)
        self.assertIn('позже', body['error'])
        status, body = self.range_get(date_from='2026-03-01')
        self.assertEqual(status, 400, 'одна дата из двух')
        status, body = self.range_get(date_from='2025-01-01', date_to='2026-05-20', step='day')
        self.assertEqual(status, 400)
        self.assertIn('Слишком много точек', body['error'])

    def test_old_quarter_link_still_opens(self):
        """Ссылка со старым period_type=quarter — те же даты своим периодом."""
        d = self.get(period_type='quarter', anchor='2026-02-01')
        self.assertEqual((d['period']['p_start'], d['period']['p_end']), ('2026-01-01', '2026-03-31'))
        self.assertEqual(d['period']['new_died'], 2)

    def test_ltv_route_reads_step(self):
        status, body = self.range_get('/api/guests/ltv', date_from='2026-01-01',
                                      date_to='2026-03-31', step='month')
        self.assertEqual(status, 200, body)
        self.assertEqual([r['p_start'] for r in body['data']['series']],
                         ['2026-01-01', '2026-02-01', '2026-03-01'])
        self.assertEqual(body['data']['step'], 'month')


class TestChurnGuests(ChurnBase):
    """Гости плиток поимённо (кликабельные плитки, 2026-10-30): список = счётчик плитки."""

    def guests(self, group, dead_days=30, anchor='2026-03-15', period_type='month', bucket=None):
        period, meta = self.ctx(period_type, anchor)
        return ga.churn_guests(self.store, period, meta, group, dead_days, bucket=bucket)

    def test_every_list_matches_its_tile(self):
        for anchor, period_type in (('2026-03-15', 'month'), ('2026-02-01', 'quarter'),
                                    ('2026-05-15', 'month'), ('2026-01-15', 'month')):
            for dead_days in ga.CHURN_DEAD_DAYS_CHOICES:
                d = self.churn(dead_days, period_type, anchor)
                p = d['period']
                tiles = {'left': p['died'] + p['new_died'], 'reactivated': p['reactivated'],
                         'new': p['new'], 'newbie_no_return': p['newbie_no_return'],
                         'slowing': p['slowing']}
                for group, count in tiles.items():
                    got = self.guests(group, dead_days, anchor, period_type)['total']
                    self.assertEqual(got, count, (anchor, period_type, dead_days, group))
                for b in d['leavers']['buckets']:
                    got = self.guests('left', dead_days, anchor, period_type, b['segment'])['total']
                    self.assertEqual(got, b['count'], (anchor, dead_days, b['segment']))

    def test_march_rows(self):
        left = self.guests('left')['guests']
        self.assertEqual([(g['name'], g['visits_total'], g['damage_month'], g['ltv']) for g in left],
                         [('F', 3, 250, 3000), ('B', 1, 83, 1000)], 'по ущербу в месяц')
        self.assertEqual([g['name'] for g in self.guests('left', bucket='1')['guests']], ['B'])
        back = self.guests('reactivated')['guests']
        self.assertEqual([(g['name'], g['pause_days'], g['visits_period'], g['revenue_period'])
                          for g in back], [('C', 78, 1, 1500)], '01.01 → 20.03 — пауза 78 дней')
        new = self.guests('new')['guests']
        self.assertEqual([(g['name'], g['first_visit'], g['revenue_period']) for g in new],
                         [('D', '2026-03-10', 3000), ('G', '2026-03-28', 1500)], 'по выручке')
        self.assertEqual([g['name'] for g in self.guests('newbie_no_return')['guests']], ['G'])

    def test_newbie_list_waits_for_maturity(self):
        d = self.guests('newbie_no_return', 60)
        self.assertEqual((d['mature'], d['total'], d['guests'], d['matures_on']),
                         (False, None, [], '2026-05-30'), '31.03 + 60 — позже 20.05')

    def test_params(self):
        self.assertEqual(ga.parse_churn_group('LEFT'), 'left')
        for bad in (None, '', 'died', 'all'):
            with self.assertRaises(ValueError):
                ga.parse_churn_group(bad)
        self.assertEqual(ga.parse_leaver_bucket('9 '), '9+', 'плюс в адресе приходит пробелом')
        self.assertIsNone(ga.parse_leaver_bucket(''))
        with self.assertRaises(ValueError):
            ga.parse_leaver_bucket('10+')
        with self.assertRaises(ValueError):
            self.guests('new', bucket='1')


class TestFavoriteStore(ChurnBase):
    """Любимая точка ушедшего во всей сети — какой бар его возвращает (правило §11)."""
    GUESTS = {
        'P': [('2026-01-10', 'bolshoy', 1000.0), ('2026-01-20', 'ligovskiy', 1000.0),
              ('2026-02-05', 'ligovskiy', 1000.0)],
        'Q': [('2026-02-10', 'ligovskiy', 1000.0), ('2026-02-12', 'bolshoy', 1000.0)],
        'R': [('2026-02-20', 'varshavskaya', 1000.0)] +
             [(d, 'kremenchugskaya', 1000.0) for d in ('2026-05-01', '2026-05-05', '2026-05-10')],
        'Z': [('2026-05-20', 'bolshoy', 1000.0)],
    }

    def left(self, venue=None):
        period, meta = self.ctx(venue=venue)
        return ga.churn_guests(self.store, period, meta, 'left', 30, venue)['guests']

    def test_network_rows_carry_favorite_store(self):
        fav = {g['name']: (g['favorite_store'], g['favorite_store_name']) for g in self.left()}
        self.assertEqual(fav['P'], ('ligovskiy', 'Лиговский'), '2 дня в Лиговском против 1')
        self.assertEqual(fav['Q'][0], 'bolshoy', 'поровну — первый по порядку заведений')
        self.assertEqual(fav['R'][0], 'varshavskaya',
                         'по дату среза: майские визиты на Кременчугской ещё не случились')
        self.assertEqual(set(fav), {'P', 'Q', 'R'})

    def test_bar_rows_have_no_favorite_store(self):
        rows = self.left('ligovskiy')
        self.assertTrue(rows)
        self.assertEqual({(g['favorite_store'], g['favorite_store_name']) for g in rows},
                         {(None, None)}, 'с баром все визиты в нём — колонка не нужна')


class TestChurnGuestSort(unittest.TestCase):
    """Порядок списка гостей плитки по колонке — те же правила, что у таблиц страницы."""

    ROWS = [
        {'name': 'Яна', 'ltv': 500, 'last_visit': '2026-03-01', 'visits_prev': 6, 'visits_recent': 2},
        {'name': None, 'ltv': 900, 'last_visit': '2026-01-10', 'visits_prev': 4, 'visits_recent': 2},
        {'name': 'ёлка', 'ltv': None, 'last_visit': '2026-02-01', 'visits_prev': None, 'visits_recent': 1},
        {'name': 'Ева', 'ltv': 500, 'last_visit': '2026-02-20', 'visits_prev': 3, 'visits_recent': 3},
        {'name': 'Bob', 'ltv': 700, 'last_visit': None, 'visits_prev': 5, 'visits_recent': 1},
    ]

    def order(self, key, direction):
        return [self.ROWS.index(g) for g in ga.sort_churn_guests(self.ROWS, key, direction)]

    def test_numbers_empty_last_and_ties_keep_order(self):
        self.assertEqual(self.order('ltv', 'desc'), [1, 4, 0, 3, 2])
        self.assertEqual(self.order('ltv', 'asc'), [0, 3, 4, 1, 2], 'пустое внизу и по возрастанию')

    def test_text_like_page(self):
        """Без регистра, «ё» как «е», кириллица перед латиницей, без имени — внизу."""
        self.assertEqual(self.order('name', 'asc'), [3, 2, 0, 4, 1])
        self.assertEqual(self.order('name', 'desc'), [4, 0, 2, 3, 1])
        names = ['Bob', '7 пятниц', 'Ёж', 'арбуз', '"Кавычки"', 'Ева', 'ель']
        self.assertEqual(sorted(names, key=ga._ru_text_key),
                         ['"Кавычки"', '7 пятниц', 'арбуз', 'Ева', 'Ёж', 'ель', 'Bob'],
                         'как Intl.Collator("ru"): знаки, цифры, кириллица, латиница')

    def test_dates_and_drop(self):
        self.assertEqual(self.order('last_visit', 'desc'), [0, 3, 2, 1, 4])
        self.assertEqual(self.order('visits_drop', 'desc'), [0, 4, 1, 3, 2])

    def test_no_key_and_input_untouched(self):
        before = list(self.ROWS)
        self.assertEqual(self.order(None, None), [0, 1, 2, 3, 4])
        ga.sort_churn_guests(self.ROWS, 'ltv', 'desc')
        self.assertEqual(self.ROWS, before)

    def test_parse(self):
        self.assertEqual(ga.parse_churn_sort(None, None), (None, None))
        self.assertEqual(ga.parse_churn_sort('name', ''), ('name', 'asc'))
        self.assertEqual(ga.parse_churn_sort('ltv', None), ('ltv', 'desc'))
        self.assertEqual(ga.parse_churn_sort('first_visit', 'ASC'), ('first_visit', 'asc'))
        for raw in (('phone', None), ('ltv', 'up'), ('', 'asc')):
            with self.assertRaises(ValueError):
                ga.parse_churn_sort(*raw)


class TestChurnGuestsRoute(RouteMixin, ChurnBase):
    GUESTS = SLOWING

    def get(self, **params):
        query = dict({'period_type': 'month', 'anchor': '2026-03-15'}, **params)
        return self.client.get('/api/guests/churn-guests', query_string=query)

    def test_json_limit_and_counter(self):
        response = self.get(group='slowing', dead_days='90', limit='2')
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        d = response.get_json()['data']
        self.assertEqual((d['group'], d['total'], d['returned'], d['limit'], d['dead_days']),
                         ('slowing', 3, 2, 2, 90))
        self.assertEqual([g['name'] for g in d['guests']], ['S1', 'BND'], 'самые ценные сверху')
        churn = self.client.get('/api/guests/churn', query_string={
            'period_type': 'month', 'anchor': '2026-03-15', 'dead_days': '90'}).get_json()
        self.assertEqual(churn['data']['period']['slowing'], d['total'], 'плитка = список')

    def test_default_threshold_and_full_list(self):
        d = self.get(group='slowing').get_json()['data']
        self.assertEqual((d['dead_days'], d['total'], d['returned'], d['limit']), (30, 1, 1, None))

    def test_bucket_with_plus(self):
        d = self.get(group='left', dead_days='90', bucket='9+').get_json()['data']
        self.assertEqual((d['bucket'], d['total']), ('9+', 0))

    def test_csv_is_whole_list(self):
        response = self.get(group='slowing', dead_days='90', limit='1', export='csv')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.mimetype.startswith('text/csv'))
        self.assertIn('churn_slowing_2026-03-31_90d.csv',
                      response.headers['Content-Disposition'])
        body = response.get_data().decode('utf-8-sig').strip().splitlines()
        self.assertEqual(body[0].split(';')[:4], ['Телефон', 'Карта', 'Имя', 'Любимая точка'])
        self.assertEqual(len(body), 1 + 3, 'выгрузка — весь список, limit не действует')

    def test_sort_whole_group_before_limit(self):
        """sort — порядок ВСЕЙ группы, потом limit: иначе сортировались бы только самые ценные."""
        base = self.get(group='slowing', dead_days='90').get_json()['data']
        names = [g['name'] for g in base['guests']]
        self.assertEqual((base['sort'], base['dir']), (None, None))
        d = self.get(group='slowing', dead_days='90', sort='name', limit='2').get_json()['data']
        self.assertEqual([g['name'] for g in d['guests']], sorted(names)[:2])
        self.assertEqual((d['sort'], d['dir'], d['total'], d['returned']), ('name', 'asc', 3, 2))
        d = self.get(group='slowing', dead_days='90', sort='last_visit', dir='asc').get_json()['data']
        visits = [g['last_visit'] for g in d['guests']]
        self.assertEqual(visits, sorted(visits))
        # У всех троих визитов стало на 2 меньше: равные остаются в порядке «самые ценные».
        d = self.get(group='slowing', dead_days='90', sort='visits_drop').get_json()['data']
        self.assertEqual({g['visits_prev'] - g['visits_recent'] for g in d['guests']}, {2})
        self.assertEqual([g['name'] for g in d['guests']], names)
        self.assertEqual(d['dir'], 'desc', 'числа без dir — сначала большие')

    def test_csv_follows_sort(self):
        response = self.get(group='slowing', dead_days='90', sort='name', dir='desc', export='csv')
        self.assertEqual(response.status_code, 200)
        rows = response.get_data().decode('utf-8-sig').strip().splitlines()[1:]
        names = [r.split(';')[2] for r in rows]
        self.assertEqual(names, sorted(names, reverse=True))

    def test_bad_sort_is_400(self):
        for params, word in (({'sort': 'phone'}, 'sort'), ({'sort': 'name', 'dir': 'up'}, 'dir'),
                             ({'dir': 'asc'}, 'dir')):
            response = self.get(group='slowing', **params)
            self.assertEqual(response.status_code, 400, params)
            self.assertIn(word, response.get_json()['error'], params)

    def test_bad_params_are_400(self):
        for params, word in (({'group': 'slowing', 'limit': '0'}, 'limit'),
                             ({'group': 'slowing', 'limit': '1.5'}, 'limit'),
                             ({}, 'group'), ({'group': 'died'}, 'group'),
                             ({'group': 'left', 'bucket': '10+'}, 'bucket'),
                             ({'group': 'new', 'bucket': '1'}, 'bucket')):
            response = self.get(**params)
            self.assertEqual(response.status_code, 400, params)
            self.assertIn(word, response.get_json()['error'], params)


if __name__ == '__main__':
    unittest.main()
