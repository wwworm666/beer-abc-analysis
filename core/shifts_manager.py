"""
Менеджер смен для системы управления графиком.
Использует SQLite для хранения данных.
Сотрудники берутся из iiko API — здесь хранятся только смены, выходные и выручка.
"""

import sqlite3
import threading
import os
from datetime import datetime, date, timedelta, timezone
from typing import List, Dict, Optional
from contextlib import contextmanager

from core import msk_time
from core.venues_config import SITE_BARS


# Маппинг точек на ключи заведений в data/daily_plans.json / plansdashboard.json.
# Единственное место связи locations <-> venue_key: точка графика называется как бар на
# сайте (таблица баров core/venues_config.SITE_BARS), подпись в сетке — short_staff.
LOCATION_VENUE_KEYS = {b['name']: b['key'] for b in SITE_BARS}

# Точки чистой базы в историческом порядке id (Варш = 1, ВО = 2, Крем = 3, Лиг = 4):
# на него опираются старые базы и тесты. Бары, которых здесь нет, добавляет
# _ensure_bar_locations — в том числе в рабочую базу, где точки уже есть.
_SEED_LOCATION_NAMES = ('Варшавская', 'Большой пр. В.О', 'Кременчугская', 'Лиговский')




def audit_ts_msk(ts):
    """Время записи журнала графика -> московское 'YYYY-MM-DDTHH:MM:SS+03:00'.

    С 2026-12-16 log_audit пишет время уже по Москве и со смещением. Старые записи —
    наивное datetime.now() сервера. На проде (Render, затем Docker на VPS) это UTC:
    в образе нет системного tzdata, TZ=Europe/Moscow не действует (core/msk_time.py,
    docs/lessons.md «TZ в контейнере задан, а время всё равно UTC»). Поэтому время
    без смещения читаем как UTC. Раньше его показывали как есть — лента «Последние
    изменения» и агенты видели время на 3 часа меньше московского, а около полуночи
    и другую дату. Строку, которая не разбирается, возвращаем как есть.
    """
    if not ts:
        return ts
    try:
        dt = datetime.fromisoformat(str(ts))
    except ValueError:
        return ts
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(msk_time.MOSCOW_TZ).isoformat(timespec='seconds')


class HandoverPenaltyConflict(Exception):
    """Штраф за кассовую смену этого дня принадлежит другому сотруднику.

    Возможно только при двух iiko-карточках с посимвольно одинаковым ФИО и
    сменой в один день: `handover_cash_penalties` различает записи по
    UNIQUE(date, employee_name), поэтому такие штрафы неразличимы. Раньше второй
    клик молча перевешивал строку на нового сотрудника (штраф первого исчезал
    вместе с причиной) — теперь операция отклоняется с объяснением.
    """


