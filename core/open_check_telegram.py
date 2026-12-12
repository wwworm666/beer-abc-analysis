"""Telegram-слой open-check бота: HTTP-вызовы и обработка команд/меню.

Реализовано на чистом requests (без aiogram) — бот простой, синхронный requests
надёжнее и тестируется локально без лишних зависимостей.

Бот делает две вещи:
- авто-оповещения (см. core/open_check_bot.py) шлются на чаты из env и на тех,
  кто сам подписался кнопкой в боте (core/open_check_subscribers.py);
- отвечает на команды /start (меню: подписаться/отписаться + статус) и /status
  (опросить iiko и показать статус баров сети прямо сейчас).

Меню простое: одна кнопка-переключатель подписки + «Статус баров сейчас».
Подписчик получает все типы уведомлений (раздельный выбор positive/alarm убран).

Содержит:
- низкоуровневые вызовы Telegram Bot API (send_message, editMessageText, ...);
- api_call_files — тот же путь с обходом блокировок, но с файлами (multipart):
  им контент-план публикует фото и видео в каналы баров (core/content_publisher.py);
- регистрацию webhook (set_webhook / delete_webhook / get_webhook_info);
- обработку входящих апдейтов (handle_update) — команды + callback подписки.
"""
import hashlib
import json
import logging
import os
import threading
import time

import requests

log = logging.getLogger("open-check-tg")

_API_HOST = "api.telegram.org"
_API = f"https://{_API_HOST}"

# --- запасной путь при блокировке основного IP ------------------------------
# Основной путь — имя api.telegram.org, запиненное на живой IP в
# docker-compose.yml (extra_hosts). Если заблокируют и его, api_call
# автоматически пробует запасные адреса: TLS к голому IP с SNI и проверкой
# сертификата на имя api.telegram.org (_SNIAdapter) + заголовок Host.
# Кандидаты: кэш последнего живого -> статический список -> текущие A-записи
# через DoH (мимо системного DNS, который может отдавать заблокированный IP).
# После сбоя основного пути _PRIMARY_COOLDOWN секунд ходим сразу через
# запасной, чтобы getUpdates-цикл не ждал таймаут на каждом вызове.
# Гонки потоков (polling + шедулер) на этих глобалах безвредны: худший
# случай — лишний перебор кандидатов.
_FALLBACK_IPS = ["149.154.167.220", "149.154.166.110"]
_DOH_URLS = (
    "https://dns.google/resolve?name=api.telegram.org&type=A",
    "https://cloudflare-dns.com/dns-query?name=api.telegram.org&type=A",
)
_PRIMARY_COOLDOWN = 300  # секунд
_primary_dead_until = 0.0
_working_ip = None

# Повтор при обрыве СОЕДИНЕНИЯ (connect), а не ответа. 2026-09-28 ночью ТСПУ
# «мигал»: к живому 149.154.167.220 не устанавливалось 5 соединений из 12, а
# повтор через секунду проходил. С одной попыткой на адрес бот отвечал примерно
# через раз («не отвечает»). Три попытки: доля неудач 0,45^3 ~ 9 % вместо 45 %.
# Повторяется только основной путь и первый (самый перспективный) запасной
# адрес; остальные запасные — по разу: они обычно заблокированы наглухо, и
# повторы только растянули бы худший случай. Connect-таймаут 4 с (было 5):
# худший случай при полной блокировке ~ основной 3x4 + первый запасной 3x4 +
# второй 4 + DoH — не дольше прежних ~45 с на вызов (см. open_check_bot.py,
# SEND_PASSES). Обрыв при чтении ответа не повторяется: сообщение могло уже
# уйти — повтор дал бы дубль.
CONNECT_ATTEMPTS = 3
CONNECT_TIMEOUT = 4


def _is_connect_error(e: Exception) -> bool:
    """Соединение не установилось по таймауту (запрос до Telegram не дошёл) — повтор безопасен.

    Только ConnectTimeout — так ТСПУ и проявляется (в логах 2026-09-28 все
    сбои — ConnectTimeoutError). Общий ConnectionError бывает и после отправки
    запроса (обрыв на чтении), там повтор мог бы задублировать сообщение.
    """
    return isinstance(e, requests.exceptions.ConnectTimeout)


def _with_connect_retries(fn, attempts: int):
    """fn() до attempts раз, пока ошибка — обрыв соединения; иная ошибка — сразу наверх."""
    for i in range(attempts):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001 — решаем по типу ниже
            if not _is_connect_error(e) or i == attempts - 1:
                raise


