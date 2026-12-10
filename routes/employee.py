from flask import Blueprint, current_app, request, jsonify
import time
from datetime import datetime, timedelta
from concurrent.futures import ThreadPoolExecutor, as_completed
from core.olap_reports import OlapReports
from core.iiko_api import IikoAPI
from core.employee_analysis import EmployeeMetricsCalculator, get_employees_from_waiter_data
from core.employee_plans import get_employee_plan_by_shifts
from core.daily_plans_generator import get_daily_plan_for_date, regenerate_daily_plans
from core.kpi_calculator import (KpiCalculator, KpiTargetsReader, clear_kpi_cache,
                                AVAILABLE_METRICS, is_dish_based, normalize_dish_name,
                                discount_of, discount_metrics, normalize_discount_name)
from core.dashboard_analysis import DashboardMetrics
from core import msk_time, periods
from core.venues_config import bar_key, site_bar
from extensions import EMPLOYEES_CACHE, EMPLOYEES_CACHE_TTL
from routes.dashboard import load_dashboard_sales

employee_bp = Blueprint('employee', __name__)

# Каталог проданных блюд для выбора в KPI-целях: OLAP по всему меню за 90 дней
# отвечает секунды, а редактор целей открывают часто — держим короткий кэш.
DISHES_CACHE = {'data': None, 'timestamp': 0}
DISHES_CACHE_TTL = 900          # 15 минут
DISHES_CATALOG_DAYS = 90        # окно, за которое собираем список позиций меню
# Список сотрудников без периода в запросе — продажи за последние 30 дней (как было до
# полосы «Бар и период»; так его зовут агенты без дат).
EMPLOYEES_DEFAULT_DAYS = 30


def _iiko_bar(raw):
    """Бар для фильтра OLAP по складу (Store.Name): имя iiko или None — вся сеть.

    Страница «Сотрудники» шлёт имя iiko из таблицы баров (KStrip.barInfo(ключ).iiko_name),
    но маршрут понимает и ключ заведения (bolshoy…), и другие написания имени («Большой пр
    В.О.» целей KPI) — всё сводится к одному имени iiko через core/venues_config.bar_key.
    Вся сеть — пусто, null, «all», «Все бары». Незнакомое значение уходит в фильтр как есть
    (как и раньше: iiko просто не найдёт чеков этого склада).
    """
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    key = bar_key(text)
    if key == '':
        return None
    return site_bar(key)['iiko_name'] if key else text


def _period_error(data):
    """Текст ошибки 400 для неверного периода (формат, одна дата, перевёрнутые) или None.

    Даты — включительно, YYYY-MM-DD (core/periods.parse_period): до правки перевёрнутые
    даты уходили в iiko и давали пустой отчёт без объяснения.
    """
    try:
        periods.parse_period(data or {})
    except periods.PeriodError as exc:
        return str(exc)
    return None


@employee_bp.route('/api/employees', methods=['GET'])
def get_employees_list():
    """Список сотрудников для выбора на «Сотрудниках» — кто продавал разливное за период.

    Query (всё необязательно):
    - date_from, date_to — период включительно, YYYY-MM-DD: страница шлёт период полосы
      «Бар и период», поэтому список совпадает с выбранным периодом. Без дат — последние
      EMPLOYEES_DEFAULT_DAYS дней по сегодняшний рабочий день бара (msk_time.business_today,
      а не часы UTC-контейнера: с 00:00 до 03:00 МСК окно съезжало на день назад);
    - bar — бар (ключ заведения или имя iiko, см. _iiko_bar); без него — вся сеть.
    Неверные или перевёрнутые даты — 400.
    """
    try:
        asked = {'date_from': request.args.get('date_from'), 'date_to': request.args.get('date_to')}
        err = _period_error(asked)
        if err:
            return jsonify({'error': err}), 400
        period = periods.parse_period(asked)
        if period is None:
            today = msk_time.business_today()
            start, end = today - timedelta(days=EMPLOYEES_DEFAULT_DAYS), today
        else:
            start, end = period.start, period.end
        date_from = start.strftime('%Y-%m-%d')
        date_to = (end + timedelta(days=1)).strftime('%Y-%m-%d')  # OLAP exclusive
        bar_name = _iiko_bar(request.args.get('bar'))

        olap = OlapReports()
        if not olap.connect():
            return jsonify({'error': 'Не удалось подключиться к iiko API'}), 500

        try:
            # Получаем данные разливного с официантами (там точно есть WaiterName)
            report_data = olap.get_draft_sales_by_waiter_report(date_from, date_to, bar_name)
        finally:
            olap.disconnect()

        if not report_data:
            return jsonify({'employees': []})

        # Извлекаем уникальные имена сотрудников
        employees = get_employees_from_waiter_data(report_data)

        return jsonify({'employees': employees})

    except Exception as e:
        print(f"[ERROR] Oshibka v /api/employees: {e}")
        import traceback
        traceback.print_exc()
        return jsonify({'error': str(e)}), 500


@employee_bp.route('/api/employee-analytics', methods=['POST'])
def employee_analytics():
    """API endpoint для детальной аналитики по одному сотруднику"""
    try:
        data = request.json
        employee_name = data.get('employee_name')
        bar_name = _iiko_bar(data.get('bar'))  # None для всех баров; ключ заведения — синоним
        date_from = data.get('date_from')
        date_to = data.get('date_to')

        if not employee_name or not date_from or not date_to:
            return jsonify({'error': 'Требуются параметры: employee_name, date_from, date_to'}), 400
        err = _period_error(data)
        if err:
            return jsonify({'error': err}), 400

        print(f"\n[EMPLOYEE] Analiz sotrudnika: {employee_name}")
        print(f"   Bar: {bar_name if bar_name else 'VSE'}")
        print(f"   Period: {date_from} - {date_to}")

        # OLAP трактует to-дату как exclusive → добавляем +1 день чтобы включить весь последний день
        # (бар работает до 2-4 ночи, чеки после полуночи попадают на следующий календарный день)
        olap_date_to = (datetime.strptime(date_to, '%Y-%m-%d') + timedelta(days=1)).strftime('%Y-%m-%d')

        # 1. Получаем данные через OLAP (ПАРАЛЛЕЛЬНО для скорости)
        olap = OlapReports()
        if not olap.connect():
            return jsonify({'error': 'Не удалось подключиться к iiko API'}), 500

        try:
            # Запускаем все OLAP запросы параллельно
            with ThreadPoolExecutor(max_workers=6) as executor:
                futures = {
                    executor.submit(olap.get_employee_aggregated_metrics, date_from, olap_date_to, bar_name): 'aggregated',
                    executor.submit(olap.get_draft_sales_by_waiter_report, date_from, olap_date_to, bar_name): 'draft',
                    executor.submit(olap.get_bottles_sales_by_waiter_report, date_from, olap_date_to, bar_name): 'bottles',
                    executor.submit(olap.get_kitchen_sales_by_waiter_report, date_from, olap_date_to, bar_name): 'kitchen',
                    executor.submit(olap.get_cancelled_orders_by_waiter, date_from, olap_date_to, bar_name): 'cancelled',
                    executor.submit(olap.get_new_loyalty_cards_by_waiter, date_from, olap_date_to, bar_name): 'loyalty_cards',
                }

                results = {}
                for future in as_completed(futures):
                    key = futures[future]
                    try:
                        results[key] = future.result()
                    except Exception as e:
                        print(f"   [ERROR] OLAP {key}: {e}")
                        results[key] = None

            aggregated_data = results.get('aggregated')
            draft_data = results.get('draft')
            bottles_data = results.get('bottles')
            kitchen_data = results.get('kitchen')
            cancelled_data = results.get('cancelled')
            loyalty_cards_data = results.get('loyalty_cards', {})
        finally:
            olap.disconnect()

        # 2. Данные из кассовых смен (сотрудник, локация, выручка, часы - всё из одного API)
        shifts_count = 0
        shift_locations = {}
        shifts_revenue = 0.0
        total_hours = 0.0
        late_count = 0
        try:
            # Проверяем кэш сотрудников
            now = time.time()
            if EMPLOYEES_CACHE['data'] and (now - EMPLOYEES_CACHE['timestamp']) < EMPLOYEES_CACHE_TTL:
                employees_list = EMPLOYEES_CACHE['data']
                print(f"   [CACHE] Using cached employees list ({len(employees_list)} employees)")
            else:
                # Загружаем свежий список
                iiko_emp = IikoAPI()
                if iiko_emp.authenticate():
                    try:
                        employees_list = iiko_emp.get_employees()
                        EMPLOYEES_CACHE['data'] = employees_list
                        EMPLOYEES_CACHE['timestamp'] = now
                        print(f"   [CACHE] Loaded fresh employees list ({len(employees_list)} employees)")
                    finally:
                        iiko_emp.logout()
                else:
                    employees_list = []

            # Ищем ID сотрудника (с нормализацией имени)
            def normalize_name(name):
                if not name:
                    return set()
                return set(name.lower().strip().split())

            employee_id = None
            employee_name_normalized = normalize_name(employee_name)
            for emp in employees_list:
                iiko_name = emp.get('name')
                if not iiko_name:
                    continue
                # Сначала точное совпадение
                if iiko_name == employee_name:
                    employee_id = emp.get('id')
                    break
                iiko_normalized = normalize_name(iiko_name)
                # Потом нормализованное (те же слова в любом порядке)
                if iiko_normalized == employee_name_normalized:
                    employee_id = emp.get('id')
                    print(f"   [MATCH] '{employee_name}' -> '{iiko_name}' (exact set)")
                    break
                # OLAP даёт "Имя Отчество", iiko — "Фамилия Имя Отчество"
                if employee_name_normalized and employee_name_normalized.issubset(iiko_normalized) and len(employee_name_normalized) >= 2:
                    employee_id = emp.get('id')
                    print(f"   [MATCH] '{employee_name}' -> '{iiko_name}' (subset)")
                    break

            # Получаем метрики из кассовых смен (unified метод)
            if employee_id:
                print(f"   Found employee_id: {employee_id}")
                iiko = IikoAPI()
                if iiko.authenticate():
                    try:
                        all_metrics = iiko.get_employee_metrics_from_shifts(date_from, date_to)
                        emp_metrics = all_metrics.get(employee_id, {})
                        shifts_count = emp_metrics.get('shifts_count', 0)
                        shift_locations = emp_metrics.get('shift_locations', {})
                        shifts_revenue = emp_metrics.get('total_revenue', 0.0)
                        total_hours = emp_metrics.get('total_hours', 0.0)
                        late_count = emp_metrics.get('late_count', 0)
                        print(f"   Loaded {shifts_count} cash shifts, {total_hours:.1f} hours, revenue: {shifts_revenue:.0f}, late: {late_count}")
                    finally:
                        iiko.logout()
            else:
                print(f"   [WARN] Employee ID not found for: {employee_name}")
        except Exception as shift_error:
            print(f"   [WARN] Error getting cash shifts: {shift_error}")

        # 3. Рассчитываем план на основе кассовых смен
        plan_revenue = get_employee_plan_by_shifts(shift_locations)
        print(f"   Plan calculated from {len(shift_locations)} cash shifts: {plan_revenue:.0f}")

        # 4. Рассчитываем все метрики (используем OLAP для консистентности с dashboard)
        # Кассовые смены используем только для смен/часов/опозданий/локаций/плана
        calculator = EmployeeMetricsCalculator()
        metrics = calculator.calculate(
            employee_name=employee_name,
            aggregated_data=aggregated_data,
            draft_data=draft_data,
            bottles_data=bottles_data,
            kitchen_data=kitchen_data,
            cancelled_data=cancelled_data,
            plan_revenue=plan_revenue,
            date_from=date_from,
            date_to=date_to,
            shifts_count_override=shifts_count,
            total_hours_override=total_hours,
            late_count_override=late_count,
            loyalty_cards_count=loyalty_cards_data.get(employee_name, 0),
            total_revenue_override=None  # Используем OLAP выручку для консистентности
        )

        return jsonify(metrics)

    except Exception as e:
        print(f"[ERROR] Oshibka v /api/employee-analytics: {e}")
        import traceback
        traceback.print_exc()
        return jsonify({'error': str(e)}), 500


