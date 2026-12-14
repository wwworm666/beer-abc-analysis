# -*- coding: utf-8 -*-
"""Карточка «KPI» дашборда: выполнение KPI-целей месяца баром (2026-12-14).

Зачем
-----
Владелец: «в дашборд нужно добавить одну карточку план-факт KPI». Цели KPI ставятся на
месяц по барам (страница «Цели», data/kpi_targets.json), но выполнение было видно только
по людям («Расчёт ЗП», «Дашборд сотрудника»). Карточка отвечает, как бар в целом идёт к
этим целям за период полосы, а внутри - показатели, бары и личный KPI сотрудников.

Как считается (тот же текст - в «Как считается» вкладок)
--------------------------------------------------------
1. Период режется по календарным месяцам (month_segments): у месяца свои KPI и цели.
   Длиннее KPI_MAX_MONTHS (3) месяцев не считаем, как на странице сотрудника.
2. Дни бара - дни, когда у бара есть ЗАКРЫТАЯ кассовая смена (смены - закрытые кассовые
   смены iiko, как в «Расчёте ЗП»). Сегодняшняя смена входит после закрытия: иначе
   продажи дня делились бы на смены без этого дня, и штучные показатели завышались.
3. Факты бара за эти дни (bar_metrics):
   - выручка, доли розлива/фасовки/кухни, чеки, средний чек, наценка, скидки - из строк
     единого запроса дашборда (routes/dashboard.load_dashboard_sales), теми же
     формулами DashboardMetrics, что у карточек;
   - доля чеков с едой = чеки, где есть позиция группы «ЕДА» / все чеки × 100;
   - продажи и выручка выбранных блюд - из тех же строк (DishName);
   - новые карты лояльности - уникальные телефоны гостей, созданных за период (его часть
     месяца, как у сотрудника; OlapReports.get_new_loyalty_phones_by_store_day);
   - «сколько раз провели скидку» - чеки бара со скидкой (get_discount_checks_by_store_day);
   - отмены - get_cancelled_by_store_day; смены, часы, опоздания - закрытые смены бара;
   - % плана = выручка / план бара на эти дни (core/employee_plans).
4. KpiCalculator.calculate_employee - тот же расчёт, что у сотрудника в «Расчёте ЗП»:
   цели бара на месяц, штучные показатели - на одну смену (факт / смены бара),
   % показателя = (факт − мин) / (цель − мин) × 100 в границах 0…200 (capped_ratio).
   Процент бара за месяц - kpi_percent: среднее % показателей.
5. Несколько месяцев и «Все бары» - среднее процентов «бар × месяц», взвешенное по числу
   закрытых смен. Бар без закрытых смен в месяце в среднее не входит («нет закрытых смен»,
   проверяется первым), бар, работавший без целей, - тоже («цели не заданы»).

Инвариант: «Итого» вкладок «Показатели» и «Бары» = число на карточке (одно и то же
поле payload['percent']). Вкладка «Сотрудники» - личный KPI людей (по всей сети, как в
«Расчёте ЗП»): он не складывается в KPI бара, итога у неё нет.

Файлы
-----
routes/dashboard.py (загрузка и кэш: load_dashboard_kpi, load_kpi_staff, POST
/api/dashboard-kpi, вкладки через /api/dashboard-card-details), core/olap_reports.py
(три счётчика «склад × день»), static/js/dashboard/modules/analytics.js (карточка),
docs/dashboard.md (раздел «Карточка KPI»), tests/test_dashboard_kpi.py.
"""

from core.dashboard_analysis import DashboardMetrics
from core.dashboard_details import normalize_date, _section
from core.employee_analysis import EmployeeMetricsCalculator
from core.employee_plans import BAR_NAME_MAPPING, normalize_bar_name
from core.kpi_calculator import (
    AVAILABLE_METRICS, KPI_MAX_MONTHS, RUSSIAN_BAR_NAMES, discount_metric_values, discount_of,
    dish_metric_map, kpi_percent, month_label, month_segments, targets_are_set,
)
from core.venues_config import IIKO_NAME_TO_KEY, SITE_BARS

_calc = DashboardMetrics()

STATUS_OK = 'ok'
STATUS_NO_TARGETS = 'no_targets'
STATUS_NO_SHIFTS = 'no_shifts'
STATUS_TOO_LONG = 'too_long'