def _proves_not_sent(e: BaseException) -> bool:
    """Ошибка ДОКАЗЫВАЕТ, что запрос до Telegram не дошёл — только тогда безопасно
    слать его другим путём (safe_resend в api_call / api_call_files).

    Не дошёл: соединение не установилось (ConnectTimeout; ConnectionError, в
    причинах которого NewConnectionError — отказ, DNS) или не прошло TLS-рукопожатие
    (SSLError). Всё прочее — ReadTimeout, обрыв посреди соединения («Connection
    aborted», RemoteDisconnected), ChunkedEncodingError, ответ не JSON (страница
    5xx прокси) — запрос мог дойти, и сообщение уже вышло: повтор дал бы дубль
    (проверка 2026-09-28: 2–4 копии поста в канале)."""
    if isinstance(e, (requests.exceptions.ConnectTimeout, requests.exceptions.SSLError)):
        return True
    if not isinstance(e, requests.exceptions.ConnectionError):
        return False
    import urllib3
    stack, seen = [e], set()
    while stack:
        x = stack.pop()
        if x is None or id(x) in seen:
            continue
        seen.add(id(x))
        if isinstance(x, urllib3.exceptions.NewConnectionError):
            return True
        stack.append(getattr(x, 'reason', None))
        stack.extend(a for a in getattr(x, 'args', ()) if isinstance(a, BaseException))
        stack.append(x.__cause__)
        stack.append(x.__context__)
    return False


def _report(outcome, value: str) -> None:
    """Итог «ответа нет» для вызывающего (safe_resend): 'unknown' — запрос мог дойти,
    'not_sent' — все пути отказали до отправки. outcome — список или None."""
    if outcome is not None:
        outcome.append(value)


class _SNIAdapter(requests.adapters.HTTPAdapter):
    """TLS к голому IP с SNI и проверкой сертификата на имя api.telegram.org."""

    def init_poolmanager(self, *args, **kwargs):
        kwargs["server_hostname"] = _API_HOST
        kwargs["assert_hostname"] = _API_HOST
        return super().init_poolmanager(*args, **kwargs)


def _doh_resolve() -> list:
    """Текущие A-записи api.telegram.org через DNS-over-HTTPS. Best-effort."""
    for url in _DOH_URLS:
        try:
            r = requests.get(url, headers={"accept": "application/dns-json"}, timeout=4)
            answers = r.json().get("Answer") or []
            ips = [a["data"] for a in answers if a.get("type") == 1]
            if ips:
                return ips
        except Exception:
            continue
    return []


def _iter_candidate_ips():
    """Запасные IP в порядке перспективности; DoH дёргается только если
    статический список не помог (ленивый генератор)."""
    seen = set()
    head = ([_working_ip] if _working_ip else []) + _FALLBACK_IPS
    for ip in head:
        if ip not in seen:
            seen.add(ip)
            yield ip
    for ip in _doh_resolve():
        if ip not in seen:
            seen.add(ip)
            yield ip


def _post_via_ip(ip: str, method: str, token: str, payload: dict, timeout) -> dict:
    """POST к Bot API по голому IP (SNI + Host = api.telegram.org)."""
    s = requests.Session()
    s.mount("https://", _SNIAdapter())
    try:
        r = s.post(f"https://{ip}/bot{token}/{method}", json=payload or {},
                   headers={"Host": _API_HOST}, timeout=timeout)
        return r.json()
    finally:
        s.close()


def _token():
    return os.environ.get("TELEGRAM_OPEN_CHECK_BOT_TOKEN")


def _scrub(e, token: str = None) -> str:
    """Убрать токен из текста перед логированием: исключения requests
    содержат полный URL вида /bot<token>/<method>."""
    s = str(e)
    for t in (token, _token(), os.environ.get("TELEGRAM_BOT_TOKEN")):
        if t:
            s = s.replace(t, "<TOKEN>")
    return s


def webhook_secret() -> str:
    """Секрет для проверки входящих webhook-запросов (заголовок Telegram).

    Выводится из токена — отдельная env не нужна. Telegram присылает его в
    X-Telegram-Bot-Api-Secret-Token, мы сверяем.
    """
    return hashlib.sha256(("ocwh:" + (_token() or "")).encode()).hexdigest()[:40]


