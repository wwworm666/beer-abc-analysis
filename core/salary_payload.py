"""
Серверная сборка payload расчёта ЗП — то же, что страница /salary шлёт в экспорт.

## Что это

Ночная выгрузка в Google Таблицу (`core/salary_scheduler.py`) работает без
браузера, а payload для экспорта до сих пор собирал фронтенд `bonus.html`
(мёрж трёх источников + сортировка). Модуль повторяет этот мёрж на сервере,
чтобы автоматическая выгрузка совпадала с тем, что видит человек на странице.

## Файлы

- `core/salary_payload.py` — этот модуль.
- `templates/bonus.html` — оригинал мёржа (`mergeAndRender`,
  `recalcEmployeeTotals`, `buildExportPayload`); при правке ЛЮБОГО из них
  второй надо править синхронно, иначе кнопка и ночная выгрузка разойдутся.
- `tests/test_salary_payload.py` — тесты мёржа (сопоставление имён, порядок).

## Как работает

1. Три источника — те же, что у страницы:
   - `POST /api/bonus-calculate` — премия за план, передача смены, штрафы;
   - `POST /api/kpi-calculate`   — KPI-премии и коэффициент смен;
   - `shifts_mgr.get_hours_by_role_for_period()` — часы/оплата по ролям и
     дневные смены (такси).
   Первые два вызываются как view-функции внутри `test_request_context`:
   так используется РОВНО та же бизнес-логика, что у страницы (дублировать
   350 строк расчёта было бы источником расхождений), и не задевается
   `before_request`-авторизация — внутренний вызов не ходит по HTTP.
2. Мёрж по имени: сопоставление «множество слов одного имени — подмножество
   другого» (`_names_match`), как `namesMatch` в bonus.html. Это нужно, потому
   что iiko и график пишут имена по-разному («Юреня Роман» / «Юреня»).
3. Порядок сотрудников = порядок КОЛОНОК в выгрузке: по алфавиту
   (`name_sort_key`) — как на странице.

## Changelog

- 2026-11-01 — `current_month` — по рабочим суткам бара (`msk_time.business_today`), а не
  наивный `date.today()` (UTC контейнера).
- 2026-08-01 — модуль создан под ночную выгрузку в Google Таблицу.
"""

import calendar

DEFAULT_ROLE_RATE = 300      # ставка роли по умолчанию (как в bonus.html)
DEFAULT_BASE_PREMIUM = 5000  # тариф KPI, если фонд не задан
LATE_PENALTY_STEP = 250      # прогрессивный штраф за опоздание (для сверки)


def month_bounds(month: str):
    """'2026-07' -> ('2026-07-01', '2026-07-31')."""
    year, mon = int(month[:4]), int(month[5:7])
    last = calendar.monthrange(year, mon)[1]
    return f"{month}-01", f"{month}-{last:02d}"


def current_month() -> str:
    """Текущий месяц по РАБОЧИМ суткам бара (core/msk_time.business_today).

    Не наивный date.today(): прод-контейнер живёт в UTC, и с 00:00 до 03:00 МСК дата
    отставала на день; а ночная смена 31-го (до 06:00 1-го числа) — это ещё прошлый
    месяц (стандарт периодов, docs/period-standard.md, раздел 1).
    """
    from core.msk_time import business_today
    return business_today().strftime('%Y-%m')


def previous_month(month: str = None) -> str:
    y, m = (int((month or current_month())[:4]), int((month or current_month())[5:7]))
    return f"{y - 1}-12" if m == 1 else f"{y}-{m - 1:02d}"


def _name_words(name):
    """Множество слов имени в нижнем регистре (nameWords в bonus.html)."""
    return set((name or '').lower().strip().split())


def _names_match(a, b):
    """Одно имя — подмножество другого по словам (namesMatch в bonus.html)."""
    wa, wb = _name_words(a), _name_words(b)
    if not wa or not wb:
        return False
    return wa <= wb or wb <= wa


def _sorted_kpi_keys(obj):
    """kpi1, kpi2, ... kpi10 по номеру (sortedKpiKeys в bonus.html)."""
    keys = [k for k in (obj or {}) if k.startswith('kpi') and k[3:].isdigit()]
    return sorted(keys, key=lambda k: int(k[3:]))


class SalarySourceError(RuntimeError):
    """Безопасное сообщение для формы, ночной выгрузки и личного снимка."""

    def __init__(self, source, status='unavailable'):
        self.source = source
        self.status = status
        reason = 'неполные данные' if status == 'incomplete' else 'нет ответа'
        super().__init__(f'{source} — {reason}. Повторите расчёт.')

    def response(self, date_from, date_to):
        return {'error': str(self), 'source': self.source, 'source_status': self.status,
                'period': {'from': date_from, 'to': date_to}}


class NoDataForPeriod(Exception):
    """За период ещё нет закрытых данных iiko (404 от расчёта).

    Штатная ситуация, а не сбой: в первые дни месяца продажи ещё не закрыты.
    Обрабатывается внутри `build_payload_for_month` — источник просто даёт
    пустой результат, а месяц выгружается по тому, что есть в графике.
    """

    def __init__(self, source, shift_revision=None):
        super().__init__(source)
        self.data = {'shift_revision': shift_revision}