@employee_bp.route('/api/employee-compare', methods=['POST'])
def employee_compare():
    """API endpoint для сравнения нескольких сотрудников"""
    try:
        data = request.json
        employee_names = data.get('employee_names', [])
        bar_name = _iiko_bar(data.get('bar'))  # ключ заведения — синоним имени iiko
        date_from = data.get('date_from')
        date_to = data.get('date_to')

        if not employee_names or not date_from or not date_to:
            return jsonify({'error': 'Требуются параметры: employee_names, date_from, date_to'}), 400
        err = _period_error(data)
        if err:
            return jsonify({'error': err}), 400

        if len(employee_names) < 2:
            return jsonify({'error': 'Выберите минимум 2 сотрудников для сравнения'}), 400

        print(f"\n[COMPARE] Sravnenie sotrudnikov: {len(employee_names)} chelovek")
        print(f"   Bar: {bar_name if bar_name else 'VSE'}")
        print(f"   Period: {date_from} - {date_to}")

        # OLAP трактует to-дату как exclusive → +1 день
        olap_date_to = (datetime.strptime(date_to, '%Y-%m-%d') + timedelta(days=1)).strftime('%Y-%m-%d')

        # Загружаем данные ОДИН раз для всех (оптимизация)
        olap = OlapReports()
        if not olap.connect():
            return jsonify({'error': 'Не удалось подключиться к iiko API'}), 500

        try:
            with ThreadPoolExecutor(max_workers=6) as executor:
                futures = {
                    executor.submit(olap.get_employee_aggregated_metrics, date_from, olap_date_to, bar_name): 'aggregated',
                    executor.submit(olap.get_draft_sales_by_waiter_report, date_from, olap_date_to, bar_name): 'draft',
                    executor.submit(olap.get_bottles_sales_by_waiter_report, date_from, olap_date_to, bar_name): 'bottles',
                    executor.submit(olap.get_kitchen_sales_by_waiter_report, date_from, olap_date_to, bar_name): 'kitchen',
                    executor.submit(olap.get_cancelled_orders_by_waiter, date_from, olap_date_to, bar_name): 'cancelled',
                    executor.submit(olap.get_new_loyalty_cards_by_waiter, date_from, olap_date_to, bar_name): 'loyalty_cards',
                }

                all_data = {}
                for future in as_completed(futures):
                    key = futures[future]
                    try:
                        all_data[key] = future.result()
                    except Exception as e:
                        print(f"   [ERROR] OLAP {key}: {e}")
                        all_data[key] = None
        finally:
            olap.disconnect()

        # Получаем список сотрудников и метрики из кассовых смен ОДНИМ запросом (оптимизация)
        now = time.time()
        all_employee_metrics = {}

        iiko = IikoAPI()
        if iiko.authenticate():
            try:
                # Список сотрудников (с кэшем)
                if EMPLOYEES_CACHE['data'] and (now - EMPLOYEES_CACHE['timestamp']) < EMPLOYEES_CACHE_TTL:
                    employees_list = EMPLOYEES_CACHE['data']
                    print(f"   [CACHE] Using cached employees ({len(employees_list)})")
                else:
                    employees_list = iiko.get_employees()
                    EMPLOYEES_CACHE['data'] = employees_list
                    EMPLOYEES_CACHE['timestamp'] = now
                    print(f"   [CACHE] Fresh employees loaded ({len(employees_list)})")

                # Получаем метрики из кассовых смен для ВСЕХ сотрудников (unified метод)
                all_employee_metrics = iiko.get_employee_metrics_from_shifts(date_from, date_to)
                print(f"   [SHIFTS] Loaded metrics for {len(all_employee_metrics)} employees from cash shifts")
            finally:
                iiko.logout()
        else:
            employees_list = []
            all_employee_metrics = {}
            print("   [ERROR] Failed to authenticate to iiko")

        # Хелпер для нормализации имен (игнорируем порядок слов)
        def normalize_name(name):
            if not name:
                return set()
            return set(name.lower().strip().split())

        # Создаём маппинг employee_id -> employee для быстрого поиска
        emp_id_to_name = {emp.get('id'): emp.get('name') for emp in employees_list}

        # DEBUG: показываем имена для сопоставления
        print(f"   [DEBUG] OLAP names to compare: {employee_names}")
        iiko_names = [emp.get('name') for emp in employees_list]
        print(f"   [DEBUG] iiko employee names: {iiko_names[:10]}...")  # первые 10

        # Рассчитываем метрики для каждого сотрудника
        calculator = EmployeeMetricsCalculator()
        results = []

        for emp_name in employee_names:
            # Находим ID сотрудника с нормализацией имени
            employee_id = None
            emp_name_normalized = normalize_name(emp_name)

            for emp in employees_list:
                iiko_name = emp.get('name')
                if not iiko_name:
                    continue
                # Сначала пробуем точное совпадение
                if iiko_name == emp_name:
                    employee_id = emp.get('id')
                    break
                iiko_normalized = normalize_name(iiko_name)
                # Потом пробуем нормализованное (те же слова в любом порядке)
                if iiko_normalized == emp_name_normalized:
                    employee_id = emp.get('id')
                    print(f"   [MATCH] '{emp_name}' -> '{iiko_name}' (exact set)")
                    break
                # OLAP даёт "Имя Отчество", iiko — "Фамилия Имя Отчество"
                # Проверяем что OLAP-имя является подмножеством iiko-имени
                if emp_name_normalized and emp_name_normalized.issubset(iiko_normalized) and len(emp_name_normalized) >= 2:
                    employee_id = emp.get('id')
                    print(f"   [MATCH] '{emp_name}' -> '{iiko_name}' (subset)")
                    break

            # Получаем метрики из кассовых смен по employee_id
            emp_metrics = {}
            shifts_count = 0
            shift_locations = {}
            total_hours = 0.0
            late_count = 0
            cash_revenue = 0.0
            if employee_id:
                emp_metrics = all_employee_metrics.get(employee_id, {})
                shifts_count = emp_metrics.get('shifts_count', 0)
                shift_locations = emp_metrics.get('shift_locations', {})
                total_hours = emp_metrics.get('total_hours', 0.0)
                late_count = emp_metrics.get('late_count', 0)
                cash_revenue = emp_metrics.get('total_revenue', 0.0)
                print(f"   [SHIFTS] {emp_name}: {shifts_count} shifts, {total_hours:.1f}h, revenue: {cash_revenue:.0f}, late: {late_count} (employee_id: {employee_id[:8]}...)")
            else:
                print(f"   [WARNING] {emp_name}: employee_id NOT FOUND in iiko!")

            # Рассчитываем план на основе кассовых смен
            plan_revenue = get_employee_plan_by_shifts(shift_locations)

            # Рассчитываем метрики (используем OLAP для консистентности с dashboard)
            # Кассовые смены используем только для смен/часов/опозданий/локаций
            loyalty_cards_data = all_data.get('loyalty_cards', {})
            metrics = calculator.calculate(
                employee_name=emp_name,
                aggregated_data=all_data.get('aggregated'),
                draft_data=all_data.get('draft'),
                bottles_data=all_data.get('bottles'),
                kitchen_data=all_data.get('kitchen'),
                cancelled_data=all_data.get('cancelled'),
                plan_revenue=plan_revenue,
                date_from=date_from,
                date_to=date_to,
                shifts_count_override=shifts_count,
                total_hours_override=total_hours,
                late_count_override=late_count,
                loyalty_cards_count=loyalty_cards_data.get(emp_name, 0),
                total_revenue_override=None  # Используем OLAP выручку для консистентности
            )

            results.append({
                'name': emp_name,
                **metrics
            })

        print(f"[OK] Sravnenie zaversheno dlya {len(results)} sotrudnikov")

        return jsonify({
            'employees': results,
            'period': {'from': date_from, 'to': date_to}
        })

    except Exception as e:
        print(f"[ERROR] Oshibka v /api/employee-compare: {e}")
        import traceback
        traceback.print_exc()
        return jsonify({'error': str(e)}), 500