# Подпись статуса бара в строке вкладки и в заметках.
STATUS_TEXT = {
    STATUS_NO_TARGETS: 'цели не заданы',
    STATUS_NO_SHIFTS: 'нет закрытых смен',
}

# Статусы личного KPI (routes/employee._kpi_by_employee) -> подпись строки «Сотрудники».
EMPLOYEE_STATUS_TEXT = {
    'no_targets': 'целей за месяц нет',
    'no_target_shifts': 'смены только на барах без целей',
    'no_shifts': 'нет закрытых смен',
    'error': 'не посчитан',
}

# Дополнительные запросы iiko по метрике KPI: какой счётчик «склад × день» нужен.
# Остальные метрики считаются из строк единого запроса дашборда и смен.
EXTRA_LOYALTY = 'loyalty'
EXTRA_DISCOUNTS = 'discounts'
EXTRA_CANCELLED = 'cancelled'
EXTRA_METHODS = {
    EXTRA_LOYALTY: 'get_new_loyalty_phones_by_store_day',
    EXTRA_DISCOUNTS: 'get_discount_checks_by_store_day',
    EXTRA_CANCELLED: 'get_cancelled_by_store_day',
}

# Поля строки KPI из KpiCalculator.calculate_employee, которые уходят в ответ.
KPI_ROW_FIELDS = (
    'name', 'metric', 'unit', 'decimals', 'per_shift', 'fact', 'target', 'min', 'no_targets',
    'fact_raw', 'shifts_divisor', 'target_period', 'min_period', 'period_decimals',
    'fact_parts', 'discount', 'dishes', 'no_dishes',
)

BAR_NAMES = {b['key']: b['name'] for b in SITE_BARS}
BAR_SHORT = {b['key']: b['short'] for b in SITE_BARS}

FORMULA_METRICS = (
    '% показателя = (факт − минимум) / (цель − минимум) × 100, от 0 до 200: факт на минимуме '
    'и ниже - 0%, на цели - 100%, потолок - 200%. Если минимум выше цели (опоздания, '
    'отмены), лучше меньше. Это тот же множитель, что у премии в «Расчёте ЗП». KPI бара = '
    'среднее % его показателей; цели и минимумы - цели бара на месяц со страницы «Цели». '
    'Факты - за дни, когда у бара есть закрытая кассовая смена (сегодняшняя смена войдёт '
    'после закрытия): доли, чеки, выручка, наценка - из тех же продаж, что карточки '
    'дашборда; доля чеков с едой = чеки с позицией группы «ЕДА» / все чеки × 100; новые '
    'карты - уникальные телефоны гостей, зарегистрированных за период; скидка - '
    'чеки, где она легла хотя бы на одну позицию. Штучные показатели (карты, скидки, '
    'блюда, отмены) ставятся на смену: под строкой - сумма за смены бара и цель на них '
    '(цель на смену × смены). Период из нескольких месяцев и «Все бары» - среднее '
    'процентов «бар × месяц», взвешенное по числу закрытых смен; бар без целей не входит.'
)

FORMULA_BARS = (
    'KPI бара = среднее % его показателей (вкладка «Показатели» при выборе бара). '
    'Вся сеть = среднее KPI баров, взвешенное по числу закрытых кассовых смен за период: '
    'Σ (KPI бара × смены бара) / Σ смен. Бар без целей на месяц в среднее не входит.'
)

FORMULA_EMPLOYEES = (
    'Личный KPI - ровно как в «Расчёте ЗП» и на странице сотрудника: факты человека по '
    'всем барам, где он работал за период, цели взвешены по его сменам на барах, '
    '% = среднее % его показателей. В списке - все, у кого за период есть закрытые '
    'кассовые смены на этом баре; под именем - смены здесь и всего. KPI бара считается '
    'по фактам бара, поэтому это не среднее строк.'
)


# ---------- мелкие хелперы ----------

def shift_venue(location):
    """Ключ бара по имени точки кассовой смены (как routes/employee._canon_venue)."""
    name = normalize_bar_name(location or '')
    return BAR_NAME_MAPPING.get(name, name)


def kpi_status(percent):
    """Цвет процента KPI: success >= 100 (цель), warning > 0 (выше минимума), danger = 0."""
    if percent is None:
        return 'neutral'
    if percent >= 100:
        return 'success'
    if percent > 0:
        return 'warning'
    return 'danger'