def api_call(method: str, payload: dict = None, timeout: int = 8, *, token: str = None,
             safe_resend: bool = False, outcome: list = None):
    # timeout=8 (было 20): webhook-хендлер вызывает api_call синхронно, а воркеров
    # всего 2 — долгий ответ Telegram не должен надолго занимать воркер.
    # timeout трактуется как read-timeout; на connect всегда 5с — заблокированный
    # IP отваливается на connect, и длинный read-timeout getUpdates его не ждёт.
    # token — чужой бот (таплист). Без аргумента используется open-check токен.
    #
    # safe_resend=True (отправка сообщений, которые нельзя задублировать: посты
    # контент-плана, ответ гостю): другой путь пробуется ТОЛЬКО если ошибка доказывает,
    # что запрос не дошёл (_proves_not_sent). ReadTimeout, обрыв посреди соединения,
    # ответ не JSON — сразу None («статус неизвестен», запрос мог дойти). outcome —
    # список, куда пишется причина None: 'unknown' или 'not_sent'. Без ключа
    # (все прежние вызовы) — поведение как раньше: любой сбой -> следующий путь.
    global _primary_dead_until, _working_ip
    token = token or _token()
    if not token:
        log.error("TELEGRAM_OPEN_CHECK_BOT_TOKEN не задан")
        _report(outcome, 'not_sent')
        return None

    if time.time() >= _primary_dead_until:
        try:
            r = _with_connect_retries(
                lambda: requests.post(f"{_API}/bot{token}/{method}", json=payload or {},
                                      timeout=(CONNECT_TIMEOUT, timeout)),
                CONNECT_ATTEMPTS)
            data = r.json()
            if not data.get("ok"):
                log.warning("TG %s -> %s", method, data.get("description"))
            return data
        except Exception as e:
            _primary_dead_until = time.time() + _PRIMARY_COOLDOWN
            if safe_resend and not _proves_not_sent(e):
                log.warning("TG %s: ответа нет (%s) — запрос мог дойти, другим путём не повторяем",
                            method, _scrub(e, token))
                _report(outcome, 'unknown')
                return None
            log.warning("TG %s: основной путь не работает (%s) — пробуем запасные IP",
                        method, _scrub(e, token))

    for n, ip in enumerate(_iter_candidate_ips()):
        try:
            data = _with_connect_retries(
                lambda ip=ip: _post_via_ip(ip, method, token, payload, (CONNECT_TIMEOUT, timeout)),
                CONNECT_ATTEMPTS if n == 0 else 1)
        except Exception as e:
            log.warning("TG %s via %s failed: %s", method, ip, _scrub(e, token))
            if safe_resend and not _proves_not_sent(e):
                _report(outcome, 'unknown')
                return None
            continue
        if _working_ip != ip:
            log.warning("TG: переключился на запасной IP %s", ip)
            _working_ip = ip
        if not data.get("ok"):
            log.warning("TG %s -> %s", method, data.get("description"))
        return data

    log.warning("TG %s failed: все пути исчерпаны (основной + %d запасных)",
                method, len(_FALLBACK_IPS))
    _report(outcome, 'not_sent')
    return None


# --- отправка файлов (multipart) — тем же путём, с обходом блокировок --------
# Контент-план (core/content_publisher.py) публикует фото и видео в каналы баров:
# sendPhoto / sendVideo / sendMediaGroup с файлами в теле multipart/form-data.
# Путь тот же, что у api_call: основной адрес, при сбое — запасные IP с SNI, кэш
# живого IP и «остывание» основного пути общие (глобалы выше). api_call для JSON
# не меняется: это отдельная функция.
#
# Файлы передаются БАЙТАМИ, а не открытыми файлами: при повторе соединения тело
# собирается заново, а открытый файл после первой попытки был бы уже дочитан до
# конца (повтор ушёл бы с пустым файлом). Повтор тем же путём — только при обрыве
# соединения (ConnectTimeout), как у api_call. Переход на запасной путь после сбоя
# основного — с safe_resend=True (его передаёт отправщик контент-плана) только если
# запрос точно не дошёл (_proves_not_sent): после ReadTimeout пост мог уже выйти.
#
# Таймаут чтения 120 с (у JSON — 8 с): видео до 50 МБ (предел Telegram на
# загрузку ботом) на медленном канале уходит десятки секунд, а таймаут чтения
# действует и на паузы при отправке тела.
FILES_READ_TIMEOUT = 120


def _files_arg(files) -> list:
    """[(поле, имя файла, байты, mime)] -> формат requests: [(поле, (имя, байты, mime))]."""
    return [(field, (filename, content, mime)) for field, filename, content, mime in (files or [])]


def _post_files_via_ip(ip: str, method: str, token: str, fields: dict, files, timeout) -> dict:
    """POST multipart к Bot API по голому IP (SNI + Host = api.telegram.org)."""
    s = requests.Session()
    s.mount("https://", _SNIAdapter())
    try:
        r = s.post(f"https://{ip}/bot{token}/{method}", data=fields or {}, files=_files_arg(files),
                   headers={"Host": _API_HOST}, timeout=timeout)
        return r.json()
    finally:
        s.close()


