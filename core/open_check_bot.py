"""Ежедневная проверка открытых смен во всех барах сети (таблица core/venues_config.SITE_BARS).

Вызывается из core/open_check_scheduler.py в 14:59 МСК и из админ-эндпоинта
routes/open_check.py для ручного теста.

Состояние "бар открыт на момент check_dt" = в iiko есть кассовая смена со
status=OPEN, чей pointOfSaleId маппится в имя бара через get_groups_with_pos(),
и openDate <= check_dt (МСК).

Диапазон запроса — yesterday..today, потому что ночная смена, открытая вчера и
ещё не закрытая, имеет openDate=вчера; без yesterday она потерялась бы.

Получатели = env-переменные ПЛЮС чаты, самоподписавшиеся кнопкой в боте
(core/open_check_subscribers.py — единый список, подписчик получает всё):
- "всё открыто"  → TELEGRAM_GROUP_CHAT_ID + подписчики
- тревоги/ошибки → TELEGRAM_ALARM_CHAT_IDS + подписчики

Матрица результата → действие:
- iiko_error=True         → получатели тревог: «!!! ОШИБКА: iiko недоступен !!!»
- closed_keys == []       → получатели "всё открыто": «Все 5 баров открыты — HH:MM МСК» (число — из таблицы)
- closed_keys != []       → получатели тревог: «!!! ALARM !!!» + «ЗАКРЫТ(Ы) — …»

Тревога и ошибка идут с parse_mode=HTML (<b>жирный заголовок</b>), динамический
текст ошибок iiko экранируется html.escape.
"""
import html
import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Callable, List, Optional

from core.iiko_api import IikoAPI
from core.employee_plans import BAR_NAME_MAPPING, normalize_bar_name
from core.venues_config import PHYSICAL_VENUES, SITE_BARS, bar_field
from core.storage_paths import get_data_path
from core.json_store import atomic_write_json

# Имена точек в кассовых сменах (corporation/groups) НЕ совпадают с OLAP
# Store.Name: например, "Пивная культура" в сменах = Кременчугская, есть и
# "Планерная" (новая точка). Поэтому маппинг берём из employee_plans.BAR_NAME_MAPPING,
# а не из venues_config.IIKO_NAME_TO_KEY (тот построен под OLAP-имена).

MOSCOW_TZ = timezone(timedelta(hours=3))

# Короткие имена баров для сообщений — как у персонала (short_staff таблицы баров
# core/venues_config.SITE_BARS): ВО, Лиг, Крем, Варш.
BAR_SHORT_NAMES = bar_field('short_staff')

log = logging.getLogger("open-check")


def now_msk() -> datetime:
    """Текущее время в Москве (naive, чтобы совпадать с _parse_iso_datetime)."""
    return datetime.now(MOSCOW_TZ).replace(tzinfo=None)


def _env_chat_ids(var_name: str) -> List[str]:
    """Разобрать env-список chat_id через запятую."""
    raw = os.environ.get(var_name, '')
    return [s.strip() for s in raw.split(',') if s.strip()]


def _is_dry_run() -> bool:
    return os.environ.get('OPEN_CHECK_DRY_RUN', '').lower() in ('1', 'true', 'yes', 'on')


# Выученные привязки pointOfSaleId -> venue_key, сохранённые на диск.
# Зачем: iiko /corporation/groups периодически отдаёт НЕПОЛНЫЙ список точек
# (узлы iiko рассинхронизированы после перезаведения кассы — 2026-06-17 так
# "пропадала" Варшавская, касса №50 / pos f4099015, хотя её смена была открыта).
# Без резерва одна неполная выдача -> ложное "ЗАКРЫТ" и тревога на пустом месте.
# Решение: всё, что хоть раз успешно смаппилось в бар, запоминаем на диск и
# используем как fallback, когда живая выдача эту точку не вернула. Карта только
# растёт (pos_id-ы стабильны; смена id у бара даст новую запись при первой же
# полной выдаче). См. docs/lessons.md.
_POS_MAP_FILE = 'open_check_pos_map.json'

# Базовый резерв: текущие pointOfSaleId 4 баров (подтверждено 2026-06-17 прямым
# запросом к iiko, см. docs/lessons.md). Нужен, чтобы детект работал сразу даже
# если /corporation/groups отдаёт неполный список (как было с Варшавской). Файл
# learned-кэша ПЕРЕКРЫВАЕТ эти значения — при смене pos_id бар переучится с
# первой же полной выдачи, а устаревшая seed-запись просто перестанет совпадать
# с реальными сменами и ни на что не повлияет.
# Сами id — поле pos_ids таблицы баров (core/venues_config.SITE_BARS); у нового бара его
# может не быть — тогда бот выучит id с первой полной выдачи /corporation/groups.
_SEED_POS_MAP = {pos_id: b['key'] for b in SITE_BARS for pos_id in b['pos_ids']}


