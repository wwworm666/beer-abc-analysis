# -*- coding: utf-8 -*-
"""
Детали внутри карточки дашборда (2026-09-04): секции-вкладки раскрытой карточки.

Что защищают тесты:

1. core/dashboard_details.py считает секции из строк единого OLAP-запроса теми
   же хелперами, что и карточка: у складываемых секций Σ строк + «Остальные» ==
   «Итого», а «Итого» == числу карточки (calculate_metrics). Реестр покрывает
   все 21 id из config.js, ошибка одной секции не ломает остальные, пустой
   период даёт пустые строки без исключений.

2. Конкретные формулы: сорта розлива схлопывают объёмы, локал/импорт по стране,
   слабая наценка исключает позиции без себестоимости и упоминает их в заметке,
   «Дни» показывают все дни недели хронологически и топ-5 на длинном периоде,
   «Бары» только для «Все заведения», гости по номеру карты (без маски).

3. Ленивые источники: секция «Литры» из блока /draft (kegs[:5], доля, итог,
   ссылка), TapsManager.tap_activity_by_tap даёт то же число, что карточка,
   «Виды скидок» карточки «Скидки» (2026-12-14) - сумма по названию скидки,
   топ-10 и «Остальные виды», сверка с карточкой в заметке.

4. Сквозной /api/dashboard-card-details: один поход в iiko на карточку и
   детали (общий кэш, '' и 'all' - один ключ), итог секции равен карточке,
   400/500/502, ленивые секции через подменённый загрузчик; запрос «Видов
   скидок» берёт фильтры единого запроса.

Сеть не трогается: OLAP и загрузчик /draft замоканы.

Запуск:
    py -3 -X utf8 -m unittest -v tests.test_dashboard_card_details
"""

import json
import os
import re
import sys
import unittest
from unittest.mock import patch

from flask import Flask

REPO_ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, REPO_ROOT)

from core import dashboard_details as details  # noqa: E402
from core.dashboard_analysis import DashboardMetrics  # noqa: E402
from core.dashboard_details import (  # noqa: E402
    CARD_SECTIONS, LAZY_ONLY_METRICS, METRIC_IDS, build_card_details, normalize_date,
    section_discount_types, section_draft_liters, section_taps,
)
from core.olap_reports import OlapReports  # noqa: E402
from core.taps_manager import TapsManager  # noqa: E402
from core.venues_config import SITE_BARS  # noqa: E402
from extensions import DASHBOARD_OLAP_CACHE  # noqa: E402
from core.plans_manager import BUDGET_METRICS, plan_score  # noqa: E402
from routes.analysis import analysis_bp  # noqa: E402
from routes.dashboard import dashboard_bp  # noqa: E402
from routes.employee import employee_bp  # noqa: E402


def olap_row(order_id, store, day, dish, category, revenue, cost, units=1, discount=0,
             country='', card='', employee='Егор'):
    """Строка единого OLAP-отчёта дашборда со всеми полями, которые читают секции."""
    return {
        "Store.Name": store,
        "DishName": dish,
        "DishGroup.TopParent": category,
        "DishForeignName": country,
        "OpenDate.Typed": day,
        "UniqOrderId.Id": order_id,
        "Delivery.CustomerCardNumber": card,
        "AuthUser": employee,
        "DishAmountInt": units,
        "DishDiscountSumInt": revenue,
        "DiscountSum": discount,
        "ProductCostBase.ProductCost": cost,
    }


DRAFT, BOTTLES, KITCHEN, OTHER = "Напитки Розлив", "Напитки Фасовка", "ЕДА", "Чай/Кофе"
STRONG = "Крепкий алкоголь"
LIG, KREM = "Лиговский", "Кременчугская"
CARD_1, CARD_2 = "79161234567", "100001"

# Неделя 24.08 (Пн) - 30.08.2026, продажи в три дня.
FIXTURE_ROWS = [
    # Чек A: Лиговский, Пн, карта 1, Егор - два объёма одного сорта + бургер
    olap_row("A", LIG, "2026-08-24", "ФестХаус Хеллес (0,5)", DRAFT, 600, 200, units=2, card=CARD_1),
    olap_row("A", LIG, "2026-08-24", "ФестХаус Хеллес (0,3)", DRAFT, 200, 70, units=1, card=CARD_1),
    olap_row("A", LIG, "2026-08-24", "Бургер", KITCHEN, 400, 150, units=1, discount=40, card=CARD_1),
    # Чек B: Кременчугская, Вт, без карты, Артем - фасовка импорт и локал
    olap_row("B", KREM, "2026-08-25", "Вайнштефан бут.", BOTTLES, 900, 500, units=3, country="Германия", employee="Артем"),
    olap_row("B", KREM, "2026-08-25", "Балтика бут.", BOTTLES, 300, 150, units=2, country="Россия", employee="Артем"),
    # Чек C: Лиговский, Ср, карта 1, Артем - розлив без себестоимости и прочее
    olap_row("C", LIG, "2026-08-26", "Крафт ИПА (0,5)", DRAFT, 350, 0, units=1, card=CARD_1, employee="Артем"),
    olap_row("C", LIG, "2026-08-26", "Чай", OTHER, 100, 20, units=1, discount=10, card=CARD_1, employee="Артем"),
    # Чек D: Кременчугская, Ср, карта 2, Егор - кухня
    olap_row("D", KREM, "2026-08-26", "Бургер", KITCHEN, 800, 300, units=2, card=CARD_2),
    olap_row("D", KREM, "2026-08-26", "Фри", KITCHEN, 150, 40, units=1, card=CARD_2),
    # Чек E: Лиговский, Вт, без карты и без сотрудника
    olap_row("E", LIG, "2026-08-25", "ФестХаус Хеллес (0,5)", DRAFT, 300, 100, units=1, employee=""),
]
TOTAL_REVENUE = 4100.0
TOTAL_CHECKS = 5
# Скидки фикстуры по видам - как их отдал бы get_discount_types_report: бургер чека A
# (40 ₽) - баллы Orderia, чай чека C (10 ₽) - скидка сотруднику, оба в Лиговском.
# Строка без названия и без суммы - позиции без скидки: с 2026-12-14 (2) запрос их не
# отдаёт (фильтр DiscountPercent > 0), но секция обязана пропустить и её.
DISCOUNT_TYPE_ROWS = [
    {"ItemSaleEventDiscountType": None, "NonCashPaymentType": None, "DiscountSum": 0,
     "UniqOrderId.OrdersCount": 5},
    {"ItemSaleEventDiscountType": "Orderia", "NonCashPaymentType": None, "DiscountSum": 40,
     "UniqOrderId.OrdersCount": 1},
    {"ItemSaleEventDiscountType": "Скидка сотруднику", "NonCashPaymentType": None, "DiscountSum": 10,
     "UniqOrderId.OrdersCount": 1},
]
PERIOD = {"date_from": "2026-08-24", "date_to": "2026-08-30"}
DATA = {"data": FIXTURE_ROWS}


def build(metric, venue="all", date_from=PERIOD["date_from"], date_to=PERIOD["date_to"], plans=None):
    return build_card_details(metric, DATA, venue, date_from, date_to, plans)