def api_call_files(method: str, fields: dict = None, files=None, timeout: int = FILES_READ_TIMEOUT, *,
                   token: str = None, safe_resend: bool = False, outcome: list = None):
    """Вызов Bot API с файлами (multipart/form-data) — тем же путём, что api_call.

    fields — обычные поля формы (chat_id, caption, media для sendMediaGroup —
    строкой JSON); files — список (поле, имя файла, байты, mime).
    Ответ — JSON Telegram ({'ok': ..., ...}) или None, если не сработал ни один
    путь (как у api_call). token — бот, от имени которого идёт вызов; без
    аргумента — бот open-check (как у api_call). safe_resend и outcome — как у
    api_call: другой путь только если запрос точно не дошёл, иначе None и 'unknown'.
    """
    global _primary_dead_until, _working_ip
    token = token or _token()
    if not token:
        log.error("TELEGRAM_OPEN_CHECK_BOT_TOKEN не задан")
        _report(outcome, 'not_sent')
        return None

    if time.time() >= _primary_dead_until:
        try:
            r = _with_connect_retries(
                lambda: requests.post(f"{_API}/bot{token}/{method}", data=fields or {}, files=_files_arg(files),
                                      timeout=(CONNECT_TIMEOUT, timeout)),
                CONNECT_ATTEMPTS)
            data = r.json()
            if not data.get("ok"):
                log.warning("TG %s -> %s", method, data.get("description"))
            return data
        except Exception as e:
            _primary_dead_until = time.time() + _PRIMARY_COOLDOWN
            if safe_resend and not _proves_not_sent(e):
                log.warning("TG %s: ответа нет (%s) — запрос мог дойти, другим путём не повторяем",
                            method, _scrub(e, token))
                _report(outcome, 'unknown')
                return None
            log.warning("TG %s: основной путь не работает (%s) — пробуем запасные IP",
                        method, _scrub(e, token))

    for n, ip in enumerate(_iter_candidate_ips()):
        try:
            data = _with_connect_retries(
                lambda ip=ip: _post_files_via_ip(ip, method, token, fields, files, (CONNECT_TIMEOUT, timeout)),
                CONNECT_ATTEMPTS if n == 0 else 1)
        except Exception as e:
            log.warning("TG %s via %s failed: %s", method, ip, _scrub(e, token))
            if safe_resend and not _proves_not_sent(e):
                _report(outcome, 'unknown')
                return None
            continue
        if _working_ip != ip:
            log.warning("TG: переключился на запасной IP %s", ip)
            _working_ip = ip
        if not data.get("ok"):
            log.warning("TG %s -> %s", method, data.get("description"))
        return data

    log.warning("TG %s failed: все пути исчерпаны (основной + %d запасных)",
                method, len(_FALLBACK_IPS))
    _report(outcome, 'not_sent')
    return None