def plural(n, one, few, many):
    """1 смена, 2 смены, 5 смен."""
    n = abs(int(n))
    if n % 100 in (11, 12, 13, 14):
        return many
    if n % 10 == 1:
        return one
    if n % 10 in (2, 3, 4):
        return few
    return many


def fmt_num(value, decimals=0):
    """1234.5 -> '1 234,5'; лишние нули после запятой убираются: 1.00 -> '1'."""
    if value is None:
        return '—'
    text = f"{float(value):,.{max(0, int(decimals))}f}".replace(',', ' ')
    if '.' in text:
        text = text.rstrip('0').rstrip('.')
    return text.replace('.', ',')


def extras_needed(kpi_config):
    """Какие счётчики «склад × день» нужны KPI месяца: {'loyalty', 'discounts', 'cancelled'}."""
    need = set()
    for conf in (kpi_config or {}).values():
        if not isinstance(conf, dict):
            continue
        metric = conf.get('metric', '')
        if metric == 'loyalty_cards_count':
            need.add(EXTRA_LOYALTY)
        elif metric == 'cancelled_count':
            need.add(EXTRA_CANCELLED)
        elif discount_of(metric):
            need.add(EXTRA_DISCOUNTS)
    return need


def _uses_plan(kpi_config):
    return any(isinstance(c, dict) and c.get('metric') == 'plan_fact_percent'
               for c in (kpi_config or {}).values())


# ---------- факты бара ----------

def bar_extras(month_extras, venue, days, store_venue):
    """Счётчики бара за его дни: новые карты, чеки по названию скидки, отмены."""
    phones = set()
    discounts = {}
    cancelled = 0
    extras = month_extras or {}
    for row in extras.get(EXTRA_LOYALTY) or []:
        if store_venue(row.get('store')) == venue and normalize_date(row.get('day')) in days:
            phones.add(row.get('phone'))
    for row in extras.get(EXTRA_DISCOUNTS) or []:
        if store_venue(row.get('store')) == venue and normalize_date(row.get('day')) in days:
            name = row.get('discount')
            discounts[name] = discounts.get(name, 0) + int(row.get('checks') or 0)
    for row in extras.get(EXTRA_CANCELLED) or []:
        if store_venue(row.get('store')) == venue and normalize_date(row.get('day')) in days:
            cancelled += int(row.get('count') or 0)
    return {'loyalty_cards': len(phones), 'discount_checks': discounts, 'cancelled': cancelled}


