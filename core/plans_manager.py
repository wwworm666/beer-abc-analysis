"""
Менеджер плановых показателей дашборда

Модуль предоставляет функции для:
- Чтения/записи плановых показателей
- Валидации данных планов
- Создания backup перед изменениями
- Безопасной работы с файлом планов на Render Disk (/kultura)

Файл планов хранится в /kultura/plansdashboard.json
Если /kultura недоступна, используется fallback на data/plansdashboard.json

Здесь же — хранилище комментариев к периодам дашборда (PeriodCommentsStore,
отдельный файл period_comments.json): до 2026-09-28 комментарий писался В ФАЙЛ
ПЛАНОВ и проходил проверку полного плана, см. докстринг класса.
"""

import json
import os
import re
from datetime import datetime, date, timedelta
from dateutil.relativedelta import relativedelta
from calendar import monthrange
from contextlib import contextmanager
from typing import Dict, Optional, List, Tuple
import threading
import shutil
import portalocker
from core import msk_time
from core.json_store import atomic_write_json, file_lock
from core.storage_paths import get_data_path
from core.day_weights import weighted_days
from core.venues_config import VENUES, PHYSICAL_VENUES


# Бюджетные метрики: план — потолок, а не цель, меньше плана хорошо.
# Скидки (до 2026-12-14 «Списания баллов») планируются как 5% выручки (plans.js LOYALTY_WRITEOFF_RATE),
# и перерасход бюджета — минус для бизнеса. Зеркало `budget: true` в
# static/js/dashboard/core/config.js; правило одно на экран и на экспорт.
BUDGET_METRICS = frozenset({'loyaltyWriteoffs'})


def plan_score(percent, budget=False):
    """Процент выполнения «в сторону хорошего» для светофора и средних.

    Обычная метрика: score = percent (факт / план × 100).
    Бюджетная: score = 200 − percent, не ниже 0 — перерасход 103% бюджета
    равносилен выполнению 97%, экономия 95% — выполнению 105%.
    Пороги общие: ≥ 100 зелёный, 90–99 жёлтый, < 90 красный; для бюджета это
    ≤ 100% зелёный, 100–110% жёлтый, > 110% красный.
    """
    if not budget:
        return percent
    return max(0.0, 200.0 - percent)