def send_message(chat_id, text: str, reply_markup: dict = None, html: bool = False) -> bool:
    # html=True — для отчётов open-check (<b> в тревоге/ошибке); меню и прочие
    # сообщения шлются плоским текстом, чтобы не экранировать всё подряд.
    payload = {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
    if html:
        payload["parse_mode"] = "HTML"
    if reply_markup is not None:
        payload["reply_markup"] = reply_markup
    data = api_call("sendMessage", payload)
    return bool(data and data.get("ok"))


def answer_callback(callback_id: str, text: str = None):
    payload = {"callback_query_id": callback_id}
    if text:
        payload["text"] = text
    return api_call("answerCallbackQuery", payload)


def edit_message_text(chat_id, message_id, text: str, reply_markup: dict = None):
    payload = {"chat_id": chat_id, "message_id": message_id, "text": text,
               "disable_web_page_preview": True}
    if reply_markup is not None:
        payload["reply_markup"] = reply_markup
    return api_call("editMessageText", payload)


def set_webhook(url: str):
    return api_call("setWebhook", {
        "url": url,
        "secret_token": webhook_secret(),
        "drop_pending_updates": True,
        "allowed_updates": ["message", "callback_query"],
    })


def delete_webhook():
    return api_call("deleteWebhook", {"drop_pending_updates": True})


def get_webhook_info():
    return api_call("getWebhookInfo")


# Имя и описания бота в Telegram (решение владельца 2026-11-07): kultura.os — сайт, kultura.research —
# ИИ-бот анализа через MCP (@MCPkulturabot), kultura.pulse — этот бот: опоздания (открыты ли кассы),
# инкассация, температура, отзывы. Ставит сам при старте приёма сообщений (sync_profile), только
# если в Telegram другое; в @BotFather не правят — при следующем старте вернётся к этим.
# Пределы Telegram: имя — до 64 символов, короткое описание — до 120, описание — до 512.
BOT_NAME = "kultura.pulse"
BOT_SHORT_DESCRIPTION = ("Пульс баров «Культура»: открылись ли вовремя, инкассация, температура, "
                         "отзывы гостей.")
BOT_DESCRIPTION = ("kultura.pulse — пульс баров сети «Культура». Каждый день в 14:59 проверяет, открыты ли "
                   "кассы всех баров, и сообщает об опозданиях; присылает тревоги по температуре, новые "
                   "отзывы гостей и сколько наличных можно забрать при инкассации. Статус баров, "
                   "температура и отзывы — по кнопкам в /start.")
# Живая аватарка (2026-11-07): ролик знака kultura.pulse из набора «Grid motion» — светлый и только
# знак, крупно, без названия (решения владельца: «для ботов нужна светлая версия», «с подписью плохо,
# логотип слишком маленький»; avatar() в brand/kultura-grid-motion/source/grid.cjs, docs/brand.md) —
# видео профиля Telegram: MPEG4, квадрат 600×600, 8 секунд, без звука (GIF для аватарки Telegram
# не берёт). Кадр для мест, где видео не играет, — 5-я секунда: знак и название уже стоят.
# Ставится один раз на файл: хеш поставленного — в PROFILE_STATE_FILE (данные сайта), по id бота;
# там же — итог последней сверки (last: когда, какой бот, что встало, что ответил Telegram) для
# страницы «Доступ агентов». Не встало — приём сообщений повторяет раз в PROFILE_RETRY_S.
BOT_AVATAR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          "brand", "kultura-grid-motion", "motion", "kultura-pulse-avatar-light.mp4")
BOT_AVATAR_MAIN_FRAME_S = 5.0
PROFILE_STATE_FILE = "open_check_profile.json"
PROFILE_RETRY_S = 3600
_profile_lock = threading.Lock()               # кнопка на странице и приём сообщений — не одновременно
PROFILE_METHODS = (("name", "getMyName", "setMyName", "BOT_NAME"),
                   ("short_description", "getMyShortDescription", "setMyShortDescription", "BOT_SHORT_DESCRIPTION"),
                   ("description", "getMyDescription", "setMyDescription", "BOT_DESCRIPTION"))


def sync_profile() -> dict:
    """Имя, описания (BOT_NAME, BOT_SHORT_DESCRIPTION, BOT_DESCRIPTION) и живая аватарка (BOT_AVATAR) —
    в Telegram, если там другие. -> {поле: 'same' | 'set' | 'no_answer' | 'error' | 'no_file'};
    итог (с ответами Telegram и именем бота по токену) — в PROFILE_STATE_FILE для страницы."""
    with _profile_lock:
        result, errors = {}, {}
        for field, getter, setter, constant in PROFILE_METHODS:
            value = globals()[constant]
            data = api_call(getter, {})
            if not data or not data.get("ok") or not isinstance(data.get("result"), dict):
                result[field], errors[field] = "no_answer", _telegram_answer(data)
                continue
            if str(data["result"].get(field) or "") == value:
                result[field] = "same"
                continue
            answer = api_call(setter, {field: value}, timeout=20)
            if answer and answer.get("ok"):
                result[field] = "set"
            else:
                result[field], errors[field] = "error", _telegram_answer(answer)
        result["avatar"] = _sync_avatar(errors)
        me = api_call("getMe")
        bot = ((me or {}).get("result") or {}).get("username") if me and me.get("ok") else ""
        state = _load_profile_state()
        state["last"] = {"at": _now_msk(), "bot": str(bot or ""), "result": result, "errors": errors}
        _save_profile_state(state)
    changed = [f for f, v in result.items() if v == "set"]
    if changed:
        log.info("профиль бота в Telegram обновлён: %s", ", ".join(changed))
    if errors:
        log.warning("профиль бота в Telegram не обновился: %s",
                    "; ".join(f"{k} — {v}" for k, v in errors.items()))
    return result


def profile_status() -> dict:
    """Для «Доступ агентов»: имя бота и итог последней сверки профиля с Telegram (last — или None)."""
    last = _load_profile_state().get("last")
    return {"name": BOT_NAME, "configured": bool(_token()), "last": last if isinstance(last, dict) else None}


def _telegram_answer(answer) -> str:
    """Что ответил Telegram на неудачный вызов — коротко, без токена."""
    if not answer:
        return "Telegram не ответил"
    return str(answer.get("description") or answer.get("error_code") or "Telegram отказал")[:200]


def _now_msk() -> str:
    from datetime import datetime
    from core.msk_time import MOSCOW_TZ
    return datetime.now(MOSCOW_TZ).isoformat(timespec="seconds")