# Правило «нет кассы -> нет премии за передачу смены» действует с этой даты
# (решение владельца). Дни ДО неё оплачиваются как раньше, без требования кассы —
# исторические месяцы (где кассовой дисциплины ещё не было) не обнуляются.
HANDOVER_CASH_RULE_FROM = '2026-07-11'

# Тариф премии «приемка-передача смены» за день со сданной кассой. То же число
# в колонке «Тариф» таблицы ЗП — core/salary_layout.HANDOVER_RATE.
HANDOVER_RATE = 500


def _canon_venue(loc):
    """Каноничный ключ точки (venue_key) для сопоставления имён из iiko и графика.

    `normalize_bar_name` лишь lower/strip — реальное схождение даёт `BAR_NAME_MAPPING`
    (напр. кассовая группа «Пивная культура» и точка графика «Кременчугская» обе ->
    `kremenchugskaya`). Без маппинга ключи бы не совпали и премия ошибочно обнулилась.
    """
    from core.employee_plans import normalize_bar_name, BAR_NAME_MAPPING
    n = normalize_bar_name(loc)
    return BAR_NAME_MAPPING.get(n, n)


def _cash_filled_day_keys(date_from, date_to):
    """Дни с заполненной кассовой дисциплиной за период — из графика (shifts.db).

    Возвращает множество ключей (venue_key, 'YYYY-MM-DD'), где касса смены сдана
    (`cash_end_kop` не NULL). Нужно для премии «передача смены»: за день без сданной
    кассы премия не платится. Кассу сдаёт дневной бармен — поэтому день точки
    считается «закрытым по кассе» для ВСЕХ, кто в этот день на ней работал.

    None при сбое чтения графика -> премию НЕ режем (fail-open: сбой БД не должен
    молча обнулять премию всей смене).
    """
    try:
        from extensions import shifts_mgr
        d0 = datetime.strptime(date_from[:10], '%Y-%m-%d').date()
        d1 = datetime.strptime(date_to[:10], '%Y-%m-%d').date()
        keys = set()
        y, m = d0.year, d0.month
        while (y, m) <= (d1.year, d1.month):
            for s in shifts_mgr.get_shifts_for_month(y, m):
                if s.get('cash_end_kop') is not None:
                    keys.add((_canon_venue(s.get('location_name', '')), s['date']))
            m += 1
            if m > 12:
                m, y = 1, y + 1
        return keys
    except Exception as e:
        print(f"   [BONUS] cash-lookup failed, «передача смены» не режем: {e}")
        return None


def _manual_handover_penalties(date_from, date_to):
    """Ручные штрафы за кассовые смены (v9/v10 shifts.db) за период.

    Возвращает ({id: {дата: note}}, {имя_lower: {дата: note}}) — дни, за которые
    владелец руками снял премию «передача смены» (сумма кассы указана неверно,
    забыты траты и т.п.).

    Два индекса, потому что имя — снимок: после переименования сотрудника в iiko
    («Алексей Стажер» -> «Алексей Марченко») штраф, записанный под старым именем,
    по имени уже не найдётся. Приоритет — id (v10); имя остаётся фоллбэком для
    строк, у которых id восстановить не удалось. Сопоставление имён — точное
    (lower/strip), как раньше: подмешивать fuzzy здесь нельзя, иначе штраф
    одного сотрудника перетечёт на однофамильца.

    ({}, {}) при сбое — fail-open, как у _cash_filled_day_keys: сбой БД не
    трогает премию.
    """
    try:
        from extensions import shifts_mgr
        from core.cash_register import index_penalties
        # Правило сопоставления (id -> имя только для строк без id) живёт в
        # core/cash_register.py: им же пользуется кассовый регистр бухгалтера,
        # и расходиться они не должны — иначе регистр покажет штраф там, где
        # расчёт его не применил.
        return index_penalties(shifts_mgr.get_handover_penalties(date_from, date_to))
    except Exception as e:
        print(f"   [BONUS] manual-penalty lookup failed, штрафы не применяем: {e}")
        return {}, {}


def _manual_penalty_days(days_detail):
    """Сколько дней с ручным штрафом кассы вычесть из оплачиваемых смен.

    День уже не оплаченный автоправилом (cash_rule_applies и касса не сдана)
    не вычитается второй раз — ручной штраф режет только дни, которые иначе
    были бы оплачены. Чистая функция — тест tests/test_handover_penalties.py.
    """
    return sum(1 for d in days_detail
               if d.get('manual_cash_penalty')
               and not (d.get('cash_rule_applies') and d.get('cash_filled') is False))


def _paid_handover_shifts(shifts_count, shift_locations, cash_filled_keys,
                          rule_from=HANDOVER_CASH_RULE_FROM):
    """Сколько смен оплачивается премией «передача смены».

    `shifts_count` — база оплаты: число ДНЕЙ смен сотрудника, а не кассовых смен
    iiko. Если в одном дне закрыто две кассовые смены (бывает, хотя не должно),
    премия платится один раз — за ту, кто открыл первым (решение владельца
    2026-08-06). До этого такой день давал 1000 ₽, а ручной штраф снимал с него
    только 500.

    За день без сданной кассовой дисциплины премию не платим — но только начиная с
    `rule_from` (`HANDOVER_CASH_RULE_FROM`): дни ДО этой даты оплачиваются всегда
    (исторические месяцы без кассы не режем). Считаем дни смен (`shift_locations`:
    дата -> точка) на/после `rule_from`, ключ которых нет в `cash_filled_keys`, и
    вычитаем из числа смен. `cash_filled_keys=None` -> данные графика недоступны,
    платим все (fail-open). Даты ISO 'YYYY-MM-DD' сравниваются строкой. Чистая
    функция — тест `tests/test_bonus_handover_cash.py`. Возвращает
    (paid_shifts, without_cash).
    """
    if cash_filled_keys is None:
        return shifts_count, 0
    without = sum(1 for d, loc in (shift_locations or {}).items()
                  if d >= rule_from and (_canon_venue(loc), d) not in cash_filled_keys)
    return max(0, shifts_count - without), without


def _handover_premium(days_detail, shift_locations, cash_filled_keys,
                      rule_from=HANDOVER_CASH_RULE_FROM):
    """Премия «приемка-передача смены» за период — единственное место расчёта.

    Правило владельца: за день премия НЕ платится, если
      (а) касса за день не сдана (с даты-отсечки `rule_from`), либо
      (б) на день проставлен ручной штраф кассы.
    Оба условия не задваиваются: день, уже не оплаченный по (а), повторно не
    вычитается по (б).

    База — число ДНЕЙ смен, а не кассовых смен iiko: если в одном дне закрыто
    две кассовые смены (бывает, хотя не должно), премия платится один раз — за
    ту, кто открыл первым (решение владельца 2026-08-06).

    Возвращает (bonus, paid_days, without_cash, manual_days).
    Чистая функция — тест `tests/test_bonus_handover_cash.py`.
    """
    base_days = len(days_detail)
    paid, without_cash = _paid_handover_shifts(
        base_days, shift_locations, cash_filled_keys, rule_from)
    manual_days = _manual_penalty_days(days_detail)
    paid = max(0, paid - manual_days)
    return paid * HANDOVER_RATE, paid, without_cash, manual_days