def section(metric, sid, **kwargs):
    found = [s for s in build(metric, **kwargs) if s["id"] == sid]
    assert found, f"{metric}: нет секции {sid}"
    return found[0]


def shown_sum(sec):
    total = sum(r["value"] for r in sec["rows"])
    if sec["rest"]:
        total += sec["rest"]["value"]
    return total


class RegistryAndInvariants(unittest.TestCase):
    """Реестр покрывает config.js; складываемые секции сходятся с карточкой."""

    def test_metric_ids_match_config_js(self):
        with open(os.path.join(REPO_ROOT, "static", "js", "dashboard", "core", "config.js"),
                  encoding="utf-8") as f:
            config = f.read()
        metrics_block = config[config.index("export const METRICS = ["):]
        ids = re.findall(r"^\s+id: '([A-Za-z]+)',", metrics_block, flags=re.MULTILINE)
        self.assertEqual(ids, METRIC_IDS)
        self.assertEqual(set(ids), set(CARD_SECTIONS))

    def test_share_cards_have_no_structure_tab(self):
        """Доли розлива/фасовки/кухни без «Структуры» (2026-09-05): доля и есть структура."""
        for metric in ("draftShare", "packagedShare", "kitchenShare"):
            self.assertNotIn("categories", [s["id"] for s in build(metric)], metric)
        self.assertEqual(["draft_liters"], [s["id"] for s in build("draftShare")])

    # (метрика, секция) -> чем должен быть «Итого»: ключ calculate_metrics и формат.
    # 'markup' = дробь x100 до 0,1; 'units:<категория>' = category_units по категории.
    CARD_TOTALS = {
        ("revenue", "days"): ("total_revenue", "money"), ("revenue", "stores"): ("total_revenue", "money"),
        ("revenue", "categories"): ("total_revenue", "money"), ("revenue", "weekdays"): ("total_revenue", "money"),
        ("checks", "days"): ("total_checks", "number"), ("checks", "stores"): ("total_checks", "number"),
        ("checks", "weekdays"): ("total_checks", "number"),
        ("averageCheck", "card_split"): ("avg_check", "money"), ("averageCheck", "stores"): ("avg_check", "money"),
        ("averageCheck", "days"): ("avg_check", "money"),
        ("markupPercent", "categories"): ("avg_markup", "markup"), ("markupPercent", "top_margin"): ("total_margin", "money"),
        ("markupPercent", "low_markup"): ("avg_markup", "markup"),
        ("revenueDraft", "top_revenue"): ("draft_revenue", "money"), ("revenueDraft", "local_import"): ("draft_revenue", "money"),
        ("markupDraft", "top_margin"): ("draft_margin", "money"), ("markupDraft", "low_markup"): ("draft_markup", "markup"),
        ("packagedShare", "top_units"): ("units:" + BOTTLES, "number"),
        ("packagedShare", "local_import"): ("bottles_revenue", "money"),
        ("revenuePackaged", "top_revenue"): ("bottles_revenue", "money"), ("revenuePackaged", "local_import"): ("bottles_revenue", "money"),
        ("markupPackaged", "top_margin"): ("bottles_margin", "money"), ("markupPackaged", "low_markup"): ("bottles_markup", "markup"),
        ("kitchenShare", "top_units"): ("units:" + KITCHEN, "number"),
        ("revenueKitchen", "top_revenue"): ("kitchen_revenue", "money"), ("revenueKitchen", "days"): ("kitchen_revenue", "money"),
        ("markupKitchen", "top_margin"): ("kitchen_margin", "money"), ("markupKitchen", "low_markup"): ("kitchen_markup", "markup"),
        ("profit", "categories"): ("total_margin", "money"), ("profit", "top_margin"): ("total_margin", "money"),
        ("profit", "stores"): ("total_margin", "money"),
        ("loyaltyWriteoffs", "categories"): ("loyalty_points_written_off", "money"),
        ("loyaltyWriteoffs", "top_discount"): ("loyalty_points_written_off", "money"),
        ("loyaltyWriteoffs", "days"): ("loyalty_points_written_off", "money"),
        # Лояльность (с 2026-09-05 одна карточка): вкладки «Чеки» и «Выручка» складываются
        # в итог всех чеков / всей выручки, «Гости» - в чеки с картой.
        ("cardChecksShare", "checks_split"): ("total_checks", "number"),
        ("cardChecksShare", "revenue_split"): ("total_revenue", "money"),
        ("cardChecksShare", "guests"): ("card_checks", "number"),
        ("cardChecksShare", "stores"): ("card_checks_share", "percent"), ("cardChecksShare", "days"): ("card_checks_share", "percent"),
        # Крепкий алкоголь (2026-11-03): в этой фикстуре его нет - итоги нули, но связка
        # «секция -> ключ карточки» проверена; ненулевые числа - tests/test_dashboard_strong_alcohol.py.
        ("revenueStrong", "top_revenue"): ("strong_revenue", "money"), ("revenueStrong", "days"): ("strong_revenue", "money"),
        ("strongShare", "top_units"): ("units:" + STRONG, "number"),
        ("markupStrong", "top_margin"): ("strong_margin", "money"), ("markupStrong", "low_markup"): ("strong_markup", "markup"),
    }

    def test_sections_sum_to_total_and_total_equals_card(self):
        """Каждая не-ленивая секция каждой из 20 метрик: строки сходятся с «Итого», «Итого» = карточка."""
        calc = DashboardMetrics()
        card = calc.calculate_metrics(DATA)
        seen = set()
        for metric in METRIC_IDS:
            for sec in build(metric):
                if sec["lazy"]:
                    continue
                label = f"{metric}/{sec['id']}"
                self.assertIsNone(sec["error"], f"{label}: {sec['error']}")
                self.assertTrue(sec["formula"], f"{label}: формула пуста")
                self.assertLessEqual(len(sec["rows"]), max(details.TOP_N, 7), label)
                if sec["additive"] and sec["total"]:
                    values = [r["value"] for r in sec["rows"]] + [sec["total"]["value"]]
                    if all(isinstance(v, int) for v in values):
                        # Целые счётчики не округлялись - тождество точное.
                        self.assertEqual(shown_sum(sec), sec["total"]["value"], f"{label}: строки не сходятся с итогом")
                    else:
                        self.assertLessEqual(abs(shown_sum(sec) - sec["total"]["value"]), len(sec["rows"]),
                                             f"{label}: строки не сходятся с итогом")
                    # Фикстура размечена полностью: остаток - только «Остальные», и не отрицательный.
                    if sec["rest"]:
                        self.assertTrue(sec["rest"]["name"].startswith("Остальные"), f"{label}: {sec['rest']}")
                        self.assertGreaterEqual(sec["rest"]["value"], 0, label)
                    if sec["total"]["value"] > 0:
                        shares = sum(r.get("share", 0) for r in sec["rows"])
                        if sec["rest"]:
                            shares += sec["rest"].get("share", 0)
                        self.assertAlmostEqual(100.0, shares, delta=0.5, msg=f"{label}: доли")
                spec = self.CARD_TOTALS.get((metric, sec["id"]))
                if spec is None:
                    continue
                key, fmt = spec
                if fmt == "markup":
                    expected = round(card[key] * 100, 1)
                elif key.startswith("units:"):
                    expected = details._round(calc.category_units(FIXTURE_ROWS, key[len("units:"):]), "number")
                else:
                    expected = details._round(card[key], fmt)
                self.assertEqual(expected, sec["total"]["value"], f"{label}: итог != карточка")
                seen.add((metric, sec["id"]))
        # Таблица ожиданий покрывает все не-ленивые секции реестра.
        self.assertEqual(set(self.CARD_TOTALS), seen)

    def test_unassigned_and_duplicated_rows_are_visible(self):
        """Чеки без бара/даты и чек в двух барах - остаток показывается точно, не прячется."""
        rows = FIXTURE_ROWS + [olap_row("F", "", "", "Фри", KITCHEN, 150, 40)]
        data = {"data": rows}
        by_id = {s["id"]: s for s in build_card_details("checks", data, "all", PERIOD["date_from"], PERIOD["date_to"])}
        self.assertEqual({"name": "Без разбивки", "value": 1, "share": round(1 / 6 * 100, 1)}, by_id["stores"]["rest"])
        self.assertEqual(("Без даты", 1), (by_id["days"]["rest"]["name"], by_id["days"]["rest"]["value"]))
        long_days = [s for s in build_card_details("checks", data, "all", "2026-08-01", "2026-08-31") if s["id"] == "days"][0]
        self.assertEqual("Без даты", long_days["rest"]["name"])
        # Деньги строки без бара тоже видны.
        rev = {s["id"]: s for s in build_card_details("revenue", data, "all", PERIOD["date_from"], PERIOD["date_to"])}
        self.assertEqual(("Без разбивки", 150), (rev["stores"]["rest"]["name"], rev["stores"]["rest"]["value"]))
        # Задвоение: чек A и в Кременчугской - по барам 3 + 3 при итоге 5.
        dup = {"data": FIXTURE_ROWS + [olap_row("A", KREM, "2026-08-24", "Фри", KITCHEN, 150, 40, card=CARD_1)]}
        stores = [s for s in build_card_details("checks", dup, "all", PERIOD["date_from"], PERIOD["date_to"]) if s["id"] == "stores"][0]
        self.assertEqual(-1, stores["rest"]["value"])
        # На полностью размеченной фикстуре копеечных «Без разбивки» нет.
        self.assertIsNone(section("revenue", "stores")["rest"])

    def test_lazy_only_metrics_match_registry(self):
        for metric in METRIC_IDS:
            sections = build_card_details(metric, {"data": []}, "all", PERIOD["date_from"], PERIOD["date_to"])
            self.assertEqual(metric in LAZY_ONLY_METRICS, all(s["lazy"] for s in sections), metric)

    def test_unknown_metric_raises(self):
        with self.assertRaises(ValueError):
            build("nope")

    def test_empty_period_gives_empty_rows_without_errors(self):
        for metric in METRIC_IDS:
            for sec in build_card_details(metric, {"data": []}, "all", "2026-08-24", "2026-08-30"):
                self.assertIsNone(sec["error"], f"{metric}/{sec['id']}")
                # Строки из нулей - шум: клиент покажет «Нет данных».
                self.assertEqual([], sec["rows"], f"{metric}/{sec['id']}")

    def test_section_error_is_isolated(self):
        def boom(ctx):
            raise RuntimeError("сломалось")
        with patch.dict(CARD_SECTIONS, {"revenue": [boom, CARD_SECTIONS["revenue"][0]]}):
            sections = build("revenue")
        self.assertEqual(2, len(sections))
        self.assertEqual("Не удалось посчитать", sections[0]["error"])
        self.assertEqual([], sections[0]["rows"])
        self.assertIsNone(sections[1]["error"])
        self.assertEqual("days", sections[1]["id"])