class PlansManager:
    """Менеджер для работы с плановыми показателями"""

    # Схема данных плана (для валидации)
    PLAN_SCHEMA = {
        'revenue': (float, int),
        'checks': (int,),
        'averageCheck': (float, int),
        'draftShare': (float, int),
        'packagedShare': (float, int),
        'kitchenShare': (float, int),
        'revenueDraft': (float, int),
        'revenuePackaged': (float, int),
        'revenueKitchen': (float, int),
        'markupPercent': (float, int),
        'profit': (float, int),
        'markupDraft': (float, int),
        'markupPackaged': (float, int),
        'markupKitchen': (float, int),
        'loyaltyWriteoffs': (float, int),
        'tapActivity': (float, int),
        'cardChecksShare': (float, int),
        # Крепкий алкоголь (2026-11-03): доля выручки, %; выручка, ₽; наценка, %.
        'strongShare': (float, int),
        'revenueStrong': (float, int),
        'markupStrong': (float, int)
    }

    # Необязательные поля схемы и их значения по умолчанию.
    # cardChecksShare - план карточки «Доля чеков с картой» (чеки с картой лояльности
    # / все чеки x 100), %. Поле появилось 2026-09-05, план по умолчанию 70% за любой
    # месяц (решение владельца), поэтому оно необязательное: старые месяцы в файле и
    # старые клиенты/скрипты без поля получают дефолт на чтении (with_defaults) и при
    # сохранении (save_plan). Фронт-зеркало - константа в
    # static/js/dashboard/modules/plans.js.
    #
    # strongShare / revenueStrong / markupStrong - план группы «Крепкий алкоголь»
    # (2026-11-03). Категория есть не у всех баров (с 09.10.2026 только на Лиговском),
    # поэтому поля необязательные, и дефолт 0 = «план не задан»: карточка показывает
    # «План не задан» (план 0 на экране = нет плана), доля 0 не меняет сумму долей
    # старых планов.
    PLAN_DEFAULTS = {
        'cardChecksShare': 70.0,
        'strongShare': 0.0,
        'revenueStrong': 0.0,
        'markupStrong': 0.0,
    }

    # Доли выручки, которые вместе дают 100 ± 1 % (проверка _validate_plan_data).
    SHARE_FIELDS = ('draftShare', 'packagedShare', 'kitchenShare', 'strongShare')

    # Поля плана в процентах от целого: не больше 100.
    PERCENT_OF_WHOLE_FIELDS = ('cardChecksShare', 'strongShare')

    # Ключ месячного плана: <venue>_<YYYY-MM> (bolshoy_2026-05, легаси all_2025-09).
    # Прочие ключи (недельные вида 2025-11-17_2025-11-23) миграция дефолтов пропускает.
    MONTH_KEY_RE = re.compile(r'[a-z]+_\d{4}-\d{2}')

    def __init__(self, data_file: str = None):
        """
        Инициализация менеджера планов

        Args:
            data_file: Путь к файлу планов (опционально)
        """
        if data_file:
            self.data_file = data_file
        else:
            self.data_file = get_data_path('plansdashboard.json', seed_from_local=True)
            print(f"[PLANS] Файл планов: {self.data_file}")

        # In-process lock для одного gunicorn-воркера
        self._lock = threading.Lock()
        # Cross-process advisory lock — защита от гонки между gunicorn-воркерами
        self._lock_path = self.data_file + '.lock'
        # Ленивый менеджер override весов дней (для override-aware расчёта периода)
        self._overrides_mgr = None

        # Инициализируем структуру файла если нужно
        self._initialize_file()
        self._ensure_daily_plans_current(force=False)

    @contextmanager
    def _file_lock(self, timeout: int = 10):
        """
        Cross-worker advisory lock на отдельном lock-файле.

        Используется в дополнение к self._lock (threading.Lock внутри воркера),
        чтобы защитить read-modify-write цикл между параллельными gunicorn-воркерами.
        """
        with portalocker.Lock(self._lock_path, mode='a', timeout=timeout):
            yield

    def _initialize_file(self):
        """Инициализировать файл планов если он не существует"""
        # Создаем директорию если нужно
        directory = os.path.dirname(self.data_file)
        if directory and not os.path.exists(directory):
            try:
                os.makedirs(directory, exist_ok=True)
                print(f"[PLANS] Создана директория: {directory}")
            except Exception as e:
                print(f"[PLANS ERROR] Не удалось создать директорию {directory}: {e}")
                raise

        # Создаем файл с пустой структурой если не существует
        if not os.path.exists(self.data_file):
            empty_structure = {
                'plans': {},
                'metadata': {
                    'lastUpdate': datetime.now().isoformat(),
                    'version': '1.0',
                    'created': datetime.now().isoformat()
                }
            }

            try:
                with open(self.data_file, 'w', encoding='utf-8') as f:
                    json.dump(empty_structure, f, indent=2, ensure_ascii=False)
                print(f"[PLANS] Создан новый файл планов: {self.data_file}")
            except Exception as e:
                print(f"[PLANS ERROR] Не удалось создать файл {self.data_file}: {e}")
                raise

    def _ensure_daily_plans_current(self, force: bool = False):
        """Проверить daily_plans.json и при необходимости пересобрать из месячных планов."""
        try:
            from core.daily_plans_generator import ensure_daily_plans_current

            regenerated = ensure_daily_plans_current(force=force)
            if regenerated:
                print("[PLANS] daily_plans.json актуализирован")
        except Exception as e:
            print(f"[PLANS WARN] Не удалось проверить daily_plans.json: {e}")

    def _read_file(self) -> Dict:
        """
        Прочитать файл планов

        Returns:
            Dict: Данные из файла

        Raises:
            FileNotFoundError: Если файл не найден
            json.JSONDecodeError: Если JSON некорректный
        """
        try:
            with open(self.data_file, 'r', encoding='utf-8') as f:
                data = json.load(f)
                return data
        except FileNotFoundError:
            print(f"[PLANS ERROR] Файл не найден: {self.data_file}")
            # Создаем файл и возвращаем пустую структуру
            self._initialize_file()
            return self._read_file()
        except json.JSONDecodeError as e:
            print(f"[PLANS ERROR] Некорректный JSON в файле {self.data_file}: {e}")
            # Пытаемся восстановить из backup
            backup_restored = self._restore_from_backup()
            if backup_restored:
                return self._read_file()
            # НЕ пересоздаём файл автоматически: иначе все планы будут затёрты
            # пустой структурой, и ошибка останется незамеченной.
            raise RuntimeError(
                f"Файл планов {self.data_file} повреждён, backup отсутствует или "
                "тоже повреждён. Автосоздание пустой структуры отключено во избежание "
                "потери данных. Восстановите файл вручную из резервной копии "
                f"({self.data_file}.backup) или загрузите планы через UI."
            ) from e

    def _write_file(self, data: Dict):
        """
        Записать данные в файл

        Args:
            data: Данные для записи

        Raises:
            IOError: Если не удалось записать файл
        """
        # Создаем backup перед записью
        self._create_backup()

        # Обновляем metadata
        if 'metadata' not in data:
            data['metadata'] = {}

        data['metadata']['lastUpdate'] = datetime.now().isoformat()
        data['metadata']['version'] = '1.0'

        try:
            # Записываем во временный файл
            temp_file = self.data_file + '.tmp'
            with open(temp_file, 'w', encoding='utf-8') as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
                f.flush()
                try:
                    os.fsync(f.fileno())  # durability: данные на диске до replace
                except OSError:
                    pass  # некоторые ФС (сетевые маунты) не поддерживают fsync

            # Атомарно переименовываем (на Unix это атомарно)
            os.replace(temp_file, self.data_file)
            print(f"[PLANS] Файл успешно обновлен: {self.data_file}")

        except Exception as e:
            print(f"[PLANS ERROR] Ошибка при записи файла: {e}")
            # Пытаемся восстановить из backup
            if os.path.exists(temp_file):
                os.remove(temp_file)
            raise

    def _create_backup(self):
        """Создать backup файла планов"""
        if os.path.exists(self.data_file):
            backup_file = self.data_file + '.backup'
            try:
                shutil.copy2(self.data_file, backup_file)
                print(f"[PLANS] Создан backup: {backup_file}")
            except Exception as e:
                print(f"[PLANS WARNING] Не удалось создать backup: {e}")

    def _restore_from_backup(self) -> bool:
        """
        Восстановить файл из backup

        Returns:
            bool: True если восстановление успешно
        """
        backup_file = self.data_file + '.backup'
        if os.path.exists(backup_file):
            try:
                shutil.copy2(backup_file, self.data_file)
                print(f"[PLANS] Файл восстановлен из backup: {backup_file}")
                return True
            except Exception as e:
                print(f"[PLANS ERROR] Не удалось восстановить из backup: {e}")
                return False
        return False

    def _validate_plan_data(self, plan_data: Dict) -> bool:
        """
        Валидация данных плана

        Args:
            plan_data: Данные плана для валидации

        Returns:
            bool: True если данные корректны

        Raises:
            ValueError: Если данные некорректны
        """
        # Проверяем наличие всех обязательных полей.
        # Поля из PLAN_DEFAULTS необязательные: если их нет - пропускаем
        # (save_plan подставляет дефолт до валидации, чтение - через with_defaults).
        for field, expected_types in self.PLAN_SCHEMA.items():
            if field not in plan_data:
                if field in self.PLAN_DEFAULTS:
                    continue
                raise ValueError(f"Missing required field: {field}")

            value = plan_data[field]

            # Проверяем тип
            if not isinstance(value, expected_types):
                raise ValueError(
                    f"Field '{field}' has wrong type. "
                    f"Expected {expected_types}, got {type(value)}"
                )

            # Проверяем что значение неотрицательное
            if value < 0:
                raise ValueError(f"Field '{field}' cannot be negative: {value}")

            # Доля чеков с картой и доля крепкого алкоголя - проценты от целого:
            # не больше 100 (отрицательное отсечено выше)
            if field in self.PERCENT_OF_WHOLE_FIELDS and value > 100:
                raise ValueError(
                    f"Field '{field}' is a percent and must be within 0..100, got {value}"
                )

        # Проверяем что сумма долей примерно равна 100%: розлив + фасовка + кухня
        # + крепкий алкоголь (с 2026-11-03; у старых планов его доля 0 - сумма прежняя).
        shares_sum = sum(plan_data.get(field) or 0 for field in self.SHARE_FIELDS)

        # Допускаем погрешность ±1% (из-за округления)
        if not (99.0 <= shares_sum <= 101.0):
            raise ValueError(
                f"Sum of shares must be approximately 100%, got {shares_sum}%"
            )

        return True

    def _missing_defaults(self, plan: Dict) -> List[str]:
        """Поля из PLAN_DEFAULTS, которых в плане нет (или они null)."""
        return [field for field in self.PLAN_DEFAULTS if plan.get(field) is None]

    def with_defaults(self, plan: Optional[Dict]) -> Optional[Dict]:
        """
        Копия плана с недостающими необязательными полями из PLAN_DEFAULTS

        Старые месяцы (до 2026-09-05) и старые клиенты без cardChecksShare получают
        70 на чтении и при сохранении; сам файл на чтении не меняется
        (миграция файла - fill_missing_defaults). Исходный словарь не изменяется.

        Args:
            plan: Данные плана; None или не-словарь возвращаются как есть

        Returns:
            Optional[Dict]: Новый словарь с заполненными дефолтами
        """
        if not isinstance(plan, dict):
            return plan
        filled = dict(plan)
        for field in self._missing_defaults(filled):
            filled[field] = self.PLAN_DEFAULTS[field]
        return filled

    def get_plan(self, period_key: str) -> Optional[Dict]:
        """
        Получить план за конкретный период

        Args:
            period_key: Ключ периода ('2024-11-04_2024-11-10')

        Returns:
            Optional[Dict]: Данные плана или None если план не найден
        """
        with self._lock:
            try:
                data = self._read_file()
                plans = data.get('plans', {})

                if period_key in plans:
                    # Дефолты необязательных полей подставляются на чтении,
                    # файл не меняется
                    plan = self.with_defaults(plans[period_key])
                    print(f"[PLANS] План найден для периода: {period_key}")
                    return plan
                else:
                    print(f"[PLANS] План НЕ найден для периода: {period_key}")
                    return None

            except Exception as e:
                print(f"[PLANS ERROR] Ошибка при чтении плана: {e}")
                return None

    def save_plan(self, period_key: str, plan_data: Dict) -> bool:
        """
        Сохранить план за период

        Args:
            period_key: Ключ периода в формате venue_YYYY-MM
            plan_data: Данные плана

        Returns:
            bool: True если сохранение успешно

        Raises:
            ValueError: Если данные плана некорректны
        """
        with self._lock, self._file_lock():
            try:
                # Недостающие необязательные поля - дефолтом, чтобы в файл всегда
                # попадало значение (старые клиенты могут прислать план без него)
                plan_data = self.with_defaults(plan_data)

                # Валидация данных
                self._validate_plan_data(plan_data)

                # Читаем текущие данные
                data = self._read_file()

                # Обновляем/добавляем план
                if 'plans' not in data:
                    data['plans'] = {}

                # Добавляем timestamps
                now = datetime.now().isoformat()
                plan_with_metadata = plan_data.copy()

                if period_key in data['plans']:
                    # Обновляем существующий план - сохраняем createdAt
                    if 'createdAt' in data['plans'][period_key]:
                        plan_with_metadata['createdAt'] = data['plans'][period_key]['createdAt']
                    else:
                        plan_with_metadata['createdAt'] = now
                    plan_with_metadata['updatedAt'] = now
                else:
                    # Создаем новый план
                    plan_with_metadata['createdAt'] = now
                    plan_with_metadata['updatedAt'] = now

                data['plans'][period_key] = plan_with_metadata

                # Сохраняем
                self._write_file(data)
                print(f"[PLANS] План успешно сохранен для периода: {period_key}")

                return True

            except ValueError as e:
                print(f"[PLANS ERROR] Ошибка валидации: {e}")
                raise
            except Exception as e:
                print(f"[PLANS ERROR] Ошибка при сохранении плана: {e}")
                return False

        # Note: ежедневные планы пересчитываются ПОСЛЕ выхода из lock (см. save_plan_with_regeneration)

    def save_plan_with_regeneration(self, period_key: str, plan_data: Dict) -> bool:
        """
        Сохранить план за период и пересчитать ежедневные планы.

        Использует целевую регенерацию только для затронутого заведения и месяца.
        Вызов вне lock для избежания блокировок.

        Args:
            period_key: Ключ периода в формате venue_YYYY-MM
            plan_data: Данные плана

        Returns:
            bool: True если сохранение успешно
        """
        ok = self.save_plan(period_key, plan_data)
        if not ok:
            return False

        # Парсим venue_key и дату из period_key (format: venue_YYYY-MM)
        try:
            parts = period_key.split('_')
            if len(parts) >= 2 and len(parts[-1]) == 7:
                venue_key = '_'.join(parts[:-1])
                year = int(parts[-1][:4])
                month = int(parts[-1][5:7])

                from core.daily_plans_generator import regenerate_daily_plan_for_venue_month
                regenerate_daily_plan_for_venue_month(venue_key, year, month)
                print(f"[PLANS] Ежедневный план пересчитан для {venue_key} {year}-{month:02d}")
        except Exception as e:
            print(f"[PLANS WARN] Не удалось пересчитать ежедневные планы: {e}")

        return True

    def get_all_plans(self) -> Dict[str, Dict]:
        """
        Получить все планы

        Returns:
            Dict[str, Dict]: Словарь всех планов {period_key: plan_data}
        """
        with self._lock:
            try:
                data = self._read_file()
                # Дефолты необязательных полей - на чтении, как в get_plan
                plans = {key: self.with_defaults(plan)
                         for key, plan in data.get('plans', {}).items()}
                print(f"[PLANS] Загружено планов: {len(plans)}")
                return plans
            except Exception as e:
                print(f"[PLANS ERROR] Ошибка при чтении планов: {e}")
                return {}

    def delete_plan(self, period_key: str) -> bool:
        """
        Удалить план за период

        Args:
            period_key: Ключ периода

        Returns:
            bool: True если удаление успешно
        """
        with self._lock, self._file_lock():
            try:
                data = self._read_file()

                if 'plans' in data and period_key in data['plans']:
                    del data['plans'][period_key]
                    self._write_file(data)
                    print(f"[PLANS] План удален для периода: {period_key}")
                    return True
                else:
                    print(f"[PLANS] План не найден для удаления: {period_key}")
                    return False

            except Exception as e:
                print(f"[PLANS ERROR] Ошибка при удалении плана: {e}")
                return False

    def fill_missing_defaults(self, dry_run: bool = False) -> Dict:
        """
        Дописать в файл планов недостающие поля из PLAN_DEFAULTS

        Разовая миграция после появления нового необязательного поля
        (CLI: scripts/fill_plan_defaults.py). На чтении дефолт и так подставляет
        with_defaults, но явное значение в файле видно в бэкапах и при правке руками.

        Правила:
        - обрабатываются только ключи вида <venue>_<YYYY-MM> (MONTH_KEY_RE)
          со словарём внутри; прочие (напр. недельный 2025-11-17_2025-11-23)
          пропускаются и перечисляются в skipped;
        - существующие значения и таймстампы createdAt/updatedAt не трогаются;
        - запись (с бэкапом .backup внутри _write_file) только если что-то
          изменилось и не dry_run.

        Идемпотентен: повторный запуск возвращает updated == [].

        Args:
            dry_run: Только собрать отчёт, файл не менять

        Returns:
            Dict: {'updated': [ключи с дописанными полями],
                   'unchanged': [ключи, где всё уже было],
                   'skipped': [ключи не месячного формата],
                   'dry_run': bool, 'file': путь к файлу планов}
        """
        with self._lock, self._file_lock():
            data = self._read_file()
            plans = data.get('plans', {})

            updated, unchanged, skipped = [], [], []
            for key, plan in plans.items():
                if not (self.MONTH_KEY_RE.fullmatch(key) and isinstance(plan, dict)):
                    skipped.append(key)
                    continue
                missing = self._missing_defaults(plan)
                if not missing:
                    unchanged.append(key)
                    continue
                for field in missing:
                    plan[field] = self.PLAN_DEFAULTS[field]
                updated.append(key)

            if updated and not dry_run:
                self._write_file(data)
                print(f"[PLANS] Дефолты дописаны в {len(updated)} планов")
            else:
                print(f"[PLANS] Дефолты{' (dry-run)' if dry_run else ''}: "
                      f"нужно дописать в {len(updated)} планов, файл не изменён")

            return {
                'updated': updated,
                'unchanged': unchanged,
                'skipped': skipped,
                'dry_run': dry_run,
                'file': self.data_file,
            }

    def get_periods_with_plans(self) -> List[str]:
        """
        Получить список всех периодов, для которых есть планы

        Returns:
            List[str]: Список ключей периодов
        """
        plans = self.get_all_plans()
        return sorted(plans.keys())

    def _get_month_key(self, venue_key: str, year: int, month: int) -> str:
        """Создать ключ месячного плана: venue_2025-10"""
        return f"{venue_key}_{year}-{month:02d}"

    def _parse_date(self, date_str: str) -> date:
        """Парсинг даты из строки YYYY-MM-DD"""
        return datetime.strptime(date_str, '%Y-%m-%d').date()

    def _overrides_for_venue(self, venue_key: str):
        """Вернуть функцию (year, month) -> {date: weight} для override этого заведения.

        Override весов дней — единый источник из core/day_weight_overrides.py.
        При ошибке/отсутствии менеджера возвращает пустые override (поведение как
        раньше — байт-в-байт).
        """
        try:
            from core.day_weight_overrides import DayWeightOverridesManager
            if self._overrides_mgr is None:
                self._overrides_mgr = DayWeightOverridesManager()
            mgr = self._overrides_mgr
            return lambda y, m: mgr.get_for_venue_month(venue_key, y, m)
        except Exception as e:
            print(f"[PLANS WARN] overrides недоступны для {venue_key}: {e}")
            return lambda y, m: {}

    def _get_months_in_period(self, start_date: date, end_date: date,
                              overrides_for=None) -> list:
        """
        Получить список месяцев в периоде с взвешенными долями

        Вес дня (пт/сб = 2x, override — из core/day_weights) берётся для конкретного
        заведения: ratio = взвешенные_дни_периода_в_месяце / взвешенные_дни_месяца

        Args:
            overrides_for: callable(year, month) -> {date: weight} или None

        Returns:
            List of tuples: (year, month, ratio)
        """
        months = []
        current = start_date.replace(day=1)

        while current <= end_date:
            year = current.year
            month = current.month
            days_in_month = monthrange(year, month)[1]

            # Границы периода внутри этого месяца
            period_start = max(start_date, current)
            month_end = current.replace(day=days_in_month)
            period_end = min(end_date, month_end)

            # Override весов этого заведения за месяц (если заданы)
            ov = overrides_for(year, month) if overrides_for else None

            # Взвешенная доля: сколько «веса» периода vs весь месяц
            period_weight = weighted_days(period_start, period_end, ov)
            month_weight = weighted_days(current, month_end, ov)
            ratio = period_weight / month_weight if month_weight > 0 else 0

            months.append((year, month, ratio))

            # Переходим к следующему месяцу
            if month == 12:
                current = current.replace(year=year + 1, month=1)
            else:
                current = current.replace(month=month + 1)

        return months

    def get_monthly_plan(self, venue_key: str, year: int, month: int) -> Optional[Dict]:
        """
        Получить месячный план для заведения

        Args:
            venue_key: Ключ заведения (core/venues_config.PHYSICAL_VENUES: bolshoy, ...)
            year: Год
            month: Месяц (1-12)

        Returns:
            Optional[Dict]: План или None
        """
        month_key = self._get_month_key(venue_key, year, month)
        return self.get_plan(month_key)

    def calculate_plan_for_period(self, venue_key: str, start_date_str: str, end_date_str: str) -> Optional[Dict]:
        """
        Рассчитать пропорциональный план для произвольного периода

        Логика:
        - Находим все месяцы, попадающие в период
        - Для каждого месяца берём пропорциональную долю (дни_периода / дни_месяца)
        - Суммируем абсолютные метрики (выручка, прибыль, чеки)
        - Усредняем относительные метрики (доли, наценки, средний чек,
          доля чеков с картой)

        Args:
            venue_key: Ключ заведения или '' для общей
            start_date_str: Начало периода 'YYYY-MM-DD'
            end_date_str: Конец периода 'YYYY-MM-DD'

        Returns:
            Optional[Dict]: Рассчитанный план или None если нет данных
        """
        try:
            start_date = self._parse_date(start_date_str)
            end_date = self._parse_date(end_date_str)

            if start_date > end_date:
                print(f"[PLANS] Некорректный период: {start_date_str} > {end_date_str}")
                return None

            # Абсолютные метрики (суммируются пропорционально)
            absolute_metrics = [
                'revenue', 'profit', 'checks', 'loyaltyWriteoffs',
                'revenueDraft', 'revenuePackaged', 'revenueKitchen', 'revenueStrong'
            ]

            # Относительные метрики (усредняются с весом).
            # cardChecksShare у месяца без поля = PLAN_DEFAULTS (get_plan -> with_defaults),
            # поэтому такой месяц не пропускается и среднее не размывается.
            # strongShare - как остальные доли, с нулями: у бара и месяца без крепкого
            # алкоголя его доля и правда 0 (сеть: 3% Лиговского и 0 у трёх баров = 0,75%).
            relative_metrics = [
                'averageCheck', 'draftShare', 'packagedShare', 'kitchenShare',
                'markupPercent', 'markupDraft', 'markupPackaged', 'markupKitchen',
                'tapActivity', 'cardChecksShare', 'strongShare'
            ]

            # Относительные метрики, которые усредняются ТОЛЬКО по месяцам и барам, где
            # они запланированы (> 0). Наценка крепкого 0 = «не задана», а не «наценка
            # 0%»: среднее с нулями баров без крепкого занизило бы план сети (один бар
            # из четырёх - вчетверо). Это совпадает с агрегатом по себестоимости: бар
            # без крепкого не даёт ни выручки, ни себестоимости крепкого.
            planned_only_metrics = ['markupStrong']

            # Инициализация результата
            result = {metric: 0.0 for metric in absolute_metrics}
            weighted_sums = {metric: 0.0 for metric in relative_metrics}
            planned_sums = {metric: 0.0 for metric in planned_only_metrics}
            planned_weights = {metric: 0.0 for metric in planned_only_metrics}
            total_weight = 0.0
            months_found = 0
            months_covered = set()   # календарные месяцы, где нашёлся план хотя бы одного бара

            # «Общее» считается как сумма баров: нормализуем агрегатные ключи к пустому.
            if venue_key in ('all', 'total', 'общая'):
                venue_key = ''

            # Если venue_key пустой - суммируем по всем заведениям
            venues_to_check = [venue_key] if venue_key else list(PHYSICAL_VENUES)

            for venue in venues_to_check:
                # Доли месяцев считаем с override весов ИМЕННО этого заведения,
                # чтобы дневная разбивка и расчёт периода были консистентны.
                months_data = self._get_months_in_period(
                    start_date, end_date, self._overrides_for_venue(venue))

                for year, month, ratio in months_data:
                    month_plan = self.get_monthly_plan(venue, year, month)

                    if month_plan:
                        months_found += 1
                        months_covered.add((year, month))

                        # Суммируем абсолютные метрики пропорционально
                        for metric in absolute_metrics:
                            if metric in month_plan:
                                result[metric] += month_plan[metric] * ratio

                        # Накапливаем относительные метрики с весом
                        weight = ratio
                        total_weight += weight

                        for metric in relative_metrics:
                            if metric in month_plan:
                                weighted_sums[metric] += month_plan[metric] * weight

                        for metric in planned_only_metrics:
                            value = month_plan.get(metric)
                            if isinstance(value, (int, float)) and value > 0:
                                planned_sums[metric] += value * weight
                                planned_weights[metric] += weight

            if months_found == 0:
                print(f"[PLANS] Нет месячных планов для периода {start_date_str} - {end_date_str}")
                return None

            # Рассчитываем средневзвешенные относительные метрики
            if total_weight > 0:
                for metric in relative_metrics:
                    result[metric] = weighted_sums[metric] / total_weight
            for metric in planned_only_metrics:
                result[metric] = (planned_sums[metric] / planned_weights[metric]
                                  if planned_weights[metric] > 0 else 0.0)

            # Округляем значения
            for key in result:
                if isinstance(result[key], float):
                    result[key] = round(result[key], 2)

            # Добавляем мета-информацию
            result['_calculated'] = True
            result['_period'] = f"{start_date_str}_{end_date_str}"
            result['_months_used'] = months_found
            # Сколько календарных месяцев покрыто планами (у «Общее» — хотя бы одного бара):
            # подпись годового плана «сумма N мес. из 12». _months_used у «Общее» считает пары
            # бар × месяц, и делить его на число баров нельзя: у бара, открытого среди года
            # (2026-12 «Марата»), планов меньше, чем у остальных.
            result['_months_covered'] = len(months_covered)
            result['_total_days'] = (end_date - start_date).days + 1

            print(f"[PLANS] Рассчитан план для {venue_key or 'общая'} на {start_date_str} - {end_date_str}: "
                  f"{months_found} месяцев, {result['_total_days']} дней, выручка={result['revenue']:.0f}")

            return result

        except Exception as e:
            print(f"[PLANS ERROR] Ошибка расчёта плана: {e}")
            import traceback
            traceback.print_exc()
            return None