@employee_bp.route('/api/bonus-calculate', methods=['POST'])
def bonus_calculate():
    """
    API endpoint для расчёта бонусов всех сотрудников.

    Формула (считается ПО ДНЯМ):
    - На каждый рабочий день: если выручка сотрудника строго больше плана ТТ →
      премия дня = 1 000 + перевыполнение дня × 5%; выручка ровно в план или
      ниже — 0
    - Премия за план = сумма премий дней (1 000 ₽ платится за КАЖДЫЙ такой день)
    - net = премия за план − штраф за опоздания, БЕЗ обрезки до нуля: страница
      ЗП, кабинет /me и выгрузка вычитают штраф из всей зарплаты целиком
    """
    try:
        data = request.json
        date_from = data.get('date_from')
        date_to = data.get('date_to')

        if not date_from or not date_to:
            return jsonify({'error': 'Требуются параметры: date_from, date_to'}), 400

        started_at = time.perf_counter()

        def bonus_log(message):
            elapsed = time.perf_counter() - started_at
            print(f"[BONUS][{elapsed:7.2f}s] {message}", flush=True)

        bonus_log(f"Raschyot bonusov za period: {date_from} - {date_to}")

        # 1. iiko: кассовые смены — выручка, локация, дата (единый источник)
        now = time.time()
        all_employee_metrics = {}

        iiko = IikoAPI()
        if iiko.authenticate():
            try:
                if EMPLOYEES_CACHE['data'] and (now - EMPLOYEES_CACHE['timestamp']) < EMPLOYEES_CACHE_TTL:
                    employees_list = EMPLOYEES_CACHE['data']
                    print(f"   [CACHE] Using cached employees ({len(employees_list)})")
                else:
                    employees_list = iiko.get_employees()
                    EMPLOYEES_CACHE['data'] = employees_list
                    EMPLOYEES_CACHE['timestamp'] = now
                    print(f"   [CACHE] Fresh employees loaded ({len(employees_list)})")

                all_employee_metrics = iiko.get_employee_metrics_from_shifts(date_from, date_to)
                print(f"   [SHIFTS] Loaded metrics for {len(all_employee_metrics)} employees")
            finally:
                iiko.logout()
        else:
            employees_list = []
            print("   [ERROR] Failed to authenticate to iiko")

        bonus_log(f"Stage shifts complete: employees={len(all_employee_metrics)}")

        if not all_employee_metrics:
            return jsonify({'error': 'Нет данных за выбранный период'}), 404

        # 2. Подготовка: планы ТТ из daily_plans.json (рассчитываются автоматически из месячных планов)
        # Формула: пт/сб = 2x, остальные дни = 1x
        from core.employee_plans import normalize_bar_name, BAR_NAME_MAPPING

        # Дни с заполненной кассовой дисциплиной (для премии «передача смены»):
        # за день без сданной кассы премию не платим. None -> данные графика
        # недоступны, премию не режем (fail-open).
        cash_filled_keys = _cash_filled_day_keys(date_from, date_to)

        # Ручные штрафы за кассовые смены: владелец снял премию за конкретный
        # день (неверная сумма кассы и т.п.). Два индекса: по стабильному id
        # (v10) и по имени — фоллбэк для строк без id (см. докстроку).
        manual_by_id, manual_by_name = _manual_handover_penalties(date_from, date_to)

        # Маппинг employee_id -> имя
        emp_id_to_name = {emp.get('id'): emp.get('name') for emp in employees_list}

        system_users = EmployeeMetricsCalculator.SYSTEM_USERS + ['']

        # 3. Расчёт по дням для каждого сотрудника (данные из кассовых смен)
        results = []
        total_bonus = 0.0
        total_penalty = 0
        total_net = 0.0

        for emp_id, emp_metrics in all_employee_metrics.items():
            emp_name = emp_id_to_name.get(emp_id, '')
            if not emp_name or emp_name in system_users:
                continue

            shift_locations = emp_metrics.get('shift_locations', {})
            shift_revenues = emp_metrics.get('shift_revenues', {})
            shift_times = emp_metrics.get('shift_times', {})
            shifts_count = emp_metrics.get('shifts_count', 0)
            late_count = emp_metrics.get('late_count', 0)
            late_dates_set = set(emp_metrics.get('late_dates', []))
            # Штрафы этого сотрудника: ОБЪЕДИНЕНИЕ найденного по стабильному id и
            # по имени. Не «id, иначе имя»: у одного человека могут лежать и
            # строка с id (новая), и строка без него (проставлена до v10, имя не
            # сошлось с реестром при бэкофилле) — приоритет id потерял бы вторую.
            # При совпадении дат побеждает запись с id.
            emp_manual = dict(manual_by_name.get(emp_name.strip().lower(), {}))
            emp_manual.update(manual_by_id.get(str(emp_id).strip(), {}))

            # Считаем по дням
            total_revenue = 0.0
            total_plan = 0.0
            total_overperformance = 0.0
            days_detail = []

            for date_str in sorted(set(list(shift_locations.keys()) + list(shift_revenues.keys()))):
                day_revenue = shift_revenues.get(date_str, 0.0)
                total_revenue += day_revenue

                # План на этот день из daily_plans.json (автоматический расчёт пт/сб = 2x)
                location = shift_locations.get(date_str, '')
                day_plan = 0.0
                day_venue = ''
                if location:
                    normalized = normalize_bar_name(location)
                    mapped_name = BAR_NAME_MAPPING.get(normalized, location)
                    day_venue = mapped_name
                    # Получаем план из daily_plans.json
                    day_plan = get_daily_plan_for_date(date_str, mapped_name)

                total_plan += day_plan

                # Перевыполнение: только положительная разница
                day_over = max(0, day_revenue - day_plan) if day_plan > 0 else 0
                total_overperformance += day_over

                # Бонус за смену: 1000 + перевыполнение × 5% (только если план выполнен)
                day_bonus = (1000 + day_over * 0.05) if day_over > 0 else 0

                # Время открытия/закрытия смены
                times = shift_times.get(date_str, {})
                open_time = times.get('open', '')
                close_time = times.get('close', '')

                # Статус кассовой дисциплины дня (для столбца «Касса» на странице ЗП):
                #   True  — касса сдана (наличные в сейфе есть в графике);
                #   False — не сдана;
                #   None  — нельзя определить (нет точки дня или график недоступен).
                # cash_rule_applies — влияет ли день на премию «передача смены»
                # (только с даты-отсечки HANDOVER_CASH_RULE_FROM).
                if not location or cash_filled_keys is None:
                    cash_filled = None
                else:
                    cash_filled = (_canon_venue(location), date_str) in cash_filled_keys

                days_detail.append({
                    'date': date_str,
                    'revenue': round(day_revenue, 2),
                    'plan': round(day_plan, 2),
                    'overperformance': round(day_over, 2),
                    'day_bonus': round(day_bonus, 2),
                    'is_late': date_str in late_dates_set,
                    'open_time': open_time,
                    'close_time': close_time,
                    'cash_filled': cash_filled,
                    'cash_rule_applies': date_str >= HANDOVER_CASH_RULE_FROM,
                    # Ручной штраф кассы: владелец снял премию за этот день
                    'manual_cash_penalty': date_str in emp_manual,
                    'manual_cash_penalty_note': emp_manual.get(date_str),
                    # Бар смены — ключ плана (kremenchugskaya, ...; '' — точки нет):
                    # по нему сводка по дням недели (/api/shift-plan-weekdays) делит
                    # смены по барам и сравнивает человека с коллегами того же бара.
                    'venue': day_venue
                })

            # Формула бонуса: 1000 за каждую успешную смену + 5% от перевыполнения
            plan_percent = (total_revenue / total_plan * 100) if total_plan > 0 else 0
            bonus = sum(d['day_bonus'] for d in days_detail)

            # Штраф за опоздания: прогрессивная шкала 250, 500, 750...
            penalty = 250 * late_count * (late_count + 1) // 2
            # Без max(0, ...): штраф вычитается из всей ЗП (часы, такси, KPI), а не
            # только из премии за план — так считают страница ЗП
            # (recalcEmployeeTotals), кабинет /me и выгрузка (строка «Вычет
            # дисциплина»). До 2026-12-10 здесь стояла обрезка до нуля, и агент,
            # читавший net, получал сумму больше той, по которой платят.
            net = bonus - penalty

            total_bonus += bonus
            total_penalty += penalty
            total_net += net

            # Сортируем дни по дате
            days_detail.sort(key=lambda x: x['date'])

            # Часы работы из кассовых смен
            total_hours = emp_metrics.get('total_hours', 0.0)

            # Премия «передача смены» — правило целиком в _handover_premium:
            # 500 ₽ за ДЕНЬ смены, кроме дней без сданной кассы (с отсечки) и
            # дней с ручным штрафом
            shift_handover_bonus, paid_shifts, shifts_without_cash, manual_days = \
                _handover_premium(days_detail, shift_locations, cash_filled_keys)
            handover_base_days = len(days_detail)

            results.append({
                'name': emp_name,
                # Стабильный ключ iiko: страница ЗП и ночная выгрузка сводят по
                # нему три источника. Имя — снимок, при переименовании в iiko
                # мёрж по имени разрывал человека на двух (2026-08-06).
                'employee_id': emp_id,
                'plan_revenue': round(total_plan, 2),
                'total_revenue': round(total_revenue, 2),
                'plan_percent': round(plan_percent, 1),
                'overperformance': round(total_overperformance, 2),
                'bonus': round(bonus, 2),
                'shifts_count': shifts_count,
                'late_count': late_count,
                'penalty': penalty,
                'net': round(net, 2),
                'shift_handover_bonus': shift_handover_bonus,
                'shift_handover_unpaid_days': shifts_without_cash,
                'shift_handover_manual_days': manual_days,
                # База премии (дни смен) и сколько из них оплачено — чтобы в
                # экспорте премия считалась формулой от своей базы, а не от
                # «Количества смен» (там дневные смены графика, другое число)
                'shift_handover_base_days': handover_base_days,
                'shift_handover_paid_days': paid_shifts,
                'total_hours': round(total_hours, 1),
                'days': days_detail
            })

        bonus_log(f"Stage calculation complete: result_employees={len(results)}")

        # Сортируем: сначала с наибольшей итоговой суммой
        results.sort(key=lambda x: x['net'], reverse=True)

        print(f"[OK] Bonus calculated for {len(results)} employees, total bonus: {total_bonus:.0f}, penalty: {total_penalty}, net: {total_net:.0f}")

        return jsonify({
            'employees': results,
            'total_bonus': round(total_bonus, 2),
            'total_penalty': total_penalty,
            'total_net': round(total_net, 2),
            'period': {'from': date_from, 'to': date_to}
        })

    except Exception as e:
        try:
            bonus_log(f"FAILED: {e}")
        except Exception:
            pass
        print(f"[ERROR] Oshibka v /api/bonus-calculate: {e}")
        import traceback
        traceback.print_exc()
        return jsonify({'error': str(e)}), 500