class Formulas(unittest.TestCase):
    """Конкретные секции на фикстуре с заранее посчитанными числами."""

    def test_draft_sorts_merge_volumes(self):
        sec = section("revenueDraft", "top_revenue")
        by_name = {r["name"]: r for r in sec["rows"]}
        self.assertEqual({"ФестХаус Хеллес", "Крафт ИПА"}, set(by_name))
        self.assertEqual(1100, by_name["ФестХаус Хеллес"]["value"])  # 600 + 200 + 300
        self.assertEqual("4 порц.", by_name["ФестХаус Хеллес"]["sub"])
        self.assertEqual(350, by_name["Крафт ИПА"]["value"])
        self.assertEqual(1450, sec["total"]["value"])
        self.assertIsNone(sec["rest"])
        self.assertEqual("money", sec["format"])

    def test_local_import_for_bottles(self):
        sec = section("revenuePackaged", "local_import")
        self.assertEqual([("Россия", 300), ("Импорт", 900)],
                         [(r["name"], r["value"]) for r in sorted(sec["rows"], key=lambda r: r["value"])])
        self.assertEqual(1200, sec["total"]["value"])
        self.assertEqual("2 шт", [r for r in sec["rows"] if r["name"] == "Россия"][0]["sub"])

    def test_low_markup_skips_zero_cost_and_notes_it(self):
        sec = section("markupDraft", "low_markup")
        names = [r["name"] for r in sec["rows"]]
        self.assertEqual(["ФестХаус Хеллес"], names)
        self.assertEqual(round((1100 - 370) / 370 * 100, 1), sec["rows"][0]["value"])
        self.assertIn("Без себестоимости: 1 поз.", sec["note"])
        self.assertFalse(sec["additive"])
        # Итог - наценка розлива по всем строкам: (1450 - 370) / 370
        self.assertEqual(round((1450 - 370) / 370 * 100, 1), sec["total"]["value"])

    def test_top_units_and_margin(self):
        units = section("packagedShare", "top_units")
        self.assertEqual([("Вайнштефан бут.", 3), ("Балтика бут.", 2)], [(r["name"], r["value"]) for r in units["rows"]])
        self.assertEqual(5, units["total"]["value"])
        margin = section("markupKitchen", "top_margin")
        self.assertEqual("Бургер", margin["rows"][0]["name"])
        self.assertEqual(750, margin["rows"][0]["value"])  # 1200 - 450
        self.assertEqual("наценка 166,7%", margin["rows"][0]["sub"])

    def test_days_week_shows_all_days_with_plan(self):
        plans = {"2026-08-24": {"all": 1000.0, "ligovskiy": 900.0}}
        sec = section("revenue", "days", plans=plans)
        self.assertEqual("По дням", sec["heading"])
        self.assertEqual(["Пн 24.08", "Вт 25.08", "Ср 26.08"], [r["name"] for r in sec["rows"]])
        self.assertEqual([1200, 1500, 1400], [r["value"] for r in sec["rows"]])
        self.assertEqual("план 1 000 ₽ · 120%", sec["rows"][0]["sub"])
        self.assertEqual("2 чек.", sec["rows"][1]["sub"])  # плана на день нет
        self.assertEqual(4100, sec["total"]["value"])

    def test_days_long_period_top_five(self):
        sec = section("checks", "days", date_from="2026-08-01", date_to="2026-08-31")
        self.assertEqual("Топ-5 дней", sec["heading"])
        # Вторник и среда - по два чека, понедельник - один.
        self.assertEqual({"Вт 25.08", "Ср 26.08"}, {r["name"] for r in sec["rows"][:2]})
        self.assertEqual([2, 2, 1], [r["value"] for r in sec["rows"]])
        self.assertEqual(TOTAL_CHECKS, sec["total"]["value"])
        worst = section("cardChecksShare", "days", date_from="2026-08-01", date_to="2026-08-31")
        self.assertEqual("5 худших дней", worst["heading"])
        self.assertEqual("Вт 25.08", worst["rows"][0]["name"])  # 0 чеков с картой из 2
        self.assertEqual(0.0, worst["rows"][0]["value"])

    def test_weekdays_average_over_calendar_days(self):
        sec = section("revenue", "weekdays")
        self.assertEqual(7, len(sec["rows"]))
        self.assertEqual(("Пн", 1200), (sec["rows"][0]["name"], sec["rows"][0]["value"]))
        self.assertEqual(0, sec["rows"][6]["value"])  # воскресенье без продаж = 0
        self.assertFalse(sec["additive"])

    def test_stores_only_for_all_venues(self):
        sec = section("revenue", "stores")
        self.assertEqual([("Кременчугская", 2150), ("Лиговский", 1950)], [(r["name"], r["value"]) for r in sec["rows"]])
        self.assertEqual(4100, sec["total"]["value"])
        self.assertEqual([], [s for s in build("revenue", venue="ligovskiy") if s["id"] == "stores"])

    def test_categories(self):
        rev = section("revenue", "categories")
        self.assertEqual({"Розлив": 1450, "Фасовка": 1200, "Кухня": 1350, "Прочее": 100},
                         {r["name"]: r["value"] for r in rev["rows"]})
        discount = section("loyaltyWriteoffs", "categories")
        self.assertEqual({"Розлив": 0, "Фасовка": 0, "Кухня": 40, "Прочее": 10},
                         {r["name"]: r["value"] for r in discount["rows"]})
        self.assertEqual(50, discount["total"]["value"])

    def test_guests_by_card_number_without_mask(self):
        sec = section("cardChecksShare", "guests")
        self.assertEqual([(CARD_1, 2), (CARD_2, 1)], [(r["name"], r["value"]) for r in sec["rows"]])
        self.assertIn("2 визит.", sec["rows"][0]["sub"])
        self.assertEqual(3, sec["total"]["value"])  # чеки с картой, как бывшая карточка

    def test_card_share_card_folds_three_former_cards(self):
        """«Доля чеков с картой» (2026-09-05): бывшие карточки лояльности - её вкладки."""
        self.assertEqual(["checks_split", "revenue_split", "guests", "stores", "days"],
                         [s["id"] for s in build("cardChecksShare")])
        for gone in ("cardChecks", "nocardChecks", "cardRevenue"):
            self.assertNotIn(gone, METRIC_IDS)
            self.assertNotIn(gone, CARD_SECTIONS)
        checks = section("cardChecksShare", "checks_split")
        self.assertEqual(["С картой лояльности", "Без карты"], [r["name"] for r in checks["rows"]])
        self.assertEqual([3, 2], [r["value"] for r in checks["rows"]])
        self.assertEqual(5, checks["total"]["value"])  # все чеки периода
        self.assertEqual("Чеки", checks["title"])
        revenue = section("cardChecksShare", "revenue_split")
        self.assertEqual([2600, 1500], [r["value"] for r in revenue["rows"]])
        self.assertEqual(4100, revenue["total"]["value"])  # вся выручка периода
        self.assertEqual("Выручка", revenue["title"])
        # Средний чек по-прежнему пользуется срезом под прежним id.
        self.assertEqual("card_split", section("averageCheck", "card_split")["id"])

    def test_card_split_average_check(self):
        sec = section("averageCheck", "card_split")
        self.assertEqual([867, 750], [r["value"] for r in sec["rows"]])  # 2600/3, 1500/2
        self.assertEqual(820, sec["total"]["value"])  # 4100 / 5
        self.assertFalse(sec["additive"])

    def test_lazy_stubs_in_bulk(self):
        ids = [s["id"] for s in build("draftShare")]
        self.assertIn("draft_liters", ids)
        stub = [s for s in build("draftShare") if s["id"] == "draft_liters"][0]
        self.assertTrue(stub["lazy"])
        self.assertEqual([], stub["rows"])
        self.assertEqual(["taps"], [s["id"] for s in build("tapActivity")])

    def test_normalize_date_accepts_both_iiko_formats(self):
        self.assertEqual("2026-08-24", normalize_date("2026-08-24"))
        self.assertEqual("2026-08-24", normalize_date("2026-08-24T00:00:00"))
        self.assertEqual("2026-08-24", normalize_date("24.08.2026"))
        self.assertEqual("2026-08-24", normalize_date("2026.08.24"))
        self.assertIsNone(normalize_date(""))
        self.assertIsNone(normalize_date(None))