# ============================================================================
# Комментарии к периодам дашборда («анализ периода»)
# ============================================================================

# Имя файла на постоянном диске (/kultura) или в data/ локально.
COMMENTS_FILE = 'period_comments.json'
COMMENTS_SCHEMA_VERSION = 1
# Предел длины текста. Ответ ИИ-анализа периода — 1–3 тыс. знаков; 10 000 оставляют
# запас на ручную правку и отсекают случайную вставку целого отчёта или мусора.
COMMENT_MAX_LEN = 10000
# Слот «любое заведение» для комментариев, сохранённых до 2026-09-28: тогда маршрут
# игнорировал venue_key, и один текст был виден при любом заведении. После переноса
# так и остаётся: старый текст показывается у всех заведений, пока у заведения нет
# своего. '*' не бывает ключом заведения, поэтому слоты не пересекаются.
LEGACY_VENUE = '*'
# Ключ периода дашборда (static/js/dashboard/core/period_model.js, WeeksGenerator):
# 'YYYY-MM-DD_YYYY-MM-DD', обе даты включительно. Только такой ключ принимает ЗАПИСЬ.
PERIOD_KEY_RE = re.compile(r'^(\d{4}-\d{2}-\d{2})_(\d{4}-\d{2}-\d{2})$')
# Предел длины ключа при ЧТЕНИИ. Чтение принимает любой ключ, под которым мог
# лежать старый комментарий в файле планов (формат не проверялся), но не
# произвольно длинную строку.
PERIOD_KEY_MAX_LEN = 64