@employee_bp.route('/api/shift-plan-weekdays', methods=['POST'])
def shift_plan_weekdays():
    """План/факт кассовых смен по дням недели за период до года (core/shift_plan_weekdays.py).

    Смены, выручка и планы — из того же расчёта премий: bonus_calculate вызывается в процессе
    (как ночная выгрузка ЗП, core/salary_payload._call_view), поэтому числа совпадают со
    страницей ЗП. Здесь только сводка: выходные против остальных дней, дни недели, бары,
    месяцы и норма графика человека. Тело: date_from, date_to, weekend_days, venue_key.
    """
    from core import shift_plan_weekdays as spw
    from core.salary_payload import NoDataForPeriod, _call_view

    data = request.get_json(silent=True) or {}
    try:
        date_from, date_to = spw.parse_period(data.get('date_from'), data.get('date_to'))
        weekend_days = spw.parse_weekend(data.get('weekend_days'))
        venue_key = spw.parse_venue(data.get('venue_key'))
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    try:
        payload = _call_view(current_app._get_current_object(), bonus_calculate,
                             '/api/bonus-calculate', method='POST',
                             json={'date_from': date_from, 'date_to': date_to})
    except NoDataForPeriod:
        return jsonify({'error': 'Нет кассовых смен за выбранный период'}), 404
    except Exception as e:
        print(f"[ERROR] /api/shift-plan-weekdays: {e}")
        return jsonify({'error': f'Расчёт премий не удался: {e}'}), 500
    return jsonify(spw.summarize(payload.get('employees') or [], date_from, date_to,
                                 weekend_days, venue_key))


def _find_employee_in_olap(data_dict, emp_name):
    """
    Найти данные сотрудника в OLAP результатах (exact match + fuzzy по словам).
    Обрабатывает случаи вроде "Артемий Новаев" vs "Новаев Артемий".
    """
    if not data_dict:
        return None
    if emp_name in data_dict:
        return data_dict[emp_name]
    emp_words = set(emp_name.lower().split())
    for name, data in data_dict.items():
        name_words = set(name.lower().split())
        if emp_words == name_words or (len(emp_words) >= 2 and emp_words.issubset(name_words)):
            return data
    return None


def _build_kpi_metrics(
    emp_name,
    kpi_olap,
    shifts_count,
    total_hours,
    late_count=0,
    loyalty_cards=0,
    cancelled_count=0,
    plan_revenue=0.0,
    dish_sales=None,
    discount_checks=None,
):
    """
    Собрать метрики для KPI из OLAP данных и кассовых смен.

    Формирует dict с теми же ключами, что возвращает EmployeeMetricsCalculator.calculate()
    и что показывает дашборд сотрудника (/employee).

    Источники:
      summary    -> total_checks, total_revenue, discount_sum
      categories -> draft/bottles/kitchen(ЕДА)/other revenue, markup,
                    food_checks (чеки строки «ЕДА») -> food_checks_share
      cashshifts -> shifts_count, total_hours, late_count
      OLAP loyalty -> loyalty_cards_count
      OLAP cancelled -> cancelled_count
      daily_plans -> plan_revenue, plan_fact_percent
      OLAP по блюдам -> dishes (для KPI на выбранные блюда)
      OLAP по скидкам -> метрики «сколько раз провели скидку» (yandex_lager_count)

    `dish_sales` — {название блюда: {'count': n, 'revenue': r}} этого сотрудника
    из get_dish_sales_by_waiter. Кладём под ключ `dishes` в разрезе источников,
    а какие блюда суммировать, решает конфиг KPI (core/kpi_calculator.resolve_fact).

    `discount_checks` — {название скидки: чеки} этого сотрудника из
    get_discount_checks_by_waiter; каждая метрика каталога с полем `discount`
    получает чеки своей скидки (_discount_metric_values).
    """
    summary = _find_employee_in_olap(kpi_olap['summary'], emp_name)
    cat_rows = _find_employee_in_olap(kpi_olap['categories'], emp_name) or []

    total_checks = summary.get('total_checks', 0) if summary else 0
    total_revenue = summary.get('total_revenue', 0) if summary else 0
    discount_sum = summary.get('discount_sum', 0) if summary else 0

    # Разбивка по категориям: кухня = строго группа «ЕДА»,
    # остальное не-напитки (НАБОРЫ, Чай/Кофе, Газ и Пэт) — «Прочее»
    draft_revenue = 0.0
    bottles_revenue = 0.0
    kitchen_revenue = 0.0
    other_revenue = 0.0
    total_cost = 0.0
    total_weighted_markup = 0.0
    # Чеки с едой: уникальные чеки сотрудника, где есть хотя бы одна позиция
    # группы «ЕДА» (их считает iiko в строке группы). Между группами чеки не
    # складываются, поэтому берём ровно строку «ЕДА», а не сумму строк.
    food_checks = 0

    for row in cat_rows:
        cat = row['category']
        rev = row['revenue']
        cost = row['cost']
        markup = row['markup']

        if cat == 'Напитки Розлив':
            draft_revenue += rev
        elif cat == 'Напитки Фасовка':
            bottles_revenue += rev
        elif cat == 'ЕДА':
            kitchen_revenue += rev
            food_checks += int(row.get('checks', 0) or 0)
        else:
            other_revenue += rev

        if cost > 0:
            total_weighted_markup += markup * cost
            total_cost += cost

    # Доли категорий (%)
    draft_share = (draft_revenue / total_revenue * 100) if total_revenue > 0 else 0
    bottles_share = (bottles_revenue / total_revenue * 100) if total_revenue > 0 else 0
    kitchen_share = (kitchen_revenue / total_revenue * 100) if total_revenue > 0 else 0
    other_share = (other_revenue / total_revenue * 100) if total_revenue > 0 else 0
    # Доля чеков с едой (%) = чеки с едой / все чеки; без чеков — 0
    food_checks_share = (food_checks / total_checks * 100) if total_checks > 0 else 0

    # Производные метрики
    avg_check = (total_revenue / total_checks) if total_checks > 0 else 0
    revenue_per_shift = (total_revenue / shifts_count) if shifts_count > 0 else 0
    revenue_per_hour = (total_revenue / total_hours) if total_hours > 0 else 0
    avg_markup = ((total_weighted_markup / total_cost) * 100) if total_cost > 0 else 0
    gross = total_revenue + discount_sum
    discount_percent = (discount_sum / gross * 100) if gross > 0 else 0
    plan_fact_percent = (total_revenue / plan_revenue * 100) if plan_revenue > 0 else 0

    return {
        'total_revenue': round(total_revenue, 2),
        'draft_share': round(draft_share, 2),
        'bottles_share': round(bottles_share, 2),
        'kitchen_share': round(kitchen_share, 2),
        'other_share': round(other_share, 2),
        'draft_revenue': round(draft_revenue, 2),
        'bottles_revenue': round(bottles_revenue, 2),
        'kitchen_revenue': round(kitchen_revenue, 2),
        'other_revenue': round(other_revenue, 2),
        'avg_check': round(avg_check, 2),
        'total_checks': total_checks,
        'food_checks': food_checks,
        'food_checks_share': round(food_checks_share, 2),
        'revenue_per_shift': round(revenue_per_shift, 2),
        'revenue_per_hour': round(revenue_per_hour, 2),
        'avg_markup': round(avg_markup, 2),
        'discount_sum': round(discount_sum, 2),
        'discount_percent': round(discount_percent, 2),
        'cancelled_count': int(cancelled_count or 0),
        'shifts_count': int(shifts_count or 0),
        'work_hours': round(total_hours or 0.0, 1),
        'late_count': int(late_count or 0),
        'loyalty_cards_count': int(loyalty_cards or 0),
        'plan_revenue': round(plan_revenue or 0.0, 2),
        'plan_fact_percent': round(plan_fact_percent, 2),
        'dishes': _dish_metric_map(dish_sales),
        **_discount_metric_values(discount_checks),
    }