class LazySources(unittest.TestCase):
    """Литры из блока /draft и краны из TapsManager."""

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(REPO_ROOT, "tests", "fixtures", "draft_kegs_sample.json"), encoding="utf-8") as f:
            payload = json.load(f)
        cls.block = payload[next(iter(payload))]

    def test_section_draft_liters_from_draft_block(self):
        sec = section_draft_liters(self.block)
        kegs = sorted(self.block["kegs"], key=lambda k: k["TotalLiters"], reverse=True)
        self.assertEqual([k["KegName"] for k in kegs[:5]], [r["name"] for r in sec["rows"]])
        self.assertEqual([round(k["TotalLiters"], 1) for k in kegs[:5]], [r["value"] for r in sec["rows"]])
        self.assertEqual([round(k["LitersSharePercent"], 1) for k in kegs[:5]], [r["share"] for r in sec["rows"]])
        self.assertEqual(round(self.block["total_liters"], 1), sec["total"]["value"])
        self.assertEqual(f"Остальные кеги ({len(kegs) - 5})", sec["rest"]["name"])
        self.assertAlmostEqual(sec["total"]["value"], shown_sum(sec), delta=0.6)
        self.assertEqual("liters", sec["format"])
        self.assertEqual("/draft", sec["link"]["href"])
        self.assertNotIn("TotalRevenue", json.dumps(sec, ensure_ascii=False))

    def test_tap_activity_by_tap_matches_card_formula(self):
        manager = TapsManager(data_file=os.path.join(REPO_ROOT, "tests", "fixtures", "no_such_taps.json"))
        bar = manager.bars["bar2"]  # 24 крана (с 2026-11-09)
        bar.taps[1].history = [{"timestamp": "2026-08-20T12:00:00+03:00", "action": "start"}]
        bar.taps[2].history = [{"timestamp": "2026-08-25T12:00:00+03:00", "action": "start"},
                               {"timestamp": "2026-08-27T18:00:00+03:00", "action": "stop"}]
        bar.taps[3].history = [{"timestamp": "2026-08-01T12:00:00", "action": "replace"},
                               {"timestamp": "bad", "action": "start"}]
        detail = manager.tap_activity_by_tap("bar2", "2026-08-24", "2026-08-30")
        by_tap = {t["tap_number"]: t["active_days"] for t in detail["taps"]}
        self.assertEqual(7, detail["days"])
        self.assertEqual(24, detail["total_taps"])
        self.assertEqual(7, by_tap[1])   # подключён до периода, работал всю неделю
        # 25 и 26 августа; 27-го срез на конец дня уже видит stop (18:00) - день пустой
        self.assertEqual(2, by_tap[2])
        self.assertEqual(7, by_tap[3])   # replace - активен, битое событие пропущено
        self.assertEqual(0, by_tap[4])
        self.assertEqual(16, detail["active_tap_days"])
        self.assertEqual(detail["active_tap_days"], sum(t["active_days"] for t in detail["taps"]))
        self.assertEqual(24, len(detail["taps"]))
        self.assertEqual(round(16 / (24 * 7) * 100, 2), detail["percent"])
        self.assertEqual(detail["percent"], manager.calculate_tap_activity_for_period("bar2", "2026-08-24", "2026-08-30"))
        self.assertEqual(0.0, manager.calculate_tap_activity_for_period("bar9", "2026-08-24", "2026-08-30"))
        # Все бары: краны всех баров таблицы (24 + 24 + 12 + 24 + 12 у «Марата» = 96),
        # те же 16 активных кран-дней
        total = sum(b["taps"] for b in SITE_BARS)
        self.assertEqual(96, total)
        all_bars = manager.tap_activity_by_tap(None, "2026-08-24", "2026-08-30")
        self.assertEqual(total, all_bars["total_taps"])
        self.assertEqual(total, len(all_bars["taps"]))
        self.assertEqual(all_bars["active_tap_days"], sum(t["active_days"] for t in all_bars["taps"]))
        self.assertEqual(round(16 / (total * 7) * 100, 2), all_bars["percent"])

        sec = section_taps(detail, bar_names={"bar2": "Лиговский"}, link_href="/taps/bar2")
        self.assertEqual("Кран 4 · Лиговский", sec["rows"][0]["name"])  # простой - первым
        self.assertEqual(0.0, sec["rows"][0]["value"])
        self.assertEqual("0 из 7 дн.", sec["rows"][0]["sub"])
        self.assertIn("Простаивали весь период: 21 из 24", sec["note"])
        self.assertEqual(round(detail["percent"], 1), sec["total"]["value"])
        self.assertEqual("/taps/bar2", sec["link"]["href"])

    def test_section_taps_all_idle_keeps_rows(self):
        """Бар без событий: нули у кранов - это содержание секции, а не «Нет данных»."""
        manager = TapsManager(data_file=os.path.join(REPO_ROOT, "tests", "fixtures", "no_such_taps.json"))
        detail = manager.tap_activity_by_tap("bar3", "2026-08-24", "2026-08-30")
        self.assertEqual(0.0, detail["percent"])
        sec = section_taps(detail, bar_names={"bar3": "Кременчугская"}, link_href="/taps/bar3")
        self.assertEqual(5, len(sec["rows"]))
        self.assertEqual("0 из 7 дн.", sec["rows"][0]["sub"])
        self.assertIn("Простаивали весь период: 12 из 12", sec["note"])
        self.assertEqual(0.0, sec["total"]["value"])