class PeriodCommentsUnavailable(RuntimeError):
    """Файл комментариев не читается. Запись запрещена: иначе она стёрла бы все
    остальные комментарии (урок docs/lessons.md «Backup перед записью»)."""


def validate_comment_venue(venue_key) -> str:
    """Ключ заведения комментария: 'all' или ключ бара из core/venues_config.VENUES.

    Raises:
        ValueError: неизвестный ключ (русское имя бара, опечатка) — текст для 400.
    """
    if not isinstance(venue_key, str) or venue_key not in VENUES:
        raise ValueError('Неизвестное заведение: ' + str(venue_key)[:40]
                         + '. Ключи: ' + ', '.join(VENUES))
    return venue_key


def validate_comment_period_key(period_key, for_write: bool) -> str:
    """Ключ периода комментария.

    Запись (for_write=True): только 'YYYY-MM-DD_YYYY-MM-DD' с настоящими датами и
    началом не позже конца — это единственный формат, который выдаёт дашборд.
    Чтение: любая непустая строка до PERIOD_KEY_MAX_LEN знаков — старые
    комментарии из файла планов могли лежать под ключом другого вида, и
    читаться они обязаны.

    Raises:
        ValueError: текст для ответа 400.
    """
    if not isinstance(period_key, str) or not period_key.strip():
        raise ValueError('Нужен ключ периода YYYY-MM-DD_YYYY-MM-DD')
    if len(period_key) > PERIOD_KEY_MAX_LEN:
        raise ValueError('Ключ периода длиннее ' + str(PERIOD_KEY_MAX_LEN) + ' знаков')
    if not for_write:
        return period_key
    match = PERIOD_KEY_RE.match(period_key)
    if not match:
        raise ValueError('Ключ периода — YYYY-MM-DD_YYYY-MM-DD (как у дашборда), '
                         'получено: ' + period_key)
    try:
        start = datetime.strptime(match.group(1), '%Y-%m-%d').date()
        end = datetime.strptime(match.group(2), '%Y-%m-%d').date()
    except ValueError:
        raise ValueError('В ключе периода несуществующая дата: ' + period_key)
    if start > end:
        raise ValueError('Начало периода позже конца: ' + period_key)
    return period_key