def _bars_word(n: int) -> str:
    """«бар» в нужном падеже после числа: 1 бар, 2–4 бара, 5–20 баров, 21 бар…"""
    n10, n100 = n % 10, n % 100
    if n10 == 1 and n100 != 11:
        return 'бар'
    if 2 <= n10 <= 4 and not 12 <= n100 <= 14:
        return 'бара'
    return 'баров'


def _load_pos_map() -> dict:
    """Выученные pointOfSaleId -> venue_key (резерв при неполной выдаче iiko).
    Базовый seed перекрывается значениями из файла learned-кэша."""
    file_d = {}
    try:
        with open(get_data_path(_POS_MAP_FILE), encoding='utf-8') as f:
            d = json.load(f)
        if isinstance(d, dict):
            file_d = {str(k): str(v) for k, v in d.items()}
    except FileNotFoundError:
        pass
    except Exception as e:
        log.warning("open_check_pos_map не читается (%s) — только seed", e)
    return {**_SEED_POS_MAP, **file_d}


def _save_pos_map(d: dict) -> None:
    try:
        atomic_write_json(get_data_path(_POS_MAP_FILE), d)
    except Exception:
        log.exception("не удалось сохранить open_check_pos_map")


def check_bars_state(
    check_dt: datetime,
    api_factory: Callable[[], IikoAPI] = IikoAPI,
) -> dict:
    """Опросить iiko и сказать, какие бары сети открыты на момент check_dt.

    Args:
        check_dt: момент проверки (naive МСК).
        api_factory: фабрика IikoAPI (DI для тестов).

    Returns dict со стабильной схемой:
        {
            'iiko_error': bool,
            'error_msg': str | None,
            'open_keys': set[str],     # подмножество PHYSICAL_VENUES
            'closed_keys': list[str],  # PHYSICAL_VENUES минус open_keys, в порядке PHYSICAL_VENUES
            'other_open': list[str],   # открытые точки вне баров сети (например planernaya)
            'unknown_pos': list[str],  # имена POS из iiko, которые не маппятся вообще
            'check_dt': datetime,
        }
    """
    today = check_dt.strftime('%Y-%m-%d')
    yesterday = (check_dt - timedelta(days=1)).strftime('%Y-%m-%d')

    def _error(msg: str) -> dict:
        return {
            'iiko_error': True,
            'error_msg': msg,
            'open_keys': set(),
            'closed_keys': list(PHYSICAL_VENUES),
            'other_open': [],
            'unknown_pos': [],
            'open_times': {},
            'check_dt': check_dt,
        }

    api = api_factory()
    if not api.authenticate():
        return _error('auth_failed')

    try:
        try:
            pos_map = api.get_groups_with_pos()
            shifts = api.get_cash_shifts(yesterday, today, status='OPEN')
        except Exception as e:
            log.exception("iiko request failed")
            return _error(str(e))
    finally:
        api.logout()

    # Дополнить выученную карту тем, что сейчас вернула живая выдача (обучение).
    learned = _load_pos_map()
    fresh_learned = dict(learned)
    for pid, nm in (pos_map or {}).items():
        vk = BAR_NAME_MAPPING.get(normalize_bar_name(nm))
        if vk:
            fresh_learned[pid] = vk
    if fresh_learned != learned:
        _save_pos_map(fresh_learned)

    open_keys = set()
    other_open: List[str] = []
    unknown_pos: List[str] = []
    open_dt_map = {}  # venue_key -> самая поздняя дата открытия открытой смены

    for sh in shifts or []:
        pos_id = sh.get('pointOfSaleId')
        if not pos_id:
            continue
        pos_name = pos_map.get(pos_id)
        if pos_name:
            venue_key = BAR_NAME_MAPPING.get(normalize_bar_name(pos_name))
            if not venue_key:
                # Имя есть, но неизвестно маппингу — это настоящий unknown.
                if pos_name not in unknown_pos:
                    unknown_pos.append(pos_name)
                continue
        else:
            # pos_id нет в живой /corporation/groups (неполная выдача iiko) —
            # резерв из выученной карты, иначе смена молча терялась бы.
            venue_key = fresh_learned.get(pos_id)
            if venue_key:
                log.warning("pos_id=%s отсутствует в /corporation/groups сейчас — "
                            "взят из learned-кэша как %s", pos_id, venue_key)
            else:
                log.warning("OPEN-смена pos_id=%s нет ни в группах, ни в learned-кэше — "
                            "пропуск (бар может ложно числиться закрытым)", pos_id)
                continue
        open_dt = api._parse_iso_datetime(sh.get('openDate', ''))
        if not (open_dt and open_dt <= check_dt):
            continue
        if venue_key in PHYSICAL_VENUES:
            open_keys.add(venue_key)
            # время открытия = старт самой свежей открытой смены этого бара
            if venue_key not in open_dt_map or open_dt > open_dt_map[venue_key]:
                open_dt_map[venue_key] = open_dt
        elif venue_key not in other_open:
            other_open.append(venue_key)

    closed_keys = [k for k in PHYSICAL_VENUES if k not in open_keys]
    open_times = {k: dt.strftime('%H:%M') for k, dt in open_dt_map.items()}
    return {
        'iiko_error': False,
        'error_msg': None,
        'open_keys': open_keys,
        'closed_keys': closed_keys,
        'other_open': other_open,
        'unknown_pos': unknown_pos,
        'open_times': open_times,
        'check_dt': check_dt,
    }