def discount_row(name, amount, checks, pay=None):
    return {"ItemSaleEventDiscountType": name, "NonCashPaymentType": pay, "DiscountSum": amount,
            "UniqOrderId.OrdersCount": checks}


class DiscountTypes(unittest.TestCase):
    """Карточка «Скидки» (до 2026-12-14 «Списания баллов»): вкладка «Виды скидок»."""

    def test_card_opens_with_discount_types(self):
        """Вкладка видов - первая в реестре карточки и ленивая (свой запрос iiko)."""
        sections = build("loyaltyWriteoffs")
        self.assertEqual(["discount_types", "categories", "top_discount", "days"], [s["id"] for s in sections])
        self.assertTrue(sections[0]["lazy"])
        self.assertEqual("Виды скидок", sections[0]["title"])
        self.assertIn("discount_types", details.LAZY_SECTIONS)
        # Остальные вкладки карточки тоже называют деньги скидками, а не баллами.
        self.assertEqual("Скидки по категориям", sections[1]["heading"])
        self.assertTrue(sections[1]["formula"].startswith("Скидки категории"))

    def test_sums_by_name_and_matches_card(self):
        """Суммы по названию, доли, чеки; итог = карточка на тех же строках."""
        card = DashboardMetrics().calculate_metrics(DATA)["loyalty_points_written_off"]
        self.assertEqual(50, card)
        sec = section_discount_types({"data": DISCOUNT_TYPE_ROWS}, card_total=card)
        self.assertIsNone(sec["error"])
        self.assertEqual("money", sec["format"])
        self.assertTrue(sec["additive"])
        self.assertEqual([{"name": "Orderia", "value": 40, "share": 80.0, "sub": "1 чек."},
                          {"name": "Скидка сотруднику", "value": 10, "share": 20.0, "sub": "1 чек."}],
                         sec["rows"])
        self.assertIsNone(sec["rest"])
        self.assertEqual({"name": "Итого", "value": 50}, sec["total"])
        self.assertIsNone(sec["note"])  # сошлось с карточкой - без оговорок
        self.assertIn("ItemSaleEventDiscountType", sec["formula"])
        self.assertIn("не складываются", sec["formula"])  # чеки по видам

    def test_same_name_merges_and_unnamed_is_visible(self):
        """Одно название в нескольких строках - одна строка; без названия - своя строка."""
        sec = section_discount_types({"data": [
            discount_row("Orderia", 30.4, 2), discount_row(" Orderia ", 9.6, 1),
            discount_row("", 7, 1), discount_row(None, 3, 1), discount_row("Надбавка", 0, 4),
        ]})
        self.assertEqual([("Orderia", 40, "3 чек."), (details.DISCOUNT_UNNAMED, 10, "2 чек.")],
                         [(r["name"], r["value"], r["sub"]) for r in sec["rows"]])
        self.assertEqual(50, sec["total"]["value"])
        self.assertIsNone(sec["note"])  # без суммы карточки сверять не с чем

    def test_unnamed_is_labeled_by_payment_type(self):
        """Скидка без названия подписана типом оплаты, чеки у каждой строки свои.

        Живой случай (ноябрь 2026, вся сеть): чек 58004 на Большом пр. закрыт без оплаты
        типом «Пролив» - 38 позиций, 18 620 ₽ ушли в скидку без названия. До правки
        строка была «Без названия в iiko · 2 102 чек.»: группа собирала и все позиции
        без скидки. Теперь запрос берёт только строки со скидкой (тест запроса ниже),
        а строка подписана типом оплаты: «Тип оплаты «Пролив» · 1 чек.».
        """
        sec = section_discount_types({"data": [
            discount_row("Orderia", 127432, 254),
            discount_row("", 18620, 1, pay="Пролив"),
            discount_row(None, 5, 1),  # ни названия, ни типа оплаты
            discount_row("CRM Marketing", 100, 2),
            discount_row(" CRM Marketing ", 30, 1, pay=" Пролив "),
        ]})
        self.assertEqual([("Orderia", 127432, "254 чек."),
                          ("Тип оплаты «Пролив»", 18620, "1 чек."),
                          ("CRM Marketing", 100, "2 чек."),
                          ("CRM Marketing (тип оплаты «Пролив»)", 30, "1 чек."),
                          (details.DISCOUNT_UNNAMED, 5, "1 чек.")],
                         [(r["name"], r["value"], r["sub"]) for r in sec["rows"]])
        self.assertEqual(127432 + 18620 + 5 + 100 + 30, sec["total"]["value"])
        self.assertIn("NonCashPaymentType", sec["formula"])
        self.assertIn("DiscountPercent > 0", sec["formula"])

    def test_top_ten_and_rest(self):
        rows = [discount_row(f"Акция {n:02d}", 100 - n, 1) for n in range(1, 13)]
        sec = section_discount_types({"data": rows})
        self.assertEqual(details.DISCOUNT_TYPES_TOP_N, len(sec["rows"]))
        self.assertEqual("Акция 01", sec["rows"][0]["name"])  # больше - выше
        self.assertEqual("Остальные виды (2)", sec["rest"]["name"])
        self.assertEqual(88 + 89, sec["rest"]["value"])
        self.assertEqual(sum(100 - n for n in range(1, 13)), sec["total"]["value"])
        self.assertEqual(sec["total"]["value"], shown_sum(sec))

    def test_note_when_card_differs(self):
        rows = {"data": [discount_row("Orderia", 40, 1)]}
        sec = section_discount_types(rows, card_total=1234.4)
        self.assertIn("На карточке 1 234 ₽", sec["note"])
        self.assertEqual(40, sec["total"]["value"])  # разницу не прячем в «Остальные»
        self.assertIsNone(sec["rest"])
        # Копейки, которые округление съедает, оговорки не дают.
        self.assertIsNone(section_discount_types(rows, card_total=40.3)["note"])

    def test_empty_period(self):
        for payload in ({"data": []}, {}, None, {"data": [discount_row(None, 0, 5)]}):
            sec = section_discount_types(payload, card_total=0)
            self.assertIsNone(sec["error"], payload)
            self.assertEqual([], sec["rows"], payload)
            self.assertIsNone(sec["rest"], payload)
            self.assertIsNone(sec["note"], payload)