def _profile_state_path() -> str:
    from core.storage_paths import get_data_path
    return get_data_path(PROFILE_STATE_FILE)


def _load_profile_state() -> dict:
    try:
        with open(_profile_state_path(), encoding="utf-8") as f:
            state = json.load(f)
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_profile_state(state: dict) -> None:
    path = _profile_state_path()
    try:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False)
        os.replace(tmp, path)
    except OSError as exc:                       # не запомнили — следующая сверка поставит ещё раз
        log.warning("не записал %s: %s", PROFILE_STATE_FILE, exc)


def _sync_avatar(errors: dict = None) -> str:
    """Живая аватарка BOT_AVATAR — когда поменялся файл (или бот). Telegram не отдаёт аватарку так,
    чтобы сравнить её с файлом, поэтому помним хеш того, что уже поставили. -> 'same' | 'set' |
    'no_file' | 'error' (повтор — следующая сверка); что не так — в errors['avatar']."""
    errors = {} if errors is None else errors
    try:
        with open(BOT_AVATAR, "rb") as f:
            data = f.read()
    except OSError:
        errors["avatar"] = "нет файла " + os.path.basename(BOT_AVATAR)
        return "no_file"
    digest = hashlib.sha256(data).hexdigest()
    key = "avatar_sha256:" + str(_token() or "").split(":", 1)[0]
    state = _load_profile_state()
    if state.get(key) == digest:
        return "same"
    photo = json.dumps({"type": "animated", "animation": "attach://avatar",
                        "main_frame_timestamp": BOT_AVATAR_MAIN_FRAME_S})
    answer = api_call_files("setMyProfilePhoto", {"photo": photo}, [("avatar", "avatar.mp4", data, "video/mp4")])
    if not answer or not answer.get("ok"):
        errors["avatar"] = _telegram_answer(answer)
        log.warning("аватарка бота не встала: %s", errors["avatar"])
        return "error"
    state = _load_profile_state()                # перечитать: между чтением и ответом мог писать другой
    state[key] = digest
    _save_profile_state(state)
    return "set"


def set_my_commands():
    return api_call("setMyCommands", {"commands": [
        {"command": "start", "description": "Подписка и меню"},
        {"command": "status", "description": "Статус баров сейчас"},
        {"command": "temp", "description": "Температура в барах сейчас"},
        {"command": "cash", "description": "Возможная инкассация по барам"},
        {"command": "reviews", "description": "Последние отзывы гостей"},
    ]})


# ---------------------------------------------------------------- меню/команды

def _menu_keyboard(subscribed: bool) -> dict:
    """Простое меню: одна кнопка подписки-переключателя + статус.
    Раньше было 5 кнопок (positive/alarm/both/off/status) — упрощено.
    «Последние отзывы» (2026-09-28) — core/review_notify.latest_reviews_text."""
    toggle = ({"text": "Отписаться от уведомлений", "callback_data": "oc_off"} if subscribed
              else {"text": "Подписаться на уведомления", "callback_data": "oc_on"})
    return {"inline_keyboard": [
        [toggle],
        [{"text": "Статус баров сейчас", "callback_data": "oc_status"}],
        [{"text": "Температура в барах", "callback_data": "oc_temp"}],
        [{"text": "Возможная инкассация", "callback_data": "oc_cash"}],
        [{"text": "Последние отзывы", "callback_data": "oc_reviews"}],
    ]}


def _start_text(chat_id, subscribed: bool) -> str:
    state = "да" if subscribed else "нет"
    return (
        f"{BOT_NAME} — пульс баров «Культура»: открытие касс, инкассация, температура, отзывы.\n"
        "Раз в день в 14:59 МСК присылает сводку: все бары открыты или какой-то закрыт.\n\n"
        f"Уведомления приходят в этот чат: {state}\n"
        f"ID этого чата: {chat_id}\n\n"
        "Кнопкой ниже можно подписаться или отписаться. "
        "«Статус баров сейчас» — проверить открытие вручную в любой момент, "
        "«Температура в барах» — текущая температура датчиков (команда /temp), "
        "«Возможная инкассация» — сколько наличных можно забрать с каждого бара "
        f"по последней сданной кассе (остаётся {CASH_CHANGE_FLOAT_RUB} ₽ на размен, команда /cash), "
        "«Последние отзывы» — пять свежих отзывов с Яндекс Карт и из бота (команда /reviews). "
        "Подписчикам новые отзывы приходят сами: с Яндекс Карт — в течение трёх часов, из гостевого "
        "бота — сразу."
    )