def _fmt_time(check_dt: datetime) -> str:
    return check_dt.strftime('%H:%M')


def _short(key: str) -> str:
    return BAR_SHORT_NAMES.get(key, key)


def format_positive_message(state: dict, check_dt: datetime) -> str:
    """Все бары открыты — спокойный тон, построчно: <код> — <время открытия>."""
    times = state.get('open_times', {})
    n = len(PHYSICAL_VENUES)
    lines = [f"Все {n} {_bars_word(n)} открыты — {_fmt_time(check_dt)} МСК"]
    for k in PHYSICAL_VENUES:
        lines.append(f"{_short(k)} — {times.get(k, '—')}")
    return "\n".join(lines)


def format_alarm_message(state: dict, check_dt: datetime) -> str:
    """Часть баров закрыта. Первые две строки жирным (HTML) и капсом — они
    видны в пуш-уведомлении и списке чатов. ЗАКРЫТ/ЗАКРЫТЫ — по числу баров."""
    times = state.get('open_times', {})
    closed = [_short(k) for k in state['closed_keys']]
    word = "ЗАКРЫТ" if len(closed) == 1 else "ЗАКРЫТЫ"
    lines = [
        "<b>!!! ALARM !!!</b>",
        f"<b>{word} — {', '.join(closed)}</b>",
        f"Проверка {_fmt_time(check_dt)} МСК",
    ]
    open_list = [k for k in PHYSICAL_VENUES if k in state['open_keys']]
    if open_list:
        lines.append("Открыты:")
        for k in open_list:
            lines.append(f"{_short(k)} — {times.get(k, '—')}")
    else:
        lines.append("Открытых нет")
    return "\n".join(lines)


def format_iiko_error_message(state: dict, check_dt: datetime) -> str:
    err = state.get('error_msg') or 'unknown_error'
    # err — произвольный текст исключения, экранируем под HTML parse_mode
    return (
        "<b>!!! ОШИБКА: iiko недоступен !!!</b>\n"
        f"Проверка {_fmt_time(check_dt)} МСК не выполнена\n"
        f"Причина: {html.escape(err)}"
    )


def format_status_reply(state: dict, check_dt: datetime) -> str:
    """Ответ на команду /status — спокойная сводка по каждому бару на текущий
    момент. Это запрос пользователя, а не авто-тревога, поэтому без «!!! ALARM !!!»:
    открытые с временем открытия, закрытые жирным. iiko-ошибка переиспользует
    шаблон ошибки."""
    if state['iiko_error']:
        return format_iiko_error_message(state, check_dt)
    times = state.get('open_times', {})
    lines = [f"Статус на {_fmt_time(check_dt)} МСК"]
    for k in PHYSICAL_VENUES:
        if k in state['open_keys']:
            lines.append(f"{_short(k)} — открыт ({times.get(k, '—')})")
        else:
            lines.append(f"<b>{_short(k)} — закрыт</b>")
    return "\n".join(lines)


def _dedupe(items: List[str]) -> List[str]:
    seen, out = set(), []
    for x in items:
        x = str(x).strip()
        if x and x not in seen:
            seen.add(x)
            out.append(x)
    return out