def bar_metrics(rows, shifts, plan_revenue=0.0, extras=None):
    """Метрики бара в ключах routes/employee._build_kpi_metrics (их читает KpiCalculator).

    rows - строки единого запроса дашборда за дни бара; shifts - его закрытые кассовые
    смены за эти дни ({date, hours, is_late}); extras - bar_extras.
    """
    extras = extras or {}
    m = _calc.calculate_metrics({'data': rows})
    total_revenue = float(m.get('total_revenue') or 0)
    total_checks = int(m.get('total_checks') or 0)
    # Кухня = строго «ЕДА»; всё, что не розлив, фасовка и кухня (крепкий алкоголь,
    # наборы, чай и кофе), - «прочее», как у KPI сотрудника.
    other_revenue = float(m.get('other_revenue') or 0) + float(m.get('strong_revenue') or 0)
    food_orders = {str(r.get('UniqOrderId.Id')) for r in rows
                   if r.get('DishGroup.TopParent') == DashboardMetrics.TOP_PARENT_KITCHEN
                   and r.get('UniqOrderId.Id')}
    food_checks = len(food_orders)
    shifts_count = len(shifts or [])
    hours = sum(float(sh.get('hours') or 0) for sh in shifts or [])
    late = sum(1 for sh in shifts or [] if sh.get('is_late'))
    discount_sum = float(m.get('loyalty_points_written_off') or 0)
    gross = total_revenue + discount_sum
    plan_revenue = float(plan_revenue or 0)

    dish_sales = {}
    for r in rows:
        dish = str(r.get('DishName') or '').strip()
        if not dish:
            continue
        cell = dish_sales.setdefault(dish, {'count': 0.0, 'revenue': 0.0})
        try:
            cell['count'] += float(r.get('DishAmountInt') or 0)
            cell['revenue'] += float(r.get('DishDiscountSumInt') or 0)
        except (TypeError, ValueError):
            continue

    return {
        'total_revenue': round(total_revenue, 2),
        'draft_share': m.get('draft_share', 0),
        'bottles_share': m.get('bottles_share', 0),
        'kitchen_share': m.get('kitchen_share', 0),
        'other_share': round(other_revenue / total_revenue * 100, 2) if total_revenue > 0 else 0,
        'draft_revenue': m.get('draft_revenue', 0),
        'bottles_revenue': m.get('bottles_revenue', 0),
        'kitchen_revenue': m.get('kitchen_revenue', 0),
        'other_revenue': round(other_revenue, 2),
        'avg_check': m.get('avg_check', 0),
        'total_checks': total_checks,
        'food_checks': food_checks,
        'food_checks_share': round(food_checks / total_checks * 100, 2) if total_checks > 0 else 0,
        'revenue_per_shift': round(total_revenue / shifts_count, 2) if shifts_count else 0,
        'revenue_per_hour': round(total_revenue / hours, 2) if hours > 0 else 0,
        # DashboardMetrics отдаёт наценку дробью (2.84), KPI - в процентах (284)
        'avg_markup': round(float(m.get('avg_markup') or 0) * 100, 2),
        'discount_sum': round(discount_sum, 2),
        'discount_percent': round(discount_sum / gross * 100, 2) if gross > 0 else 0,
        'cancelled_count': int(extras.get('cancelled') or 0),
        'shifts_count': shifts_count,
        'work_hours': round(hours, 1),
        'late_count': late,
        'loyalty_cards_count': int(extras.get('loyalty_cards') or 0),
        'plan_revenue': round(plan_revenue, 2),
        'plan_fact_percent': round(total_revenue / plan_revenue * 100, 2) if plan_revenue > 0 else 0,
        'dishes': dish_metric_map(dish_sales),
        **discount_metric_values(extras.get('discount_checks')),
    }


# ---------- расчёт ----------

def _kpi_row(key, row):
    out = {'key': key, 'percent': round(float(row.get('capped_ratio') or 0) * 100, 1),
           'ratio': float(row.get('capped_ratio') or 0)}
    for field in KPI_ROW_FIELDS:
        if field in row:
            out[field] = row[field]
    return out


def _bar_month(kpi_calc, venue, seg, month_targets, kpi_keys, kpi_config, shifts, sales_by,
               month_extras, store_venue, plan_fn):
    """KPI одного бара за месяц периода: {venue, name, month, status, targets, percent, shifts, kpis}.

    Сначала смены, потом цели: бар без закрытых смен в месяце (ещё не открылся, закрыт,
    смена ещё идёт) - «нет закрытых смен», даже если целей у него тоже нет. «Цели не
    заданы» - только у бара, который работал. До 2026-12-14 (4) цели проверялись первыми,
    и Марата за месяцы до открытия (11.12.2026) попадал в заметку «Без целей ... в итог
    сети не входят». targets - заданы ли цели (для точного сообщения сети, _payload).
    """
    seg_from, seg_to, month = seg
    name = BAR_NAMES.get(venue, venue)
    loc_targets = (month_targets or {}).get(RUSSIAN_BAR_NAMES.get(venue, venue))
    has_targets = isinstance(loc_targets, dict) and any(targets_are_set(loc_targets.get(k))
                                                        for k in kpi_keys)
    unit = {'venue': venue, 'name': name, 'month': month, 'status': STATUS_NO_SHIFTS,
            'targets': has_targets, 'percent': None, 'ratio': None, 'shifts': 0, 'days': 0,
            'kpis': []}
    own = [sh for sh in shifts if seg_from <= (sh.get('date') or '') <= seg_to]
    if not own:
        return unit
    unit['status'] = STATUS_NO_TARGETS
    if not has_targets:
        return unit
    days = {sh['date'] for sh in own}
    rows = [r for day in sorted(days) for r in sales_by.get((venue, day), [])]
    shift_locations = {sh['date']: sh.get('location') for sh in own}
    plan = plan_fn(shift_locations) if (plan_fn and _uses_plan(kpi_config)) else 0.0
    metrics = bar_metrics(rows, own, plan, bar_extras(month_extras, venue, days, store_venue))
    result = kpi_calc.calculate_employee(employee_name=name, metrics=metrics,
                                         shift_locations=shift_locations, month=month,
                                         shifts_divisor=len(own))
    if not result or not result.get('kpis'):
        return unit
    kpis = [_kpi_row(key, result['kpis'][key]) for key in kpi_keys if key in result['kpis']]
    unit.update(status=STATUS_OK, percent=kpi_percent(result), shifts=len(own), days=len(days),
                ratio=sum(k['ratio'] for k in kpis) / len(kpis), kpis=kpis)
    return unit


