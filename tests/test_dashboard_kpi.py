# -*- coding: utf-8 -*-
"""
Карточка «KPI» дашборда (2026-12-14): core/dashboard_kpi.py и POST /api/dashboard-kpi.

Что защищают тесты:

1. Факты бара (bar_metrics) - те же ключи и формулы, что у сотрудника
   (routes/employee._build_kpi_metrics): KpiCalculator читает их одинаково, новая
   метрика каталога не превратится у бара молча в ноль.

2. Расчёт: дни бара - только дни с ЗАКРЫТОЙ кассовой сменой (продажи, новые карты и
   скидки других дней не входят); штучные показатели - на смену;
   % = (факт − мин) / (цель − мин) × 100 в границах 0…200; KPI = среднее %; «Все бары»
   и несколько месяцев - среднее «бар × месяц», взвешенное по сменам; бар без целей в
   итог не входит и называется в предупреждении.

3. Статусы без процента: no_targets, no_shifts, too_long - с понятным сообщением. Смены
   проверяются раньше целей: бар без закрытых смен (Марата до открытия 11.12.2026) -
   «нет закрытых смен», а не «без целей»; «цели не заданы» - только у бара, который
   работал (2026-12-14 (4)).

4. Вкладки: «Итого» «Показателей» и «Баров» = число карточки; подписи «факт · цель ·
   мин»; «Сотрудники» - личный KPI тех, кто работал на баре (как «Расчёт ЗП»).

5. Запросы iiko «склад × день» берут те же фильтры, что запросы KPI сотрудника;
   маршрут: валидация, общий кэш карточки и вкладок, сбой iiko -> 502 без кэша.

Сеть не трогается: iiko замокан, цели - временный файл. Числа в ожиданиях
посчитаны вручную в комментариях.

Запуск:
    py -3 -X utf8 -m unittest -v tests.test_dashboard_kpi
"""

import json
import os
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from flask import Flask

REPO_ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, REPO_ROOT)

from core import dashboard_details as details  # noqa: E402
from core import dashboard_kpi as dk  # noqa: E402
from core.kpi_calculator import (  # noqa: E402
    AVAILABLE_METRICS, KpiCalculator, KpiTargetsReader, discount_of, is_dish_based,
)
from core.olap_reports import OlapReports  # noqa: E402
from extensions import DASHBOARD_OLAP_CACHE  # noqa: E402
from routes import dashboard as dashboard_routes  # noqa: E402
from routes.analysis import analysis_bp  # noqa: E402
from routes.dashboard import dashboard_bp  # noqa: E402
from routes.employee import _build_kpi_metrics, employee_bp  # noqa: E402

BOL, LIG = "Большой пр. В.О", "Лиговский"
KREM, MARATA = "Пивная культура", "Паб Культура Марата"   # имена касс в сменах iiko
DEC = ("2026-12-01", "2026-12-07")
YANDEX = "ЯндексКарты Лагер"

# Цели декабря: как настоящие (карты и «ЯндексКарты Лагер» - на смену, доля розлива),
# пороги подобраны так, чтобы проценты считались в уме. Ноябрь - один KPI у Большого:
# для периода из двух месяцев с разными наборами KPI.
TARGETS = {
    "defaults": {"norm_shifts": 15, "kpi_pool": 15000, "max_ratio": 2},
    "months": {
        "2026-11": {
            "kpi_config": {"kpi1": {"metric": "draft_share", "name": "Доля розлива (%)"}},
            "Большой пр В.О.": {"kpi1": {"target": 70, "min": 60}},
        },
        "2026-12": {
            "kpi_config": {
                "kpi1": {"metric": "loyalty_cards_count", "name": "Новые карты лояльности (шт)",
                         "per_shift": True},
                "kpi2": {"metric": "draft_share", "name": "Доля розлива (%)"},
                "kpi3": {"metric": "yandex_lager_count", "name": "Скидки «ЯндексКарты Лагер» (шт)",
                         "per_shift": True},
            },
            "Большой пр В.О.": {"kpi1": {"target": 1, "min": 0.5}, "kpi2": {"target": 65, "min": 61},
                                "kpi3": {"target": 0.5, "min": 0}},
            "Лиговский": {"kpi1": {"target": 1, "min": 0.5}, "kpi2": {"target": 60, "min": 56},
                          "kpi3": {"target": 0.5, "min": 0}},
        },
    },
}