def _positive_recipients() -> List[str]:
    """Кому слать "всё открыто": env TELEGRAM_GROUP_CHAT_ID + самоподписавшиеся чаты."""
    from core import open_check_subscribers as subs
    g = os.environ.get('TELEGRAM_GROUP_CHAT_ID', '').strip()
    env = [g] if g else []
    return _dedupe(env + subs.get_recipients())


def _alarm_recipients() -> List[str]:
    """Кому слать тревоги/ошибки: env TELEGRAM_ALARM_CHAT_IDS + самоподписавшиеся чаты."""
    from core import open_check_subscribers as subs
    return _dedupe(_env_chat_ids('TELEGRAM_ALARM_CHAT_IDS') + subs.get_recipients())


# Повторные проходы отправки в момент рассылки. 2026-08-16 блокировка ТСПУ
# «мигала»: IP, дважды давший таймаут, заработал через несколько секунд —
# одного повторного прохода с паузой хватило бы. Проходов всего 2 (пауза 10с),
# а не больше: длинный хвост забирает очередь досылки (open_check_pending +
# resend-поток каждые 5 минут). Худший случай по времени: Telegram «висит» на
# чтении (connect проходит, read — таймаут) — каждый провальный send_message
# стоит до ~45с (primary 5+8с, 2 запасных IP по 5+8с, DoH), 4 чата x 2 прохода
# ~= 5 минут. Ручной /run-now это переживает ТОЛЬКО потому, что gunicorn идёт
# с --worker-class gthread (его --timeout 180 — liveness-проверка, in-flight
# запросы не убиваются) и у Caddy нет proxy-таймаута. При переходе на sync-
# воркеры или добавлении таймаута прокси сюда нужен дедлайн на суммарное время.
SEND_PASSES = 2
SEND_RETRY_PAUSE_SEC = 10


def _send_with_retries(recipients: List[str], text: str,
                       passes: int = SEND_PASSES,
                       pause_sec: float = SEND_RETRY_PAUSE_SEC,
                       sleep_fn: Optional[Callable[[float], None]] = None) -> dict:
    """Разослать text по чатам: до `passes` проходов, между проходами пауза.

    Возвращает {'sent': int, 'failed': [chat_id, ...]} — failed в исходном
    порядке. Каждый провал логируется с chat_id (2026-08-16 из лога было не
    понять, КОМУ не дошло — вычисляли по порядку рассылки).
    """
    from core.open_check_telegram import send_message
    if sleep_fn is None:
        sleep_fn = time.sleep  # в момент вызова, не определения (тестируемость)
    sent = 0
    pending = list(recipients)
    for attempt in range(1, passes + 1):
        failed = []
        for chat_id in pending:
            # html=True: шаблоны тревоги/ошибки содержат <b>; динамика экранирована
            if send_message(chat_id, text, html=True):
                sent += 1
            else:
                failed.append(chat_id)
                log.warning("не доставлено chat_id=%s (проход %d/%d)",
                            chat_id, attempt, passes)
        pending = failed
        if not pending:
            break
        if attempt < passes:
            sleep_fn(pause_sec)
    if pending:
        log.error("после %d проходов НЕ доставлено %d чатам: %s",
                  passes, len(pending), pending)
    return {'sent': sent, 'failed': pending}