def _group_status(statuses):
    """Статус месяца, бара за период или всего ответа по статусам его частей.

    Посчитана хоть одна часть - ok. Иначе «цели не заданы», если хоть один бар работал без
    целей: это поправимо на «Целях», и «нет смен» у других баров или месяцев эту причину не
    прячет (Марата за октябрь-декабрь 2026 - «цели на декабрь не заданы», а не «нет смен»).
    Иначе - «нет закрытых смен»: бар не работал или смена ещё не закрыта.
    """
    statuses = set(statuses)
    if STATUS_OK in statuses:
        return STATUS_OK
    if STATUS_NO_TARGETS in statuses:
        return STATUS_NO_TARGETS
    return STATUS_NO_SHIFTS


def _month_entry(seg, units, kpi_keys, kpi_config):
    """Месяц периода: процент, показатели (с разбивкой по барам) и бары."""
    seg_from, seg_to, month = seg
    ok = [u for u in units if u['status'] == STATUS_OK and u['shifts'] > 0]
    weight = sum(u['shifts'] for u in ok)
    weighted = sum(u['ratio'] * u['shifts'] for u in ok)
    kpis = []
    for key in kpi_keys:
        bars = []
        for u in ok:
            row = next((k for k in u['kpis'] if k['key'] == key), None)
            if row is not None:
                # name строки - название KPI, бар - в поле bar
                bars.append({'venue': u['venue'], 'bar': u['name'], 'shifts': u['shifts'], **row})
        if not bars:
            continue
        conf = (kpi_config or {}).get(key) or {}
        bar_weight = sum(b['shifts'] for b in bars)
        kpis.append({
            'key': key,
            'name': conf.get('name') or bars[0].get('name') or key,
            'metric': bars[0].get('metric'),
            'unit': bars[0].get('unit'),
            'percent': round(sum(b['ratio'] * b['shifts'] for b in bars) / bar_weight * 100, 1),
            'bars': bars,
        })
    return {
        'month': month, 'label': month_label(month), 'from': seg_from, 'to': seg_to,
        'status': _group_status(u['status'] for u in units),
        'percent': round(weighted / weight * 100, 1) if weight else None,
        'shifts': weight, '_weighted': weighted,
        'kpis': kpis,
        'bars': [{**{k: u[k] for k in ('venue', 'name', 'status', 'targets', 'percent', 'shifts',
                                       'days')},
                  '_ratio': u['ratio']} for u in units],
    }


def too_long_payload(venue_key, date_from, date_to, months_count):
    """Период длиннее KPI_MAX_MONTHS: в iiko не ходим, карточка пишет почему."""
    return {
        'venue': venue_key or 'all', 'period': {'from': date_from, 'to': date_to},
        'status': STATUS_TOO_LONG, 'percent': None, 'shifts': 0, 'kpi_count': 0,
        'message': (f'KPI считается помесячно: период из {months_count} месяцев не считаем, '
                    f'выберите не длиннее {KPI_MAX_MONTHS}'),
        'months': [], 'bars': [], 'warnings': [],
    }


