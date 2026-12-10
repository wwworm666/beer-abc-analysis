"""
Модуль для детального анализа эффективности сотрудника
"""

from typing import Dict, Iterable, List, Optional, Tuple


def name_words(name) -> frozenset:
    """Слова имени без регистра, лишних пробелов и разницы «ё»/«е»."""
    return frozenset(str(name or '').lower().replace('ё', 'е').split())


def match_name(name, candidates: Iterable) -> Tuple[Optional[str], Optional[str]]:
    """Найти среди имён `candidates` того же человека, что `name`.

    Единое правило для всех отчётов страницы «Сотрудник» (OLAP по AuthUser, список
    сотрудников iiko, карты лояльности) — до 2026-12-10 сводный отчёт искал имя по
    словам, а розлив, фасовка, кухня и отмены — только точным совпадением, и
    «Петров Иван» вместо «Иван Петров» давал выручку без долей и топа.

    Порядок:
      1. точное совпадение;
      2. те же слова в любом порядке («Иван Петров» = «Петров Иван»);
      3. все слова `name` (не меньше двух) входят в имя-кандидат
         («Иван Петров» -> «Петров Иван Сергеевич»).
    На шагах 2-3 подходящее имя должно быть одно: двое похожих — это два разных
    человека, и подставить любого значит показать чужие цифры.

    Возвращает (имя-кандидат, как найдено): how — 'exact' | 'words' | 'subset';
    (None, 'ambiguous') — похожих несколько; (None, None) — не найдено.
    """
    if not name:
        return None, None
    cands = [c for c in dict.fromkeys(candidates) if c]
    if name in cands:
        return name, 'exact'
    words = name_words(name)
    if not words:
        return None, None
    same = [c for c in cands if name_words(c) == words]
    if len(same) == 1:
        return same[0], 'words'
    if len(same) > 1:
        return None, 'ambiguous'
    if len(words) >= 2:
        wider = [c for c in cands if words < name_words(c)]
        if len(wider) == 1:
            return wider[0], 'subset'
        if len(wider) > 1:
            return None, 'ambiguous'
    return None, None


def lookup_by_name(mapping: Optional[dict], name, default=0):
    """Значение словаря «имя -> число» для `name` по правилу match_name."""
    if not mapping:
        return default
    key, _how = match_name(name, mapping.keys())
    return mapping[key] if key is not None else default