def validate_comment_text(text) -> str:
    """Текст комментария: строка до COMMENT_MAX_LEN знаков, пробелы по краям обрезаются.

    Пустая строка допустима: это «очистить комментарий» (см. PeriodCommentsStore.save).

    Raises:
        ValueError: не строка или слишком длинный текст — текст для 400.
    """
    if not isinstance(text, str):
        raise ValueError('comment должен быть строкой')
    text = text.strip()
    if len(text) > COMMENT_MAX_LEN:
        raise ValueError('Комментарий длиннее ' + str(COMMENT_MAX_LEN) + ' знаков ('
                         + str(len(text)) + ')')
    return text


class PeriodCommentsStore:
    """Комментарии к периодам дашборда: отдельный файл, ключ (заведение, период).

    Почему отдельно от планов. До 2026-09-28 POST /api/comments/<venue>/<period>
    читал ЗАПИСЬ ПЛАНА по ключу периода, дописывал в неё поле comment и сохранял
    через save_plan — с проверкой всех 16 полей плана. Для ключа периода дашборда
    ('2026-09-14_2026-09-20') плана нет, поэтому каждое сохранение падало с 500
    «Missing required field: revenue»; venue_key при этом не использовался вовсе.
    Теперь комментарий — отдельная сущность без полей плана, и у каждого
    заведения свой текст.

    Модель файла (period_comments.json):
        {version: 1,
         comments: {<venue_key>: {<period_key>: {text, updated_at, updated_by}}},
         legacy_migrated_at: ISO-время переноса старых комментариев (МСК),
         legacy_keys: [ключи периодов, перенесённые из файла планов]}
    venue_key — 'all' или ключ бара; LEGACY_VENUE ('*') — перенесённые старые.

    Чтение get(venue, period):
        1. свой комментарий заведения;
        2. иначе старый общий (слот '*') — как раньше, он виден у любого заведения;
        3. иначе None.
    Пустой текст у заведения (очищенный комментарий) скрывает и старый общий:
    человек очистил комментарий — показывать нечего.

    Перенос старых комментариев (_ensure_migrated): один раз на файл — записи
    файла планов с непустым строковым полем comment копируются в слот '*' под
    тем же ключом. Файл планов НЕ меняется (поле comment внутри записи плана
    ни на что не влияет, а запись в файл планов без нужды — лишний риск для
    боевых планов). Файл планов не читается — перенос откладывается до
    следующего обращения, комментарии при этом работают.

    Надёжность записи — как у core/supplier_directory.py: in-process Lock +
    межпроцессный file_lock, строгое перечитывание под замком, атомарная запись.
    Битый файл -> PeriodCommentsUnavailable (маршрут отвечает 503), файл не
    перезаписывается.
    """

    def __init__(self, data_file: str = None, legacy_plans_file: str = None):
        """
        Args:
            data_file: путь к файлу комментариев (тесты); по умолчанию
                get_data_path(COMMENTS_FILE) — /kultura на проде, data/ локально
            legacy_plans_file: путь к plansdashboard.json для переноса старых
                комментариев; None — переносить нечего
        """
        self.data_file = data_file or get_data_path(COMMENTS_FILE, seed_from_local=False)
        self.legacy_plans_file = legacy_plans_file
        self._lock = threading.Lock()
        self._lock_path = self.data_file + '.lock'
        self._migrated = False

    # ------------------------------------------------------------ файл

    @staticmethod
    def _empty() -> Dict:
        return {'version': COMMENTS_SCHEMA_VERSION, 'comments': {}}

    def _read(self) -> Dict:
        """Содержимое файла; нет файла — пустая структура; битый — исключение."""
        if not os.path.exists(self.data_file):
            return self._empty()
        try:
            with open(self.data_file, 'r', encoding='utf-8') as f:
                data = json.load(f)
        except (OSError, ValueError) as e:
            raise PeriodCommentsUnavailable(
                'Файл комментариев не читается (' + type(e).__name__ + '): ' + self.data_file)
        if not isinstance(data, dict) or not isinstance(data.get('comments'), dict):
            raise PeriodCommentsUnavailable(
                'Файл комментариев повреждён (нет раздела comments): ' + self.data_file)
        for venue_slot in data['comments'].values():
            if not isinstance(venue_slot, dict):
                raise PeriodCommentsUnavailable(
                    'Файл комментариев повреждён (раздел заведения не словарь): '
                    + self.data_file)
        return data

    def _legacy_comments(self) -> Dict[str, Dict]:
        """{ключ периода: запись} из файла планов — записи с непустым полем comment.

        Ошибки чтения файла планов пробрасываются: решает _ensure_migrated.
        """
        if not self.legacy_plans_file or not os.path.exists(self.legacy_plans_file):
            return {}
        with open(self.legacy_plans_file, 'r', encoding='utf-8') as f:
            data = json.load(f)
        plans = data.get('plans') if isinstance(data, dict) else None
        found = {}
        for key, plan in (plans or {}).items():
            if not isinstance(plan, dict):
                continue
            text = plan.get('comment')
            if isinstance(text, str) and text.strip():
                found[key] = {
                    'text': text.strip()[:COMMENT_MAX_LEN],
                    # Время записи плана — лучшее, что известно о времени комментария.
                    'updated_at': plan.get('updatedAt') or plan.get('createdAt'),
                    'updated_by': None,
                }
        return found

    def _ensure_migrated(self):
        """Один раз перенести старые комментарии из файла планов (сам файл не меняется)."""
        if self._migrated:
            return
        with self._lock, file_lock(self._lock_path):
            data = self._read()
            if data.get('legacy_migrated_at'):
                self._migrated = True
                return
            try:
                legacy = self._legacy_comments()
            except (OSError, ValueError) as e:
                print('[COMMENTS WARN] Файл планов не читается, перенос старых комментариев '
                      'отложен: ' + type(e).__name__ + ': ' + str(e))
                return
            slot = data['comments'].setdefault(LEGACY_VENUE, {})
            moved = []
            for key in sorted(legacy):
                if key not in slot:
                    slot[key] = legacy[key]
                    moved.append(key)
            data['version'] = COMMENTS_SCHEMA_VERSION
            data['legacy_migrated_at'] = msk_time.now().isoformat(timespec='seconds')
            data['legacy_keys'] = moved
            atomic_write_json(self.data_file, data)
            self._migrated = True
            if moved:
                print('[COMMENTS] Перенесено старых комментариев из файла планов: '
                      + str(len(moved)) + ' (' + ', '.join(moved) + ')')

    # ------------------------------------------------------------ API

    def get(self, venue_key: str, period_key: str) -> Optional[Dict]:
        """Комментарий периода для заведения или None (правила — в докстринге класса).

        Returns:
            {comment, venue_key, period_key, updated_at, updated_by, legacy} или None;
            legacy=True — старый общий комментарий (сохранён до 2026-09-28 без заведения).
        """
        self._ensure_migrated()
        comments = self._read()['comments']
        own = (comments.get(venue_key) or {}).get(period_key)
        if own is not None:
            if not own.get('text'):
                return None
            return self._view(venue_key, period_key, own, legacy=False)
        old = (comments.get(LEGACY_VENUE) or {}).get(period_key)
        if old is not None and old.get('text'):
            return self._view(venue_key, period_key, old, legacy=True)
        return None

    def save(self, venue_key: str, period_key: str, text: str,
             author: Optional[str] = None) -> Dict:
        """Сохранить (заменить) комментарий заведения за период.

        Аргументы уже проверены validate_comment_* (маршрут отвечает 400 до вызова).
        Пустой text — «очистить»: запись остаётся пустой, чтобы старый общий
        комментарий этого периода у заведения больше не показывался.

        Returns:
            {comment, venue_key, period_key, updated_at, updated_by, legacy: False}
        Raises:
            PeriodCommentsUnavailable: файл битый — он не перезаписывается.
        """
        self._ensure_migrated()
        record = {
            'text': text,
            'updated_at': msk_time.now().isoformat(timespec='seconds'),
            'updated_by': author,
        }
        with self._lock, file_lock(self._lock_path):
            data = self._read()
            data['version'] = COMMENTS_SCHEMA_VERSION
            data['comments'].setdefault(venue_key, {})[period_key] = record
            atomic_write_json(self.data_file, data)
        return self._view(venue_key, period_key, record, legacy=False)

    @staticmethod
    def _view(venue_key: str, period_key: str, record: Dict, legacy: bool) -> Dict:
        return {
            'comment': record.get('text') or None,
            'venue_key': venue_key,
            'period_key': period_key,
            'updated_at': record.get('updated_at'),
            'updated_by': record.get('updated_by'),
            'legacy': legacy,
        }