def build_dashboard_kpi(venue_key, date_from, date_to, sales_rows, shifts, extras, kpi_calc,
                        plan_fn=None, segments=None):
    """KPI бара (или всей сети) за период из уже загруженных данных - чистая функция.

    Args:
        venue_key: ключ бара или 'all'
        sales_rows: строки единого запроса дашборда за период (для бара - уже с
            фильтром бара, для 'all' - все бары, делятся по Store.Name)
        shifts: закрытые кассовые смены сети за период [{date, location, hours, is_late}]
        extras: {'YYYY-MM': {'loyalty': [...], 'discounts': [...], 'cancelled': [...]}} -
            ответы счётчиков «склад × день» за месяц периода (только нужные KPI месяца)
        kpi_calc: KpiCalculator (цели читает его reader)
        plan_fn: {дата: точка} -> план выручки (core/employee_plans.get_employee_plan_by_shifts)

    Returns:
        {venue, period, status, message, percent, shifts, kpi_count, months, bars, warnings}
    """
    venue_key = venue_key or 'all'
    single = venue_key != 'all'
    segments = segments or month_segments(date_from, date_to)
    if len(segments) > KPI_MAX_MONTHS:
        return too_long_payload(venue_key, date_from, date_to, len(segments))
    venues = [venue_key] if single else [b['key'] for b in SITE_BARS]

    def store_venue(store):
        # У одного бара запрос уже с фильтром склада: все строки - его (как у карточек).
        return venue_key if single else IIKO_NAME_TO_KEY.get(str(store or '').strip())

    sales_by = {}
    for record in sales_rows or []:
        venue = store_venue(record.get('Store.Name'))
        day = normalize_date(record.get('OpenDate.Typed'))
        if venue and day:
            sales_by.setdefault((venue, day), []).append(record)

    shifts_by = {v: [] for v in venues}
    for shift in shifts or []:
        venue = shift_venue(shift.get('location'))
        day = shift.get('date') or ''
        if venue in shifts_by and date_from <= day <= date_to:
            shifts_by[venue].append(shift)

    months = []
    for seg in segments:
        month = seg[2]
        month_targets = kpi_calc.reader.get_targets_for_month(month)
        kpi_keys = kpi_calc.reader.get_kpi_keys_for_month(month)
        kpi_config = kpi_calc.reader.get_kpi_config_for_month(month)
        units = [_bar_month(kpi_calc, v, seg, month_targets, kpi_keys, kpi_config, shifts_by[v],
                            sales_by, (extras or {}).get(month), store_venue, plan_fn)
                 for v in venues]
        months.append(_month_entry(seg, units, kpi_keys, kpi_config))

    return _payload(venue_key, date_from, date_to, months, venues)


def _payload(venue_key, date_from, date_to, months, venues):
    ok_months = [m for m in months if m['status'] == STATUS_OK]
    weight = sum(m['shifts'] for m in ok_months)
    percent = round(sum(m['_weighted'] for m in ok_months) / weight * 100, 1) if weight else None
    for m in months:
        m.pop('_weighted', None)

    bars = []
    for venue in venues:
        units = [b for m in months for b in m['bars'] if b['venue'] == venue]
        ok = [u for u in units if u['status'] == STATUS_OK and u['shifts']]
        shifts = sum(u['shifts'] for u in ok)
        bars.append({
            'venue': venue, 'name': BAR_NAMES.get(venue, venue), 'short': BAR_SHORT.get(venue, venue),
            'status': _group_status(u['status'] for u in units), 'shifts': shifts,
            # из несокращённых долей, как итог: у одного месяца = kpi_percent бара
            'percent': (round(sum(u['_ratio'] * u['shifts'] for u in ok) / shifts * 100, 1)
                        if shifts else None),
        })
    for m in months:
        for b in m['bars']:
            b.pop('_ratio', None)

    status = _group_status(m['status'] for m in months)
    single = venue_key != 'all'
    message = None
    if status == STATUS_NO_TARGETS:
        # только месяцы, где работали без целей: месяц без смен здесь не называем
        missing = [m for m in months if m['status'] == STATUS_NO_TARGETS]
        labels = ', '.join(m['label'] for m in missing)
        message = (f'Цели KPI для бара на {labels} не заданы' if single
                   else f'Цели KPI на {labels} не заданы')
        if not single and any(b['status'] == STATUS_NO_SHIFTS and b['targets']
                              for m in missing for b in m['bars']):
            # цели есть только у баров без закрытых смен (смена ещё идёт, бар не работал):
            # «цели не заданы» без уточнения было бы неправдой - называем бары со сменами
            worked = dict.fromkeys(b['name'] for m in missing for b in m['bars']
                                   if b['status'] == STATUS_NO_TARGETS)
            message += (f" у баров со сменами ({', '.join(worked)}); "
                        'у баров с целями закрытых смен нет')
    elif status == STATUS_NO_SHIFTS:
        # без «сегодняшней»: так же бывает за прошлый месяц, когда бар ещё не работал
        message = 'Нет закрытых кассовых смен за период. Смена входит в KPI после закрытия'

    warnings = []
    if status == STATUS_OK:
        if len(months) > 1:
            for m in months:
                if m['status'] != STATUS_OK:
                    warnings.append(f"{m['label']}: {STATUS_TEXT[m['status']]}, эти дни не учтены")
        if not single:
            for m in months:
                missing = [b['name'] for b in m['bars'] if b['status'] == STATUS_NO_TARGETS]
                if missing and m['status'] == STATUS_OK:
                    warnings.append(f"Без целей на {m['label']}: {', '.join(missing)} - "
                                    'в итог сети не входят')

    return {
        'venue': venue_key,
        'period': {'from': date_from, 'to': date_to},
        'status': status,
        'message': message,
        'percent': percent,
        'shifts': weight,
        'kpi_count': sum(len(m['kpis']) for m in ok_months),
        'months': months,
        'bars': bars,
        'warnings': warnings,
    }