class ShiftsManager:
    """Thread-safe менеджер для работы со сменами в SQLite."""

    # Версия схемы. Миграции ТОЛЬКО additive (ALTER TABLE ADD COLUMN /
    # CREATE TABLE IF NOT EXISTS) — DROP запрещён: в проде живые данные.
    # Перед миграцией файл БД копируется в shifts.db.backup_v{N}.
    # v4: таблица schedule_audit (журнал «кто что менял в графике»).
    # v5: roles.rate_per_hour — ставка за час по ролям (расчёт ЗП считает часы
    #     из графика × ставку роли; iiko как источник часов оплаты больше не нужен).
    # v6: shifts.employee_id + schedule_employees.iiko_id — стабильный ключ
    #     сотрудника из iiko (GUID). employee_name остаётся только для показа/
    #     фоллбэка и обновляется на актуальное при синке. Переименование сотрудника
    #     в iiko больше не плодит дублей: смены и реестр привязаны к id, а не к
    #     строке-имени. См. sync_employees() и docs/schedule.md.
    # v7: касса на смене — ручной ввод бармена в конце смены (без iiko):
    #     cash_expense_kop (траты из кассы), cash_expense_note (на что),
    #     cash_collection_kop (инкассация), cash_end_kop (наличные на конец смены).
    #     Деньги в КОПЕЙКАХ (INTEGER — точно, без float). NULL = не заполнено,
    #     0 = «не было». Заполняет дневная смена; замена бумажного чеклиста
    #     кассовой дисциплины. См. set_shift_cash() и docs/schedule.md.
    # v8: salary_adjustments — ручные корректировки ЗП по месяцам. UI ввода
    #     убран 2026-07-31 (решение владельца: отпуск/доп доход/вычеты ведутся
    #     только в Excel-таблице); таблица оставлена — миграции additive-only,
    #     DROP запрещён.
    # v9: handover_cash_penalties — ручной штраф за кассовую смену (страница
    #     /salary): владелец помечает конкретный день сотрудника (сумма кассы
    #     указана неверно, забыты траты и т.п.) — премия «передача смены»
    #     (500 ₽) за этот день не платится, поверх автоправила «нет кассы — нет
    #     премии». Одна строка на (date, employee_name).
    # v10: handover_cash_penalties.employee_id — тот же стабильный ключ iiko, что
    #     у смен (v6). Имя оставлено снимком для показа: без id переименование
    #     сотрудника в iiko молча осиротило бы уже проставленные штрафы (расчёт
    #     ищет их по имени). Существующие строки получают id по имени из реестра.
    #     UNIQUE(date, employee_name) не меняется (DROP/rebuild запрещён) —
    #     совпадение строки ищется по id ИЛИ имени, см. set_handover_penalty().
    # v11: bar_acceptance — приёмка бара на открытии («Как принял бар?»):
    #     чисто / замечания / плохо, строка «что не так» и фото. Одна строка на
    #     смену (UNIQUE shift_id), отвечает открывающая дневная смена. Отдельная
    #     таблица, а не колонки в shifts: это про чистоту, а не про график, и
    #     сюда же лягут чек-листы. См. core/bar_acceptance.py, docs/cleanliness.md.
    SCHEMA_VERSION = 11

    def __init__(self, db_path: str = None):
        self.db_path = db_path or self._get_default_path()
        self._lock = threading.Lock()
        self._init_database()

    def _get_default_path(self) -> str:
        """Определить путь к БД: Render disk или локальная папка."""
        if os.path.exists('/kultura'):
            return '/kultura/shifts.db'
        data_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'data')
        os.makedirs(data_dir, exist_ok=True)
        return os.path.join(data_dir, 'shifts.db')

    @contextmanager
    def _get_connection(self):
        """Context manager для подключения к БД.

        WAL-mode + busy_timeout: под gunicorn 2 worker'а пишут в shifts.db одновременно;
        с дефолтным rollback journal писатели блокируют читателей и друг друга.
        WAL даёт concurrent read+write; busy_timeout=5000 ретраит блокировки.
        """
        conn = sqlite3.connect(self.db_path, check_same_thread=False, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("PRAGMA synchronous=NORMAL")
            # FK в SQLite по умолчанию выключены, хотя в схеме объявлены. Без этого
            # смена создаётся с несуществующими location_id/role_id (orphan), а INNER JOIN
            # потом прячет её из сетки и занижает часы. Включаем на каждом подключении.
            conn.execute("PRAGMA foreign_keys=ON")
            yield conn
        finally:
            conn.close()

    def _backup_before_migration(self, conn, current_version: int):
        """Снять консистентный снапшот БД перед миграцией схемы.

        Используется SQLite backup API (а не копирование файла): при WAL-режиме
        простой copy главного файла без -wal даёт неконсистентный снимок.
        """
        if not os.path.exists(self.db_path):
            return
        backup_path = f"{self.db_path}.backup_v{current_version}"
        try:
            dst = sqlite3.connect(backup_path)
            try:
                conn.backup(dst)
            finally:
                dst.close()
            print(f"[ShiftsManager] Бэкап БД перед миграцией: {backup_path}")
        except Exception as e:
            print(f"[ShiftsManager WARNING] Не удалось создать бэкап БД: {e}")

    @staticmethod
    def _ensure_columns(cursor, table: str, columns: Dict[str, str]):
        """Additive-миграция: добавить недостающие колонки таблицы.

        columns: {имя: SQL-объявление типа}. Существующие колонки не трогаются —
        ALTER TABLE ADD COLUMN в SQLite не меняет имеющиеся данные.

        'duplicate column' глотается: под gunicorn 2 воркера мигрируют
        одновременно, и второй может проиграть гонку между проверкой и ALTER.
        """
        cursor.execute(f"PRAGMA table_info({table})")
        existing = {row[1] for row in cursor.fetchall()}
        for name, decl in columns.items():
            if name in existing:
                continue
            try:
                cursor.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
                print(f"[ShiftsManager] Миграция: ALTER TABLE {table} ADD COLUMN {name} {decl}")
            except sqlite3.OperationalError as e:
                if 'duplicate column' in str(e).lower():
                    print(f"[ShiftsManager] Колонка {table}.{name} уже добавлена другим воркером")
                else:
                    raise

    def _init_database(self):
        """Создать недостающие таблицы/колонки. Никогда не удаляет данные."""
        with self._lock:
            with self._get_connection() as conn:
                cursor = conn.cursor()

                # Проверяем версию схемы
                cursor.execute("PRAGMA user_version")
                current_version = cursor.fetchone()[0]

                if current_version < self.SCHEMA_VERSION:
                    self._backup_before_migration(conn, current_version)
                    print(f"[ShiftsManager] Миграция схемы v{current_version} -> v{self.SCHEMA_VERSION} (additive)")

                # Точки (бары). venue_key — мост к планам (data/daily_plans.json).
                cursor.execute('''
                    CREATE TABLE IF NOT EXISTS locations (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        name TEXT NOT NULL UNIQUE,
                        short_name TEXT NOT NULL,
                        venue_key TEXT
                    )
                ''')

                # Роли. rate_per_hour — ставка за час (v5): расчёт ЗП берёт часы из
                # графика (fact_minutes) и умножает на ставку роли смены.
                cursor.execute('''
                    CREATE TABLE IF NOT EXISTS roles (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        name TEXT NOT NULL UNIQUE,
                        short_name TEXT,
                        color TEXT,
                        sort_order INTEGER DEFAULT 0,
                        rate_per_hour REAL NOT NULL DEFAULT 300
                    )
                ''')

                # Смены — employee_name хранится напрямую (из iiko API).
                # start_time — ПЛАНОВОЕ время начала 'HH:MM'; NULL = стандартная смена.
                # fact_minutes — ФАКТ отработанных минут, вводится барменом руками
                # в конце смены (единственный источник факта часов: смена может
                # длиться дольше кассовой, по API это не вытащить).
                cursor.execute('''
                    CREATE TABLE IF NOT EXISTS shifts (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        date TEXT NOT NULL,
                        employee_name TEXT NOT NULL,
                        location_id INTEGER NOT NULL,
                        role_id INTEGER NOT NULL,
                        notes TEXT,
                        start_time TEXT,
                        fact_minutes INTEGER,
                        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                        updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                        FOREIGN KEY (location_id) REFERENCES locations(id),
                        FOREIGN KEY (role_id) REFERENCES roles(id)
                    )
                ''')

                # Пожелания выходных — employee_name напрямую
                cursor.execute('''
                    CREATE TABLE IF NOT EXISTS day_off_requests (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        employee_name TEXT NOT NULL,
                        date_from TEXT NOT NULL,
                        date_to TEXT NOT NULL,
                        reason TEXT,
                        created_at TEXT DEFAULT CURRENT_TIMESTAMP
                    )
                ''')

                # Выручка по дням
                cursor.execute('''
                    CREATE TABLE IF NOT EXISTS daily_revenue (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        date TEXT NOT NULL,
                        location_id INTEGER NOT NULL,
                        plan_revenue REAL DEFAULT 0,
                        fact_revenue REAL,
                        updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                        FOREIGN KEY (location_id) REFERENCES locations(id),
                        UNIQUE(date, location_id)
                    )
                ''')

                # Пожелания сотрудников (свободный текст)
                cursor.execute('''
                    CREATE TABLE IF NOT EXISTS wishes (
                        employee_name TEXT PRIMARY KEY,
                        text TEXT NOT NULL DEFAULT '',
                        updated_at TEXT DEFAULT CURRENT_TIMESTAMP
                    )
                ''')

                # Реестр сотрудников графика. iiko — поставщик кандидатов (upsert,
                # никогда не удаляет): сотрудник в отпуске >30 дней пропадает из
                # OLAP-выборки, но остаётся здесь. Ключ — имя как в iiko, чтобы
                # не мигрировать shifts.employee_name.
                cursor.execute('''
                    CREATE TABLE IF NOT EXISTS schedule_employees (
                        name TEXT PRIMARY KEY,
                        short_label TEXT,
                        active INTEGER NOT NULL DEFAULT 1,
                        sort_order INTEGER NOT NULL DEFAULT 0
                    )
                ''')

                # Журнал изменений графика (v4): append-only «кто что менял».
                # actor_name — снимок display_name автора (журнал читается, даже
                # если аккаунт потом переименуют/удалят). entity_date — дата, к
                # которой относится изменение (для фильтра истории по месяцу).
                # summary — готовая русская строка для показа. Журнал ничего не
                # удаляет и не редактирует — только добавляет записи.
                cursor.execute('''
                    CREATE TABLE IF NOT EXISTS schedule_audit (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        ts TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        actor_login TEXT,
                        actor_name TEXT,
                        action TEXT NOT NULL,
                        entity_date TEXT,
                        employee_name TEXT,
                        summary TEXT NOT NULL
                    )
                ''')

                # Additive-миграции для БД, созданных прошлыми версиями схемы
                self._ensure_columns(cursor, 'shifts', {
                    'start_time': 'TEXT',
                    'fact_minutes': 'INTEGER',
                })
                self._ensure_columns(cursor, 'locations', {
                    'venue_key': 'TEXT',
                })
                # v5: ставка за час по ролям. DEFAULT 300 = текущая единая ставка,
                # поэтому до правок владельцем оплата не меняется.
                self._ensure_columns(cursor, 'roles', {
                    'rate_per_hour': 'REAL NOT NULL DEFAULT 300',
                })
                # v6: стабильный ключ сотрудника из iiko (GUID). employee_name —
                # только показ/фоллбэк, обновляется на актуальное при синке.
                # day_off/wishes получают employee_id впрок (на будущее).
                self._ensure_columns(cursor, 'shifts', {'employee_id': 'TEXT'})
                self._ensure_columns(cursor, 'schedule_employees', {'iiko_id': 'TEXT'})
                self._ensure_columns(cursor, 'day_off_requests', {'employee_id': 'TEXT'})
                self._ensure_columns(cursor, 'wishes', {'employee_id': 'TEXT'})
                # v7: касса на смене (ручной ввод бармена, без iiko). Деньги в
                # копейках (INTEGER — точно). NULL = не заполнено, 0 = «не было».
                self._ensure_columns(cursor, 'shifts', {
                    'cash_expense_kop': 'INTEGER',
                    'cash_expense_note': 'TEXT',
                    'cash_collection_kop': 'INTEGER',
                    'cash_end_kop': 'INTEGER',
                })

                # v8: ручные корректировки ЗП. UI и API убраны 2026-07-31
                # (владелец ведёт эти строки в Excel) — таблица оставлена:
                # миграции additive-only, DROP запрещён.
                cursor.execute('''
                    CREATE TABLE IF NOT EXISTS salary_adjustments (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        month TEXT NOT NULL,
                        employee_name TEXT NOT NULL,
                        category TEXT NOT NULL,
                        amount REAL NOT NULL DEFAULT 0,
                        note TEXT,
                        updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                        UNIQUE(month, employee_name, category)
                    )
                ''')

                # v9: ручной штраф за кассовую смену — помеченный владельцем день
                # сотрудника исключается из премии «передача смены» (-500 ₽).
                # UNIQUE(date, employee_name): один штраф на день; note — причина
                # (неверная сумма, забыты траты) для журнала.
                cursor.execute('''
                    CREATE TABLE IF NOT EXISTS handover_cash_penalties (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        date TEXT NOT NULL,
                        employee_name TEXT NOT NULL,
                        note TEXT,
                        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                        UNIQUE(date, employee_name)
                    )
                ''')

                # v10: стабильный ключ сотрудника у штрафа. Без него штраф жил
                # только на имени-снимке, и переименование в iiko («Алексей
                # Стажер» -> «Алексей Марченко») теряло его молча: расчёт ищет
                # штрафы по текущему имени из iiko.
                self._ensure_columns(cursor, 'handover_cash_penalties',
                                     {'employee_id': 'TEXT'})
                # Бэкофилл id уже проставленным штрафам — по имени из реестра
                # (после синка имена реестра равны текущим именам iiko).
                # Однозначность: iiko_id в реестре уникален, имя ищется точным
                # совпадением, поэтому подставить чужой id нельзя.
                cursor.execute('''
                    UPDATE handover_cash_penalties SET employee_id = (
                        SELECT e.iiko_id FROM schedule_employees e
                         WHERE e.name = handover_cash_penalties.employee_name
                           AND e.iiko_id IS NOT NULL
                    )
                    WHERE employee_id IS NULL
                ''')

                # v11: приёмка бара на открытии смены («Как принял бар?»).
                # UNIQUE(shift_id) — одна приёмка на смену: вопрос задаётся один
                # раз, повторный ответ в тот же день ПЕРЕЗАПИСЫВАЕТ строку (правка
                # опечатки), а created_at остаётся первым — по расхождению
                # created_at/updated_at журнал показывает «изменено».
                # ON DELETE CASCADE: смена удалена — приёмка теряет смысл (журнал
                # строится JOIN'ом по сменам, осиротевшая строка была бы невидима).
                # Файл фото при этом остаётся на диске — см. docs/cleanliness.md.
                # status: 'clean' | 'issues' | 'bad' (core/bar_acceptance.py).
                # photo — только ИМЯ файла в каталоге фото, не путь: путь зависит
                # от окружения (/kultura против data/), а имя переносимо.
                cursor.execute('''
                    CREATE TABLE IF NOT EXISTS bar_acceptance (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        shift_id INTEGER NOT NULL UNIQUE
                            REFERENCES shifts(id) ON DELETE CASCADE,
                        date TEXT NOT NULL,
                        location_id INTEGER,
                        employee_id TEXT,
                        employee_name TEXT,
                        status TEXT NOT NULL,
                        note TEXT,
                        photo TEXT,
                        author_login TEXT,
                        author_name TEXT,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    )
                ''')

                # Индексы
                cursor.execute('CREATE INDEX IF NOT EXISTS idx_shifts_date ON shifts(date)')
                cursor.execute('CREATE INDEX IF NOT EXISTS idx_shifts_employee ON shifts(employee_name)')
                cursor.execute('CREATE INDEX IF NOT EXISTS idx_shifts_emp_id ON shifts(employee_id)')
                cursor.execute('CREATE UNIQUE INDEX IF NOT EXISTS idx_emp_iiko_id '
                               'ON schedule_employees(iiko_id) WHERE iiko_id IS NOT NULL')
                cursor.execute('CREATE INDEX IF NOT EXISTS idx_shifts_location ON shifts(location_id)')
                cursor.execute('CREATE INDEX IF NOT EXISTS idx_dayoff_employee ON day_off_requests(employee_name)')
                cursor.execute('CREATE INDEX IF NOT EXISTS idx_dayoff_dates ON day_off_requests(date_from, date_to)')
                cursor.execute('CREATE INDEX IF NOT EXISTS idx_revenue_date ON daily_revenue(date)')
                cursor.execute('CREATE INDEX IF NOT EXISTS idx_audit_entity_date ON schedule_audit(entity_date)')
                cursor.execute('CREATE INDEX IF NOT EXISTS idx_audit_id ON schedule_audit(id)')
                cursor.execute('CREATE INDEX IF NOT EXISTS idx_salary_adj_month ON salary_adjustments(month)')
                cursor.execute('CREATE INDEX IF NOT EXISTS idx_handover_pen_date ON handover_cash_penalties(date)')
                cursor.execute('CREATE INDEX IF NOT EXISTS idx_bar_acc_date ON bar_acceptance(date)')

                cursor.execute(f"PRAGMA user_version = {self.SCHEMA_VERSION}")
                conn.commit()

                # Seed-данные
                self._seed_data(cursor, conn)

    def _seed_data(self, cursor, conn):
        """Начальные данные: точки и роли."""
        cursor.execute('SELECT COUNT(*) FROM locations')
        if cursor.fetchone()[0] == 0:
            # Сокращения — канонические, как у владельца: Варш, Крем, ВО, Лиг (short_staff)
            short = {b['name']: b['short_staff'] for b in SITE_BARS}
            locations = [(name, short[name]) for name in _SEED_LOCATION_NAMES]
            cursor.executemany(
                'INSERT INTO locations (name, short_name) VALUES (?, ?)',
                locations
            )
            print(f"[ShiftsManager] Добавлено {len(locations)} точек")

        # Проставить venue_key существующим точкам (идемпотентно)
        for name, venue_key in LOCATION_VENUE_KEYS.items():
            cursor.execute(
                "UPDATE locations SET venue_key = ? WHERE name = ? "
                "AND (venue_key IS NULL OR venue_key = '')",
                (venue_key, name)
            )

        self._ensure_bar_locations(cursor)

        # Починить устаревшие сокращения в существующих БД (только известные
        # старые значения — пользовательские правки не трогаются)
        for name, old_short, new_short in (
            ('Варшавская', 'Вар', 'Варш'),
            ('Кременчугская', 'Кр', 'Крем'),
        ):
            cursor.execute(
                "UPDATE locations SET short_name = ? WHERE name = ? AND short_name = ?",
                (new_short, name, old_short)
            )

        cursor.execute('SELECT COUNT(*) FROM roles')
        if cursor.fetchone()[0] == 0:
            roles = [
                ('бармен', 'Б', '#4CAF50', 1),
                ('второй бармен', '2Б', '#2196F3', 2),
            ]
            cursor.executemany(
                'INSERT INTO roles (name, short_name, color, sort_order) VALUES (?, ?, ?, ?)',
                roles
            )
            print(f"[ShiftsManager] Добавлено {len(roles)} ролей")

        # Роль «стажёр» убрана (владелец: только бармен и второй бармен).
        # Удаляем ТОЛЬКО если на неё не ссылается ни одна смена — иначе смены
        # осиротели бы (role_id FK). Идемпотентно, как прочие seed-фиксы выше.
        cursor.execute('''
            DELETE FROM roles
            WHERE name = 'стажёр'
              AND id NOT IN (SELECT DISTINCT role_id FROM shifts)
        ''')

        conn.commit()

    @staticmethod
    def _ensure_bar_locations(cursor):
        """Точка графика для каждого бара таблицы core/venues_config.SITE_BARS (идемпотентно).

        Зачем: точки создаются при первом запуске на пустой базе, и новый бар сети (2026-12
        «Марата») в рабочей базе сам не появлялся бы — ни в графике, ни в кассе, ни в
        «Чистоте». Бар считается заведённым, если есть точка с его venue_key или с его
        именем; иначе добавляется точка (имя бара, short_staff, ключ) в конец списка.
        """
        for bar in SITE_BARS:
            cursor.execute('SELECT 1 FROM locations WHERE venue_key = ? OR name = ? LIMIT 1',
                           (bar['key'], bar['name']))
            if cursor.fetchone():
                continue
            cursor.execute('INSERT INTO locations (name, short_name, venue_key) VALUES (?, ?, ?)',
                           (bar['name'], bar['short_staff'], bar['key']))
            print(f"[ShiftsManager] Добавлена точка {bar['name']} ({bar['key']})")

    # ==================== LOCATIONS ====================

    def get_locations(self) -> List[Dict]:
        """Получить список точек."""
        with self._lock:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute('SELECT * FROM locations ORDER BY id')
                return [dict(row) for row in cursor.fetchall()]

    # ==================== ROLES ====================

    def get_roles(self) -> List[Dict]:
        """Получить список ролей (включая rate_per_hour — ставку за час)."""
        with self._lock:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute('SELECT * FROM roles ORDER BY sort_order')
                return [dict(row) for row in cursor.fetchall()]

    def set_role_rate(self, role_id: int, rate_per_hour: float) -> bool:
        """Установить ставку за час для роли (используется в расчёте ЗП)."""
        rate = max(0.0, float(rate_per_hour))
        with self._lock:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute('UPDATE roles SET rate_per_hour = ? WHERE id = ?',
                               (rate, role_id))
                conn.commit()
                return cursor.rowcount > 0

    # ==================== SHIFTS ====================

    def get_shifts_for_month(self, year: int, month: int) -> List[Dict]:
        """Получить все смены за месяц."""
        first_day = date(year, month, 1)
        if month == 12:
            last_day = date(year + 1, 1, 1) - timedelta(days=1)
        else:
            last_day = date(year, month + 1, 1) - timedelta(days=1)

        with self._lock:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute('''
                    SELECT
                        s.id, s.date, s.employee_name, s.employee_id, s.notes,
                        s.start_time, s.fact_minutes,
                        s.cash_expense_kop, s.cash_expense_note,
                        s.cash_collection_kop, s.cash_end_kop,
                        l.id as location_id, l.name as location_name, l.short_name as location_short,
                        r.id as role_id, r.name as role_name, r.short_name as role_short, r.color as role_color
                    FROM shifts s
                    JOIN locations l ON s.location_id = l.id
                    JOIN roles r ON s.role_id = r.id
                    WHERE s.date >= ? AND s.date <= ?
                    ORDER BY s.date, l.id, r.sort_order
                ''', (first_day.isoformat(), last_day.isoformat()))
                return [dict(row) for row in cursor.fetchall()]

    def get_shifts_for_period(self, date_from: str, date_to: str) -> List[Dict]:
        """Смены за диапазон дат включительно — тот же набор полей, что у
        get_shifts_for_month, плюс start_time (нужен, чтобы отличить дневную
        смену от вечерней).

        Период на странице ЗП — свободный диапазон, а не календарный месяц,
        поэтому обход по месяцам тут не годится. Используется кассовым регистром
        (`core/cash_register.py`).
        """
        with self._lock:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute('''
                    SELECT
                        s.id, s.date, s.employee_name, s.employee_id, s.notes,
                        s.start_time, s.fact_minutes,
                        s.cash_expense_kop, s.cash_expense_note,
                        s.cash_collection_kop, s.cash_end_kop,
                        l.id as location_id, l.name as location_name, l.short_name as location_short,
                        r.id as role_id, r.name as role_name, r.short_name as role_short,
                        r.sort_order as role_sort
                    FROM shifts s
                    JOIN locations l ON s.location_id = l.id
                    JOIN roles r ON s.role_id = r.id
                    WHERE s.date >= ? AND s.date <= ?
                    ORDER BY s.date, l.id, r.sort_order
                ''', (date_from, date_to))
                return [dict(row) for row in cursor.fetchall()]

    def get_shifts_for_employee(self, employee_id: str,
                                date_from: str, date_to: str) -> List[Dict]:
        """Смены одного сотрудника (по стабильному employee_id) за диапазон дат
        включительно — для экспорта личного графика в календарь (.ics,
        core/calendar_ics.py). Пустой employee_id -> []."""
        if not employee_id:
            return []
        with self._lock:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute('''
                    SELECT
                        s.id, s.date, s.employee_name, s.employee_id,
                        s.start_time, s.fact_minutes,
                        l.id as location_id, l.name as location_name, l.short_name as location_short,
                        l.venue_key as venue_key,
                        r.id as role_id, r.name as role_name
                    FROM shifts s
                    JOIN locations l ON s.location_id = l.id
                    JOIN roles r ON s.role_id = r.id
                    WHERE s.employee_id = ? AND s.date >= ? AND s.date <= ?
                    ORDER BY s.date, s.start_time
                ''', (employee_id, date_from, date_to))
                return [dict(row) for row in cursor.fetchall()]

    def get_shift(self, shift_id: int) -> Optional[Dict]:
        """Одна смена с именами точки и роли (для журнала: читаемое описание
        изменения и снимок состояния перед удалением)."""
        with self._lock:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute('''
                    SELECT
                        s.id, s.date, s.employee_name, s.employee_id, s.notes,
                        s.start_time, s.fact_minutes,
                        s.cash_expense_kop, s.cash_expense_note,
                        s.cash_collection_kop, s.cash_end_kop,
                        l.id as location_id, l.name as location_name, l.short_name as location_short,
                        r.id as role_id, r.name as role_name, r.short_name as role_short
                    FROM shifts s
                    JOIN locations l ON s.location_id = l.id
                    JOIN roles r ON s.role_id = r.id
                    WHERE s.id = ?
                ''', (shift_id,))
                row = cursor.fetchone()
                return dict(row) if row else None

    def get_hours_by_role_for_period(self, date_from: str, date_to: str,
                                     today: str = None) -> List[Dict]:
        """Часы по ролям и оплата для каждого сотрудника за период (для расчёта ЗП).

        Источник часов — fact_minutes из графика: это единственный верный источник
        часов оплаты (iiko-часы для оплаты больше не используются). Смены без факта
        (fact_minutes NULL) часов не дают; ПРОШЕДШИЕ из них (date < today) попадают
        в shifts_without_fact — предупреждение «пробел в часах» на странице ЗП.
        Будущие смены и смена сегодня не считаются пробелом: факт вносится после
        смены, иначе в начале месяца весь график светился бы как «без часов».
        Оплата роли = часы × roles.rate_per_hour.
        `shifts_planned` — ВСЕ смены периода, включая будущие: по ним кабинет
        считает цель KPI на месяц целиком («в графике 12 смен — цель 6 шт»),
        иначе цель ползла бы вверх с каждой отработанной сменой.
        Даты включительно (date >= from AND date <= to). today — ISO-дата «сегодня»
        (по умолчанию — рабочие сутки бара, msk_time.business_today: ночная смена до
        06:00 МСК ещё идёт и пробелом в часах не считается; наивный date.today() в
        UTC-контейнере отставал на день; параметр — для детерминированных тестов).
        """
        if today is None:
            today = msk_time.business_today().isoformat()
        with self._lock:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                # Идентичность сотрудника — стабильный employee_id (v6), имя только
                # для показа. Фоллбэк на имя, пока у смены нет id (до бэкофилла).
                # day_shifts — состоявшиеся ПОЛНОЦЕННЫЕ ДНЕВНЫЕ смены (такси
                # 700 ₽/смена на странице ЗП). Определение «вечер» зеркалит
                # S.isEvening из static/js/schedule/screens.js — единый язык
                # страниц графика: роль «второй …» ИЛИ start_time >= '18:00';
                # дневная = всё остальное. «Состоявшиеся» = есть факт часов или
                # дата уже прошла (как в сумме shifts_with_fact + without_fact).
                cursor.execute('''
                    SELECT COALESCE(s.employee_id, s.employee_name) AS emp_key,
                           MIN(s.employee_name) AS employee_name,
                           MAX(s.employee_id) AS employee_id,
                           r.id AS role_id, r.name AS role_name, r.short_name AS role_short,
                           COALESCE(r.rate_per_hour, 0) AS rate_per_hour,
                           r.sort_order AS sort_order,
                           COALESCE(SUM(s.fact_minutes), 0) AS minutes,
                           SUM(CASE WHEN s.fact_minutes IS NOT NULL THEN 1 ELSE 0 END) AS shifts_with_fact,
                           SUM(CASE WHEN s.fact_minutes IS NULL AND s.date < ? THEN 1 ELSE 0 END) AS shifts_without_fact,
                           COUNT(*) AS shifts_planned,
                           SUM(CASE WHEN r.name NOT LIKE 'второй%'
                                     AND (s.start_time IS NULL OR s.start_time < '18:00')
                                     AND (s.fact_minutes IS NOT NULL OR s.date < ?)
                                    THEN 1 ELSE 0 END) AS day_shifts
                    FROM shifts s
                    JOIN roles r ON s.role_id = r.id
                    WHERE s.date >= ? AND s.date <= ?
                    GROUP BY emp_key, r.id
                    ORDER BY employee_name, r.sort_order
                ''', (today, today, date_from, date_to))
                rows = [dict(row) for row in cursor.fetchall()]

        by_emp = {}
        for row in rows:
            emp = by_emp.setdefault(row['emp_key'], {
                'employee_name': row['employee_name'],
                # Стабильный ключ iiko (v6): по нему страница ЗП сводит часы с
                # премиями. Имя — снимок и после переименования в iiko не
                # совпадёт с именем расчёта. None у смен до бэкофилла id.
                'employee_id': row['employee_id'],
                'roles': [], 'total_minutes': 0, 'total_pay': 0.0,
                'shifts_with_fact': 0, 'shifts_without_fact': 0,
                'day_shifts': 0, 'shifts_planned': 0,
            })
            minutes = row['minutes'] or 0
            rate = row['rate_per_hour'] or 0
            pay = minutes / 60.0 * rate
            emp['roles'].append({
                'role_id': row['role_id'], 'role_name': row['role_name'],
                'role_short': row['role_short'], 'rate_per_hour': rate,
                'minutes': minutes, 'hours': round(minutes / 60.0, 2),
                'pay': round(pay, 2),
            })
            emp['total_minutes'] += minutes
            emp['total_pay'] += pay
            emp['shifts_with_fact'] += row['shifts_with_fact']
            emp['shifts_without_fact'] += row['shifts_without_fact']
            emp['day_shifts'] += row['day_shifts']
            emp['shifts_planned'] += row['shifts_planned']

        result = []
        for emp in by_emp.values():
            emp['total_hours'] = round(emp['total_minutes'] / 60.0, 2)
            emp['total_pay'] = round(emp['total_pay'], 2)
            result.append(emp)
        result.sort(key=lambda e: -e['total_pay'])
        return result

    def create_shift(self, date_str: str, employee_name: str, location_id: int,
                     role_id: int, notes: str = None, start_time: str = None,
                     employee_id: str = None) -> int:
        """Создать смену. start_time 'HH:MM' — плановое начало (NULL = стандарт).
        employee_id — стабильный id сотрудника из iiko (v6); employee_name пишется
        как снимок для показа/фоллбэка."""
        with self._lock:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute('''
                    INSERT INTO shifts (date, employee_name, location_id, role_id, notes, start_time, employee_id)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                ''', (date_str, employee_name, location_id, role_id, notes, start_time, employee_id))
                conn.commit()
                return cursor.lastrowid

    def set_shift_fact(self, shift_id: int, fact_minutes: Optional[int]) -> bool:
        """Записать факт отработанных минут (None = очистить).

        Вводится барменом руками в конце смены — единственный источник факта часов.
        """
        with self._lock:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    'UPDATE shifts SET fact_minutes = ?, updated_at = ? WHERE id = ?',
                    (fact_minutes, datetime.now().isoformat(), shift_id)
                )
                conn.commit()
                return cursor.rowcount > 0

    def set_shift_cash(self, shift_id: int, expense_kop: Optional[int],
                       collection_kop: Optional[int], cash_end_kop: Optional[int],
                       expense_note: Optional[str] = None) -> bool:
        """Записать кассу смены (ручной ввод бармена в конце смены, без iiko).

        Деньги — в КОПЕЙКАХ (INTEGER, точно). Смысл значений:
          None  — поле не заполнено (касса за смену не сдана);
          0     — «трат/инкассации не было»;
          >0    — сумма.
        Все None + пустая заметка = очистить кассу смены. expense_note — на что
        потрачено (свободный текст, в журнал не пишется). Пишется атомарно одним
        UPDATE, как set_shift_fact; касса и часы независимы (очистка одного не
        трогает другое). Заполняет, как правило, дневная смена — см.
        docs/schedule.md, «Кассовая дисциплина».
        """
        note = (expense_note or '').strip() or None
        with self._lock:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    'UPDATE shifts SET cash_expense_kop = ?, cash_expense_note = ?, '
                    'cash_collection_kop = ?, cash_end_kop = ?, updated_at = ? '
                    'WHERE id = ?',
                    (expense_kop, note, collection_kop, cash_end_kop,
                     datetime.now().isoformat(), shift_id)
                )
                conn.commit()
                return cursor.rowcount > 0

    def get_latest_cash_by_location(self) -> Dict:
        """Последняя сданная касса (cash_end_kop) по каждой точке — самая свежая
        смена с непустым `cash_end`. Для отчёта «возможная инкассация» (сколько
        наличных сейчас в сейфе каждого бара, из ручного пересчёта бармена, без iiko).

        Возвращает `{location_id: {location_id, location_name, short_name,
        cash_end_kop, date}}`. Точки без единой сданной кассы в результат НЕ
        попадают (у бота -> «нет данных»). При нескольких сменах самого свежего дня
        берётся последняя по `id` (последняя внесённая) — детерминированно.
        """
        with self._lock:
            with self._get_connection() as conn:
                cur = conn.cursor()
                cur.execute('''
                    SELECT location_id, location_name, short_name, cash_end_kop, date
                    FROM (
                        SELECT s.location_id,
                               l.name AS location_name, l.short_name AS short_name,
                               s.cash_end_kop, s.date,
                               ROW_NUMBER() OVER (
                                   PARTITION BY s.location_id
                                   ORDER BY s.date DESC, s.id DESC) AS rn
                        FROM shifts s
                        JOIN locations l ON s.location_id = l.id
                        WHERE s.cash_end_kop IS NOT NULL
                    ) WHERE rn = 1
                ''')
                return {row['location_id']: dict(row) for row in cur.fetchall()}

    # ==================== BAR ACCEPTANCE (v11) ====================
    # Приёмка бара на открытии смены: «Как принял бар?» -> чисто / замечания /
    # плохо. Правила (кто отвечает, что обязательно, когда можно) живут в
    # core/bar_acceptance.py; здесь только хранение.

    def get_bar_acceptance(self, shift_id: int) -> Optional[Dict]:
        """Приёмка одной смены или None, если на неё не отвечали."""
        with self._lock:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute('SELECT * FROM bar_acceptance WHERE shift_id = ?',
                               (shift_id,))
                row = cursor.fetchone()
                return dict(row) if row else None

    def get_bar_acceptances_for_period(self, date_from: str, date_to: str) -> List[Dict]:
        """Приёмки за диапазон дат включительно (журнал «Чистота» за месяц)."""
        with self._lock:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    'SELECT * FROM bar_acceptance WHERE date >= ? AND date <= ? '
                    'ORDER BY date, id', (date_from, date_to))
                return [dict(row) for row in cursor.fetchall()]

    def set_bar_acceptance(self, shift_id: int, *, date: str, location_id,
                           employee_id, employee_name, status: str,
                           note: Optional[str], photo: Optional[str],
                           author_login: Optional[str],
                           author_name: Optional[str]) -> Dict:
        """Записать приёмку смены (создать или перезаписать). Возвращает строку.

        `created_at` при перезаписи СОХРАНЯЕТСЯ (берётся из существующей строки),
        меняется только `updated_at`: по их расхождению журнал показывает
        «изменено», а первый ответ остаётся датированным своим временем.

        Возвращает и прежнее имя файла фото под ключом `prev_photo` — вызывающий
        удаляет осиротевший файл сам (модуль хранения фото ничего не знает о БД).

        Время — МОСКОВСКОЕ (`core.msk_time`), в отличие от `updated_at` смены:
        эта отметка ПОКАЗЫВАЕТСЯ («принял в 09:12»), а в прод-образе нет
        системного tzdata, и наивный `datetime.now()` там отдаёт UTC — приёмка
        в 09:12 читалась бы как 06:12. См. docs/lessons.md.
        """
        now = msk_time.now().isoformat()
        with self._lock:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute('SELECT created_at, photo FROM bar_acceptance '
                               'WHERE shift_id = ?', (shift_id,))
                prev = cursor.fetchone()
                created_at = prev['created_at'] if prev else now
                prev_photo = prev['photo'] if prev else None
                cursor.execute('''
                    INSERT INTO bar_acceptance
                        (shift_id, date, location_id, employee_id, employee_name,
                         status, note, photo, author_login, author_name,
                         created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(shift_id) DO UPDATE SET
                        date = excluded.date,
                        location_id = excluded.location_id,
                        employee_id = excluded.employee_id,
                        employee_name = excluded.employee_name,
                        status = excluded.status,
                        note = excluded.note,
                        photo = excluded.photo,
                        author_login = excluded.author_login,
                        author_name = excluded.author_name,
                        updated_at = excluded.updated_at
                ''', (shift_id, date, location_id, employee_id, employee_name,
                      status, note, photo, author_login, author_name,
                      created_at, now))
                conn.commit()
                cursor.execute('SELECT * FROM bar_acceptance WHERE shift_id = ?',
                               (shift_id,))
                row = dict(cursor.fetchone())
        row['prev_photo'] = prev_photo
        return row

    def update_shift(self, shift_id: int, **kwargs) -> bool:
        """Обновить смену. Факт часов сюда НЕ входит — он меняется только через
        set_shift_fact (роут /fact с проверкой 0..1440), чтобы битые минуты не
        попадали в расчёт ЗП в обход валидации."""
        allowed = {'date', 'employee_name', 'location_id', 'role_id', 'notes',
                   'start_time'}
        updates = {k: v for k, v in kwargs.items() if k in allowed}
        if not updates:
            return False

        updates['updated_at'] = datetime.now().isoformat()
        set_clause = ', '.join(f'{k} = ?' for k in updates.keys())
        values = list(updates.values()) + [shift_id]

        with self._lock:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute(f'UPDATE shifts SET {set_clause} WHERE id = ?', values)
                conn.commit()
                return cursor.rowcount > 0

    def delete_shift(self, shift_id: int) -> bool:
        """Удалить смену."""
        with self._lock:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute('DELETE FROM shifts WHERE id = ?', (shift_id,))
                conn.commit()
                return cursor.rowcount > 0

    def find_slot_clash(self, date_str: str, employee_id: Optional[str],
                        employee_name: str, role_id: int, start_time: Optional[str],
                        exclude_id: Optional[int] = None) -> Optional[Dict]:
        """Смена того же человека в тот же день и в том же слоте (день/вечер).

        Один человек не стоит в один слот на двух точках, а две одинаковые смены —
        дубль. Сетка /schedule до 2026-12-16 рисовала одну смену на клетку, и вторая
        пропадала из вида, а «Покрытие точек» считало её закрытой дырой. Роуты
        создания и правки смены отвечают на такой случай 409. День и вечер в один
        день — допустимы (кисть «Вечер» добавляет вторую смену к дневной).

        Человек — по employee_id; у старых смен без id — по имени. Слот — правило
        core.cash_register.is_evening (зеркало S.isEvening страниц графика).
        exclude_id — сама редактируемая смена. Возвращает смену-конфликт
        (get_shift) или None.
        """
        from core.cash_register import is_evening
        with self._lock:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                row = cursor.execute('SELECT name FROM roles WHERE id = ?', (role_id,)).fetchone()
                if row is None:
                    return None   # роли нет — ответит проверка FK при записи
                evening = is_evening(row['name'], start_time)
                if employee_id:
                    who, params = ('(s.employee_id = ? OR (s.employee_id IS NULL '
                                   'AND s.employee_name = ?))'), [employee_id, employee_name]
                else:
                    who, params = 's.employee_name = ?', [employee_name]
                cursor.execute(f'''
                    SELECT s.id, s.start_time, r.name AS role_name
                    FROM shifts s JOIN roles r ON s.role_id = r.id
                    WHERE s.date = ? AND {who} AND s.id <> ?
                    ORDER BY s.id
                ''', [date_str] + params + [exclude_id if exclude_id is not None else -1])
                same = [r['id'] for r in cursor.fetchall()
                        if is_evening(r['role_name'], r['start_time']) == evening]
        return self.get_shift(same[0]) if same else None

    def count_upcoming_shifts(self, employee_id: str, from_date: str) -> Dict:
        """Смены сотрудника с from_date включительно: {'count', 'next_date'}.

        Для ответа на «Активен: нет» в реестре: снятый с графика остаётся в сетке
        в тех месяцах, где у него есть смены, — страница называет, сколько их
        впереди и с какого дня, чтобы владелец снял или передал их.
        """
        with self._lock:
            with self._get_connection() as conn:
                row = conn.execute(
                    'SELECT COUNT(*) AS c, MIN(date) AS d FROM shifts '
                    'WHERE employee_id = ? AND date >= ?', (employee_id, from_date)).fetchone()
        return {'count': row['c'] or 0, 'next_date': row['d']}

    # ==================== DAY OFF REQUESTS ====================

    def get_day_off_requests(self, employee_name: str = None,
                              date_from: str = None, date_to: str = None) -> List[Dict]:
        """Получить пожелания выходных с фильтрацией."""
        with self._lock:
            with self._get_connection() as conn:
                cursor = conn.cursor()

                query = 'SELECT * FROM day_off_requests WHERE 1=1'
                params = []

                if employee_name:
                    query += ' AND employee_name = ?'
                    params.append(employee_name)

                if date_from:
                    query += ' AND date_to >= ?'
                    params.append(date_from)

                if date_to:
                    query += ' AND date_from <= ?'
                    params.append(date_to)

                query += ' ORDER BY date_from'
                cursor.execute(query, params)
                return [dict(row) for row in cursor.fetchall()]

    def get_day_off_request(self, request_id: int) -> Optional[Dict]:
        """Одна заявка на выходной по id (для журнала перед удалением)."""
        with self._lock:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute('SELECT * FROM day_off_requests WHERE id = ?', (request_id,))
                row = cursor.fetchone()
                return dict(row) if row else None

    @staticmethod
    def _employee_id_for_name(cursor, name: str) -> Optional[str]:
        """Стабильный iiko_id по текущему имени: реестр графика, иначе смены с этим
        именем. None — человек не привязан (запись останется только по имени)."""
        row = cursor.execute(
            'SELECT iiko_id FROM schedule_employees WHERE name = ? AND iiko_id IS NOT NULL',
            (name,)).fetchone()
        if row is None:
            row = cursor.execute(
                'SELECT employee_id AS iiko_id FROM shifts '
                'WHERE employee_name = ? AND employee_id IS NOT NULL LIMIT 1', (name,)).fetchone()
        return row['iiko_id'] if row else None

    def create_day_off_request(self, employee_name: str, date_from: str,
                                date_to: str, reason: str = None) -> int:
        """Создать пожелание выходного.

        employee_id проставляется по реестру (с 2026-12-16): по нему sync_employees
        переносит на заявку новое имя после переименования в iiko. Раньше заявка
        жила только по имени и после переименования отваливалась от человека —
        серый выходной и красный конфликт в сетке пропадали.
        """
        with self._lock:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute('''
                    INSERT INTO day_off_requests (employee_name, date_from, date_to, reason,
                                                  employee_id)
                    VALUES (?, ?, ?, ?, ?)
                ''', (employee_name, date_from, date_to, reason,
                      self._employee_id_for_name(cursor, employee_name)))
                conn.commit()
                return cursor.lastrowid

    def delete_day_off_request(self, request_id: int) -> bool:
        """Удалить пожелание выходного."""
        with self._lock:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute('DELETE FROM day_off_requests WHERE id = ?', (request_id,))
                conn.commit()
                return cursor.rowcount > 0

    # ==================== REVENUE ====================

    def get_revenue_for_day(self, date_str: str) -> List[Dict]:
        """Получить выручку по всем точкам за день."""
        with self._lock:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute('''
                    SELECT
                        l.id as location_id, l.name as location_name, l.short_name,
                        COALESCE(r.plan_revenue, 0) as plan_revenue,
                        r.fact_revenue
                    FROM locations l
                    LEFT JOIN daily_revenue r ON l.id = r.location_id AND r.date = ?
                    ORDER BY l.id
                ''', (date_str,))
                return [dict(row) for row in cursor.fetchall()]

    def get_revenue_for_month(self, year: int, month: int) -> List[Dict]:
        """Все записи план/факт выручки за месяц (для сводки и фоллбэка планов)."""
        first_day = date(year, month, 1)
        if month == 12:
            last_day = date(year + 1, 1, 1) - timedelta(days=1)
        else:
            last_day = date(year, month + 1, 1) - timedelta(days=1)

        with self._lock:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute('''
                    SELECT date, location_id, plan_revenue, fact_revenue
                    FROM daily_revenue
                    WHERE date >= ? AND date <= ?
                    ORDER BY date, location_id
                ''', (first_day.isoformat(), last_day.isoformat()))
                return [dict(row) for row in cursor.fetchall()]

    def update_revenue(self, date_str: str, location_id: int,
                       plan_revenue: float = None, fact_revenue: float = None) -> bool:
        """Обновить или создать запись о выручке (атомарный UPSERT).

        Read-modify-write (SELECT, затем UPDATE/INSERT) под per-process Lock не защищал
        от гонки между 2 воркерами gunicorn: оба видели «строки нет» и шли в INSERT ->
        UNIQUE(date, location_id) -> IntegrityError у второго -> 500, а sync-month рвался
        на середине месяца. Единый INSERT ... ON CONFLICT делает это одной атомарной
        операцией и идемпотентно. None-аргумент сохраняет прежнее значение (COALESCE);
        у новой строки plan по умолчанию 0, fact = NULL — как раньше.
        """
        now = datetime.now().isoformat()
        with self._lock:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute('''
                    INSERT INTO daily_revenue (date, location_id, plan_revenue, fact_revenue, updated_at)
                    VALUES (?, ?, COALESCE(?, 0), ?, ?)
                    ON CONFLICT(date, location_id) DO UPDATE SET
                        plan_revenue = COALESCE(?, plan_revenue),
                        fact_revenue = COALESCE(?, fact_revenue),
                        updated_at = ?
                ''', (date_str, location_id, plan_revenue, fact_revenue, now,
                      plan_revenue, fact_revenue, now))
                conn.commit()
                return True

    def sync_revenue_from_iiko(self, date_str: str, revenue_by_location: Dict[str, float]) -> int:
        """Синхронизировать фактическую выручку из iiko."""
        updated = 0
        locations = {loc['name']: loc['id'] for loc in self.get_locations()}

        for location_name, fact_revenue in revenue_by_location.items():
            location_id = locations.get(location_name)
            if location_id:
                self.update_revenue(date_str, location_id, fact_revenue=fact_revenue)
                updated += 1

        return updated

    # ==================== WISHES ====================

    def get_wishes(self) -> List[Dict]:
        """Получить все пожелания."""
        with self._lock:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute('SELECT employee_name, text FROM wishes ORDER BY employee_name')
                return [dict(row) for row in cursor.fetchall()]

    def save_wish(self, employee_name: str, text: str) -> bool:
        """Сохранить или обновить пожелание сотрудника.

        employee_id — по реестру, как у заявок на выходной: по нему sync_employees
        переносит новое имя из iiko (с 2026-12-16). Уже проставленный id не стирается.
        """
        with self._lock:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute('''
                    INSERT INTO wishes (employee_name, text, updated_at, employee_id)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(employee_name) DO UPDATE SET
                        text = excluded.text,
                        updated_at = excluded.updated_at,
                        employee_id = COALESCE(wishes.employee_id, excluded.employee_id)
                ''', (employee_name, text, datetime.now().isoformat(),
                      self._employee_id_for_name(cursor, employee_name)))
                conn.commit()
                return True

    # ==================== SCHEDULE EMPLOYEES ====================

    @staticmethod
    def _norm_name(n: str) -> str:
        """Нормализация имени для сопоставления независимо от порядка слов
        («Васильев Никита» == «Никита Васильев»)."""
        return ' '.join(sorted((n or '').strip().lower().split()))

    def get_schedule_employees(self, include_inactive: bool = False) -> List[Dict]:
        """Реестр сотрудников графика + люди из смен, которых нет в реестре.

        Идентичность — стабильный iiko_id (поле `id`). Имя — для показа.
        Записи из shifts (по id или, если id ещё нет, по имени) добавляются
        виртуально, чтобы история смен никогда не осталась без сотрудника в списке.
        """
        with self._lock:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute('''
                    SELECT iiko_id AS id, name, short_label, active, sort_order, 1 AS in_registry
                    FROM schedule_employees
                    UNION
                    SELECT DISTINCT s.employee_id AS id, s.employee_name AS name,
                           NULL, 1, 999, 0
                    FROM shifts s
                    WHERE NOT EXISTS (
                        SELECT 1 FROM schedule_employees e
                        WHERE (e.iiko_id IS NOT NULL AND e.iiko_id = s.employee_id)
                           OR e.name = s.employee_name
                    )
                    ORDER BY sort_order, name
                ''')
                rows = [dict(row) for row in cursor.fetchall()]
        if not include_inactive:
            rows = [r for r in rows if r['active']]
        return rows

    def sync_employees(self, pairs, overrides=None) -> Dict:
        """Синхронизация реестра графика с iiko по СТАБИЛЬНОМУ id (v6).

        pairs: список (iiko_id, name) — текущий справочник iiko.
        overrides: {старое_имя_в_сменах: iiko_id_или_текущее_имя} — ручная привязка
            для редких случаев, где имя изменилось так, что авто-сопоставление по
            строке невозможно (напр. «Артемий»→«Артем»). Разовая чистка наследия.

        В одной транзакции (идемпотентно):
          1) upsert реестра по iiko_id (имя обновляется на текущее; legacy-строка с
             тем же именем «усыновляется» — получает id, сохраняя метку/порядок);
          2) распространение переименований: shifts.employee_name по employee_id;
             с 2026-12-16 — и на заявки на выходной и пожелания (строкам без id
             id даётся по реестру до переименования или по имени);
          3) бэкофилл shifts.employee_id у смен без него (override → точное имя →
             однозначная перестановка слов); имя смены при этом канонизируется;
          4) удаление осиротевших legacy-строк реестра (без id и без смен по имени).
        Возвращает отчёт с числами и списком несопоставленных имён.
        """
        overrides = overrides or {}
        pairs = [(str(i).strip(), (n or '').strip())
                 for i, n in pairs if i and (n or '').strip()]
        id_to_name, name_to_id, norm_to_ids = {}, {}, {}
        for i, n in pairs:
            id_to_name[i] = n
            name_to_id.setdefault(n, i)
            norm_to_ids.setdefault(self._norm_name(n), set()).add(i)

        def resolve(name):
            ov = overrides.get(name)
            if ov:
                if ov in id_to_name:
                    return ov
                if ov in name_to_id:
                    return name_to_id[ov]
            if name in name_to_id:
                return name_to_id[name]
            ids = norm_to_ids.get(self._norm_name(name))
            if ids and len(ids) == 1:
                return next(iter(ids))
            return None

        added = updated = refreshed = backfilled = removed = other_refreshed = 0
        unmatched = []
        with self._lock:
            with self._get_connection() as conn:
                cur = conn.cursor()
                # 1) распространить переименования на смены, уже привязанные по id
                for i, n in pairs:
                    cur.execute(
                        'UPDATE shifts SET employee_name = ? '
                        'WHERE employee_id = ? AND employee_name <> ?', (n, i, n))
                    refreshed += cur.rowcount
                    # то же для снимка имени у штрафов кассы (v10): расчёт ищет
                    # их по id, но в журнале и на странице видно имя
                    cur.execute(
                        'UPDATE handover_cash_penalties SET employee_name = ? '
                        'WHERE employee_id = ? AND employee_name <> ?', (n, i, n))
                # 1б) то же для заявок на выходной и пожеланий (2026-12-16). Страница
                #     ищет их по имени, поэтому после переименования в iiko они
                #     отваливались от человека: пропадали серые выходные и красные
                #     конфликты, пожелание «исчезало». Сначала даём id строкам без него —
                #     по реестру ДО переименования (имя там ещё старое) или тем же
                #     resolve, что у смен, — потом переносим новое имя по id.
                registry = {r['name']: r['iiko_id'] for r in cur.execute(
                    'SELECT name, iiko_id FROM schedule_employees WHERE iiko_id IS NOT NULL')}
                for table in ('day_off_requests', 'wishes'):
                    loose = [r['employee_name'] for r in cur.execute(
                        f'SELECT DISTINCT employee_name FROM {table} WHERE employee_id IS NULL')]
                    for nm in loose:
                        eid = registry.get(nm) or resolve(nm)
                        if eid:
                            cur.execute(
                                f'UPDATE {table} SET employee_id = ? '
                                f'WHERE employee_name = ? AND employee_id IS NULL', (eid, nm))
                for i, n in pairs:
                    cur.execute(
                        'UPDATE day_off_requests SET employee_name = ? '
                        'WHERE employee_id = ? AND employee_name <> ?', (n, i, n))
                    other_refreshed += cur.rowcount
                    # имя — ключ таблицы пожеланий: если под новым именем пожелание уже
                    # есть, старое не трогаем (OR IGNORE), а не роняем всю синхронизацию
                    cur.execute(
                        'UPDATE OR IGNORE wishes SET employee_name = ? '
                        'WHERE employee_id = ? AND employee_name <> ?', (n, i, n))
                    other_refreshed += cur.rowcount
                # 2) бэкофилл employee_id у смен без него (+ канонизация имени)
                rows = cur.execute(
                    'SELECT employee_name, COUNT(*) c FROM shifts '
                    'WHERE employee_id IS NULL GROUP BY employee_name').fetchall()
                for r in rows:
                    nm, c = r['employee_name'], r['c']
                    eid = resolve(nm)
                    if eid and eid in id_to_name:
                        cur.execute(
                            'UPDATE shifts SET employee_id = ?, employee_name = ? '
                            'WHERE employee_name = ? AND employee_id IS NULL',
                            (eid, id_to_name[eid], nm))
                        backfilled += cur.rowcount
                    else:
                        unmatched.append({'name': nm, 'shifts': c})
                # 3) upsert реестра по id. Новых людей без смен добавляем неактивными
                #    (видны в админке, скрыты из кисти — владелец включает барменов);
                #    у кого есть смены — активными. Legacy-строку с тем же именем
                #    усыновляем (даём id), сохраняя метку/порядок/активность владельца.
                for i, n in pairs:
                    row = cur.execute(
                        'SELECT name FROM schedule_employees WHERE iiko_id = ?', (i,)).fetchone()
                    if row:
                        if row['name'] != n:
                            cur.execute(
                                'UPDATE schedule_employees SET name = ? WHERE iiko_id = ?', (n, i))
                            updated += 1
                        continue
                    legacy = cur.execute(
                        'SELECT 1 FROM schedule_employees WHERE name = ? AND iiko_id IS NULL',
                        (n,)).fetchone()
                    if legacy:
                        cur.execute(
                            'UPDATE schedule_employees SET iiko_id = ? WHERE name = ?', (i, n))
                        updated += 1
                    else:
                        has_shifts = cur.execute(
                            'SELECT 1 FROM shifts WHERE employee_id = ? LIMIT 1', (i,)).fetchone()
                        cur.execute(
                            'INSERT OR IGNORE INTO schedule_employees (name, iiko_id, active) '
                            'VALUES (?, ?, ?)', (n, i, 1 if has_shifts else 0))
                        added += cur.rowcount
                # 4) убрать осиротевшие legacy-строки реестра (без id и без смен по имени)
                cur.execute(
                    'DELETE FROM schedule_employees WHERE iiko_id IS NULL '
                    'AND name NOT IN (SELECT DISTINCT employee_name FROM shifts '
                    '                 WHERE employee_id IS NULL)')
                removed = cur.rowcount
                conn.commit()
        return {'added': added, 'updated': updated, 'names_refreshed': refreshed,
                'dayoff_wish_names_refreshed': other_refreshed,
                'shifts_backfilled': backfilled, 'legacy_removed': removed,
                'unmatched': unmatched}

    def update_schedule_employee(self, iiko_id: str, short_label: str = None,
                                 active: int = None, sort_order: int = None) -> bool:
        """Обновить параметры сотрудника в реестре по стабильному iiko_id (v6)."""
        with self._lock:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                updates, params = [], []
                if short_label is not None:
                    updates.append('short_label = ?')
                    params.append(short_label.strip() or None)
                if active is not None:
                    updates.append('active = ?')
                    params.append(1 if active else 0)
                if sort_order is not None:
                    updates.append('sort_order = ?')
                    params.append(int(sort_order))
                if not updates:
                    return False
                params.append(iiko_id)
                cursor.execute(
                    f'UPDATE schedule_employees SET {", ".join(updates)} WHERE iiko_id = ?',
                    params)
                conn.commit()
                return cursor.rowcount > 0

    # ==================== HANDOVER CASH PENALTIES (штраф за кассовую смену) ====================

    def get_handover_penalties(self, date_from: str, date_to: str) -> List[Dict]:
        """Ручные штрафы за кассовые смены за период (даты включительно).

        Возвращает [{date, employee_id, employee_name, note}]. Каждая строка =
        день, за который сотруднику не платится премия «передача смены» (решение
        владельца поверх автоправила «нет кассы — нет премии»).

        `employee_id` (v10) — стабильный ключ iiko, по нему штраф и надо искать:
        `employee_name` — снимок на момент простановки, и после переименования
        сотрудника в iiko он уже не совпадёт с именем в расчёте. У строк, для
        которых id восстановить не удалось (сотрудника нет в реестре), id = None
        и остаётся только имя.
        """
        with self._lock:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute('''
                    SELECT date, employee_id, employee_name, note
                    FROM handover_cash_penalties
                    WHERE date >= ? AND date <= ?
                    ORDER BY date
                ''', (date_from, date_to))
                return [dict(row) for row in cursor.fetchall()]

    def set_handover_penalty(self, date_str: str, employee_name: str,
                             penalized: bool, note: str = None,
                             employee_id: str = None) -> bool:
        """Поставить/снять штраф за кассовую смену дня. Возвращает True, если
        состояние изменилось (для журнала: повторный клик — не событие).

        penalized=True — UPSERT строки (повторная простановка обновляет note),
        penalized=False — удаление. Валидация даты/имени — в роуте.

        Личность сотрудника (v10) — `employee_id` (стабильный ключ iiko, тот же
        что у смен). Строка дня ищется по id, а если id не передан — по имени,
        как раньше. Имя пишется снимком для показа и ОБНОВЛЯЕТСЯ при совпадении
        по id: иначе после переименования в iiko («Алексей Стажер» -> «Алексей
        Марченко») клик создал бы вторую строку на тот же день, а расчёт нашёл
        бы только одну из них.
        """
        note = (note or '').strip() or None
        employee_id = (employee_id or '').strip() or None
        with self._lock:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                # BEGIN IMMEDIATE: SELECT+запись атомарны и между 2 gunicorn-
                # воркерами — «changed» не соврёт журналу при одновременных кликах
                cursor.execute('BEGIN IMMEDIATE')
                # Строка дня ищется ОДИНАКОВО для простановки и снятия: сначала
                # по стабильному id, затем по имени. Асимметрия давала состояние
                # «поставить можно, снять нельзя»: снятие не находило строку с
                # чужим/устаревшим id, отвечало changed=False и ничего не удаляло,
                # а страница рисовала премию восстановленной.
                cursor.execute(
                    'SELECT id, note, employee_id FROM handover_cash_penalties '
                    'WHERE date = ? AND (employee_id = ? OR employee_name = ?) '
                    'ORDER BY CASE WHEN employee_id = ? THEN 0 ELSE 1 END, id '
                    'LIMIT 1',
                    (date_str, employee_id, employee_name, employee_id)
                )
                row = cursor.fetchone()
                # Строка принадлежит ДРУГОМУ сотруднику (совпало только имя, а id
                # другой): два человека с посимвольно одинаковым ФИО на одном дне.
                # Модель (UNIQUE по дате+имени) их не различает, поэтому не сливаем
                # молча — раньше ON CONFLICT перевешивал строку на нового человека,
                # и штраф первого исчезал вместе с причиной.
                if row and employee_id and row['employee_id'] \
                        and row['employee_id'] != employee_id:
                    raise HandoverPenaltyConflict(
                        f"На {date_str} уже есть штраф у другого сотрудника с тем же "
                        f"именем «{employee_name}». Записи не различить по имени — "
                        f"переименуйте одного из них в iiko и синхронизируйте реестр")
                if penalized:
                    changed = row is None or row['note'] != note
                    if row:
                        # Снимок имени обновляем только если новое имя на эту дату
                        # не занято другой строкой: UNIQUE(date, employee_name) не
                        # менялся, и безусловный UPDATE ловил IntegrityError (500 в
                        # роуте, а затем падал и синк сотрудников)
                        cursor.execute(
                            'SELECT 1 FROM handover_cash_penalties '
                            'WHERE date = ? AND employee_name = ? AND id <> ?',
                            (date_str, employee_name, row['id']))
                        name_taken = cursor.fetchone() is not None
                        if name_taken:
                            cursor.execute(
                                'UPDATE handover_cash_penalties SET note = ?, '
                                '    employee_id = COALESCE(?, employee_id) '
                                'WHERE id = ?', (note, employee_id, row['id']))
                        else:
                            cursor.execute(
                                'UPDATE handover_cash_penalties SET note = ?, '
                                '    employee_name = ?, '
                                '    employee_id = COALESCE(?, employee_id) '
                                'WHERE id = ?',
                                (note, employee_name, employee_id, row['id']))
                    else:
                        # ON CONFLICT здесь — гонка двух воркеров на одну и ту же
                        # (дата, имя): id НЕ перезаписываем (COALESCE от
                        # существующего), иначе строка уехала бы к другому человеку
                        cursor.execute('''
                            INSERT INTO handover_cash_penalties
                                (date, employee_id, employee_name, note, created_at)
                            VALUES (?, ?, ?, ?, ?)
                            ON CONFLICT(date, employee_name) DO UPDATE SET
                                note = excluded.note,
                                employee_id = COALESCE(employee_id, excluded.employee_id)
                        ''', (date_str, employee_id, employee_name, note,
                              datetime.now().isoformat()))
                else:
                    if row:
                        cursor.execute(
                            'DELETE FROM handover_cash_penalties WHERE id = ?',
                            (row['id'],))
                    changed = row is not None
                conn.commit()
                return changed

    # ==================== AUDIT (журнал изменений графика) ====================

    def log_audit(self, action: str, summary: str, actor_login: str = None,
                  actor_name: str = None, entity_date: str = None,
                  employee_name: str = None) -> int:
        """Записать действие в журнал изменений графика (append-only).

        action — машинный код (shift_create / shift_update / shift_delete /
        fact_set / fact_clear / dayoff_create / dayoff_delete / role_rate /
        revenue_set / revenue_sync / revenue_sync_month / employee_update /
        employees_sync / salary_adjustment). summary — готовая русская строка
        для показа. Изменения без
        собственной даты (ставка, реестр) логируются с entity_date = сегодня, чтобы
        попасть в историю текущего месяца. actor_name — снимок display_name автора
        (журнал читается, даже если аккаунт потом переименуют/удалят).
        entity_date — дата, к которой относится изменение (фильтр истории по
        месяцу). ts — московское время со смещением ('2026-12-16T17:32:05+03:00'),
        а не наивное серверное: в прод-контейнере наивное время — UTC. Читать журнал
        — через get_audit: он приводит к Москве и старые записи (audit_ts_msk).
        """
        with self._lock:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute('''
                    INSERT INTO schedule_audit
                        (ts, actor_login, actor_name, action, entity_date, employee_name, summary)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                ''', (msk_time.now().isoformat(timespec='seconds'), actor_login,
                      actor_name, action, entity_date, employee_name, summary))
                conn.commit()
                return cursor.lastrowid

    def get_audit(self, year: int = None, month: int = None,
                  limit: int = 200) -> List[Dict]:
        """Журнал изменений, новые сверху. Если задан год+месяц — только записи
        того месяца (по entity_date); иначе последние `limit` записей.

        Порядок по id DESC (монотонен вставке) — стабилен при равных ts.
        ts в ответе — всегда московское время со смещением (audit_ts_msk), в том
        числе у старых записей, сделанных до 2026-12-16 по UTC.
        """
        limit = max(1, min(int(limit), 1000))
        with self._lock:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                if year and month:
                    prefix = f"{year}-{int(month):02d}-%"
                    cursor.execute('''
                        SELECT id, ts, actor_login, actor_name, action,
                               entity_date, employee_name, summary
                        FROM schedule_audit
                        WHERE entity_date LIKE ?
                        ORDER BY id DESC
                        LIMIT ?
                    ''', (prefix, limit))
                else:
                    cursor.execute('''
                        SELECT id, ts, actor_login, actor_name, action,
                               entity_date, employee_name, summary
                        FROM schedule_audit
                        ORDER BY id DESC
                        LIMIT ?
                    ''', (limit,))
                rows = [dict(row) for row in cursor.fetchall()]
        for row in rows:
            row['ts'] = audit_ts_msk(row['ts'])
        return rows


# Singleton instance
_shifts_manager = None


def get_shifts_manager() -> ShiftsManager:
    """Получить singleton экземпляр ShiftsManager."""
    global _shifts_manager
    if _shifts_manager is None:
        _shifts_manager = ShiftsManager()
    return _shifts_manager