def _live_status_text() -> str:
    """Опросить iiko прямо сейчас и собрать ответ на /status."""
    from core.open_check_bot import check_bars_state, format_status_reply, now_msk
    dt = now_msk()
    return format_status_reply(check_bars_state(dt), dt)


def _live_temperature_text() -> str:
    """Опросить термометры Tuya прямо сейчас и собрать ответ на /temp.

    Формат как у /status: короткие имена баров, html, проблемные строки жирным.
    «Проблема» здесь — температура вне нормы (холодно/тепло/жарко) или нет данных.
    Бар, за которым не закреплён датчик, — обычная строка «датчика нет», не проблема.
    Показания берутся живым опросом Tuya (см. core/tuya_temperature.py); та же
    логика, что на странице /temperature.
    """
    import html as _html
    from core.tuya_temperature import read_all, is_configured, venues_with_sensor
    from core.venues_config import PHYSICAL_VENUES
    from core.open_check_bot import now_msk, BAR_SHORT_NAMES

    if not is_configured():
        return "Мониторинг температуры не настроен (нет TUYA_ACCESS_ID/SECRET)."

    dt = now_msk()
    try:
        data = read_all()
    except Exception as e:
        return f"Не удалось опросить датчики: {_html.escape(str(e))}"

    # cold/warm/hot — вне комфортной нормы; такие строки выделяем жирным.
    band_label = {"cold": "холодно", "warm": "тепло", "hot": "жарко"}
    lines = [f"Температура на {dt.strftime('%H:%M')} МСК"]
    any_ok = False
    with_sensor = venues_with_sensor()
    for k in PHYSICAL_VENUES:
        short = BAR_SHORT_NAMES.get(k, k)
        if k not in with_sensor and k not in data:
            lines.append(f"{short} — датчика нет")
            continue
        r = data.get(k) or {}
        t = r.get("temperature")
        if t is None:
            lines.append(f"<b>{short} — нет данных</b>")
            continue
        any_ok = True
        parts = [f"{t:.1f} C"]
        h = r.get("humidity")
        if h is not None:
            parts.append(f"влажность {h:.0f}%")
        band = r.get("band")
        problem = band in band_label
        if problem:
            parts.append(band_label[band])
        line = f"{short} — {', '.join(parts)}"
        lines.append(f"<b>{line}</b>" if problem else line)
    if not any_ok:
        lines.append("")
        lines.append("Датчики не ответили. Проверьте TUYA_* и доступ к Tuya Cloud.")
    return "\n".join(lines)


# Бизнес-правила инкассации (в рублях; единственное место значений):
#  - размен, который остаётся в баре и НЕ инкассируется;
#  - шаг инкассации: забираем только кратно этой сумме (сотни/копейки в банкомат
#    не носим — остаток лежит в баре сверх размена).
CASH_CHANGE_FLOAT_RUB = 5000
INCASS_STEP_RUB = 1000


def _fmt_rub(kop) -> str:
    """Копейки -> рубли с пробелом-разделителем тысяч: 1534050 -> '15 341'."""
    return f"{round(kop / 100):,}".replace(",", " ")