def _discount_metric_values(discount_checks):
    """{название скидки: чеки} -> {метрика: чеки} для метрик каталога с `discount`.

    Названия сравниваются по normalize_discount_name (регистр, пробелы, «ё»):
    в каталоге название вписано со слов владельца, в iiko может отличаться
    написанием. Строки iiko с одним ключом складываются — считаем их одной
    скидкой, записанной по-разному. Метрика без чеков своей скидки — 0.
    """
    by_key = {}
    for name, checks in (discount_checks or {}).items():
        key = normalize_discount_name(name)
        if key:
            by_key[key] = by_key.get(key, 0) + int(checks or 0)
    return {metric: by_key.get(normalize_discount_name(name), 0)
            for metric, name in discount_metrics().items()}


def _configured_discounts(kpi_config):
    """Скидки, которые считают KPI месяца, — нужен ли запрос по скидкам.

    Порядок — по первому появлению, дубли (две метрики на одну скидку)
    схлопнуты по normalize_discount_name.
    """
    seen, names = set(), []
    for conf in (kpi_config or {}).values():
        if not isinstance(conf, dict):
            continue
        name = discount_of(conf.get('metric', ''))
        key = normalize_discount_name(name) if name else ''
        if key and key not in seen:
            seen.add(key)
            names.append(name)
    return names


def _dish_metric_map(dish_sales):
    """{блюдо: {count, revenue}} -> {'count': {ключ: n}, 'revenue': {ключ: r}}.

    Ключ — нормализованное имя (регистр и лишние пробелы не важны), потому что
    в настройке KPI лежит написание на момент выбора.
    """
    counts, revenues = {}, {}
    for dish, values in (dish_sales or {}).items():
        key = normalize_dish_name(dish)
        if not key:
            continue
        counts[key] = counts.get(key, 0) + float((values or {}).get('count', 0) or 0)
        revenues[key] = revenues.get(key, 0) + float((values or {}).get('revenue', 0) or 0)
    return {'count': counts, 'revenue': revenues}


def _configured_dishes(kpi_config):
    """Все блюда, выбранные в KPI месяца — что запрашивать у OLAP.

    Порядок сохраняем (по первому появлению), дубли между показателями
    схлопываем: один запрос обслуживает все KPI на блюда.
    """
    seen, names = set(), []
    for conf in (kpi_config or {}).values():
        if not isinstance(conf, dict) or not is_dish_based(conf.get('metric', '')):
            continue
        for dish in (conf.get('dishes') or []):
            key = normalize_dish_name(dish)
            if key and key not in seen:
                seen.add(key)
                names.append(dish)
    return names


@employee_bp.route('/api/kpi-calculate', methods=['POST'])
def kpi_calculate():
    """
    API endpoint для расчёта KPI-бонусов всех сотрудников.

    Формула (core/kpi_calculator.py):
    - ratio = (Факт - Мин) / (Цель - Мин), capped [0, max_ratio]
    - промежуточная премия = ratio × (фонд / кол-во KPI)
    - итого = Σ промежуточных × (смены на точках с целями / норма)
    - цели взвешены по сменам на точках
    - штучные метрики (карты, чеки, выручка, отмены, опоздания) с августа 2026
      считаются НА КАССОВУЮ СМЕНУ: факт / кассовые смены против цели за смену;
      месячные цели старых конфигов делятся на норму смен (нормализация в
      KpiTargetsReader), поэтому month_targets и kpi_config в ответе — уже в
      единицах «за смену» для таких KPI
    """
    try:
        data = request.json
        date_from = data.get('date_from')
        date_to = data.get('date_to')

        if not date_from or not date_to:
            return jsonify({'error': 'Требуются параметры: date_from, date_to'}), 400

        month = date_from[:7]  # "YYYY-MM"
        started_at = time.perf_counter()

        def kpi_log(message):
            elapsed = time.perf_counter() - started_at
            print(f"[KPI][{elapsed:7.2f}s] {message}", flush=True)

        kpi_log(f"Raschyot KPI-bonusov za period: {date_from} - {date_to}, month: {month}")

        # 1. Проверяем наличие целей за месяц
        clear_kpi_cache()
        kpi_calc = KpiCalculator()
        month_targets = kpi_calc.reader.get_targets_for_month(month)
        kpi_config = kpi_calc.reader.get_kpi_config_for_month(month)
        # Блюда custom-KPI («продажи брискетов и щёчек») — их продажи тянем
        # отдельным лёгким OLAP-запросом, если такие показатели в месяце есть
        wanted_dishes = _configured_dishes(kpi_config)
        # Скидки KPI «сколько раз провели скидку» («ЯндексКарты Лагер») — чеки
        # со скидками по сотрудникам, тоже только если такой показатель в месяце есть
        wanted_discounts = _configured_discounts(kpi_config)
        kpi_log(f"Stage targets loaded: locations={len(month_targets)}, dishes={len(wanted_dishes)}, "
                f"discounts={len(wanted_discounts)}")
        if not month_targets:
            # reason отличает «цели не заданы» от «iiko не вернул смен» (тоже 404):
            # страница ЗП в первом случае считает остальное с KPI = 0, как ночная
            # выгрузка и кабинет /me, а во втором показывает ошибку
            return jsonify({'error': f'Нет KPI-целей за месяц {month}. Настройте цели в разделе «Настройка KPI-целей».',
                            'reason': 'no_targets', 'month': month}), 404

        # 2. iiko: список сотрудников + кассовые смены
        now = time.time()
        all_employee_metrics = {}

        iiko = IikoAPI()
        if iiko.authenticate():
            try:
                if EMPLOYEES_CACHE['data'] and (now - EMPLOYEES_CACHE['timestamp']) < EMPLOYEES_CACHE_TTL:
                    employees_list = EMPLOYEES_CACHE['data']
                    print(f"   [CACHE] Using cached employees ({len(employees_list)})")
                else:
                    employees_list = iiko.get_employees()
                    EMPLOYEES_CACHE['data'] = employees_list
                    EMPLOYEES_CACHE['timestamp'] = now
                    print(f"   [CACHE] Fresh employees loaded ({len(employees_list)})")

                all_employee_metrics = iiko.get_employee_metrics_from_shifts(date_from, date_to)
                print(f"   [SHIFTS] Loaded metrics for {len(all_employee_metrics)} employees")
            finally:
                iiko.logout()
        else:
            employees_list = []
            print("   [ERROR] Failed to authenticate to iiko")

        kpi_log(f"Stage shifts complete: employees={len(all_employee_metrics)}")

        if not all_employee_metrics:
            return jsonify({'error': 'Нет данных о сменах за выбранный период'}), 404

        # 3. OLAP: легковесные запросы параллельно
        # - kpi_olap (2 внутренних запроса): summary + categories
        # - cancelled: отмены/возвраты по официантам
        # - loyalty: новые карты лояльности по официантам (уникальные телефоны)
        # - dishes: продажи выбранных блюд по официантам (только если настроены)
        # - discounts: чеки со скидками по официантам (только если есть KPI на скидку)
        olap_date_to = (datetime.strptime(date_to, '%Y-%m-%d') + timedelta(days=1)).strftime('%Y-%m-%d')

        olap = OlapReports()
        if not olap.connect():
            return jsonify({'error': 'Не удалось подключиться к iiko OLAP'}), 500

        try:
            kpi_log("Stage OLAP started (kpi summary/categories + cancelled + loyalty"
                    + (" + dishes" if wanted_dishes else "")
                    + (" + discounts" if wanted_discounts else "") + ")")
            with ThreadPoolExecutor(max_workers=4) as olap_executor:
                future_kpi = olap_executor.submit(olap.get_kpi_olap_data, date_from, olap_date_to)
                future_cancelled = olap_executor.submit(olap.get_cancelled_orders_by_waiter, date_from, olap_date_to)
                future_loyalty = olap_executor.submit(olap.get_new_loyalty_cards_by_waiter, date_from, olap_date_to)
                future_dishes = (olap_executor.submit(olap.get_dish_sales_by_waiter,
                                                      date_from, olap_date_to, wanted_dishes)
                                 if wanted_dishes else None)
                future_discounts = (olap_executor.submit(olap.get_discount_checks_by_waiter,
                                                         date_from, olap_date_to)
                                    if wanted_discounts else None)

                kpi_olap = future_kpi.result()
                cancelled_raw = future_cancelled.result()
                loyalty_cards_data = future_loyalty.result() or {}
                dish_sales_data = (future_dishes.result() or {}) if future_dishes else {}
                discount_data = future_discounts.result() if future_discounts else {}
        finally:
            olap.disconnect()

        kpi_log("Stage OLAP complete")

        if kpi_olap is None:
            return jsonify({'error': 'OLAP не вернул данные (таймаут или ошибка). Попробуйте ещё раз или уменьшите период.'}), 500
        if discount_data is None:
            # Без ответа по скидкам KPI «ЯндексКарты Лагер» молча стал бы ×0 у
            # всех — частичный сбой показываем ошибкой, а не нулями
            return jsonify({'error': 'OLAP не вернул чеки со скидками (таймаут или ошибка). Попробуйте ещё раз.'}), 500

        # Сворачиваем cancelled OLAP {data: [...]} → {waiter_name: count}
        cancelled_by_waiter = {}
        if cancelled_raw and cancelled_raw.get('data'):
            for record in cancelled_raw['data']:
                waiter = record.get('WaiterName', '')
                if waiter:
                    try:
                        cancelled_by_waiter[waiter] = cancelled_by_waiter.get(waiter, 0) + int(record.get('OrderNum', 0) or 0)
                    except (ValueError, TypeError):
                        continue

        # 4. Маппинг employee_id -> имя
        emp_id_to_name = {emp.get('id'): emp.get('name') for emp in employees_list}
        system_users = EmployeeMetricsCalculator.SYSTEM_USERS + ['']

        # 5. Расчёт KPI для каждого сотрудника
        results = []
        total_premium = 0.0
        processed_employees = 0

        for emp_id, emp_shifts in all_employee_metrics.items():
            emp_name = emp_id_to_name.get(emp_id, '')
            if not emp_name or emp_name in system_users:
                continue

            shift_locations = emp_shifts.get('shift_locations', {})
            shifts_count = emp_shifts.get('shifts_count', 0)
            total_hours = emp_shifts.get('total_hours', 0.0)
            late_count = emp_shifts.get('late_count', 0)

            if shifts_count == 0:
                continue

            # План сотрудника = сумма дневных планов ТТ по локациям из смен
            plan_revenue = get_employee_plan_by_shifts(shift_locations)

            # Новые карты лояльности, отмены, продажи блюд и чеки со скидками —
            # fuzzy-матч имени (порядок слов может различаться)
            loyalty_cards = _find_employee_in_olap(loyalty_cards_data, emp_name) or 0
            cancelled_count = _find_employee_in_olap(cancelled_by_waiter, emp_name) or 0
            dish_sales = _find_employee_in_olap(dish_sales_data, emp_name) or {}
            discount_checks = _find_employee_in_olap(discount_data, emp_name) or {}

            # Собираем метрики из OLAP данных + смен (без EmployeeMetricsCalculator)
            metrics = _build_kpi_metrics(
                emp_name,
                kpi_olap,
                shifts_count,
                total_hours,
                late_count=late_count,
                loyalty_cards=loyalty_cards,
                cancelled_count=cancelled_count,
                plan_revenue=plan_revenue,
                dish_sales=dish_sales,
                discount_checks=discount_checks,
            )

            # Рассчитываем KPI-бонус
            kpi_result = kpi_calc.calculate_employee(
                employee_name=emp_name,
                metrics=metrics,
                shift_locations=shift_locations,
                month=month,
            )

            if kpi_result:
                kpi_result['total_hours'] = round(total_hours, 1)
                # Стабильный ключ iiko — для мёржа на странице ЗП (см.
                # bonus_calculate: по имени-снимку переименованный сотрудник
                # разрывался на двух)
                kpi_result['employee_id'] = emp_id
                results.append(kpi_result)
                total_premium += kpi_result['total_premium']

            processed_employees += 1
            if processed_employees == 1 or processed_employees % 3 == 0:
                kpi_log(
                    f"Stage employee loop: processed={processed_employees}, "
                    f"results={len(results)}, current={emp_name}"
                )

        # Сортируем по убыванию премии
        results.sort(key=lambda x: x['total_premium'], reverse=True)

        defaults = kpi_calc.reader.get_defaults()

        # kpi_names из конфига месяца
        kpi_names = {k: v.get('name', k) for k, v in kpi_config.items()}

        # Блюда, которых за период не оказалось НИ У КОГО: обычно переименовали
        # позицию в iiko, и настройка KPI показывает на несуществующее имя —
        # молча считать такой KPI нулём нельзя, страница про это предупреждает
        sold_dishes = {normalize_dish_name(d)
                       for rows in dish_sales_data.values() for d in (rows or {})}
        dishes_not_found = [d for d in wanted_dishes
                            if normalize_dish_name(d) not in sold_dishes]
        if dishes_not_found:
            kpi_log(f"Stage dishes: ne nadeno v prodazhakh: {dishes_not_found}")

        # Скидки KPI, которых за период не провёл НИКТО: либо скидку ещё не
        # проводили, либо в iiko она называется иначе, чем в каталоге метрик, —
        # страница предупреждает, а не показывает молча ноль
        applied_discounts = {normalize_discount_name(d)
                             for rows in discount_data.values() for d in (rows or {})}
        discounts_not_found = [d for d in wanted_discounts
                               if normalize_discount_name(d) not in applied_discounts]
        if discounts_not_found:
            kpi_log(f"Stage discounts: ne provodilis' za period: {discounts_not_found}")

        kpi_log(f"Stage final complete: results={len(results)}, total_premium={total_premium:.0f}")
        print(f"[OK] KPI calculated for {len(results)} employees, total premium: {total_premium:.0f}")

        return jsonify({
            'employees': results,
            'total_premium': round(total_premium, 2),
            'employee_count': len(results),
            'avg_premium': round(total_premium / len(results), 2) if results else 0,
            'period': {'from': date_from, 'to': date_to},
            'month': month,
            'defaults': defaults,
            'kpi_names': kpi_names,
            'kpi_config': kpi_config,
            'month_targets': month_targets,
            'available_metrics': AVAILABLE_METRICS,
            'dishes_not_found': dishes_not_found,
            'discounts_not_found': discounts_not_found,
        })

    except Exception as e:
        try:
            kpi_log(f"FAILED: {e}")
        except Exception:
            pass
        print(f"[ERROR] Oshibka v /api/kpi-calculate: {e}")
        import traceback
        traceback.print_exc()
        return jsonify({'error': str(e)}), 500