# ---------- вкладки карточки ----------

def _meter(percent):
    """Шкала 0…200 % под строкой вкладки: метка цели на 100 %."""
    if percent is None:
        return None
    return {'value': percent, 'max': 200, 'mark': 100, 'status': kpi_status(percent)}


def _base_unit(metric):
    return (AVAILABLE_METRICS.get(metric) or {}).get('unit', '')


def _with_unit(text, unit):
    if not unit:
        return text
    return f'{text}%' if unit == '%' else f'{text} {unit}'


def kpi_fact_text(row):
    """Подпись строки показателя одного бара: факт, цель и минимум.

    Штучные «на смену» - в штуках за смены бара, как у сотрудника в «Расчёте ЗП»
    (владелец 2026-09-06: «0,75 из 1,67 - непонятно чего»): факт за смены, цель и
    минимум = значения на смену × смены бара.
    """
    if row.get('no_dishes'):
        return 'блюда для показателя не выбраны'
    if row.get('no_targets'):
        return 'цель для бара не задана'
    metric = row.get('metric', '')
    if row.get('per_shift'):
        unit = _base_unit(metric)
        dec = row.get('period_decimals', 0)
        shifts = int(row.get('shifts_divisor') or 0)
        return (f"факт {_with_unit(fmt_num(row.get('fact_raw'), dec), unit)} · "
                f"цель {fmt_num(row.get('target_period'), 1)} · "
                f"мин {fmt_num(row.get('min_period'), 1)} "
                f"(за {shifts} {plural(shifts, 'смену', 'смены', 'смен')})")
    unit = row.get('unit') or _base_unit(metric)
    dec = row.get('decimals', 1)
    fact = _with_unit(fmt_num(row.get('fact'), dec), unit)
    parts = row.get('fact_parts')
    if parts:
        fact += f" ({fmt_num(parts.get('num'))} из {fmt_num(parts.get('den'))} чеков)"
    return (f"факт {fact} · цель {_with_unit(fmt_num(row.get('target'), dec), unit)} · "
            f"мин {_with_unit(fmt_num(row.get('min'), dec), unit)}")


def _status_section(sid, title, payload):
    """Вкладка без строк: KPI не посчитан (нет целей, нет смен, длинный период)."""
    return _section(sid, title, title, '', 'percent', [], additive=False,
                    error=payload.get('message') or 'KPI не посчитан')


def section_kpi_metrics(payload):
    """Вкладка «Показатели»: % каждого KPI, под ним факт, цель и минимум; итог = карточка."""
    title = 'Показатели'
    if payload.get('status') != STATUS_OK:
        return _status_section('kpi_metrics', title, payload)
    single = payload.get('venue') != 'all'
    ok_months = [m for m in payload.get('months') or [] if m['status'] == STATUS_OK]
    many = len(ok_months) > 1
    rows = []
    for m in ok_months:
        for kpi in m['kpis']:
            name = f"{kpi['name']}, {m['label']}" if many else kpi['name']
            if single:
                sub = kpi_fact_text(kpi['bars'][0])
            else:
                sub = ' · '.join(f"{BAR_SHORT.get(b['venue'], b['bar'])} {fmt_num(b['percent'], 1)}%"
                                 for b in kpi['bars'])
            rows.append({'name': name, 'value': kpi['percent'], 'sub': sub,
                         'meter': _meter(kpi['percent'])})
    heading = 'Показатели KPI бара' if single else 'Показатели KPI сети'
    total_hint = ('Среднее % показателей = число на карточке' if not many and single
                  else 'Среднее «бар × месяц», взвешенное по сменам = число на карточке')
    return _section('kpi_metrics', title, heading, FORMULA_METRICS, 'percent', rows, additive=False,
                    total={'name': 'Итого', 'value': payload.get('percent'), 'hint': total_hint},
                    note=' · '.join(payload.get('warnings') or []) or None,
                    link={'href': '/goals', 'label': 'Цели KPI'})