# Тестирование модуля
if __name__ == "__main__":
    print("=" * 60)
    print("ТЕСТИРОВАНИЕ PlansManager")
    print("=" * 60)

    # Используем тестовый файл
    test_file = 'data/test_plans.json'

    # Удаляем тестовый файл если существует
    if os.path.exists(test_file):
        os.remove(test_file)
    if os.path.exists(test_file + '.backup'):
        os.remove(test_file + '.backup')

    manager = PlansManager(data_file=test_file)

    # Тест 1: Создание плана
    print("\n1. Создание тестового плана:")
    test_plan = {
        'revenue': 1000000.0,
        'checks': 500,
        'averageCheck': 2000.0,
        'draftShare': 45.0,
        'packagedShare': 30.0,
        'kitchenShare': 25.0,
        'revenueDraft': 450000.0,
        'revenuePackaged': 300000.0,
        'revenueKitchen': 250000.0,
        'markupPercent': 200.0,
        'profit': 500000.0,
        'markupDraft': 250.0,
        'markupPackaged': 180.0,
        'markupKitchen': 150.0,
        'loyaltyWriteoffs': 50000.0
    }

    try:
        success = manager.save_plan('2024-11-04_2024-11-10', test_plan)
        print(f"   {'✓' if success else '✗'} План сохранен: {success}")
    except Exception as e:
        print(f"   ✗ Ошибка: {e}")

    # Тест 2: Чтение плана
    print("\n2. Чтение плана:")
    loaded_plan = manager.get_plan('2024-11-04_2024-11-10')
    if loaded_plan:
        print(f"   ✓ План загружен")
        print(f"   Выручка: {loaded_plan['revenue']}")
        print(f"   Создан: {loaded_plan.get('createdAt', 'N/A')}")
    else:
        print(f"   ✗ План не найден")

    # Тест 3: Обновление плана
    print("\n3. Обновление плана:")
    test_plan['revenue'] = 1200000.0
    try:
        success = manager.save_plan('2024-11-04_2024-11-10', test_plan)
        print(f"   {'✓' if success else '✗'} План обновлен")
        updated_plan = manager.get_plan('2024-11-04_2024-11-10')
        if updated_plan:
            print(f"   Новая выручка: {updated_plan['revenue']}")
            print(f"   Обновлен: {updated_plan.get('updatedAt', 'N/A')}")
    except Exception as e:
        print(f"   ✗ Ошибка: {e}")

    # Тест 4: Валидация (некорректные данные)
    print("\n4. Валидация некорректных данных:")
    invalid_plan = test_plan.copy()
    invalid_plan['revenue'] = -1000  # Отрицательное значение

    try:
        manager.save_plan('2024-11-11_2024-11-17', invalid_plan)
        print("   ✗ Валидация НЕ сработала (ошибка!)")
    except ValueError as e:
        print(f"   ✓ Валидация сработала: {e}")

    # Тест 5: Получение всех планов
    print("\n5. Получение всех планов:")
    all_plans = manager.get_all_plans()
    print(f"   Всего планов: {len(all_plans)}")
    for period_key in all_plans.keys():
        print(f"   - {period_key}")

    # Тест 6: Получение списка периодов
    print("\n6. Периоды с планами:")
    periods = manager.get_periods_with_plans()
    print(f"   Периоды: {periods}")

    # Тест 7: Удаление плана
    print("\n7. Удаление плана:")
    success = manager.delete_plan('2024-11-04_2024-11-10')
    print(f"   {'✓' if success else '✗'} План удален: {success}")

    # Проверяем что план действительно удален
    deleted_plan = manager.get_plan('2024-11-04_2024-11-10')
    print(f"   {'✓' if deleted_plan is None else '✗'} План больше не существует: {deleted_plan is None}")

    # Тест 8: Backup/restore
    print("\n8. Проверка backup файла:")
    backup_exists = os.path.exists(test_file + '.backup')
    print(f"   {'✓' if backup_exists else '✗'} Backup файл создан: {backup_exists}")

    # Очистка
    print("\n9. Очистка тестовых файлов:")
    if os.path.exists(test_file):
        os.remove(test_file)
        print("   ✓ Тестовый файл удален")
    if os.path.exists(test_file + '.backup'):
        os.remove(test_file + '.backup')
        print("   ✓ Backup файл удален")

    print("\n" + "=" * 60)
    print("✅ Тестирование завершено!")
    print("=" * 60)