def make_calc(test, targets=None):
    """KpiCalculator на временном файле целей (удаляется после теста)."""
    fd, path = tempfile.mkstemp(suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(targets or TARGETS, f, ensure_ascii=False)
    test.addCleanup(os.remove, path)
    return KpiCalculator(KpiTargetsReader(path))


def sale(store, day, order, top, revenue, cost, dish="Пиво 0,5", qty=1, discount=0.0):
    """Строка единого запроса дашборда (load_dashboard_sales)."""
    return {"Store.Name": store, "OpenDate.Typed": day, "UniqOrderId.Id": order,
            "DishGroup.TopParent": top, "DishName": dish, "DishAmountInt": qty,
            "DishDiscountSumInt": revenue, "ProductCostBase.ProductCost": cost,
            "DiscountSum": discount}


def build_sales():
    rows = []
    # Большой: 10 чеков в день, в каждом розлив 640 и еда 360 -> доля розлива 64 %.
    for day in ("2026-11-29", "2026-11-30", "2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"):
        for i in range(10):
            order = f"b-{day}-{i}"
            rows.append(sale(BOL, day, order, "Напитки Розлив", 640, 160))
            rows.append(sale(BOL, day, order, "ЕДА", 360, 90, dish="Брискет"))
    # 5 декабря у Большого смена ещё не закрыта: эта продажа не должна попасть в KPI
    # (иначе доля розлива 25 600 / 139 999 = 18 % -> 0 %).
    rows.append(sale(BOL, "2026-12-05", "b-open", "ЕДА", 99999, 1))
    # Лиговский: розлив 500 и фасовка 500 -> доля розлива 50 % (ниже минимума 56).
    for day in ("2026-12-01", "2026-12-02", "2026-12-03"):
        for i in range(10):
            order = f"l-{day}-{i}"
            rows.append(sale(LIG, day, order, "Напитки Розлив", 500, 125))
            rows.append(sale(LIG, day, order, "Напитки Фасовка", 500, 250))
    return rows


SALES = build_sales()


def shift(location, day, hours=12.0, late=False):
    return {"date": day, "location": location, "hours": hours, "is_late": late, "revenue": 0}


# Закрытые кассовые смены сети: у Большого 29.11-04.12 (05.12 смена открыта), у
# Лиговского 01-02.12 (03.12 смены нет).
SHIFTS = ([shift(BOL, d) for d in ("2026-11-29", "2026-11-30", "2026-12-01", "2026-12-03", "2026-12-04")]
          + [shift(BOL, "2026-12-02", late=True)]
          + [shift(LIG, d, hours=10.0) for d in ("2026-12-01", "2026-12-02")])

# Кременчугская работала 01-02.12, но целей у неё нет: она - «цели не заданы» и называется
# в заметке. У Варшавской и Марата закрытых смен нет - «нет закрытых смен», без заметки.
NETWORK_SHIFTS = SHIFTS + [shift(KREM, d) for d in ("2026-12-01", "2026-12-02")]

# Счётчики «склад × день» декабря (ответы get_*_by_store_day).
LOYALTY = [
    {"store": BOL, "day": "2026-12-01", "phone": "p1"},
    {"store": BOL, "day": "2026-12-02", "phone": "p1"},   # тот же гость - одна карта
    {"store": BOL, "day": "2026-12-03", "phone": "p2"},
    {"store": BOL, "day": "2026-12-04", "phone": "p3"},
    {"store": BOL, "day": "2026-12-05", "phone": "p4"},   # день без закрытой смены
    {"store": LIG, "day": "2026-12-01", "phone": "p9"},
]
DISCOUNTS = [
    {"store": BOL, "day": "2026-12-01", "discount": YANDEX, "checks": 2},
    {"store": BOL, "day": "2026-12-02", "discount": YANDEX, "checks": 1},
    {"store": BOL, "day": "2026-12-03", "discount": "Orderia", "checks": 5},  # не та скидка
    {"store": LIG, "day": "2026-12-02", "discount": "Яндекс карты лагер", "checks": 1},  # другое написание
    {"store": LIG, "day": "2026-12-03", "discount": YANDEX, "checks": 4},     # день без смены
]


def extras_for(store=None):
    """Счётчики декабря; store - как у настоящего запроса с фильтром Store.Name."""
    keep = (lambda rows: [r for r in rows if r["store"] == store]) if store else (lambda rows: list(rows))
    return {"2026-12": {"loyalty": keep(LOYALTY), "discounts": keep(DISCOUNTS)}}


def build(test, venue, period=DEC, calc=None, store=None, shifts=SHIFTS):
    sales = SALES if venue == "all" else [r for r in SALES if r["Store.Name"] == store]
    return dk.build_dashboard_kpi(venue, period[0], period[1], sales, shifts,
                                  extras_for(store), calc or make_calc(test))


def kpis_of(payload, month="2026-12"):
    entry = next(m for m in payload["months"] if m["month"] == month)
    return {k["key"]: k for k in entry["kpis"]}


class Helpers(unittest.TestCase):
    """Мелкие правила: светофор, склонения, числа, какие счётчики нужны."""

    def test_kpi_status_same_table_as_js(self):
        # Та же таблица - в tests/test_dashboard_render.mjs (kpiStatus в analytics.js).
        table = [(250, "success"), (100, "success"), (99.9, "warning"), (50, "warning"),
                 (0.1, "warning"), (0, "danger"), (None, "neutral")]
        for percent, status in table:
            self.assertEqual(status, dk.kpi_status(percent), percent)

    def test_plural_and_numbers(self):
        self.assertEqual(["смена", "смены", "смен", "смен", "смена", "смены"],
                         [dk.plural(n, "смена", "смены", "смен") for n in (1, 3, 5, 11, 21, 22)])
        self.assertEqual("1 234,5", dk.fmt_num(1234.5, 1))
        self.assertEqual("4", dk.fmt_num(4.0, 1))       # лишние нули убираются
        self.assertEqual("1,6", dk.fmt_num(1.6, 1))
        self.assertEqual("0", dk.fmt_num(0, 1))
        self.assertEqual("—", dk.fmt_num(None))

    def test_extras_needed(self):
        conf = TARGETS["months"]["2026-12"]["kpi_config"]
        self.assertEqual({"loyalty", "discounts"}, dk.extras_needed(conf))
        self.assertEqual({"cancelled"}, dk.extras_needed({"kpi1": {"metric": "cancelled_count"}}))
        self.assertEqual(set(), dk.extras_needed({"kpi1": {"metric": "draft_share"}, "x": "мусор"}))
        # Каждый счётчик - существующий метод OlapReports.
        for method in dk.EXTRA_METHODS.values():
            self.assertTrue(callable(getattr(OlapReports, method, None)), method)

    def test_shift_venue_knows_cash_names(self):
        self.assertEqual("bolshoy", dk.shift_venue(BOL))
        self.assertEqual("kremenchugskaya", dk.shift_venue("Пивная культура"))  # имя кассы
        self.assertEqual("marata", dk.shift_venue("Паб Культура Марата"))


class BarMetrics(unittest.TestCase):
    """Факты бара - в ключах и формулах KPI сотрудника."""

    def test_same_keys_as_employee_metrics(self):
        employee = _build_kpi_metrics("X", {"summary": {}, "categories": {}}, 0, 0)
        self.assertEqual(set(employee), set(dk.bar_metrics([], [])))

    def test_every_catalog_metric_has_a_fact(self):
        metrics = dk.bar_metrics([], [])
        for metric in AVAILABLE_METRICS:
            if is_dish_based(metric):
                self.assertIn("dishes", metrics, metric)
            else:
                self.assertIn(metric, metrics, metric)
        self.assertTrue(any(discount_of(m) for m in AVAILABLE_METRICS), "в каталоге нет скидок")

    def test_values(self):
        rows = [
            sale(BOL, "2026-12-01", "o1", "Напитки Розлив", 600, 150, discount=100),
            sale(BOL, "2026-12-01", "o1", "ЕДА", 300, 100, dish="Брискет", qty=2),
            sale(BOL, "2026-12-01", "o2", "Напитки Фасовка", 200, 100),
            sale(BOL, "2026-12-01", "o3", "Крепкий алкоголь", 100, 25),
            sale(BOL, "2026-12-01", "o3", "НАБОРЫ", 100, 25),
        ]
        shifts = [shift(BOL, "2026-12-01", hours=10, late=True)]
        m = dk.bar_metrics(rows, shifts, plan_revenue=2600,
                           extras={"loyalty_cards": 2, "cancelled": 1, "discount_checks": {YANDEX: 3}})
        self.assertEqual(1300, m["total_revenue"])
        self.assertEqual(3, m["total_checks"])
        self.assertEqual(46.15, m["draft_share"])               # 600 / 1300
        self.assertEqual(15.38, m["other_share"])               # (100 крепкий + 100 наборы) / 1300
        self.assertEqual(1, m["food_checks"])                   # еда только в o1
        self.assertEqual(33.33, m["food_checks_share"])
        self.assertEqual(225.0, m["avg_markup"])                # (1300 − 400) / 400 × 100, в процентах
        self.assertEqual(7.14, m["discount_percent"])           # 100 / (1300 + 100)
        self.assertEqual(1300, m["revenue_per_shift"])
        self.assertEqual(130, m["revenue_per_hour"])
        self.assertEqual((1, 10.0, 1), (m["shifts_count"], m["work_hours"], m["late_count"]))
        self.assertEqual((2, 1), (m["loyalty_cards_count"], m["cancelled_count"]))
        self.assertEqual(50.0, m["plan_fact_percent"])          # 1300 / 2600
        self.assertEqual(3, m["yandex_lager_count"])
        self.assertEqual({"брискет": 2.0}, {k: v for k, v in m["dishes"]["count"].items() if "брискет" in k})

    def test_bar_extras_only_own_days(self):
        days = {"2026-12-01", "2026-12-02"}
        store_venue = lambda store: {BOL: "bolshoy", LIG: "ligovskiy"}.get(store)  # noqa: E731
        out = dk.bar_extras(extras_for()["2026-12"], "bolshoy", days, store_venue)
        self.assertEqual(1, out["loyalty_cards"])               # p1 дважды - одна карта
        self.assertEqual({YANDEX: 3}, out["discount_checks"])   # 2 + 1, Orderia 03.12 не в днях
        self.assertEqual(0, out["cancelled"])


class BuildSingleBar(unittest.TestCase):
    """Один бар: Большой, декабрь, 4 закрытые смены (01-04.12)."""

    def setUp(self):
        self.payload = build(self, "bolshoy", store=BOL)

    def test_card_percent(self):
        p = self.payload
        self.assertEqual("ok", p["status"])
        self.assertIsNone(p["message"])
        # Карты: {p1, p2, p3} = 3 за 4 смены = 0,75 -> (0,75 − 0,5) / (1 − 0,5) = 50 %;
        # розлив 64 % -> (64 − 61) / (65 − 61) = 75 %; «Лагер» 3 / 4 = 0,75 -> 0,75 / 0,5 = 150 %.
        # KPI = (50 + 75 + 150) / 3 = 91,7 %.
        self.assertEqual(91.7, p["percent"])
        self.assertEqual((4, 3), (p["shifts"], p["kpi_count"]))
        kpis = kpis_of(p)
        self.assertEqual([50.0, 75.0, 150.0], [kpis[k]["percent"] for k in ("kpi1", "kpi2", "kpi3")])
        self.assertEqual({"venue": "bolshoy", "name": BOL, "short": "ВО", "status": "ok",
                          "shifts": 4, "percent": 91.7}, p["bars"][0])

    def test_only_days_with_closed_shift(self):
        """05.12 (смена открыта): продажа 99 999 ₽ и новая карта p4 не учтены."""
        bar = kpis_of(self.payload)["kpi1"]["bars"][0]
        self.assertEqual((3, 4), (bar["fact_raw"], bar["shifts_divisor"]))
        self.assertEqual(64.0, kpis_of(self.payload)["kpi2"]["bars"][0]["fact"])
        dec = self.payload["months"][0]
        self.assertEqual((4, 4), (dec["bars"][0]["shifts"], dec["bars"][0]["days"]))

    def test_fact_texts(self):
        rows = {r["name"]: r for r in dk.section_kpi_metrics(self.payload)["rows"]}
        self.assertEqual("факт 3 шт · цель 4 · мин 2 (за 4 смены)",
                         rows["Новые карты лояльности (шт)"]["sub"])
        self.assertEqual("факт 64% · цель 65% · мин 61%", rows["Доля розлива (%)"]["sub"])
        self.assertEqual("факт 3 шт · цель 2 · мин 0 (за 4 смены)",
                         rows["Скидки «ЯндексКарты Лагер» (шт)"]["sub"])

    def test_metrics_section(self):
        sec = dk.section_kpi_metrics(self.payload)
        self.assertEqual(("kpi_metrics", "Показатели", "Показатели KPI бара"),
                         (sec["id"], sec["title"], sec["heading"]))
        self.assertEqual([50.0, 75.0, 150.0], [r["value"] for r in sec["rows"]])
        self.assertEqual({"value": 150.0, "max": 200, "mark": 100, "status": "success"}, sec["rows"][2]["meter"])
        self.assertEqual("warning", sec["rows"][0]["meter"]["status"])
        # Инвариант: «Итого» вкладки = число на карточке.
        self.assertEqual(("Итого", self.payload["percent"]), (sec["total"]["name"], sec["total"]["value"]))
        self.assertFalse(sec["additive"])
        self.assertEqual(dk.FORMULA_METRICS, sec["formula"])
        self.assertEqual("/goals", sec["link"]["href"])
        self.assertIsNone(sec["note"])

    def test_partial_targets_count_as_zero(self):
        """KPI без цели у бара - 0 %, как 0 ₽ премии у сотрудника («Расчёт ЗП»)."""
        targets = json.loads(json.dumps(TARGETS))
        del targets["months"]["2026-12"]["Большой пр В.О."]["kpi3"]
        p = build(self, "bolshoy", store=BOL, calc=make_calc(self, targets))
        self.assertEqual(41.7, p["percent"])                    # (50 + 75 + 0) / 3
        row = dk.section_kpi_metrics(p)["rows"][2]
        self.assertEqual((0.0, "цель для бара не задана"), (row["value"], row["sub"]))


class BuildNetwork(unittest.TestCase):
    """«Все бары»: Большой (4 смены) и Лиговский (2 смены); у трёх баров целей нет, из них
    работала только Кременчугская."""

    def setUp(self):
        self.payload = build(self, "all", shifts=NETWORK_SHIFTS)

    def test_weighted_by_shifts(self):
        p = self.payload
        # Лиговский: карты 1 / 2 = 0,5 -> 0 %; розлив 50 % < 56 -> 0 %; «Лагер» 1 / 2 -> 100 %
        # (4 чека 03.12 - день без смены). KPI 33,3 %.
        # Сеть: (91,67 × 4 + 33,33 × 2) / 6 = 72,2 %.
        self.assertEqual(("ok", 72.2, 6, 3), (p["status"], p["percent"], p["shifts"], p["kpi_count"]))
        bars = {b["venue"]: b for b in p["bars"]}
        self.assertEqual((91.7, 4), (bars["bolshoy"]["percent"], bars["bolshoy"]["shifts"]))
        self.assertEqual((33.3, 2), (bars["ligovskiy"]["percent"], bars["ligovskiy"]["shifts"]))
        self.assertEqual(("no_targets", None),
                         (bars["kremenchugskaya"]["status"], bars["kremenchugskaya"]["percent"]))
        for venue in ("varshavskaya", "marata"):
            self.assertEqual(("no_shifts", None), (bars[venue]["status"], bars[venue]["percent"]))
        # Показатель сети - тоже по сменам: карты (50 × 4 + 0 × 2) / 6 = 33,3 и т. д.
        kpis = kpis_of(p)
        self.assertEqual([33.3, 50.0, 133.3], [kpis[k]["percent"] for k in ("kpi1", "kpi2", "kpi3")])
        # В заметке - только бар, который работал без целей.
        self.assertEqual(["Без целей на декабрь 2026: Кременчугская - в итог сети не входят"],
                         p["warnings"])

    def test_sections(self):
        metrics = dk.section_kpi_metrics(self.payload)
        self.assertEqual("Показатели KPI сети", metrics["heading"])
        self.assertEqual(["ВО 50% · Лиг 0%", "ВО 75% · Лиг 0%", "ВО 150% · Лиг 100%"],
                         [r["sub"] for r in metrics["rows"]])
        self.assertEqual(72.2, metrics["total"]["value"])
        self.assertIn("Без целей на декабрь 2026", metrics["note"])

        bars = dk.section_kpi_bars(self.payload)
        self.assertEqual(("kpi_bars", "Бары"), (bars["id"], bars["title"]))
        self.assertEqual([(BOL, 91.7, "4 закрытые смены"), (LIG, 33.3, "2 закрытые смены"),
                          ("Кременчугская", None, "цели не заданы"),
                          ("Варшавская", None, "нет закрытых смен"), ("Марата", None, "нет закрытых смен")],
                         [(r["name"], r["value"], r["sub"]) for r in bars["rows"]])
        self.assertIsNone(bars["rows"][2]["meter"])
        # Инвариант: «Вся сеть» = число на карточке = «Итого» «Показателей».
        self.assertEqual(("Вся сеть", 72.2), (bars["total"]["name"], bars["total"]["value"]))
        self.assertEqual(dk.FORMULA_BARS, bars["formula"])

    def test_bar_without_shifts_is_not_without_targets(self):
        """Бар, который не работал (Марата до открытия 11.12.2026), - «нет закрытых смен».

        До 2026-12-14 (4) цели проверялись раньше смен, и заметка писала «Без целей на ноябрь
        2026: Марата - в итог сети не входят», хотя бар ещё не был открыт.
        """
        p = build(self, "all")                     # смены только у Большого и Лиговского
        self.assertEqual(("ok", 72.2, []), (p["status"], p["percent"], p["warnings"]))
        dec = p["months"][0]
        self.assertEqual({"kremenchugskaya": "no_shifts", "varshavskaya": "no_shifts", "marata": "no_shifts"},
                         {b["venue"]: b["status"] for b in dec["bars"] if b["status"] != "ok"})
        self.assertEqual(["нет закрытых смен"] * 3, [r["sub"] for r in dk.section_kpi_bars(p)["rows"][2:]])
        self.assertIsNone(dk.section_kpi_metrics(p)["note"])

    def test_store_rows_are_split_by_bar(self):
        """В сети строки делятся по Store.Name: у Большого те же 91,7 %, что при выборе бара."""
        single = build(self, "bolshoy", store=BOL)
        bars = {b["venue"]: b for b in self.payload["bars"]}
        self.assertEqual(single["percent"], bars["bolshoy"]["percent"])


class Periods(unittest.TestCase):
    """Несколько месяцев, длинный период, нет смен, нет целей."""

    def test_two_months_weighted_by_shifts(self):
        # Ноябрь (29-30.11, 2 смены): розлив 64 % -> (64 − 60) / (70 − 60) = 40 %.
        # Декабрь (01-02.12, 2 смены): карты {p1} 1 / 2 = 0,5 -> 0 %; розлив 75 %;
        # «Лагер» 3 / 2 = 1,5 -> 300 % -> потолок 200 %. Месяц (0 + 75 + 200) / 3 = 91,7 %.
        # Период: (40 × 2 + 91,67 × 2) / 4 = 65,8 %.
        p = build(self, "bolshoy", period=("2026-11-29", "2026-12-02"), store=BOL)
        self.assertEqual(("ok", 65.8, 4, 4), (p["status"], p["percent"], p["shifts"], p["kpi_count"]))
        self.assertEqual([("2026-11", 40.0, 2), ("2026-12", 91.7, 2)],
                         [(m["month"], m["percent"], m["shifts"]) for m in p["months"]])
        self.assertEqual([], p["warnings"])
        sec = dk.section_kpi_metrics(p)
        self.assertEqual(["Доля розлива (%), ноябрь 2026", "Новые карты лояльности (шт), декабрь 2026",
                          "Доля розлива (%), декабрь 2026", "Скидки «ЯндексКарты Лагер» (шт), декабрь 2026"],
                         [r["name"] for r in sec["rows"]])
        self.assertEqual([40.0, 0.0, 75.0, 200.0], [r["value"] for r in sec["rows"]])
        self.assertEqual(65.8, sec["total"]["value"])
        self.assertIn("взвешенное по сменам", sec["total"]["hint"])

    def test_month_without_targets_is_skipped_with_warning(self):
        # Лиговский работал 30.11, но на ноябрь целей нет - считается только декабрь (33,3 %).
        p = build(self, "ligovskiy", period=("2026-11-29", "2026-12-02"), store=LIG,
                  shifts=SHIFTS + [shift(LIG, "2026-11-30", hours=10.0)])
        self.assertEqual(("ok", 33.3), (p["status"], p["percent"]))
        self.assertEqual(["no_targets", "ok"], [m["status"] for m in p["months"]])
        self.assertEqual(["ноябрь 2026: цели не заданы, эти дни не учтены"], p["warnings"])

    def test_month_without_shifts_is_skipped_with_warning(self):
        # Тот же период, но в ноябре у Лиговского закрытых смен нет: месяц - «нет закрытых
        # смен», а не «цели не заданы» (смены проверяются первыми).
        p = build(self, "ligovskiy", period=("2026-11-29", "2026-12-02"), store=LIG)
        self.assertEqual(("ok", 33.3), (p["status"], p["percent"]))
        self.assertEqual(["no_shifts", "ok"], [m["status"] for m in p["months"]])
        self.assertEqual(["ноябрь 2026: нет закрытых смен, эти дни не учтены"], p["warnings"])

    def test_too_long(self):
        p = build(self, "all", period=("2026-09-01", "2026-12-14"))
        self.assertEqual(("too_long", None, [], []), (p["status"], p["percent"], p["months"], p["bars"]))
        self.assertEqual("KPI считается помесячно: период из 4 месяцев не считаем, выберите не длиннее 3",
                         p["message"])
        sec = dk.section_kpi_metrics(p)
        self.assertEqual(([], p["message"]), (sec["rows"], sec["error"]))

    def test_no_closed_shifts(self):
        p = build(self, "bolshoy", period=("2026-12-10", "2026-12-12"), store=BOL)
        self.assertEqual(("no_shifts", None), (p["status"], p["percent"]))
        self.assertEqual("Нет закрытых кассовых смен за период. Смена входит в KPI после закрытия",
                         p["message"])
        self.assertEqual(p["message"], dk.section_kpi_bars(p)["error"])

    def test_bar_before_opening(self):
        """Марата за ноябрь: ни смен, ни целей - «нет закрытых смен», а не «цели не заданы»."""
        p = build(self, "marata", period=("2026-11-01", "2026-11-30"), store=MARATA)
        self.assertEqual(("no_shifts", None), (p["status"], p["percent"]))
        self.assertIn("Нет закрытых кассовых смен за период", p["message"])

    def test_no_targets(self):
        p = build(self, "marata", store=MARATA, shifts=SHIFTS + [shift(MARATA, "2026-12-03")])
        self.assertEqual(("no_targets", "Цели KPI для бара на декабрь 2026 не заданы"),
                         (p["status"], p["message"]))
        # Октябрь-декабрь: смены только в декабре. Без процента, причина - цели декабря:
        # месяцы без смен её не прячут и в сообщении не названы.
        p = build(self, "marata", period=("2026-10-01", "2026-12-07"), store=MARATA,
                  shifts=SHIFTS + [shift(MARATA, "2026-12-03")])
        self.assertEqual(["no_shifts", "no_shifts", "no_targets"], [m["status"] for m in p["months"]])
        self.assertEqual(("no_targets", "Цели KPI для бара на декабрь 2026 не заданы"),
                         (p["status"], p["message"]))
        empty = make_calc(self, {"defaults": {}, "months": {}})
        p = build(self, "all", calc=empty)
        self.assertEqual(("no_targets", "Цели KPI на декабрь 2026 не заданы"), (p["status"], p["message"]))
        self.assertEqual(0, p["kpi_count"])

    def test_network_targets_only_at_bars_without_closed_shifts(self):
        """05.12: у Большого смена ещё открыта, Лиговский не работал, а Марата (без целей)
        смену закрыл. Процента нет; сообщение не говорит, что целей нет у всей сети."""
        p = build(self, "all", period=("2026-12-05", "2026-12-05"),
                  shifts=SHIFTS + [shift(MARATA, "2026-12-05")])
        self.assertEqual(("no_targets", None), (p["status"], p["percent"]))
        self.assertEqual("Цели KPI на декабрь 2026 не заданы у баров со сменами (Марата); "
                         "у баров с целями закрытых смен нет", p["message"])


class EmployeesSection(unittest.TestCase):
    """Вкладка «Сотрудники»: личный KPI тех, у кого есть смены на баре."""

    STAFF = {
        "status": "ok",
        "by_id": {"e1": {"status": "ok", "percent": 110.0},
                  "e2": {"status": "no_targets", "percent": None},
                  "e4": {"status": "ok", "percent": 0.0}},
        "warnings": ["Ноябрь 2026: целей нет"],
        "employees": [{"id": "e1", "name": "Анна"}, {"id": "e2", "name": "Борис"},
                      {"id": "e3", "name": "Вера"}, {"id": "e4", "name": "Глеб"},
                      {"id": "sys", "name": "Системный пользователь"}],
        "metrics_by_id": {
            "e1": {"shifts": [shift(BOL, "2026-12-01"), shift(BOL, "2026-12-02"),
                              shift(BOL, "2026-12-03"), shift(LIG, "2026-12-04")]},
            "e2": {"shifts": [shift(BOL, "2026-12-04")]},
            "e3": {"shifts": [shift(LIG, "2026-12-01"), shift(LIG, "2026-12-02")]},
            "e4": {"shifts": [shift(BOL, "2026-12-05")]},
            "sys": {"shifts": [shift(BOL, "2026-12-06")]},
        },
    }

    def test_bar(self):
        sec = dk.section_kpi_employees("bolshoy", self.STAFF)
        self.assertEqual(("kpi_employees", "Сотрудники", "Личный KPI сотрудников бара"),
                         (sec["id"], sec["title"], sec["heading"]))
        # Вера на Большом не работала, системный пользователь не сотрудник.
        self.assertEqual([("Анна", 110.0, "3 смены здесь из 4"), ("Глеб", 0.0, "1 смена здесь"),
                          ("Борис", None, "1 смена здесь · целей за месяц нет")],
                         [(r["name"], r["value"], r["sub"]) for r in sec["rows"]])
        self.assertEqual("danger", sec["rows"][1]["meter"]["status"])
        self.assertIsNone(sec["rows"][2]["meter"])
        self.assertIsNone(sec["total"])                         # личный KPI не складывается в KPI бара
        self.assertEqual("/salary", sec["link"]["href"])
        self.assertEqual("Ноябрь 2026: целей нет", sec["note"])

    def test_network_and_long_period(self):
        sec = dk.section_kpi_employees("all", self.STAFF)
        self.assertEqual([("Анна", "4 смены"), ("Глеб", "1 смена"), ("Борис", "1 смена · целей за месяц нет"),
                          ("Вера", "2 смены · не посчитан")],
                         [(r["name"], r["sub"]) for r in sec["rows"]])
        too_long = dk.too_long_payload("all", "2026-09-01", "2026-12-14", 4)
        self.assertEqual(too_long["message"], dk.section_kpi_employees("bolshoy", too_long)["error"])


# ---------------------------------------------------------------- запросы iiko

def fake_olap(token="t"):
    olap = OlapReports.__new__(OlapReports)
    olap.token = token
    olap.api = type("Api", (), {"base_url": "https://example.invalid/resto/api"})()
    return olap


def capture(call, rows):
    """Тело запроса OLAP и результат метода; HTTP подменён."""
    with patch("core.olap_reports.requests.post") as post:
        post.return_value.status_code = 200
        post.return_value.json.return_value = {"data": rows}
        result = call()
    return post.call_args.kwargs["json"], result


class StoreDayRequests(unittest.TestCase):
    """Счётчики бара: те же фильтры, что у KPI сотрудника, только «склад × день» вместо него."""

    def test_discount_checks(self):
        olap = fake_olap()
        body, out = capture(lambda: olap.get_discount_checks_by_store_day("2026-12-01", "2026-12-08", LIG), [
            {"Store.Name": LIG, "OpenDate.Typed": "2026-12-01", "ItemSaleEventDiscountType": YANDEX,
             "UniqOrderId.OrdersCount": 2},
            {"Store.Name": LIG, "OpenDate.Typed": "2026-12-01", "ItemSaleEventDiscountType": "",
             "UniqOrderId.OrdersCount": 40},
        ])
        self.assertEqual(["Store.Name", "OpenDate.Typed", "ItemSaleEventDiscountType"], body["groupByRowFields"])
        self.assertEqual(["UniqOrderId.OrdersCount"], body["aggregateFields"])
        self.assertEqual([{"store": LIG, "day": "2026-12-01", "discount": YANDEX, "checks": 2}], out)
        waiter, _ = capture(lambda: olap.get_discount_checks_by_waiter("2026-12-01", "2026-12-08", LIG), [])
        self.assertEqual(waiter["filters"], body["filters"])

    def test_new_loyalty_phones(self):
        olap = fake_olap()
        body, out = capture(lambda: olap.get_new_loyalty_phones_by_store_day("2026-12-01", "2026-12-08"), [
            {"Store.Name": BOL, "OpenDate.Typed": "2026-12-02", "Delivery.CustomerPhone": "+79990000001"},
            {"Store.Name": BOL, "OpenDate.Typed": "2026-12-02", "Delivery.CustomerPhone": ""},
        ])
        self.assertEqual(["Store.Name", "OpenDate.Typed", "Delivery.CustomerPhone"], body["groupByRowFields"])
        self.assertNotIn("Store.Name", body["filters"])         # сеть - без фильтра склада
        self.assertEqual([{"store": BOL, "day": "2026-12-02", "phone": "+79990000001"}], out)
        waiter, _ = capture(lambda: olap.get_new_loyalty_cards_by_waiter("2026-12-01", "2026-12-08"), [])
        self.assertEqual(waiter["filters"], body["filters"])    # «новая» - создана в периоде

    def test_cancelled(self):
        olap = fake_olap()
        body, out = capture(lambda: olap.get_cancelled_by_store_day("2026-12-01", "2026-12-08", BOL), [
            {"Store.Name": BOL, "OpenDate.Typed": "2026-12-03", "OrderNum": 2}])
        self.assertEqual(["Store.Name", "OpenDate.Typed"], body["groupByRowFields"])
        self.assertEqual(["OrderNum"], body["aggregateFields"])
        self.assertEqual([{"store": BOL, "day": "2026-12-03", "count": 2}], out)
        self.assertEqual(olap._build_cancelled_orders_request("2026-12-01", "2026-12-08", BOL)["filters"],
                         body["filters"])

    def test_failures_return_none(self):
        olap = fake_olap()
        for method in dk.EXTRA_METHODS.values():
            with patch("core.olap_reports.requests.post") as post:
                post.return_value.status_code = 500
                post.return_value.text = "boom"
                self.assertIsNone(getattr(olap, method)("2026-12-01", "2026-12-08"), method)
            with patch("core.olap_reports.requests.post") as post:
                self.assertIsNone(getattr(fake_olap(token=None), method)("2026-12-01", "2026-12-08"), method)
                post.assert_not_called()


# ---------------------------------------------------------------- маршрут и загрузчики

def make_client():
    app = Flask(__name__)
    app.register_blueprint(dashboard_bp)
    app.register_blueprint(employee_bp)
    app.register_blueprint(analysis_bp)
    return app.test_client()


SHIFTS_PAYLOAD = {
    "employees": [{"id": "e1", "name": "Анна"}, {"id": "e2", "name": "Борис"}],
    # Смены сети - по сотрудникам, как у «Расчёта ЗП»; карточка берёт их все.
    "metrics_by_id": {"e1": {"shifts": SHIFTS[:4]}, "e2": {"shifts": SHIFTS[4:]}},
}


class Endpoint(unittest.TestCase):
    """POST /api/dashboard-kpi и вкладки KPI в /api/dashboard-card-details."""

    def setUp(self):
        DASHBOARD_OLAP_CACHE.clear()
        self.addCleanup(DASHBOARD_OLAP_CACHE.clear)
        self.calc = make_calc(self)

    def patched(self, sales=None, shifts=SHIFTS_PAYLOAD, extras=None):
        """Загрузчики iiko подменены; KpiCalculator - на временных целях."""
        mocks = {
            "KpiCalculator": MagicMock(return_value=self.calc),
            "load_dashboard_sales": MagicMock(return_value={"data": SALES} if sales is None else sales),
            "load_kpi_shifts": MagicMock(return_value=shifts),
            "load_kpi_extras": MagicMock(return_value=extras_for()["2026-12"] if extras is None else extras),
        }
        for name, mock in mocks.items():
            patcher = patch.object(dashboard_routes, name, mock)
            patcher.start()
            self.addCleanup(patcher.stop)
        return mocks

    def test_validation(self):
        mocks = self.patched()
        client = make_client()
        for body in ({}, {"date_from": "2026-12-01"}, {"date_from": "2026-12-32", "date_to": "2026-12-31"},
                     {"date_from": "2026-12-07", "date_to": "2026-12-01"},
                     {"bar": "Лиговский", "date_from": "2026-12-01", "date_to": "2026-12-07"}):
            response = client.post("/api/dashboard-kpi", json=body)
            self.assertEqual(400, response.status_code, body)
        mocks["load_dashboard_sales"].assert_not_called()

    def test_card_and_tabs_share_one_calculation(self):
        mocks = self.patched()
        client = make_client()
        response = client.post("/api/dashboard-kpi", json={"bar": "", "date_from": DEC[0], "date_to": DEC[1]})
        self.assertEqual(200, response.status_code, response.get_data(as_text=True))
        card = response.get_json()
        self.assertEqual(("all", "ok", 72.2), (card["venue"], card["status"], card["percent"]))
        mocks["load_dashboard_sales"].assert_called_once_with("all", DEC[0], DEC[1])
        # Счётчики - один запрос на месяц, только нужные KPI месяца, на даты месяца.
        mocks["load_kpi_extras"].assert_called_once_with("all", DEC[0], DEC[1], {"loyalty", "discounts"})

        for section_id, total in (("kpi_metrics", "Итого"), ("kpi_bars", "Вся сеть")):
            response = client.post("/api/dashboard-card-details", json={
                "venue_key": "all", "metric": "kpi", "section": section_id,
                "date_from": DEC[0], "date_to": DEC[1]})
            self.assertEqual(200, response.status_code, response.get_data(as_text=True))
            section = response.get_json()["section"]
            self.assertEqual((section_id, total, card["percent"]),
                             (section["id"], section["total"]["name"], section["total"]["value"]))
        # Вкладки взяты из кэша карточки: iiko спрошен один раз.
        self.assertEqual(1, mocks["load_dashboard_sales"].call_count)

    def test_single_bar(self):
        mocks = self.patched(sales={"data": [r for r in SALES if r["Store.Name"] == BOL]},
                             extras=extras_for(BOL)["2026-12"])
        response = make_client().post("/api/dashboard-kpi", json={
            "bar": "bolshoy", "date_from": DEC[0], "date_to": DEC[1]})
        self.assertEqual(200, response.status_code, response.get_data(as_text=True))
        self.assertEqual(91.7, response.get_json()["percent"])
        mocks["load_kpi_extras"].assert_called_once_with("bolshoy", DEC[0], DEC[1], {"loyalty", "discounts"})

    def test_too_long_without_iiko(self):
        mocks = self.patched()
        response = make_client().post("/api/dashboard-kpi", json={
            "bar": "all", "date_from": "2026-09-01", "date_to": "2026-12-14"})
        self.assertEqual(200, response.status_code)
        self.assertEqual("too_long", response.get_json()["status"])
        mocks["load_dashboard_sales"].assert_not_called()
        mocks["load_kpi_shifts"].assert_not_called()

    def test_month_without_targets_needs_no_counters(self):
        mocks = self.patched(shifts={"employees": [{"id": "e1", "name": "Анна"}],
                                     "metrics_by_id": {"e1": {"shifts": [shift(BOL, "2026-10-02")]}}})
        response = make_client().post("/api/dashboard-kpi", json={
            "bar": "all", "date_from": "2026-10-01", "date_to": "2026-10-07"})
        self.assertEqual("no_targets", response.get_json()["status"])
        mocks["load_kpi_extras"].assert_not_called()

    def test_iiko_failure_is_502_and_not_cached(self):
        for broken in ("load_dashboard_sales", "load_kpi_shifts", "load_kpi_extras"):
            DASHBOARD_OLAP_CACHE.clear()
            mocks = self.patched()
            mocks[broken].return_value = None
            client = make_client()
            for _ in range(2):
                response = client.post("/api/dashboard-kpi", json={
                    "bar": "all", "date_from": DEC[0], "date_to": DEC[1]})
                self.assertEqual(502, response.status_code, broken)
            self.assertEqual(2, mocks[broken].call_count, broken + ': сбой закэширован')
            response = client.post("/api/dashboard-card-details", json={
                "venue_key": "all", "metric": "kpi", "section": "kpi_metrics",
                "date_from": DEC[0], "date_to": DEC[1]})
            self.assertEqual(502, response.status_code, broken)

    def test_card_details_stubs(self):
        """Без section у карточки KPI - только ленивые заглушки, OLAP не нужен."""
        mocks = self.patched()
        client = make_client()
        for venue, ids in (("all", ["kpi_metrics", "kpi_bars", "kpi_employees"]),
                           ("ligovskiy", ["kpi_metrics", "kpi_employees"])):
            response = client.post("/api/dashboard-card-details", json={
                "venue_key": venue, "metric": "kpi", "date_from": DEC[0], "date_to": DEC[1]})
            self.assertEqual(200, response.status_code, response.get_data(as_text=True))
            sections = response.get_json()["sections"]
            self.assertEqual(ids, [s["id"] for s in sections])
            self.assertTrue(all(s["lazy"] for s in sections))
        mocks["load_dashboard_sales"].assert_not_called()

    def test_employees_tab(self):
        self.patched()
        staff = {"status": "ok", "by_id": {"e1": {"status": "ok", "percent": 87.5}}, "warnings": [],
                 "employees": SHIFTS_PAYLOAD["employees"], "metrics_by_id": SHIFTS_PAYLOAD["metrics_by_id"]}
        with patch.object(dashboard_routes, "load_kpi_staff", return_value=staff) as loader:
            response = make_client().post("/api/dashboard-card-details", json={
                "venue_key": "bolshoy", "metric": "kpi", "section": "kpi_employees",
                "date_from": DEC[0], "date_to": DEC[1]})
        self.assertEqual(200, response.status_code, response.get_data(as_text=True))
        rows = response.get_json()["section"]["rows"]
        # У Бориса 2 смены на Большом из 4 (две на Лиговском), а личного KPI в ответе нет.
        self.assertEqual([("Анна", 87.5, "4 смены здесь"), ("Борис", None, "2 смены здесь из 4 · не посчитан")],
                         [(r["name"], r["value"], r["sub"]) for r in rows])
        loader.assert_called_once_with(DEC[0], DEC[1])
        with patch.object(dashboard_routes, "load_kpi_staff", return_value=None):
            response = make_client().post("/api/dashboard-card-details", json={
                "venue_key": "bolshoy", "metric": "kpi", "section": "kpi_employees",
                "date_from": DEC[0], "date_to": DEC[1]})
        self.assertEqual(502, response.status_code)


class Loaders(unittest.TestCase):
    """Загрузчики смен, счётчиков и личного KPI: сбой iiko - None и без кэша."""

    def setUp(self):
        DASHBOARD_OLAP_CACHE.clear()
        self.addCleanup(DASHBOARD_OLAP_CACHE.clear)

    def test_shifts(self):
        with patch("routes.employee._iiko_staff_and_shifts", return_value=([], {}, False)) as fetch:
            self.assertIsNone(dashboard_routes.load_kpi_shifts("2026-12-01", "2026-12-07"))
            self.assertIsNone(dashboard_routes.load_kpi_shifts("2026-12-01", "2026-12-07"))
            self.assertEqual(2, fetch.call_count)                # сбой не закэширован
        # Пустые смены в прошлом - сбой iiko (в прошлом смены есть всегда).
        with patch("routes.employee._iiko_staff_and_shifts", return_value=([], {}, True)):
            self.assertIsNone(dashboard_routes.load_kpi_shifts("2020-01-01", "2020-01-01"))
            # Будущее (сегодня и позже) - честный пустой ответ: смены ещё не закрыты.
            self.assertEqual({"employees": [], "metrics_by_id": {}},
                             dashboard_routes.load_kpi_shifts("2099-01-01", "2099-01-01"))
        good = ([{"id": "e1", "name": "Анна"}], {"e1": {"shifts": SHIFTS[:1]}}, True)
        with patch("routes.employee._iiko_staff_and_shifts", return_value=good):
            self.assertEqual({"employees": good[0], "metrics_by_id": good[1]},
                             dashboard_routes.load_kpi_shifts("2026-12-01", "2026-12-07"))

    def test_extras(self):
        calls = []

        class Olap:
            fail = None

            def connect(self):
                return True

            def disconnect(self):
                pass

            def _answer(self, kind, *args):
                calls.append((kind,) + args)
                return None if kind == Olap.fail else [{"kind": kind}]

            def get_new_loyalty_phones_by_store_day(self, *args):
                return self._answer("loyalty", *args)

            def get_discount_checks_by_store_day(self, *args):
                return self._answer("discounts", *args)

            def get_cancelled_by_store_day(self, *args):
                return self._answer("cancelled", *args)

        with patch.object(dashboard_routes, "OlapReports", Olap):
            out = dashboard_routes.load_kpi_extras("ligovskiy", "2026-12-01", "2026-12-31", {"loyalty", "discounts"})
            self.assertEqual({"loyalty": [{"kind": "loyalty"}], "discounts": [{"kind": "discounts"}]}, out)
            # Конец периода +1 день (у iiko он исключительный), фильтр - имя бара iiko.
            self.assertEqual(sorted([("discounts", "2026-12-01", "2027-01-01", LIG),
                                     ("loyalty", "2026-12-01", "2027-01-01", LIG)]), sorted(calls))
            Olap.fail = "cancelled"
            for _ in range(2):
                self.assertIsNone(dashboard_routes.load_kpi_extras("all", "2026-12-01", "2026-12-07",
                                                                   {"cancelled"}))
            self.assertEqual(2, sum(1 for c in calls if c[0] == "cancelled"))
            self.assertIsNone(calls[-1][3])                     # сеть - без фильтра бара

    def test_staff(self):
        with patch.object(dashboard_routes, "load_kpi_shifts", return_value=SHIFTS_PAYLOAD), \
                patch.object(dashboard_routes, "_kpi_targets_stamp", return_value=1), \
                patch("routes.employee._kpi_by_employee",
                      return_value=({"e1": {"status": "ok", "percent": 90.0, "months": [{"status": "ok"}]}},
                                    {}, ["предупреждение"])) as calc:
            staff = dashboard_routes.load_kpi_staff(*DEC)
        self.assertEqual(("ok", ["предупреждение"]), (staff["status"], staff["warnings"]))
        self.assertEqual(SHIFTS_PAYLOAD["metrics_by_id"], staff["metrics_by_id"])
        # Тот же расчёт, что «Расчёт ЗП»: смены и сотрудники из того же загрузчика.
        args = calc.call_args.args
        self.assertEqual((DEC[0], DEC[1]), args[:2])
        self.assertEqual((SHIFTS_PAYLOAD["employees"], SHIFTS_PAYLOAD["metrics_by_id"], True), args[2])
        self.assertEqual(["e1", "e2"], sorted(args[3]))
        DASHBOARD_OLAP_CACHE.clear()
        broken = ({"e1": {"months": [{"status": "error"}]}}, {}, [])
        with patch.object(dashboard_routes, "load_kpi_shifts", return_value=SHIFTS_PAYLOAD), \
                patch("routes.employee._kpi_by_employee", return_value=broken):
            self.assertIsNone(dashboard_routes.load_kpi_staff(*DEC))
        self.assertEqual("too_long", dashboard_routes.load_kpi_staff("2026-09-01", "2026-12-14")["status"])


class Registry(unittest.TestCase):
    """Карточка «KPI» в реестре деталей: три ленивые вкладки, «Бары» - только у сети."""

    def test_registry(self):
        self.assertEqual("kpi", details.METRIC_IDS[-1])
        self.assertEqual(("kpi_metrics", "kpi_bars", "kpi_employees"), details.KPI_SECTIONS)
        for sid in details.KPI_SECTIONS:
            self.assertIn(sid, details.LAZY_SECTIONS)
        self.assertIn("kpi", details.LAZY_ONLY_METRICS)
        self.assertEqual(["Показатели", "Бары", "Сотрудники"],
                         [details.lazy_stub(sid)["title"] for sid in details.KPI_SECTIONS])


if __name__ == "__main__":
    unittest.main()