def shifts_differ(bonus, kpi):
    # Без настроенных целей KPI второй запрос смен не нужен. При наличии
    # обеих версий нельзя смешать два состояния даже в рамках одного месяца.
    revision = (kpi or {}).get('shift_revision')
    return revision is not None and revision != (bonus or {}).get('shift_revision')


def _call_view(app, view, path, **kwargs):
    """Вызвать view-функцию напрямую в тестовом контексте запроса.

    Не HTTP: `before_request` (авторизация) не отрабатывает, что и нужно для
    внутреннего вызова из планировщика.
    """
    with app.test_request_context(path, **kwargs):
        resp = app.make_response(view())
    data = resp.get_json(silent=True)
    data = data if isinstance(data, dict) else {}
    status = data.get('source_status')
    source = data.get('source') or ('KPI' if 'kpi' in path else 'Премии')
    body = kwargs.get('json') or {}
    if status in ('ok', 'empty') and body.get('date_from') and body.get('date_to'):
        if data.get('period') != {'from': body['date_from'], 'to': body['date_to']}:
            raise SalarySourceError(source, 'incomplete')
    if resp.status_code == 404 and status == 'empty':
        raise NoDataForPeriod(source, data.get('shift_revision'))
    if resp.status_code != 200 or status != 'ok' or not isinstance(data.get('employees'), list):
        raise SalarySourceError(source, 'unavailable' if status == 'unavailable' else 'incomplete')
    return data


def _emp_id(rec):
    """Стабильный ключ iiko записи источника ('' если его нет)."""
    return str((rec or {}).get('employee_id') or '').strip()


def _find_match(entry, records, used):
    """Индекс записи для сотрудника: сначала по стабильному id, потом по имени.

    Два прохода на каждый источник, а не один: id — точное совпадение и не может
    ошибиться, поэтому сначала расходятся все, у кого id есть с обеих сторон, и
    только остаток сопоставляется по словам имени. Иначе переименованный в iiko
    сотрудник («Алексей Стажер» -> «Алексей Марченко») не находился по имени и
    попадал в выгрузку ДВУМЯ людьми с половиной ЗП у каждого (2026-08-06).

    Во втором проходе запись с ДРУГИМ id пропускается: если обе стороны знают id
    и они разные — это разные люди, и похожее имя тут не аргумент (иначе часы
    одного бармена уехали бы в ЗП другого). Имя связывает только там, где id
    отсутствует хотя бы с одной стороны — смены до бэкофилла id и люди не из iiko.
    """
    eid = str(entry.get('employee_id') or '').strip()
    if eid:
        for i, rec in enumerate(records):
            if i not in used and _emp_id(rec) == eid:
                return i
    for i, rec in enumerate(records):
        if i in used:
            continue
        rid = _emp_id(rec)
        if eid and rid and rid != eid:
            continue
        if _names_match(entry['name'], rec.get('employee_name')):
            return i
    return None


def _merge_employees(bonus_emps, kpi_emps, hours_emps):
    """Мёрж трёх источников по стабильному id, фоллбэк — имя.

    Порядок и структура — как в mergeAndRender() (templates/bonus.html): при
    правке одного править второй, иначе кнопка экспорта и ночная выгрузка
    разойдутся.
    """
    merged = []
    kpi_used = set()
    for be in bonus_emps:
        entry = {'name': be.get('name'), 'employee_id': _emp_id(be),
                 'bonus': be, 'kpi': None, 'hours': None}
        i = _find_match(entry, kpi_emps, kpi_used)
        if i is not None:
            entry['kpi'] = kpi_emps[i]
            kpi_used.add(i)
        merged.append(entry)

    for i, ke in enumerate(kpi_emps):
        if i not in kpi_used:
            merged.append({'name': ke.get('employee_name'), 'employee_id': _emp_id(ke),
                           'bonus': None, 'kpi': ke, 'hours': None})

    hours_used = set()
    for entry in merged:
        i = _find_match(entry, hours_emps, hours_used)
        if i is not None:
            entry['hours'] = hours_emps[i]
            hours_used.add(i)
    for i, he in enumerate(hours_emps):
        if i not in hours_used:
            merged.append({'name': he.get('employee_name'), 'employee_id': _emp_id(he),
                           'bonus': None, 'kpi': None, 'hours': he})
    return merged


def name_sort_key(name):
    """Ключ алфавитной сортировки сотрудника (решение владельца 2026-08-06).

    Регистр не важен, «ё» считается за «е» (иначе в Unicode она уезжает после
    «я»). Сравнение — обычное посимвольное, БЕЗ locale-коллации: тот же
    алгоритм повторён в `templates/bonus.html` (`empSortKey`), а порядок
    колонок в выгрузке обязан совпадать со страницей. Для кириллицы и латиницы
    порядок кодовых точек совпадает с алфавитным, и оба языка дают один
    результат — чего нельзя гарантировать для `localeCompare`.
    """
    return (name or '').strip().lower().replace('ё', 'е')