class DiscountTypesRequest(unittest.TestCase):
    """OlapReports.get_discount_types_report: по названию скидки, фильтры - как у карточки."""

    def _olap(self, token="t"):
        # Конструктор создаёт IikoAPI (читает конфиг) - обходим __init__.
        olap = OlapReports.__new__(OlapReports)
        olap.token = token
        olap.api = type("Api", (), {"base_url": "https://example.invalid/resto/api"})()
        return olap

    def test_request_body_and_rows(self):
        olap = self._olap()
        rows = [discount_row("Orderia", 40, 1)]
        with patch("core.olap_reports.requests.post") as post:
            post.return_value.status_code = 200
            post.return_value.json.return_value = {"data": rows}
            result = olap.get_discount_types_report("2026-08-24", "2026-08-31", LIG)
        self.assertEqual({"data": rows}, result)
        url = post.call_args.args[0]
        body = post.call_args.kwargs["json"]
        self.assertEqual("https://example.invalid/resto/api/v2/reports/olap", url)
        self.assertEqual({"key": "t"}, post.call_args.kwargs["params"])
        self.assertEqual("SALES", body["reportType"])
        # Название скидки СТРОКИ: у строки одно, деньги по видам не двоятся; тип
        # оплаты - подпись скидки без названия (чек «без оплаты» типом «Пролив»).
        self.assertEqual(["ItemSaleEventDiscountType", "NonCashPaymentType"], body["groupByRowFields"])
        self.assertEqual(["DiscountSum", "UniqOrderId.OrdersCount"], body["aggregateFields"])
        # Только строки со скидкой: иначе «чеки» группы без названия - почти все чеки
        # периода. DiscountSum в iiko не фильтруется, поэтому фильтр по проценту.
        self.assertEqual({"filterType": "Range", "from": 0, "to": 1000,
                          "includeLow": False, "includeHigh": True},
                         body["filters"]["DiscountPercent"])
        # Период, бар и удалённые - ровно как у единого запроса карточки.
        main = olap._build_all_sales_olap_request("2026-08-24", "2026-08-31", LIG)
        self.assertEqual(main["filters"],
                         {k: v for k, v in body["filters"].items() if k != "DiscountPercent"})
        self.assertNotIn("DiscountPercent", main["filters"])  # единый запрос не задет
        self.assertEqual([LIG], body["filters"]["Store.Name"]["values"])

    def test_failures_return_none(self):
        olap = self._olap()
        with patch("core.olap_reports.requests.post") as post:
            post.return_value.status_code = 500
            post.return_value.text = "boom"
            self.assertIsNone(olap.get_discount_types_report("2026-08-24", "2026-08-31"))
            post.side_effect = ConnectionError("нет сети")
            self.assertIsNone(olap.get_discount_types_report("2026-08-24", "2026-08-31"))
        with patch("core.olap_reports.requests.post") as post:
            post.return_value.status_code = 200
            post.return_value.json.return_value = {}
            self.assertEqual({"data": []}, olap.get_discount_types_report("2026-08-24", "2026-08-31"))
        with patch("core.olap_reports.requests.post") as post:
            self.assertIsNone(self._olap(token=None).get_discount_types_report("2026-08-24", "2026-08-31"))
            post.assert_not_called()


class FixtureOlap:
    """iiko отвечает фикстурой и считает обращения."""

    calls = 0
    types_calls = 0  # отдельный запрос «Видов скидок»

    def __init__(self):
        self.api = type("Api", (), {"base_url": "https://example.invalid/resto/api"})()

    def connect(self):
        return True

    def disconnect(self):
        return None

    def get_all_sales_report(self, date_from, date_to, bar_name=None):
        FixtureOlap.calls += 1
        # Как iiko: фильтр Store.Name оставляет строки одного бара.
        rows = [dict(r) for r in FIXTURE_ROWS if not bar_name or r["Store.Name"] == bar_name]
        return {"data": rows}

    def get_discount_types_report(self, date_from, date_to, bar_name=None):
        FixtureOlap.types_calls += 1
        # Все скидки фикстуры - в Лиговском; у другого бара iiko отдаст только строку без скидки.
        if bar_name and bar_name != LIG:
            return {"data": [dict(DISCOUNT_TYPE_ROWS[0])]}
        return {"data": [dict(r) for r in DISCOUNT_TYPE_ROWS]}


class FailingOlap(FixtureOlap):
    def get_all_sales_report(self, date_from, date_to, bar_name=None):
        FixtureOlap.calls += 1
        return None


def make_client():
    app = Flask(__name__)
    app.register_blueprint(dashboard_bp)
    app.register_blueprint(employee_bp)
    app.register_blueprint(analysis_bp)
    return app.test_client()