@employee_bp.route('/api/kpi-dishes', methods=['GET'])
def kpi_dishes():
    """Каталог проданных блюд — выбор позиций для KPI на блюдо.

    Отдаёт то, что реально продавалось за последние DISHES_CATALOG_DAYS дней:
    настройка KPI хранит DishName, и в списке должны быть ровно те написания,
    которыми блюда приходят в продажах. Ответ кэшируется на DISHES_CACHE_TTL —
    редактор целей открывают часто, а список меняется редко.

    Ответ: {dishes: [{name, group, amount}], days, cached}
    """
    try:
        now = time.time()
        fresh = request.args.get('refresh') in ('1', 'true', 'yes')
        if not fresh and DISHES_CACHE['data'] is not None \
                and (now - DISHES_CACHE['timestamp']) < DISHES_CACHE_TTL:
            return jsonify({'dishes': DISHES_CACHE['data'],
                            'days': DISHES_CATALOG_DAYS, 'cached': True})

        # Окно — по сегодняшний рабочий день бара, а не по часам UTC-контейнера.
        date_to_obj = msk_time.business_today()
        date_from = (date_to_obj - timedelta(days=DISHES_CATALOG_DAYS)).strftime('%Y-%m-%d')
        date_to = (date_to_obj + timedelta(days=1)).strftime('%Y-%m-%d')  # OLAP exclusive

        olap = OlapReports()
        if not olap.connect():
            return jsonify({'error': 'Не удалось подключиться к iiko OLAP'}), 500
        try:
            dishes = olap.get_dish_names(date_from, date_to)
        finally:
            olap.disconnect()

        DISHES_CACHE['data'] = dishes
        DISHES_CACHE['timestamp'] = now
        return jsonify({'dishes': dishes, 'days': DISHES_CATALOG_DAYS, 'cached': False})
    except Exception as e:
        print(f"[ERROR] Oshibka v /api/kpi-dishes: {e}")
        return jsonify({'error': str(e)}), 500


@employee_bp.route('/api/kpi-targets', methods=['GET'])
def kpi_targets_get():
    """Получить текущие KPI-цели для редактора (и памятки /goals).

    Месяцы отдаются в явной форме «на смену»: у штучных метрик в месяцах с
    `per_shift_from_month` проставлен флаг `per_shift`, месячные цели поделены
    на норму смен (`converted_from_monthly` перечисляет, что было
    сконвертировано). Редактор шлёт это же обратно — первое сохранение месяца
    закрепляет явный вид в файле.
    """
    try:
        clear_kpi_cache()
        reader = KpiTargetsReader()
        data = reader.get_editor_data()
        data['available_metrics'] = AVAILABLE_METRICS
        return jsonify(data)
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@employee_bp.route('/api/kpi-targets', methods=['POST'])
def kpi_targets_save():
    """Сохранить KPI-цели (служебные ключи ответа GET отбрасываются)."""
    try:
        new_data = request.json
        if not new_data or not isinstance(new_data.get('months'), dict):
            return jsonify({'error': 'Неверный формат данных'}), 400

        clear_kpi_cache()
        reader = KpiTargetsReader()
        reader.save_targets(new_data)
        return jsonify({'status': 'ok'})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