def collectable_kop(cash_end_kop: int, float_kop: int, step_kop: int = None) -> int:
    """Сколько можно инкассировать: всё сверх размена, округлённое ВНИЗ до шага
    (кратно 1000 ₽), не меньше 0. Остаток (меньше шага) остаётся в баре сверх
    размена. Чистая функция (детерминированно, тестируется)."""
    if step_kop is None:
        step_kop = INCASS_STEP_RUB * 100
    avail = max(0, cash_end_kop - float_kop)
    return (avail // step_kop) * step_kop


def _live_cash_collection_text() -> str:
    """Сколько можно инкассировать с каждого бара по ПОСЛЕДНЕЙ сданной кассе.

    Инкассируем всё сверх минимума на размен (`CASH_CHANGE_FLOAT_RUB`) — в баре
    всегда остаётся размен. Наличные берём из графика (ручной пересчёт бармена —
    «наличные в сейфе на конец смены»), без iiko. Дата кассы показывается, чтобы
    было видно свежесть данных.
    """
    import html as _html
    from core.shifts_manager import get_shifts_manager
    mgr = get_shifts_manager()
    locs = mgr.get_locations()
    latest = mgr.get_latest_cash_by_location()
    float_kop = CASH_CHANGE_FLOAT_RUB * 100

    # Один бар — блок из двух строк (главная цифра «забрать» жирным + деталь мельче),
    # между барами пустая строка: так цифры не слипаются. html=True при отправке.
    lines = ["<b>Возможная инкассация</b>",
             f"Оставляем {_fmt_rub(float_kop)} ₽ на размен, забираем кратно "
             f"{_fmt_rub(INCASS_STEP_RUB * 100)} ₽.", ""]
    total = 0
    for loc in locs:
        short = _html.escape(loc.get("short_name") or loc.get("name"))
        info = latest.get(loc["id"])
        if not info or info.get("cash_end_kop") is None:
            lines.append(f"<b>{short}</b> — нет данных по кассе")
            lines.append("")
            continue
        end = info["cash_end_kop"]
        collect = collectable_kop(end, float_kop)
        total += collect
        d = str(info.get("date") or "")
        dm = f"{d[8:10]}.{d[5:7]}" if len(d) >= 10 else d
        if collect > 0:
            lines.append(f"<b>{short}</b> — забрать <b>{_fmt_rub(collect)} ₽</b>")
        else:
            lines.append(f"<b>{short}</b> — забрать <b>0</b> (ниже размена)")
        lines.append(f"в сейфе {_fmt_rub(end)}, касса от {dm}")
        lines.append("")
    lines.append(f"<b>Итого к инкассации: {_fmt_rub(total)} ₽</b>")
    return "\n".join(lines)


def _send_menu(chat_id, subs) -> None:
    sub = subs.is_subscribed(chat_id)
    send_message(chat_id, _start_text(chat_id, sub), reply_markup=_menu_keyboard(sub))


def _handle_callback(cq: dict, subs) -> None:
    cq_id = cq.get("id")
    if not cq_id:
        return  # малформед-апдейт без callback id — подтверждать нечем
    data = cq.get("data")
    message = cq.get("message", {})
    chat_id = message.get("chat", {}).get("id")
    message_id = message.get("message_id")
    if chat_id is None:
        answer_callback(cq_id)
        return

    if data == "oc_status":
        answer_callback(cq_id, "Проверяю...")
        send_message(chat_id, _live_status_text(), html=True)
        return

    if data == "oc_temp":
        answer_callback(cq_id, "Опрашиваю датчики...")
        send_message(chat_id, _live_temperature_text(), html=True)
        return

    if data == "oc_cash":
        answer_callback(cq_id, "Считаю кассу...")
        send_message(chat_id, _live_cash_collection_text(), html=True)
        return

    if data == "oc_reviews":
        from core.review_notify import latest_reviews_text
        answer_callback(cq_id)
        send_message(chat_id, latest_reviews_text(), html=True)
        return

    # subscribed = состояние ПОСЛЕ переключения (не перечитываем файл повторно).
    if data == "oc_on":
        subs.subscribe(chat_id)
        subscribed, note = True, "Подписка оформлена"
    elif data == "oc_off":
        subs.unsubscribe(chat_id)
        subscribed, note = False, "Подписка отключена"
    else:
        answer_callback(cq_id)
        return

    answer_callback(cq_id, note)
    if message_id is not None:
        edit_message_text(chat_id, message_id, _start_text(chat_id, subscribed),
                          reply_markup=_menu_keyboard(subscribed))


def handle_update(update: dict) -> None:
    """Обработать один апдейт. Команды: /start (меню+подписка), /status, /temp
    (температура баров), /cash, /reviews (последние отзывы), /subscribe, /unsubscribe. Подписка и быстрые действия —
    кнопками (callback_query)."""
    from core import open_check_subscribers as subs

    cq = update.get("callback_query")
    if cq:
        _handle_callback(cq, subs)
        return

    msg = update.get("message")
    if not msg:
        return
    text = (msg.get("text") or "").strip()
    chat_id = msg.get("chat", {}).get("id")
    if not text or chat_id is None:
        return
    cmd = text.split("@")[0].split()[0]
    if cmd in ("/start", "/menu", "/help"):
        _send_menu(chat_id, subs)
    elif cmd == "/status":
        # html=True: format_status_reply помечает закрытые бары <b>…</b>
        send_message(chat_id, _live_status_text(), html=True)
    elif cmd in ("/temp", "/temperature", "/t", "/температура"):
        # html=True: бары вне нормы помечаются <b>…</b>
        send_message(chat_id, _live_temperature_text(), html=True)
    elif cmd in ("/cash", "/incass", "/инкассация", "/касса"):
        send_message(chat_id, _live_cash_collection_text(), html=True)
    elif cmd in ("/reviews", "/отзывы"):
        from core.review_notify import latest_reviews_text
        send_message(chat_id, latest_reviews_text(), html=True)
    elif cmd == "/subscribe":
        subs.subscribe(chat_id)
        send_message(chat_id, "Подписка оформлена. Уведомления будут приходить в этот чат.")
    elif cmd in ("/unsubscribe", "/stop"):
        subs.unsubscribe(chat_id)
        send_message(chat_id, "Подписка отключена. Уведомления больше не приходят.")