def section_kpi_bars(payload):
    """Вкладка «Бары» (только «Все бары»): KPI каждого бара; итог - вся сеть = карточка."""
    title = 'Бары'
    if payload.get('status') != STATUS_OK:
        return _status_section('kpi_bars', title, payload)
    bars = sorted(payload.get('bars') or [],
                  key=lambda b: (b['percent'] is None, -(b['percent'] or 0)))
    rows = []
    for bar in bars:
        if bar['status'] == STATUS_OK:
            shifts = bar['shifts']
            sub = f"{shifts} {plural(shifts, 'закрытая смена', 'закрытые смены', 'закрытых смен')}"
        else:
            sub = STATUS_TEXT.get(bar['status'], bar['status'])
        rows.append({'name': bar['name'], 'value': bar['percent'], 'sub': sub,
                     'meter': _meter(bar['percent'])})
    return _section('kpi_bars', title, 'KPI по барам', FORMULA_BARS, 'percent', rows, additive=False,
                    total={'name': 'Вся сеть', 'value': payload.get('percent'),
                           'hint': 'Среднее KPI баров, взвешенное по сменам = число на карточке'},
                    note=' · '.join(payload.get('warnings') or []) or None)


def section_kpi_employees(venue_key, staff):
    """Вкладка «Сотрудники»: личный KPI всех, у кого за период есть смены на баре.

    staff - ответ routes/dashboard.load_kpi_staff: {'by_id': {id: {status, percent,
    ...}} из routes/employee._kpi_by_employee (по всей сети, как «Расчёт ЗП»),
    'warnings', 'employees', 'metrics_by_id'} или payload «период длинный».
    """
    title = 'Сотрудники'
    staff = staff or {}
    if staff.get('status') == STATUS_TOO_LONG:
        return _status_section('kpi_employees', title, staff)
    venue_key = venue_key or 'all'
    names = {e.get('id'): e.get('name') for e in staff.get('employees') or []}
    system = set(EmployeeMetricsCalculator.SYSTEM_USERS)
    by_id = staff.get('by_id') or {}
    rows = []
    for emp_id, metrics in (staff.get('metrics_by_id') or {}).items():
        name = names.get(emp_id)
        if not name or name in system:
            continue
        every = metrics.get('shifts') or []
        own = every if venue_key == 'all' else [sh for sh in every
                                                if shift_venue(sh.get('location')) == venue_key]
        if not own:
            continue
        here = len(own)
        if venue_key == 'all':
            sub = f"{here} {plural(here, 'смена', 'смены', 'смен')}"
        else:
            sub = f"{here} {plural(here, 'смена', 'смены', 'смен')} здесь"
            if len(every) != here:
                sub += f" из {len(every)}"
        info = by_id.get(emp_id) or {}
        percent = info.get('percent') if info.get('status') == STATUS_OK else None
        if percent is None:
            sub += ' · ' + EMPLOYEE_STATUS_TEXT.get(info.get('status'), 'не посчитан')
        rows.append({'name': name, 'value': percent, 'sub': sub, 'meter': _meter(percent)})
    rows.sort(key=lambda r: (r['value'] is None, -(r['value'] or 0), r['name']))
    heading = 'Личный KPI сотрудников бара' if venue_key != 'all' else 'Личный KPI сотрудников'
    return _section('kpi_employees', title, heading, FORMULA_EMPLOYEES, 'percent', rows,
                    additive=False, note=' · '.join(staff.get('warnings') or []) or None,
                    link={'href': '/salary', 'label': 'Расчёт ЗП'})