class DetailsEndpoint(unittest.TestCase):
    """POST /api/dashboard-card-details."""

    def setUp(self):
        DASHBOARD_OLAP_CACHE.clear()
        FixtureOlap.calls = 0
        FixtureOlap.types_calls = 0

    @patch("routes.dashboard.taps_manager.calculate_tap_activity_for_period", return_value=0)
    @patch("routes.dashboard.OlapReports", FixtureOlap)
    def test_details_share_cache_and_match_card(self, _tap_activity):
        client = make_client()
        card = client.post("/api/dashboard-analytics", json={"bar": "", **PERIOD})
        self.assertEqual(200, card.status_code, card.get_data(as_text=True))
        card = card.get_json()

        response = client.post("/api/dashboard-card-details",
                               json={"venue_key": "all", "metric": "revenueDraft", **PERIOD})
        self.assertEqual(200, response.status_code, response.get_data(as_text=True))
        payload = response.get_json()
        self.assertEqual(1, FixtureOlap.calls)  # один поход в iiko на карточку и детали
        self.assertEqual("revenueDraft", payload["metric"])
        self.assertEqual({"from": PERIOD["date_from"], "to": PERIOD["date_to"]}, payload["period"])
        sections = {s["id"]: s for s in payload["sections"]}
        self.assertEqual(["top_revenue", "local_import", "draft_liters"], [s["id"] for s in payload["sections"]])
        self.assertEqual(round(card["revenueDraft"]), sections["top_revenue"]["total"]["value"])
        self.assertTrue(sections["draft_liters"]["lazy"])

        employees = client.post("/api/employee-metrics-breakdown", json={"venue_key": "all", **PERIOD}).get_json()
        self.assertEqual(1, FixtureOlap.calls)
        egor = [e for e in employees["employees"] if e["name"] == "Егор"][0]
        self.assertEqual(2, egor["cardChecks"])
        self.assertEqual(0, egor["nocardChecks"])
        self.assertEqual(round(card["cardRevenue"]), employees["total"]["cardRevenue"])
        self.assertEqual(card["cardChecks"], employees["total"]["cardChecks"])

    @patch("routes.dashboard.OlapReports", FixtureOlap)
    def test_validation(self):
        client = make_client()
        self.assertEqual(400, client.post("/api/dashboard-card-details", json={"metric": "revenue"}).status_code)
        self.assertEqual(400, client.post("/api/dashboard-card-details", json={"metric": "nope", **PERIOD}).status_code)
        self.assertEqual(400, client.post("/api/dashboard-card-details",
                                          json={"metric": "revenue", "section": "nope", **PERIOD}).status_code)
        self.assertEqual(0, FixtureOlap.calls)

    @patch("routes.dashboard.OlapReports", FailingOlap)
    def test_iiko_failure_is_500_and_not_cached(self):
        client = make_client()
        for _ in range(2):
            response = client.post("/api/dashboard-card-details", json={"metric": "revenue", **PERIOD})
            self.assertEqual(500, response.status_code)
        self.assertEqual(2, FixtureOlap.calls)

    @patch("routes.dashboard.OlapReports", FailingOlap)
    def test_taps_bulk_does_not_touch_olap(self):
        """У кранов все секции ленивые: недоступный iiko не прячет локальные данные кранов."""
        client = make_client()
        response = client.post("/api/dashboard-card-details", json={"metric": "tapActivity", **PERIOD})
        self.assertEqual(200, response.status_code, response.get_data(as_text=True))
        sections = response.get_json()["sections"]
        self.assertEqual(["taps"], [s["id"] for s in sections])
        self.assertTrue(sections[0]["lazy"])
        self.assertEqual(0, FixtureOlap.calls)
        # Доля розлива с 2026-09-05 тоже только ленивая («Литры») - OLAP не нужен.
        response = client.post("/api/dashboard-card-details", json={"metric": "draftShare", **PERIOD})
        self.assertEqual(200, response.status_code, response.get_data(as_text=True))
        self.assertEqual(["draft_liters"], [s["id"] for s in response.get_json()["sections"]])
        self.assertEqual(0, FixtureOlap.calls)

    @patch("routes.dashboard.DailyPlansGenerator")
    @patch("routes.dashboard.taps_manager.calculate_tap_activity_for_period", return_value=0)
    @patch("routes.dashboard.OlapReports", FixtureOlap)
    def test_single_venue_without_stores_and_with_daily_plan(self, _tap_activity, plans_cls):
        plans_cls.return_value.load_daily_plans.return_value = {"2026-08-24": {"ligovskiy": 900.0, "all": 1000.0}}
        client = make_client()
        response = client.post("/api/dashboard-card-details",
                               json={"venue_key": "ligovskiy", "metric": "revenue", **PERIOD})
        self.assertEqual(200, response.status_code, response.get_data(as_text=True))
        sections = {s["id"]: s for s in response.get_json()["sections"]}
        self.assertNotIn("stores", sections)  # один бар - разреза по барам нет
        days = sections["days"]
        self.assertEqual(1950, days["total"]["value"])  # только Лиговский: 1200 + 300 + 450
        self.assertEqual("план 900 ₽ · 133%", days["rows"][0]["sub"])  # 1200 / 900
        self.assertEqual(1, FixtureOlap.calls)
        plans_cls.return_value.load_daily_plans.assert_called_once_with()

    @patch("routes.dashboard.load_draft_kegs")
    @patch("routes.dashboard.DraftKegAnalysis")
    def test_lazy_draft_liters(self, analysis_cls, loader):
        with open(os.path.join(REPO_ROOT, "tests", "fixtures", "draft_kegs_sample.json"), encoding="utf-8") as f:
            block = json.load(f)["Общая"]
        loader.return_value = {"transactions": [], "sales": [], "dish_map": {}, "fetched_at": "12:34"}
        analysis_cls.return_value.build.return_value = block
        client = make_client()
        response = client.post("/api/dashboard-card-details",
                               json={"venue_key": "ligovskiy", "metric": "draftShare", "section": "draft_liters", **PERIOD})
        self.assertEqual(200, response.status_code, response.get_data(as_text=True))
        sec = response.get_json()["section"]
        self.assertEqual("draft_liters", sec["id"])
        self.assertEqual(5, len(sec["rows"]))
        self.assertIn("данные iiko на 12:34", sec["note"])
        loader.assert_called_once_with("Лиговский", PERIOD["date_from"], PERIOD["date_to"])
        # Сырьё и ВКЛЮЧИТЕЛЬНЫЕ даты уходят в расчёт ровно как на /draft.
        analysis_cls.assert_called_once_with(transactions=[], sales=[], dish_map={},
                                             date_from=PERIOD["date_from"], date_to=PERIOD["date_to"])
        analysis_cls.return_value.build.assert_called_once_with("Лиговский")

        loader.return_value = None
        response = client.post("/api/dashboard-card-details",
                               json={"venue_key": "all", "metric": "draftShare", "section": "draft_liters", **PERIOD})
        self.assertEqual(502, response.status_code)

    def test_lazy_taps_uses_taps_manager(self):
        client = make_client()
        with patch("routes.dashboard.taps_manager") as manager:
            manager.tap_activity_by_tap.return_value = {
                "days": 7, "total_taps": 24, "active_tap_days": 14, "percent": 8.33,
                "taps": [{"bar_id": "bar2", "bar_name": "Бар 2", "tap_number": n, "active_days": 7 if n < 3 else 0,
                          "current_beer": None} for n in range(1, 25)],
            }
            response = client.post("/api/dashboard-card-details",
                                   json={"venue_key": "ligovskiy", "metric": "tapActivity", "section": "taps", **PERIOD})
        self.assertEqual(200, response.status_code, response.get_data(as_text=True))
        sec = response.get_json()["section"]
        manager.tap_activity_by_tap.assert_called_once_with("bar2", PERIOD["date_from"], PERIOD["date_to"])
        self.assertEqual("/taps/bar2", sec["link"]["href"])
        self.assertEqual(8.3, sec["total"]["value"])  # проценты в секции - до 0,1, как на карточке
        self.assertTrue(sec["rows"][0]["name"].endswith("Лиговский"))

    @patch("routes.dashboard.taps_manager.calculate_tap_activity_for_period", return_value=0)
    @patch("routes.dashboard.OlapReports", FixtureOlap)
    def test_lazy_discount_types_matches_card(self, _tap_activity):
        """«Виды скидок»: свой запрос iiko в кэше, итог = карточка «Скидки»."""
        client = make_client()
        card = client.post("/api/dashboard-analytics", json={"bar": "", **PERIOD}).get_json()
        self.assertEqual(50, card["loyaltyWriteoffs"])

        bulk = client.post("/api/dashboard-card-details", json={"metric": "loyaltyWriteoffs", **PERIOD})
        self.assertEqual(200, bulk.status_code, bulk.get_data(as_text=True))
        stub = bulk.get_json()["sections"][0]
        self.assertEqual(("discount_types", True), (stub["id"], stub["lazy"]))
        self.assertEqual(0, FixtureOlap.types_calls)  # заглушка в iiko не ходит

        body = {"venue_key": "all", "metric": "loyaltyWriteoffs", "section": "discount_types", **PERIOD}
        for _ in range(2):
            response = client.post("/api/dashboard-card-details", json=body)
            self.assertEqual(200, response.status_code, response.get_data(as_text=True))
        sec = response.get_json()["section"]
        self.assertEqual("discount_types", sec["id"])
        self.assertEqual(["Orderia", "Скидка сотруднику"], [r["name"] for r in sec["rows"]])
        self.assertEqual(card["loyaltyWriteoffs"], sec["total"]["value"])
        self.assertIsNone(sec["note"])
        self.assertEqual(1, FixtureOlap.types_calls)  # второй раз - из кэша
        self.assertEqual(1, FixtureOlap.calls)  # сумма карточки - из кэша карточки

        # Бар без скидок: пустая вкладка, а не ошибка.
        response = client.post("/api/dashboard-card-details",
                               json={**body, "venue_key": "kremenchugskaya"})
        self.assertEqual(200, response.status_code, response.get_data(as_text=True))
        self.assertEqual([], response.get_json()["section"]["rows"])
        self.assertEqual(2, FixtureOlap.types_calls)  # у бара свой ключ кэша

    def test_lazy_discount_types_iiko_failure(self):
        """Сбой запроса видов - 500, не кэшируется; сбой карточки - вкладка без сверки."""
        class TypesFail(FixtureOlap):
            def get_discount_types_report(self, date_from, date_to, bar_name=None):
                FixtureOlap.types_calls += 1
                return None

        class SalesFail(FixtureOlap):
            def get_all_sales_report(self, date_from, date_to, bar_name=None):
                FixtureOlap.calls += 1
                return None

        client = make_client()
        body = {"metric": "loyaltyWriteoffs", "section": "discount_types", **PERIOD}
        with patch("routes.dashboard.OlapReports", TypesFail):
            for _ in range(2):
                response = client.post("/api/dashboard-card-details", json=body)
                self.assertEqual(500, response.status_code)
                self.assertIn("скидки по видам", response.get_json()["error"])
        self.assertEqual(2, FixtureOlap.types_calls)
        self.assertEqual(0, FixtureOlap.calls)  # до суммы карточки не дошло

        with patch("routes.dashboard.OlapReports", SalesFail):
            response = client.post("/api/dashboard-card-details", json=body)
        self.assertEqual(200, response.status_code, response.get_data(as_text=True))
        sec = response.get_json()["section"]
        self.assertEqual(50, sec["total"]["value"])
        self.assertIsNone(sec["note"])


