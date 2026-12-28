import hashlib
import math
import re
import time
import requests
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from typing import List, Dict, Optional
from config import IIKO_BASE_URL, IIKO_LOGIN, IIKO_PASSWORD

# Дефолтный таймаут для всех iiko-запросов: (connect, read).
# Без него зависший iiko/Tailscale держит sync-воркер gunicorn до SIGKILL по
# --timeout, а два таких зависа исчерпывают пул из 2 воркеров — сайт не отвечает.
DEFAULT_TIMEOUT = (5, 60)

# Кэш статичного маппинга торговых точек (get_groups_with_pos): XML /corporation/groups
# меняется редко, но перечитывался на каждый employee-запрос.
_GROUPS_CACHE = {'data': None, 'timestamp': 0.0}
_GROUPS_CACHE_TTL = 600  # 10 минут


class IikoReadError(RuntimeError):
    """Источник и причина без URL запроса, тела ответа и ключа сессии."""

    def __init__(self, source, status='unavailable'):
        self.source = source
        self.status = status
        super().__init__(source)


def response_failed(data):
    return (bool(data.get('error') or data.get('errors')) or data.get('success') is False
            or str(data.get('result', '')).strip().upper() in ('ERROR', 'FAILED', 'FAILURE', 'FALSE'))


class IikoAPI:
    """Класс для работы с iiko API"""

    # Расчёт ЗП включает строгую проверку на своём экземпляре. У графика,
    # бота и клиентов без вызова __init__ остаётся обычное чтение.
    require_complete_shifts = False

    def __init__(self):
        self.base_url = IIKO_BASE_URL
        self.login = IIKO_LOGIN
        self.password = IIKO_PASSWORD
        self.token = None
    
    def get_sha1_hash(self, text):
        """Получить SHA-1 хэш от текста"""
        return hashlib.sha1(text.encode()).hexdigest()
    
    def authenticate(self):
        """Получить токен авторизации"""
        if not self.login or not self.password:
            print("[ERROR] IIKO_LOGIN/IIKO_PASSWORD не заданы — авторизация невозможна. "
                  "Проверьте .env / переменные окружения.")
            return False

        password_hash = self.get_sha1_hash(self.password)

        url = f"{self.base_url}/auth"
        params = {
            "login": self.login,
            "pass": password_hash
        }

        print(f"[AUTH] Podklyuchaus k {self.base_url}...")

        # iiko периодически принудительно сбрасывает соединение на авторизации
        # (ConnectionResetError 10054), особенно при всплеске сессий. Ретраим
        # транзиентные сетевые сбои с лёгким backoff — auth идемпотентна.
        # HTTP-ошибки (неверный логин/пароль) НЕ ретраим — это не транзиентно.
        max_attempts = 3
        for attempt in range(1, max_attempts + 1):
            try:
                response = requests.get(url, params=params, timeout=30)

                if response.status_code == 200:
                    # Токен приходит в формате <string>токен</string>
                    self.token = response.text.strip().replace("<string>", "").replace("</string>", "")
                    if not self.token or '<' in self.token:
                        self.token = None
                        return False
                    print("[OK] iiko auth")
                    return True
                else:
                    print(f"[ERROR] Oshibka avtorizacii: {response.status_code}")
                    return False

            except (requests.exceptions.ConnectionError,
                    requests.exceptions.Timeout) as e:
                print(f"[WARN] Setevoy sboy avtorizacii (popitka {attempt}/{max_attempts}): {type(e).__name__}")
                if attempt < max_attempts:
                    time.sleep(1.5 * attempt)
                else:
                    print(f"[ERROR] Avtorizaciya ne udalas posle {max_attempts} popytok")
                    return False
            except Exception as e:
                print(f"[ERROR] Oshibka podklyucheniya: {type(e).__name__}")
                return False

        return False
    
    def logout(self):
        """Освободить токен (освободить слот лицензии)"""
        if not self.token:
            return

        url = f"{self.base_url}/logout"
        params = {"key": self.token}

        try:
            requests.get(url, params=params, timeout=5)
            print("[OK] Token osvobozhden")
        except Exception as e:
            # Логируем: неосвобождённый слот лицензии важно видеть, а не глотать молча.
            print(f"[WARN] Ne udalos osvobodit token (slot licenzii mozhet techt): {type(e).__name__}")

    # =====================================================
    # ATTENDANCE API (Явки сотрудников) - DEPRECATED
    # Используйте get_employee_metrics_from_shifts() вместо этого
    # =====================================================

    def get_attendance(
        self,
        date_from: str,
        date_to: str,
        department_id: Optional[str] = None,
        employee_id: Optional[str] = None
    ) -> List[Dict]:
        """
        DEPRECATED: Используйте get_employee_metrics_from_shifts() для получения данных о сменах.

        Attendance API возвращает только "Пивная культура" для всех сотрудников,
        что не позволяет корректно определить место работы.
        Cash Shifts API (/v2/cashshifts) содержит точные данные о локации.

        Получить явки сотрудников за период.

        Args:
            date_from: Дата начала (YYYY-MM-DD)
            date_to: Дата окончания (YYYY-MM-DD)
            department_id: UUID подразделения (опционально)
            employee_id: UUID сотрудника (опционально)

        Returns:
            Список явок с полями: id, employee_id, date, start_time, end_time, duration_minutes
        """
        if not self.token:
            print("[ERROR] Нужна авторизация")
            return []

        # Формируем URL в зависимости от параметров
        if department_id and employee_id:
            url = f"{self.base_url}/employees/attendance/department/{department_id}/byEmployee/{employee_id}/"
        elif department_id:
            url = f"{self.base_url}/employees/attendance/department/{department_id}/"
        elif employee_id:
            url = f"{self.base_url}/employees/attendance/byEmployee/{employee_id}/"
        else:
            url = f"{self.base_url}/employees/attendance"

        params = {
            "key": self.token,
            "from": date_from,
            "to": date_to,
            "withPaymentDetails": "false"
        }

        print(f"[ATTENDANCE] Загружаю явки с {date_from} по {date_to}...")

        try:
            response = requests.get(url, params=params, timeout=DEFAULT_TIMEOUT)

            if response.status_code == 200:
                return self._parse_attendance_xml(response.text)
            else:
                print(f"[ERROR] Ошибка получения явок: {response.status_code}")
                print(f"   Ответ: {response.text[:200]}")
                return []

        except Exception as e:
            print(f"[ERROR] Ошибка запроса: {e}")
            return []

    def _parse_attendance_xml(self, xml_text: str) -> List[Dict]:
        """Парсинг XML ответа с явками."""
        attendances = []

        try:
            root = ET.fromstring(xml_text)

            for att in root.findall('.//attendance'):
                attendance = {}

                # ID явки
                id_elem = att.find('id')
                attendance['id'] = id_elem.text if id_elem is not None else None

                # ID сотрудника
                emp_id = att.find('employeeId')
                attendance['employee_id'] = emp_id.text if emp_id is not None else None

                # ID подразделения
                dept_id = att.find('departmentId')
                attendance['department_id'] = dept_id.text if dept_id is not None else None

                # Название подразделения
                dept_name = att.find('departmentName')
                attendance['department_name'] = dept_name.text if dept_name is not None else None

                # Время начала
                date_from = att.find('dateFrom')
                if date_from is not None and date_from.text:
                    dt = self._parse_iso_datetime(date_from.text)
                    if dt:
                        attendance['date'] = dt.strftime('%Y-%m-%d')
                        attendance['start_time'] = dt.strftime('%H:%M')
                        attendance['start_datetime'] = dt

                # Время окончания
                date_to = att.find('dateTo')
                if date_to is not None and date_to.text:
                    dt = self._parse_iso_datetime(date_to.text)
                    if dt:
                        attendance['end_time'] = dt.strftime('%H:%M')
                        attendance['end_datetime'] = dt
                else:
                    # Смена ещё открыта
                    attendance['end_time'] = None
                    attendance['end_datetime'] = None

                # Рассчитываем продолжительность
                if attendance.get('start_datetime') and attendance.get('end_datetime'):
                    delta = attendance['end_datetime'] - attendance['start_datetime']
                    attendance['duration_minutes'] = int(delta.total_seconds() / 60)
                else:
                    attendance['duration_minutes'] = None

                # Убираем datetime объекты (не нужны для графа)
                attendance.pop('start_datetime', None)
                attendance.pop('end_datetime', None)

                attendances.append(attendance)

            print(f"[OK] Загружено {len(attendances)} явок")
            return attendances

        except ET.ParseError as e:
            print(f"[ERROR] Ошибка парсинга XML: {e}")
            return []

    def _parse_iso_datetime(self, iso_str: str) -> Optional[datetime]:
        """Парсинг ISO datetime строки. Если есть таймзона — конвертируем в МСК (UTC+3).

        iiko отдаёт дробные секунды с РАЗНЫМ числом цифр (напр. openDate
        '2026-06-17T13:42:51.45' — 2 цифры, т.к. iiko срезает хвостовой ноль), а
        datetime.fromisoformat в Python 3.10 (база docker-образа) требует РОВНО 3
        или 6 цифр и иначе бросает ValueError. Это давало ложное "бар закрыт" в
        open-check (смена с такой датой молча отбрасывалась). Нормализуем дробную
        часть до 6 цифр, чтобы парс работал на всех версиях Python.
        См. docs/lessons.md."""
        MOSCOW_TZ = timezone(timedelta(hours=3))
        if not iso_str:
            return None
        s = iso_str.strip()
        # Дополнить/обрезать дробные секунды до 6 цифр (tz-суффикс сохраняем).
        m = re.match(r'^(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2})\.(\d+)(.*)$', s)
        if m:
            frac = (m.group(2) + '000000')[:6]
            s = f"{m.group(1)}.{frac}{m.group(3)}"
        try:
            dt = datetime.fromisoformat(s)
            if dt.tzinfo is not None:
                # Конвертируем в московское время и убираем tzinfo
                dt = dt.astimezone(MOSCOW_TZ).replace(tzinfo=None)
            return dt
        except Exception as e:
            print(f"[WARN] _parse_iso_datetime failed for '{iso_str}': {e}")
            return None

    # =====================================================
    # CASH SHIFTS API (Кассовые смены v2)
    # =====================================================

    def get_cash_shifts(
        self,
        date_from: str,
        date_to: str,
        department_id: Optional[str] = None,
        status: Optional[str] = None
    ) -> List[Dict]:
        """
        Получить кассовые смены за период.

        Args:
            date_from: Дата начала (YYYY-MM-DD)
            date_to: Дата окончания (YYYY-MM-DD)
            department_id: UUID подразделения (опционально)
            status: Статус смены: OPEN, CLOSED (опционально)

        Returns:
            Список кассовых смен с полями: id, departmentId, pointOfSale, etc.
        """
        def failed(status='unavailable'):
            if self.require_complete_shifts:
                raise IikoReadError('Кассовые смены iiko', status)
            return []

        if not self.token:
            return failed()

        # V2 API для кассовых смен (возвращает JSON)
        url = f"{self.base_url}/v2/cashshifts/list"

        params = {
            "key": self.token,
            "openDateFrom": date_from,
            "openDateTo": date_to
        }

        if department_id:
            params["departmentId"] = department_id
        if status:
            params["status"] = status

        print(f"[CASHSHIFTS] Загружаю кассовые смены с {date_from} по {date_to}...")

        try:
            response = requests.get(url, params=params, timeout=DEFAULT_TIMEOUT)
            if response.status_code != 200:
                print(f"[ERROR] iiko cashshifts HTTP {response.status_code}")
                return failed()
            data = response.json()
        except IikoReadError:
            raise
        except ValueError:
            return failed('incomplete')
        except Exception as exc:
            print(f"[ERROR] iiko cashshifts {type(exc).__name__}")
            return failed()

        if isinstance(data, dict):
            if response_failed(data):
                return failed('incomplete')
            data = data.get('response')
        if not isinstance(data, list) or any(not isinstance(row, dict) for row in data):
            return failed('incomplete')
        print(f"[OK] Загружено {len(data)} кассовых смен")
        return data

    def get_groups_with_pos(self, *, refresh=False) -> Dict[str, str]:
        """
        Получить маппинг pointOfSaleId -> название группы (торговой точки).

        Returns:
            Dict {point_of_sale_id: group_name}
        """
        if not self.token:
            print("[ERROR] Нужна авторизация")
            return {}

        # Кэш: статичный маппинг точек не нужно перечитывать на каждый запрос.
        if not refresh and _GROUPS_CACHE['data'] is not None and \
                (time.time() - _GROUPS_CACHE['timestamp']) < _GROUPS_CACHE_TTL:
            return _GROUPS_CACHE['data']

        url = f"{self.base_url}/corporation/groups"
        params = {"key": self.token}

        print("[GROUPS] Загружаю группы (торговые точки)...")

        try:
            response = requests.get(url, params=params, timeout=DEFAULT_TIMEOUT)

            if response.status_code == 200:
                pos_mapping = {}
                root = ET.fromstring(response.text)

                for group in root.findall('.//groupDto'):
                    name = group.find('name').text if group.find('name') is not None else 'Unknown'

                    for pos in group.findall('.//pointOfSaleDto'):
                        pos_id = pos.find('id').text if pos.find('id') is not None else None
                        if pos_id:
                            pos_mapping[pos_id] = name

                print(f"[OK] Загружено {len(pos_mapping)} точек продаж")
                if pos_mapping:
                    _GROUPS_CACHE['data'] = pos_mapping
                    _GROUPS_CACHE['timestamp'] = time.time()
                return pos_mapping
            else:
                print(f"[ERROR] Ошибка: {response.status_code}")
                return {}

        except Exception as e:
            print(f"[ERROR] iiko groups {type(e).__name__}")
            return {}

    def get_employee_locations_from_shifts(
        self,
        date_from: str,
        date_to: str
    ) -> Dict[str, Dict[str, str]]:
        """
        Получить места работы сотрудников по кассовым сменам.

        Returns:
            Dict {employee_id: {date: location_name}}
        """
        pos_mapping = self.get_groups_with_pos()
        shifts = self.get_cash_shifts(date_from, date_to, status='CLOSED')

        employee_locations = {}

        for shift in shifts:
            emp_id = shift.get('responsibleUserId')
            pos_id = shift.get('pointOfSaleId')
            open_date = shift.get('openDate', '')[:10]  # YYYY-MM-DD

            if not emp_id or not open_date:
                continue

            location = pos_mapping.get(pos_id, 'Неизвестная точка')

            if emp_id not in employee_locations:
                employee_locations[emp_id] = {}

            employee_locations[emp_id][open_date] = location

        print(f"[OK] Определены точки для {len(employee_locations)} сотрудников")
        return employee_locations

    def get_employee_metrics_from_shifts(
        self,
        date_from: str,
        date_to: str
    ) -> Dict[str, Dict]:
        """
        Получить агрегированные данные по сотрудникам из кассовых смен.

        Unified метод: сотрудник, локация, дата, выручка, часы - всё из одного API.

        Args:
            date_from: Дата начала (YYYY-MM-DD)
            date_to: Дата окончания (YYYY-MM-DD)

        Returns:
            Dict {employee_id: {
                'shifts_count': int,           # Количество смен
                'dates': [str],                # Даты смен
                'locations': {str: int},       # Локация -> кол-во смен
                'shift_locations': {str: str}, # Дата -> локация (для расчёта плана)
                'shift_revenues': {str: float},# Дата -> выручка за день
                'shift_times': {str: dict},    # Дата -> {'open': time_str, 'close': time_str}
                'total_revenue': float,        # Выручка (salesCard + salesCash)
                'revenue_card': float,         # Выручка картой
                'revenue_cash': float,         # Выручка наличными
                'total_hours': float,          # Часы работы (из openDate/closeDate)
                'late_count': int,             # Смен, открытых позже 14:30
                'late_dates': [str],           # Даты таких смен
                'shifts': [{                   # Каждая кассовая смена отдельно — чтобы
                    'date': str,               # страница «Сотрудник» могла считать смены,
                    'location': str,           # часы и опоздания только выбранного бара
                    'hours': float,            # (routes/employee._shifts_for_bar)
                    'is_late': bool,
                    'revenue': float,
                }],
            }}
        """
        if not self.token:
            if self.require_complete_shifts:
                raise IikoReadError('Авторизация iiko')
            return {}

        shifts = self.get_cash_shifts(date_from, date_to, status='CLOSED')
        if not shifts:
            return {}

        pos_mapping = self.get_groups_with_pos()
        if self.require_complete_shifts:
            if (pos_mapping and pos_mapping is _GROUPS_CACHE['data']
                    and any(row.get('pointOfSaleId') not in pos_mapping for row in shifts)):
                pos_mapping = self.get_groups_with_pos(refresh=True)
            if not pos_mapping:
                raise IikoReadError('Точки продаж iiko')

        employee_data = {}
        _late_debug_count = 0

        for i, shift in enumerate(shifts):
            if self.require_complete_shifts:
                self._check_closed_shift(shift, pos_mapping, date_from, date_to)
            emp_id = shift.get('responsibleUserId')
            if not emp_id:
                continue

            pos_id = shift.get('pointOfSaleId')
            open_date_str = shift.get('openDate', '')

            # Диагностика: логируем первые 3 смены для отладки формата дат
            if i < 3:
                print(f"   [DEBUG] shift[{i}] openDate raw: '{open_date_str}', type: {type(open_date_str).__name__}")
            close_date_str = shift.get('closeDate', '')
            open_date = open_date_str[:10] if open_date_str else ''  # YYYY-MM-DD

            # Рассчитываем длительность смены в часах
            shift_hours = 0.0
            if open_date_str and close_date_str:
                try:
                    open_dt = self._parse_iso_datetime(open_date_str)
                    close_dt = self._parse_iso_datetime(close_date_str)
                    if open_dt and close_dt:
                        delta = close_dt - open_dt
                        shift_hours = delta.total_seconds() / 3600
                        # Защита от отрицательных или слишком больших значений
                        if shift_hours < 0 or shift_hours > 24:
                            shift_hours = 0.0
                except:
                    pass

            # Опоздание = смена открыта позже 14:30
            is_late = False
            if open_date_str:
                try:
                    open_dt_check = self._parse_iso_datetime(open_date_str)
                    if open_dt_check:
                        if open_dt_check.hour > 14 or (open_dt_check.hour == 14 and open_dt_check.minute > 30):
                            is_late = True
                            _late_debug_count += 1
                except:
                    pass

            # Выручка
            sales_card = float(shift.get('payOrders', 0) or 0)
            sales_cash = float(shift.get('payOrdersCash', 0) or 0)

            location = pos_mapping.get(pos_id, 'Неизвестная точка')

            # Инициализируем данные сотрудника
            if emp_id not in employee_data:
                employee_data[emp_id] = {
                    'shifts_count': 0,
                    'dates': [],
                    'locations': {},
                    'shift_locations': {},
                    'shift_revenues': {},
                    'shift_times': {},
                    'total_revenue': 0.0,
                    'revenue_card': 0.0,
                    'revenue_cash': 0.0,
                    'total_hours': 0.0,
                    'late_count': 0,
                    'late_dates': set(),
                    'shifts': []
                }

            emp = employee_data[emp_id]

            # Агрегируем данные
            emp['shifts_count'] += 1
            emp['total_hours'] += shift_hours
            if is_late:
                emp['late_count'] += 1
                if open_date:
                    emp['late_dates'].add(open_date)

            if open_date and open_date not in emp['dates']:
                emp['dates'].append(open_date)

            if location:
                emp['locations'][location] = emp['locations'].get(location, 0) + 1
                if open_date:
                    emp['shift_locations'][open_date] = location

            shift_revenue = sales_card + sales_cash
            emp['shifts'].append({
                'date': open_date,
                'location': location,
                'hours': shift_hours,
                'is_late': is_late,
                'revenue': shift_revenue,
            })
            emp['total_revenue'] += shift_revenue
            emp['revenue_card'] += sales_card
            emp['revenue_cash'] += sales_cash
            if open_date:
                emp['shift_revenues'][open_date] = emp['shift_revenues'].get(open_date, 0.0) + shift_revenue

                # Сохраняем время открытия/закрытия смены (HH:MM)
                open_time = ''
                close_time = ''
                if open_date_str:
                    try:
                        open_dt = self._parse_iso_datetime(open_date_str)
                        if open_dt:
                            open_time = open_dt.strftime('%H:%M')
                    except:
                        pass
                if close_date_str:
                    try:
                        close_dt = self._parse_iso_datetime(close_date_str)
                        if close_dt:
                            close_time = close_dt.strftime('%H:%M')
                    except:
                        pass

                # Если на эту дату уже есть смена, берём самое раннее открытие и самое позднее закрытие
                if open_date in emp['shift_times']:
                    existing = emp['shift_times'][open_date]
                    if open_time and (not existing['open'] or open_time < existing['open']):
                        existing['open'] = open_time
                    if close_time and (not existing['close'] or close_time > existing['close']):
                        existing['close'] = close_time
                else:
                    emp['shift_times'][open_date] = {'open': open_time, 'close': close_time}

        # Сортируем даты, конвертируем set -> sorted list
        for emp_id in employee_data:
            employee_data[emp_id]['dates'].sort()
            employee_data[emp_id]['late_dates'] = sorted(employee_data[emp_id]['late_dates'])

        print(f"[OK] Получены метрики из смен для {len(employee_data)} сотрудников (late shifts total: {_late_debug_count}/{len(shifts)})")
        return employee_data

    def _check_closed_shift(self, row, points, date_from, date_to):
        """В строгом режиме пропуск строки или подстановка нулей исказили бы ведомость."""
        point = points.get(row.get('pointOfSaleId'))
        if not point or point == 'Unknown':
            raise IikoReadError('Точки продаж iiko', 'incomplete')
        try:
            opened = self._parse_iso_datetime(row.get('openDate'))
            closed = self._parse_iso_datetime(row.get('closeDate'))
            # В API v2 payOrders — сумма заказов. Вариант с дополнительным
            # payOrdersCash поддерживаем как раньше. salesCash уже внутри суммы.
            amounts = [row['payOrders']]
            if row.get('payOrdersCash') is not None:
                amounts.append(row['payOrdersCash'])
            valid = (isinstance(row.get('responsibleUserId'), str) and row['responsibleUserId'].strip()
                     and str(row.get('status', 'CLOSED')).upper() in ('CLOSED', 'ACCEPTED', 'UNACCEPTED')
                     and opened and closed and opened <= closed
                     and date_from <= row['openDate'][:10] <= date_to
                     and all(not isinstance(value, bool) and math.isfinite(float(value)) for value in amounts))
        except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
            valid = False
        if not valid:
            raise IikoReadError('Кассовые смены iiko', 'incomplete')

    def get_employees(self) -> List[Dict]:
        """Получить список сотрудников."""
        if not self.token:
            print("[ERROR] Нужна авторизация")
            return []

        url = f"{self.base_url}/employees"
        params = {"key": self.token}

        print("[EMPLOYEES] Загружаю список сотрудников...")

        try:
            response = requests.get(url, params=params, timeout=DEFAULT_TIMEOUT)

            if response.status_code == 200:
                return self._parse_employees_xml(response.text)
            else:
                print(f"[ERROR] Ошибка: {response.status_code}")
                return []

        except Exception as e:
            print(f"[ERROR] iiko employees {type(e).__name__}")
            return []

    def get_shift_employee(self, employee_id: str) -> Optional[dict]:
        """Проверить отсутствующую в списке карточку по точному UUID смены."""
        if not self.token or not re.fullmatch(r'[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}', employee_id):
            return None
        try:
            response = requests.get(f'{self.base_url}/employees/byId/{employee_id}',
                                    params={'key': self.token}, timeout=DEFAULT_TIMEOUT)
        except requests.RequestException as exc:
            raise IikoReadError('Сотрудники iiko') from exc
        if response.status_code != 200:
            return None
        rows = self._parse_employees_xml(response.text)
        if len(rows) == 1 and rows[0]['id'] == employee_id and (rows[0]['name'] or '').strip():
            return rows[0]
        return None

    def _parse_employees_xml(self, xml_text: str) -> List[Dict]:
        """Парсинг XML со списком сотрудников."""
        employees = []

        try:
            root = ET.fromstring(xml_text)

            for emp in ([root] if root.tag == 'employee' else root.findall('.//employee')):
                employee = {}

                id_elem = emp.find('id')
                employee['id'] = id_elem.text if id_elem is not None else None

                name_elem = emp.find('name')
                employee['name'] = name_elem.text if name_elem is not None else None

                code_elem = emp.find('code')
                employee['code'] = code_elem.text if code_elem is not None else None

                employees.append(employee)

            print(f"[OK] Загружено {len(employees)} сотрудников")
            return employees

        except ET.ParseError as e:
            print(f"[ERROR] Ошибка парсинга: {e}")
            return []

# Тестовый запуск
if __name__ == "__main__":
    print("🍺 Тестируем подключение к iiko API\n")
    
    api = IikoAPI()
    
    if api.authenticate():
        print("\n🎉 Все работает! Можем переходить к получению данных.")
        api.logout()
    else:
        print("\n❌ Не удалось подключиться. Проверьте настройки в config.py")