def build_payload_for_month(app, month: str) -> dict:
    """Payload экспорта за месяц — точная копия того, что шлёт страница /salary."""
    from extensions import shifts_mgr
    from routes.employee import bonus_calculate, kpi_calculate

    date_from, date_to = month_bounds(month)
    body = {'date_from': date_from, 'date_to': date_to}

    # В начале месяца закрытых продаж в iiko ещё нет — расчёт отвечает 404.
    # Это не повод не выгружать месяц: часы и смены уже есть в графике, и
    # вкладка должна существовать с первого дня, наполняясь по ходу месяца.
    # Премии в этот момент честно равны нулю — они ещё не заработаны.
    try:
        bonus_data = _call_view(app, bonus_calculate, '/api/bonus-calculate',
                                method='POST', json=body)
    except NoDataForPeriod as empty:
        bonus_data = empty.data
    try:
        kpi_data = _call_view(app, kpi_calculate, '/api/kpi-calculate',
                              method='POST', json=body)
    except NoDataForPeriod as empty:
        kpi_data = empty.data
    if shifts_differ(bonus_data, kpi_data):
        raise SalarySourceError('Кассовые смены iiko изменились во время расчёта', 'incomplete')

    hours_emps = shifts_mgr.get_hours_by_role_for_period(date_from, date_to)
    roles_raw = shifts_mgr.get_roles()

    merged = _merge_employees(bonus_data.get('employees') or [],
                              kpi_data.get('employees') or [],
                              hours_emps)
    # Колонки — по алфавиту (то же на странице ЗП: искать человека в таблице
    # удобнее по имени, чем по сумме). Сортировка стабильная, поэтому полные
    # тёзки сохраняют порядок мёржа.
    merged.sort(key=lambda e: name_sort_key(e.get('name')))

    kpi_config = kpi_data.get('kpi_config') or {}
    kpi_keys = _sorted_kpi_keys(kpi_config)
    kpi_names = [(kpi_config.get(k) or {}).get('name') or k for k in kpi_keys]

    # Тариф KPI = фонд / кол-во KPI; берём у первого сотрудника с KPI,
    # иначе из defaults — как в buildExportPayload()
    defaults = kpi_data.get('defaults') or {}
    base_per_kpi = next((e['kpi']['base_per_kpi'] for e in merged
                         if e.get('kpi') and e['kpi'].get('base_per_kpi')), None)
    if base_per_kpi is None:
        if defaults.get('kpi_pool') and kpi_keys:
            base_per_kpi = round(defaults['kpi_pool'] / len(kpi_keys))
        else:
            base_per_kpi = defaults.get('base_premium') or DEFAULT_BASE_PREMIUM

    roles = [{'name': r.get('name'),
              'rate': r.get('rate_per_hour') if r.get('rate_per_hour') is not None
              else DEFAULT_ROLE_RATE}
             for r in sorted(roles_raw, key=lambda r: r.get('sort_order') or 0)]

    employees = []
    for e in merged:
        b, k, h = e.get('bonus'), e.get('kpi'), e.get('hours')
        hours_by_role, pay_by_role = {}, {}
        for r in (h or {}).get('roles') or []:
            hours_by_role[r['role_name']] = r.get('hours')
            pay_by_role[r['role_name']] = r.get('pay')
        # «Количество смен» = дневные смены графика — база такси. Человека нет в
        # графике — 0, как такси на странице ЗП и в /me. До 2026-12-10 здесь
        # был фоллбэк на кассовые смены iiko: лист умножал их на 700 и включал
        # в ИТОГО, и итог такого человека в файле был больше, чем на сайте
        # (а кассовые смены — ещё и вечерние, за которые такси не платится).
        shifts_count = (h.get('day_shifts') or 0) if h else 0
        koef = (k or {}).get('koef') or 0
        kpis = (k or {}).get('kpis') or {}
        kpi_premiums = [((kpis.get(key) or {}).get('intermediate_premium') or 0) * koef
                        if kpis.get(key) else 0 for key in kpi_keys]
        employees.append({
            'name': e.get('name'),
            'hours_by_role': hours_by_role,
            'pay_by_role': pay_by_role,
            'shifts_count': shifts_count,
            'handover_bonus': (b or {}).get('shift_handover_bonus') or 0,
            # Оплаченные дни — база строки премии в листе (см. salary_layout:
            # премия = оплаченные дни x тариф, а не «Количество смен» x тариф)
            'handover_paid_days': (b or {}).get('shift_handover_paid_days') or 0,
            'day_plan_bonus': (b or {}).get('bonus') or 0,
            'kpi_premiums': kpi_premiums,
            'late_penalty': (b or {}).get('penalty') or 0,
            # Отпуск/доп доход/вычеты владелец ведёт в Excel — строки пустые
            'adjustments': {},
        })

    return {'month': month, 'kpi_names': kpi_names, 'base_per_kpi': base_per_kpi,
            'roles': roles, 'employees': employees}