class DraftLoaderSharesCache(unittest.TestCase):
    """core/draft_loader.py: /api/draft-kegs и карточка читают одну запись кэша."""

    class DraftOlap(FixtureOlap):
        def get_draft_writeoff_report(self, date_from, date_to, bar_name=None):
            FixtureOlap.calls += 1
            return {"data": []}

        def get_draft_sales_by_dish(self, date_from, date_to, bar_name=None):
            return {"data": []}

        def get_dish_ingredient_map(self, date_from, date_to, use_cache=True):
            return {}

    def setUp(self):
        DASHBOARD_OLAP_CACHE.clear()
        FixtureOlap.calls = 0

    def test_same_cache_key_for_page_and_card(self):
        from core.draft_loader import load_draft_kegs
        with patch("core.draft_loader.OlapReports", self.DraftOlap):
            raw = load_draft_kegs(None, PERIOD["date_from"], PERIOD["date_to"])
            self.assertEqual({"transactions", "sales", "dish_map", "fetched_at"}, set(raw))
            self.assertIn("draft_kegs_v2_ALL_2026-08-24_2026-08-31", DASHBOARD_OLAP_CACHE)
            client = make_client()
            response = client.post("/api/draft-kegs", json={"bar": "", **PERIOD})
            # Пустые проводки: страница честно отдаёт 404 «Нет данных», но в iiko не ходит -
            # сырьё взято из той же записи кэша, что положил load_draft_kegs.
            self.assertEqual(404, response.status_code)
        self.assertEqual(1, FixtureOlap.calls)



class BudgetMetrics(unittest.TestCase):
    """Скидки (до 2026-12-14 «Списания баллов») — бюджетная метрика (2026-09-05): план — потолок, меньше лучше."""

    def test_plan_score_mirror(self):
        # Обычная метрика - как есть; бюджетная - зеркало 200 - p, не ниже нуля.
        self.assertEqual(103, plan_score(103))
        self.assertEqual(97, plan_score(103, budget=True))
        self.assertEqual(105, plan_score(95, budget=True))
        self.assertEqual(100, plan_score(100, budget=True))
        self.assertEqual(0, plan_score(250, budget=True))
        # Светофор экспорта: до 100% бюджета зелёный (score >= 100), 100-110% жёлтый
        # (score >= 90), дальше красный.
        self.assertGreaterEqual(plan_score(110, budget=True), 90)
        self.assertLess(plan_score(110.5, budget=True), 90)

    def test_budget_metrics_mirror_frontend(self):
        """BUDGET_METRICS = метрики с `budget: true` в config.js и в comparison.js."""
        js_dir = os.path.join(REPO_ROOT, "static", "js", "dashboard")
        with open(os.path.join(js_dir, "core", "config.js"), encoding="utf-8") as f:
            config = f.read()
        ids = [(m.start(), m.group(1)) for m in re.finditer(r"id: '([A-Za-z]+)'", config)]
        config_budget = set()
        for m in re.finditer(r"budget: true", config):
            config_budget.add([i for pos, i in ids if pos < m.start()][-1])
        self.assertEqual(set(BUDGET_METRICS), config_budget)

        with open(os.path.join(js_dir, "modules", "comparison.js"), encoding="utf-8") as f:
            comparison = f.read()
        comparison_budget = set(re.findall(r"key: '([A-Za-z]+)'[^\n]*budget: true", comparison))
        self.assertEqual(set(BUDGET_METRICS), comparison_budget)


if __name__ == "__main__":
    unittest.main()