def _breakdown_row(name, m):
    """
    Строка разбивки карточки: метрики DashboardMetrics.calculate_metrics в ключах
    фронта (camelCase, те же имена, что id метрик в config.js) с округлением для показа.

    Наценки у калькулятора - дробь (2.2448); дашборд умножает их на 100 в роуте,
    здесь то же самое, чтобы строка сотрудника и карточка были в одних единицах.
    Деньги и чеки - до рубля/штуки, доли и наценки - до 0,1%.
    """
    def pct(fraction):
        return round(fraction * 100, 1)

    return {
        'name': name,
        'revenue': round(m['total_revenue'], 0),
        'checks': m['total_checks'],
        'averageCheck': round(m['avg_check'], 0),
        'draftShare': round(m['draft_share'], 1),
        'packagedShare': round(m['bottles_share'], 1),
        'kitchenShare': round(m['kitchen_share'], 1),
        'otherShare': round(m['other_share'], 1),
        'revenueDraft': round(m['draft_revenue'], 0),
        'revenuePackaged': round(m['bottles_revenue'], 0),
        'revenueKitchen': round(m['kitchen_revenue'], 0),
        'revenueOther': round(m['other_revenue'], 0),
        'profit': round(m['total_margin'], 0),
        'markupPercent': pct(m['avg_markup']),
        'markupDraft': pct(m['draft_markup']),
        'markupPackaged': pct(m['bottles_markup']),
        'markupKitchen': pct(m['kitchen_markup']),
        'markupOther': pct(m['other_markup']),
        'loyaltyWriteoffs': round(m['loyalty_points_written_off'], 0),
        # Лояльность (2026-09-04): ключи уже есть в calculate_metrics по сотруднику,
        # поэтому вкладка «Сотрудники» у четырёх карточек группы «Лояльность»
        # появляется без новых данных. card + nocard == checks по построению.
        'cardChecks': m['card_checks'],
        'nocardChecks': m['nocard_checks'],
        'cardChecksShare': round(m['card_checks_share'], 1),
        'cardRevenue': round(m['card_revenue'], 0),
        'nocardRevenue': round(m['nocard_revenue'], 0),
        # Крепкий алкоголь (2026-11-03): вкладка «Сотрудники» у трёх карточек группы
        # «Крепкий алкоголь» - из тех же строк, сумма выручки по сотрудникам = карточке.
        'strongShare': round(m['strong_share'], 1),
        'revenueStrong': round(m['strong_revenue'], 0),
        'markupStrong': pct(m['strong_markup'])
    }


@employee_bp.route('/api/employee-metrics-breakdown', methods=['POST'])
def employee_metrics_breakdown():
    """
    Разбивка метрик карточки дашборда по сотрудникам (раскрытие карточки).

    Данные - те же, что у самой карточки: единый OLAP-запрос «Аналитики» из
    общего кэша (routes/dashboard.py, load_dashboard_sales), разложенный по
    AuthUser (DashboardMetrics.calculate_metrics_by_employee). Одни формулы и
    один ответ iiko, поэтому сумма по сотрудникам равна карточке по построению,
    а 'total' в ответе - буквально её числа.

    До 2026-09-04 здесь было четыре отдельных OLAP-запроса без кэша: на открытом
    периоде список обгонял карточку на 10 минут кэша, а сбой одного из запросов
    молча обнулял категорию (доли 0%, прибыль = выручке).
    """
    try:
        data = request.json
        venue_key = data.get('venue_key', 'all')
        date_from = data.get('date_from')
        date_to = data.get('date_to')

        if not date_from or not date_to:
            return jsonify({'error': 'Требуются параметры: date_from, date_to'}), 400

        print(f"\n[BREAKDOWN] Razbiyka metrik po sotrudnikam")
        print(f"   Venue: {venue_key}, Period: {date_from} - {date_to}")

        all_sales_data = load_dashboard_sales(venue_key, date_from, date_to)
        if all_sales_data is None:
            return jsonify({'error': 'Не удалось получить данные из OLAP'}), 500

        calculator = DashboardMetrics()
        total = calculator.calculate_metrics(all_sales_data)
        by_employee = calculator.calculate_metrics_by_employee(all_sales_data)

        result = [_breakdown_row(name, metrics) for name, metrics in by_employee.items()]
        # Сортируем по выручке
        result.sort(key=lambda x: x['revenue'], reverse=True)

        print(f"[OK] Razbiyka: {len(result)} sotrudnikov")

        return jsonify({
            'employees': result,
            # Итог по всем строкам периода - те же числа, что на карточке.
            'total': _breakdown_row('Итого', total),
            'period': {'from': date_from, 'to': date_to},
            'venue': venue_key
        })

    except Exception as e:
        print(f"[ERROR] Oshibka v /api/employee-metrics-breakdown: {e}")
        import traceback
        traceback.print_exc()
        return jsonify({'error': str(e)}), 500


@employee_bp.route('/api/employee-discount-checks', methods=['POST'])
def employee_discount_checks():
    """
    Детализация скидок ДО ЧЕКА по одному сотруднику: каждый чек со скидкой
    (дата, касса, номер чека, тип скидки, сумма скидки, сумма чека) + свод по типам.

    Отвечает на вопрос «кто кому сколько списывает»: разворачивает общую сумму
    скидок сотрудника (поле «% скидок» на карточке) в построчный список чеков.

    Тело запроса: employee_name, bar (Store.Name или null = все), date_from, date_to.
    """
    try:
        data = request.json
        employee_name = data.get('employee_name')
        bar_name = _iiko_bar(data.get('bar'))  # None = все бары; ключ заведения — синоним
        date_from = data.get('date_from')
        date_to = data.get('date_to')

        if not employee_name or not date_from or not date_to:
            return jsonify({'error': 'Требуются параметры: employee_name, date_from, date_to'}), 400
        err = _period_error(data)
        if err:
            return jsonify({'error': err}), 400

        # OLAP трактует to-дату как exclusive → +1 день (чеки после полуночи — следующий день)
        olap_date_to = (datetime.strptime(date_to, '%Y-%m-%d') + timedelta(days=1)).strftime('%Y-%m-%d')

        olap = OlapReports()
        if not olap.connect():
            return jsonify({'error': 'Не удалось подключиться к iiko API'}), 500
        try:
            resp = olap.get_employee_discount_checks(
                date_from, olap_date_to, bar_name=bar_name, employee=employee_name
            )
        finally:
            olap.disconnect()

        rows = (resp or {}).get('data', []) or []

        checks = []
        by_type = {}
        total_discount = 0.0
        total_gross = 0.0   # полная сумма чеков без скидки (база для общего % скидки)
        loyalty_checks = 0  # чеки с проведённой картой лояльности (опознан гость)
        for row in rows:
            discount = float(row.get('DiscountSum', 0) or 0)
            if discount <= 0:  # страховка: оставляем только чеки со скидкой
                continue
            dtype = row.get('OrderDiscount.Type') or 'Без типа'
            guest_name = (row.get('Delivery.CustomerName') or '').strip()
            guest_card = (row.get('Delivery.CustomerCardNumber') or '').strip()
            has_loyalty = bool(guest_name or guest_card)  # пусто = карта не проводилась
            check_sum = float(row.get('DishDiscountSumInt', 0) or 0)   # со скидкой (заплачено)
            check_gross = float(row.get('DishSumInt', 0) or 0)         # полная сумма без скидки
            # % скидки от полной суммы чека = DiscountSum / DishSumInt
            discount_pct = (discount / check_gross * 100) if check_gross > 0 else 0.0
            checks.append({
                'date': row.get('OpenDate.Typed', ''),
                'store': row.get('Store.Name', ''),
                'check': row.get('OrderNum', ''),
                'type': dtype,
                'discount': round(discount, 2),
                'check_sum': round(check_sum, 2),
                'check_gross': round(check_gross, 2),
                'discount_pct': round(discount_pct, 1),
                'guest_name': guest_name,
                'guest_card': guest_card,  # карта/телефон гостя (телефон, если регистрировался по нему)
                'has_loyalty': has_loyalty,
            })
            total_discount += discount
            total_gross += check_gross
            if has_loyalty:
                loyalty_checks += 1
            if dtype not in by_type:
                by_type[dtype] = {'type': dtype, 'discount': 0.0, 'gross': 0.0, 'count': 0}
            by_type[dtype]['discount'] += discount
            by_type[dtype]['gross'] += check_gross
            by_type[dtype]['count'] += 1

        # Сортировка: чеки — хронологически (по дате, затем по номеру чека, по возрастанию);
        # свод по типам — по сумме скидки убыв.
        def _check_order(c):
            try:
                num = int(c['check'])
            except (TypeError, ValueError):
                num = 0
            return (c['date'], num)
        checks.sort(key=_check_order)
        by_type_list = sorted(by_type.values(), key=lambda x: x['discount'], reverse=True)
        for t in by_type_list:
            # % скидки от полной суммы чеков этого типа = sum(DiscountSum) / sum(DishSumInt)
            t['discount_pct'] = round((t['discount'] / t['gross'] * 100) if t['gross'] > 0 else 0.0, 1)
            t['discount'] = round(t['discount'], 2)
            t['gross'] = round(t['gross'], 2)

        print(f"[OK] Skidki po chekam: {employee_name} — {len(checks)} chekov, {len(by_type_list)} tipov")

        return jsonify({
            'employee_name': employee_name,
            'checks': checks,
            'by_type': by_type_list,
            'total_discount': round(total_discount, 2),
            'total_gross': round(total_gross, 2),
            'total_discount_pct': round((total_discount / total_gross * 100) if total_gross > 0 else 0.0, 1),
            'total_checks': len(checks),
            'loyalty_checks': loyalty_checks,
            'period': {'from': date_from, 'to': date_to},
        })

    except Exception as e:
        print(f"[ERROR] Oshibka v /api/employee-discount-checks: {e}")
        import traceback
        traceback.print_exc()
        return jsonify({'error': str(e)}), 500