class EmployeeMetricsCalculator:
    """Класс для расчета метрик эффективности одного сотрудника"""

    # Системные пользователи для фильтрации
    SYSTEM_USERS = [
        'Пользователь для централизованной доставки',
        'Системный пользователь',
        'Неизвестно'
    ]

    def calculate(
        self,
        employee_name: str,
        aggregated_data: Optional[dict],
        draft_data: Optional[dict],
        bottles_data: Optional[dict],
        kitchen_data: Optional[dict],
        cancelled_data: Optional[dict],
        attendances: Optional[List[dict]] = None,
        plan_revenue: float = 0.0,
        date_from: str = None,
        date_to: str = None,
        shifts_count_override: int = None,
        total_hours_override: float = None,
        late_count_override: int = 0,
        loyalty_cards_count: int = 0,
        total_revenue_override: float = None,
        shift_revenue: float = None
    ) -> dict:
        """
        Рассчитать все метрики для сотрудника

        Args:
            employee_name: Имя сотрудника
            aggregated_data: Агрегированные данные по сотрудникам (OrderNum, DishDiscountSumInt)
            draft_data: Данные разливного пива (OLAP)
            bottles_data: Данные фасовки (OLAP)
            kitchen_data: Данные кухни (OLAP)
            cancelled_data: Данные отмен/возвратов (OLAP)
            attendances: Данные о сменах (iiko attendance API) - deprecated
            plan_revenue: План выручки
            date_from: Дата начала периода (YYYY-MM-DD)
            date_to: Дата окончания периода (YYYY-MM-DD)
            shifts_count_override: Количество смен из кассовых смен
            total_hours_override: Часы работы из кассовых смен
            late_count_override: Опоздания — смены, открытые позже 14:30
            shift_revenue: Выручка кассовых смен, которые открыл сотрудник
                (для shift_plan_percent — так план считает «Расчёт ЗП»)

        Returns:
            dict с метриками
        """
        # Получаем агрегированные данные для сотрудника
        # aggregated_data теперь keyed по AuthUser ("Авторизовал") — формат может отличаться от employee_name
        # Имя ищется одним правилом во всех отчётах (match_name): точно, те же слова
        # в любом порядке, или все слова внутри более длинного имени — но только
        # если похожее имя одно. Несколько похожих — предупреждение, а не чужие цифры.
        warnings = []
        ambiguous = False
        emp_aggregated = {}
        if aggregated_data:
            agg_name, how = match_name(employee_name, aggregated_data.keys())
            if agg_name is not None:
                emp_aggregated = aggregated_data[agg_name] or {}
            ambiguous = ambiguous or how == 'ambiguous'

        # Количество чеков — уникальные заказы из OLAP
        total_checks = int(emp_aggregated.get('UniqOrderId.OrdersCount', 0) or 0)
        discount_sum = float(emp_aggregated.get('DiscountSum', 0) or 0)

        # Выручка: приоритет — кассовые смены (override), fallback — OLAP
        if total_revenue_override is not None:
            total_revenue = total_revenue_override
        else:
            total_revenue = float(emp_aggregated.get('DishDiscountSumInt', 0) or 0)

        # Средний чек — считаем из OLAP (выручка OLAP / чеки OLAP), не мешая с кассовыми сменами
        olap_revenue = float(emp_aggregated.get('DishDiscountSumInt', 0) or 0)

        # Фильтруем записи по сотруднику для расчёта по категориям.
        # kitchen_data содержит всё кроме напитков (OLAP ExcludeValues);
        # кухня = строго группа «ЕДА», остальное (НАБОРЫ, Чай/Кофе, Газ и Пэт) — «Прочее»
        draft_records, how_d = self._records_of(draft_data, employee_name)
        bottles_records, how_b = self._records_of(bottles_data, employee_name)
        non_drink_records, how_k = self._records_of(kitchen_data, employee_name)
        cancelled_records, how_c = self._records_of(cancelled_data, employee_name)
        ambiguous = ambiguous or 'ambiguous' in (how_d, how_b, how_k, how_c)
        kitchen_records = [r for r in non_drink_records if r.get('DishGroup.TopParent', '') == 'ЕДА']
        other_records = [r for r in non_drink_records if r.get('DishGroup.TopParent', '') != 'ЕДА']

        # 1. Выручка по категориям
        draft_revenue = self._sum_revenue(draft_records)
        bottles_revenue = self._sum_revenue(bottles_records)
        kitchen_revenue = self._sum_revenue(kitchen_records)
        other_revenue = self._sum_revenue(other_records)

        # 2. Доли категорий
        draft_share = (draft_revenue / total_revenue * 100) if total_revenue > 0 else 0
        bottles_share = (bottles_revenue / total_revenue * 100) if total_revenue > 0 else 0
        kitchen_share = (kitchen_revenue / total_revenue * 100) if total_revenue > 0 else 0
        other_share = (other_revenue / total_revenue * 100) if total_revenue > 0 else 0

        # 3. Данные о сменах
        shifts_count = 0
        total_hours = 0.0

        # Приоритет: override параметры (из кассовых смен) > attendances (deprecated)
        if shifts_count_override is not None:
            shifts_count = shifts_count_override
        if total_hours_override is not None:
            total_hours = total_hours_override

        if shifts_count_override is None and total_hours_override is None and attendances:
            # DEPRECATED: fallback на attendance API
            filtered_attendances = []
            for a in attendances:
                shift_date = a.get('date')
                if shift_date and date_from and date_to:
                    if date_from <= shift_date <= date_to:
                        filtered_attendances.append(a)
                else:
                    filtered_attendances.append(a)

            shifts_count = len([a for a in filtered_attendances if a.get('duration_minutes')])
            total_hours = sum((a.get('duration_minutes') or 0) for a in filtered_attendances) / 60

        # 4. Выручка/смена и выручка/час
        revenue_per_shift = (total_revenue / shifts_count) if shifts_count > 0 else 0
        revenue_per_hour = (total_revenue / total_hours) if total_hours > 0 else 0

        # 5. Средний чек — из OLAP (оба значения из одного источника)
        avg_check = (olap_revenue / total_checks) if total_checks > 0 else 0

        # 6. Топ сортов пива (только напитки)
        drink_records = draft_records + bottles_records
        top_beers = self._get_top_beers(drink_records)

        # 7. Наценка (взвешенная средняя) — по всем категориям, включая «Прочее»
        all_records = draft_records + bottles_records + kitchen_records + other_records
        avg_markup = self._calculate_weighted_markup(all_records) * 100

        # 8. % скидок от выручки
        gross_revenue = total_revenue + discount_sum
        discount_percent = (discount_sum / gross_revenue * 100) if gross_revenue > 0 else 0

        # 9. Отмены/возвраты - количество удалённых чеков (напрямую из cancelled_data)
        cancelled_count = int(self._sum_field(cancelled_records, 'OrderNum'))

        # 10. План/факт выручки в процентах. Две разные доли, обе от одного плана —
        # суммы дневных планов бара в дни смен сотрудника (core/employee_plans):
        #   plan_fact_percent  — ЛИЧНЫЕ продажи (OLAP по «Авторизовал») / план:
        #                        вклад человека, в смену вдвоём каждый даст меньше 100%;
        #   shift_plan_percent — выручка кассовых смен, которые он открыл / план:
        #                        выполнение плана сменой — так считает «Расчёт ЗП».
        plan_fact_percent = (total_revenue / plan_revenue * 100) if plan_revenue > 0 else 0
        shift_plan_percent = ((shift_revenue or 0) / plan_revenue * 100) if plan_revenue > 0 else 0

        if ambiguous:
            warnings.append(
                f'В отчётах iiko несколько похожих имён на «{employee_name}»: продажи не '
                'сопоставлены, чтобы не показать чужие. Выберите имя из списка.')

        return {
            'employee_name': employee_name,
            'total_revenue': round(total_revenue, 2),

            # Доли по категориям (other_* — скрытая категория «Прочее»)
            'draft_share': round(draft_share, 2),
            'bottles_share': round(bottles_share, 2),
            'kitchen_share': round(kitchen_share, 2),
            'other_share': round(other_share, 2),

            # Выручка по категориям
            'draft_revenue': round(draft_revenue, 2),
            'bottles_revenue': round(bottles_revenue, 2),
            'kitchen_revenue': round(kitchen_revenue, 2),
            'other_revenue': round(other_revenue, 2),

            # Эффективность
            'shifts_count': shifts_count,
            'work_hours': round(total_hours, 1),
            'revenue_per_shift': round(revenue_per_shift, 2),
            'revenue_per_hour': round(revenue_per_hour, 2),

            # Продажи
            'top_beers': top_beers,

            # Чеки
            'total_checks': total_checks,
            'avg_check': round(avg_check, 2),

            # Наценка и скидки
            'avg_markup': round(avg_markup, 2),
            'discount_sum': round(discount_sum, 2),
            'discount_percent': round(discount_percent, 2),

            # Отмены - количество удалённых чеков
            'cancelled_count': cancelled_count,

            # План/факт: план — дневные планы бара в дни смен; личные продажи и
            # выручка кассовых смен — две разные доли (см. п. 10 выше)
            'plan_revenue': round(plan_revenue, 2),
            'plan_fact_percent': round(plan_fact_percent, 1),
            'shift_revenue': round(shift_revenue or 0, 2),
            'shift_plan_percent': round(shift_plan_percent, 1),

            # Опоздания (смены, открытые позже 14:30 — core/iiko_api)
            'late_count': late_count_override,

            # Новые карты лояльности
            'loyalty_cards_count': loyalty_cards_count,

            # Что не удалось сопоставить — показывается на странице, а не молча нулём
            'warnings': warnings,
        }

    def _records_of(self, data: Optional[dict], employee_name: str) -> Tuple[List[dict], Optional[str]]:
        """Строки OLAP-отчёта сотрудника и как найдено имя (match_name).

        Имя в строках — WaiterName (это «Авторизовал», core/olap_reports
        ._alias_auth_to_waiter). Имя ищется тем же правилом, что в сводном отчёте.
        """
        if not data or not data.get('data'):
            return [], None
        rows = data['data']
        name, how = match_name(employee_name, (r.get('WaiterName') for r in rows))
        if name is None:
            return [], how
        return [r for r in rows if r.get('WaiterName') == name], how

    def _filter_by_employee(self, data: Optional[dict], employee_name: str) -> List[dict]:
        """Записи сотрудника (см. _records_of)."""
        return self._records_of(data, employee_name)[0]

    def _sum_revenue(self, records: List[dict]) -> float:
        """
        Суммирование выручки (DishDiscountSumInt).

        ВАЖНО: OLAP API v2 возвращает DishDiscountSumInt в РУБЛЯХ (float),
        а не в копейках. Это подтверждается документацией iiko (тип MONEY).
        """
        total = 0.0
        for r in records:
            try:
                val = r.get('DishDiscountSumInt', 0)
                if val:
                    total += float(val)
            except (ValueError, TypeError):
                continue
        return total

    def _sum_field(self, records: List[dict], field: str) -> float:
        """Суммирование произвольного поля"""
        total = 0.0
        for r in records:
            try:
                val = r.get(field, 0)
                if val:
                    total += float(val)
            except (ValueError, TypeError):
                continue
        return total

    def _calculate_weighted_markup(self, records: List[dict]) -> float:
        """Расчет взвешенной наценки по себестоимости"""
        total_weighted = 0.0
        total_cost = 0.0

        for r in records:
            try:
                markup = r.get('ProductCostBase.MarkUp', 0)
                cost = r.get('ProductCostBase.ProductCost', 0)
                if markup and cost:
                    markup = float(markup)
                    cost = float(cost)
                    if cost > 0:
                        total_weighted += markup * cost
                        total_cost += cost
            except (ValueError, TypeError):
                continue

        return (total_weighted / total_cost) if total_cost > 0 else 0

    def _get_top_beers(self, records: List[dict], top_n: int = 10) -> List[dict]:
        """Получить топ продаваемых сортов пива"""
        if not records:
            return []

        # Группируем по названию блюда
        beer_sales = {}
        for r in records:
            dish_name = r.get('DishName', '')
            if dish_name:
                if dish_name not in beer_sales:
                    beer_sales[dish_name] = {'quantity': 0, 'revenue': 0.0}
                try:
                    qty = r.get('DishAmountInt', 0)
                    rev = r.get('DishDiscountSumInt', 0)
                    if qty:
                        beer_sales[dish_name]['quantity'] += int(qty)
                    if rev:
                        beer_sales[dish_name]['revenue'] += float(rev)
                except (ValueError, TypeError):
                    continue

        # Сортируем по выручке
        sorted_beers = sorted(
            beer_sales.items(),
            key=lambda x: x[1]['revenue'],
            reverse=True
        )

        return [
            {
                'name': name,
                'quantity': data['quantity'],
                'revenue': round(data['revenue'], 2)
            }
            for name, data in sorted_beers[:top_n]
        ]


def get_employees_from_waiter_data(data: dict) -> List[str]:
    """
    Извлечь уникальные имена сотрудников из OLAP данных

    Args:
        data: Результат OLAP запроса с WaiterName

    Returns:
        Отсортированный список уникальных имен сотрудников
    """
    if not data or not data.get('data'):
        return []

    system_users = [
        'Пользователь для централизованной доставки',
        'Системный пользователь',
        'Неизвестно',
        ''
    ]

    employees = set()
    for record in data['data']:
        name = record.get('WaiterName', '')
        if name and name not in system_users:
            employees.add(name)

    return sorted(list(employees))