def send_report(state: dict, check_dt: datetime, note: Optional[str] = None,
                queue_failures: bool = True) -> dict:
    """Отправить отчёт по матрице (синхронно, через Telegram HTTP API).

    Доставка «до победы»: до SEND_PASSES проходов сразу, недоставленное — в
    очередь досылки (core/open_check_pending.py), которую resend-поток
    планировщика опустошает до конца дня.

    note: доп. строка в конце сообщения (например, честная пометка catch-up
    «проверка выполнена после перезапуска»). Без HTML-спецсимволов.

    queue_failures=False — не ставить провалы в очередь досылки. Нужен ручному
    /run-now: тестовый прогон в 10:00 при лежащем Telegram иначе поставил бы в
    очередь тревогу «ЗАКРЫТЫ все» (бары ещё не открылись), и после
    восстановления связи она разошлась бы всем как настоящая.

    DRY-RUN режим (env OPEN_CHECK_DRY_RUN=1): сообщение уходит только первому
    получателю своего списка («все открыты» — групповому чату; список пуст — первому из
    тревог, затем из позитива) с префиксом [DRY-RUN], без очереди.
    """
    token = os.environ.get('TELEGRAM_OPEN_CHECK_BOT_TOKEN')
    if not token:
        log.error("TELEGRAM_OPEN_CHECK_BOT_TOKEN не задан — отправка пропущена")
        return {'sent': 0, 'skipped': True, 'reason': 'no_token'}

    dry_run = _is_dry_run()

    if state['iiko_error']:
        text = format_iiko_error_message(state, check_dt)
        recipients = _alarm_recipients()
        target = 'alarm'
    elif not state['closed_keys']:
        text = format_positive_message(state, check_dt)
        recipients = _positive_recipients()
        target = 'positive'
    else:
        text = format_alarm_message(state, check_dt)
        recipients = _alarm_recipients()
        target = 'alarm'

    if note:
        text = f"{text}\n\n{note}"

    if dry_run:
        text = '[DRY-RUN] ' + text
        first = recipients[:1] or _alarm_recipients()[:1] or _positive_recipients()[:1]
        recipients = first
        target = 'dry-run'

    if not recipients:
        log.warning("Нет получателей (target=%s, dry_run=%s) — текст: %s", target, dry_run, text)
        return {'sent': 0, 'skipped': True, 'reason': 'no_recipients',
                'target': target, 'text': text}

    result = _send_with_retries(recipients, text)
    sent, failed = result['sent'], result['failed']

    if failed and not dry_run and queue_failures:
        from core import open_check_pending
        open_check_pending.add(
            date_str=check_dt.strftime('%Y-%m-%d'),
            text=text,
            chats=failed,
            target=target,
            first_try=_fmt_time(check_dt),
        )

    log.info("send_report target=%s dry_run=%s sent=%d/%d failed=%s text=%r",
             target, dry_run, sent, len(recipients), failed, text)
    return {
        'sent': sent,
        'recipients': len(recipients),
        'failed': failed,
        'skipped': False,
        'target': target,
        'dry_run': dry_run,
        'text': text,
    }


def send_crash_alarm(check_dt: datetime, err_text: str) -> dict:
    """Тревога «сама проверка упала» — для except-ветки планировщика.

    Раньше исключение из run_check только печаталось в лог: lock за день уже
    взят, сообщение не ушло — день терялся молча. Заголовок отличается от
    «iiko недоступен»: тут сломан наш код/окружение, а не iiko.
    Доставка та же, что у send_report: ретраи + очередь досылки.
    """
    text = (
        "<b>!!! ОШИБКА: проверка баров упала !!!</b>\n"
        f"Проверка {_fmt_time(check_dt)} МСК не выполнена\n"
        f"Причина: {html.escape(err_text)}"
    )
    recipients = _alarm_recipients()
    if _is_dry_run():
        # Как в send_report: тестовый трафик помечен и идёт одному получателю.
        text = '[DRY-RUN] ' + text
        recipients = recipients[:1]
    if not recipients:
        log.error("send_crash_alarm: нет получателей — текст: %s", text)
        return {'sent': 0, 'skipped': True, 'reason': 'no_recipients'}
    result = _send_with_retries(recipients, text)
    if result['failed'] and not _is_dry_run():
        from core import open_check_pending
        open_check_pending.add(
            date_str=check_dt.strftime('%Y-%m-%d'),
            text=text,
            chats=result['failed'],
            target='alarm',
            first_try=_fmt_time(check_dt),
        )
    return {'sent': result['sent'], 'failed': result['failed'], 'skipped': False}


def run_check(check_dt: Optional[datetime] = None, note: Optional[str] = None,
              queue_failures: bool = True) -> dict:
    """Sync-обёртка для шедулера и admin-endpoint.

    Не делает lock — это ответственность шедулера. Admin-endpoint с force=1
    всегда хочет запуск, и lock-логика к нему не применяется.

    note: доп. строка в конце сообщения (catch-up-пометка планировщика).
    queue_failures: см. send_report; ручной /run-now передаёт False.
    """
    if check_dt is None:
        check_dt = now_msk()

    state = check_bars_state(check_dt)
    if state.get('other_open'):
        log.info("открыты точки вне баров сети: %s", state['other_open'])
    if state['unknown_pos']:
        log.info("unknown_pos в iiko (не маппятся): %s", state['unknown_pos'])

    report = send_report(state, check_dt, note=note, queue_failures=queue_failures)

    return {
        'check_dt': check_dt.isoformat(),
        'state': {
            'iiko_error': state['iiko_error'],
            'error_msg': state['error_msg'],
            'open_keys': sorted(state['open_keys']),
            'closed_keys': state['closed_keys'],
            'open_times': state.get('open_times', {}),
            'other_open': state.get('other_open', []),
            'unknown_pos': state['unknown_pos'],
        },
        'report': report,
    }
