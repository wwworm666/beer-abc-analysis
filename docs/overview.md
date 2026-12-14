# Архитектура проекта

## Что это

**Beer ABC Analysis** — Flask веб-приложение для аналитики баров сети (пять с 2026-12-11; таблица баров — `core/venues_config.SITE_BARS`) «КУЛЬТУРА ПИВА» (Санкт-Петербург, ИНВЕСТАГРО ООО). Интегрируется с **iiko API** (продажи, кассовые смены), **Честным Знаком** (маркировка/сроки годности), **Telegram** (operations-боты).

Покрывает:
- Дашборд План/Факт (20 карточек × 4 точки + общая; с 2026-11-03 — группа «Крепкий алкоголь»)
- ABC/XYZ-анализ ассортимента пива, разливного и кухни
- Конструктор OLAP-отчётов iiko (/explorer): любые поля в строки, столбцы и показатели, фильтры, итоги как в iikoOffice, Excel, сохранённые отчёты
- Управление 60 разливными кранами (START/STOP/REPLACE)
- Остатки + сводный заказ с velocity-классификацией
- Shelf-Life Cockpit (tier-логика срочности уценки)
- Дашборд сотрудника, KPI/бонусы, график смен
- Три бота Telegram — карта «кто что делает, где работает, кто через кого пишет»: [telegram-bots.md](telegram-bots.md).
  Open-check бот @kultura_open_bot (касса в 14:59, тревоги, отзывы) и гостевой @kult_taplist_bot
  (краны, подписка, отзывы) работают внутри сайта
- ИИ-помощник владельца в Telegram — бот @MCPkulturabot на Claude API с инструментами сайта по MCP;
  работает на отдельном сервере в Амстердаме ([kultura-bot.md](kultura-bot.md), папка `kultura_bot/`)
- Страница **kultura.research** (/research, только администраторам) — те же вопросы боту из браузера:
  краткий ответ или Research, беседы сохраняются; отвечает тот же сервер бота ([research-page.md](research-page.md))
- PWA-виджет выручки (Android/iOS)

Прод: **https://beerkultura.ru** (Selectel Cloud Server, Docker Compose + Caddy + gunicorn `--workers 2`).

---

## Файлы

### Точка входа и инфраструктура

- [app.py](../app.py) — инициализация Flask, регистрация blueprint'ов, запуск шедулеров (CHZ, open-check), Telegram init
- [extensions.py](../extensions.py) — глобальные синглтоны (taps_manager, plans_manager, venues_manager, кэши OLAP/employees)
- [config.py](../config.py) — iiko API конфиг (SERVER/LOGIN/PASSWORD)
- [requirements.txt](../requirements.txt) — Flask 3.0, pandas 2.2, gunicorn 21.2, aiogram 3.4, paramiko, portalocker, openpyxl, **playwright** (menu_tool и PNG графиков), **anthropic** (только тесты сервера бота @MCPkulturabot: сайт к Claude не обращается)
- [kultura_bot/](../kultura_bot/README.md) — бот @MCPkulturabot целиком: инструкции, агенты, настройки, сервер бота (`engine/`, Амстердам) и его установка (`deploy/`), сторона сайта (секреты, привязки, API бота), графики ([kultura-bot.md](kultura-bot.md))
- [.env.example](../.env.example) — шаблон переменных окружения
- [Dockerfile](../Dockerfile), [docker-compose.yml](../docker-compose.yml), [Caddyfile](../Caddyfile) — актуальный деплой на Selectel VPS
- [render.yaml](../render.yaml) — **legacy** (rollback-страховка на 1-2 недели, не используется)

### Backend: routes/ (11 blueprints)

Регистрация в [routes/__init__.py](../routes/__init__.py). `menu_bp` вынесен в [menu_tool/](../menu_tool/) как отдельное локальное приложение на порту 5050 — в прод не включается (Chromium-рендер не помещается в Starter-план).

| Blueprint | URL-префикс | Что отдаёт | Файл |
|---|---|---|---|
| `pages_bp` | `/` | HTML-страницы (/dashboard, /packaging, /draft, /explorer, /taps/<bar>, /schedule, /goals, /employee, /salary, /bonus, /expiration). **Главная `/` — редирект 302 на `/me`** (личная страница «Я»); дашборд живёт на `/dashboard`. Слитые страницы отдают 301: `/discounts` — на `/guests#promo`, `/waiters` — на `/draft#bartenders` | [routes/pages.py](../routes/pages.py) |
| `analysis_bp` | `/api` | ABC/XYZ, draft (кеги + бармены одним ответом), акции (`/api/discount-*`; дубль RFM удалён — канон в `guests_bp`) | [routes/analysis.py](../routes/analysis.py) |
| `dashboard_bp` | `/api` | dashboard-analytics, venues, weeks, plans CRUD, export xlsx | [routes/dashboard.py](../routes/dashboard.py) |
| `employee_bp` | `/api` | employee KPI, salary, bonus | [routes/employee.py](../routes/employee.py) |
| `taps_bp` | `/api` | краны START/STOP/REPLACE, taplist export CSV | [routes/taps.py](../routes/taps.py) |
| `stocks_bp` | `/api` | taplist, kitchen, bottles, order-board, expiry, chz refresh | [routes/stocks.py](../routes/stocks.py) |
| `orders_bp` | `/api/orders` | черновик заказа, отправка, «приехало», отмена, история | [routes/orders.py](../routes/orders.py) |
| `suppliers_bp` | `/api/suppliers` | справочник поставщиков: написания, срок и дни доставки, кратность | [routes/suppliers.py](../routes/suppliers.py) |
| `receiving_bp` | `/receiving`, `/receiving/review`, `/api/receiving` | приёмка на РЦ: сканы, проверка по iiko, разбор бухгалтерии ([receiving.md](receiving.md)) | [routes/receiving.py](../routes/receiving.py) |
| `schedule_bp` | `/api` | график смен по барам | [routes/schedule.py](../routes/schedule.py) |
| `misc_bp` | `/api` | dish-group, wiki, Telegram webhook | [routes/misc.py](../routes/misc.py) |
| `expiration_bp` | `/api` | Shelf-Life Cockpit (board, recommend) | [routes/expiration.py](../routes/expiration.py) |
| `explorer_bp` | `/`, `/api` | Конструктор OLAP-отчётов iiko | [routes/explorer.py](../routes/explorer.py) |
| `open_check_bp` | `/api`, `/telegram/openbot` | ручной run + webhook open-check бота | [routes/open_check.py](../routes/open_check.py) |
| `yml_bp` | `/yandex`, `/api/yml`, `/feeds/kitchen/<bar>` | фиды Яндекса: страница правок, API, публичный YML бара ([yandex-feeds.md](yandex-feeds.md)) | [routes/yml_feeds.py](../routes/yml_feeds.py) |

### Backend: core/ (33 модуля)

#### iiko-интеграция и данные
- [iiko_api.py](../core/iiko_api.py) — auth (SHA-1), cashshifts v2, attendance, POS-mapping
- [olap_reports.py](../core/olap_reports.py) — OLAP v2 (all_sales, beer, draft, kitchen), nomenclature, store_balances, store_operations
- [iiko_barcodes.py](../core/iiko_barcodes.py) — парсер XML iiko `/products` → `{gtin14: [iiko_pid]}` (для стыковки с ЧЗ)
- [data_processor.py](../core/data_processor.py) — генерация недель (ISO), бакетирование

#### Аналитика
- [dashboard_analysis.py](../core/dashboard_analysis.py) — метрики дашборда (выручка, доли, чеки, средний чек, наценка, прибыль, баллы, чеки с картой лояльности / без карты, крепкий алкоголь; активность кранов считается в routes/dashboard.py)
- [dashboard_kpi.py](../core/dashboard_kpi.py) — карточка «KPI» дашборда: выполнение KPI-целей месяца баром и сетью (те же цели и формула, что в «Расчёте ЗП»)
- [abc_analysis.py](../core/abc_analysis.py), [xyz_analysis.py](../core/xyz_analysis.py) — ABC (Парето 80/15/5) + XYZ (CV)
- [category_analysis.py](../core/category_analysis.py) — анализ по категориям
- [draft_analysis.py](../core/draft_analysis.py) — разливное: 2-этапная нормализация имён, корректный BeerSharePercent
- [waiter_analysis.py](../core/waiter_analysis.py) — анализ по официантам
- [trends_analyzer.py](../core/trends_analyzer.py), [comparison_calculator.py](../core/comparison_calculator.py) — тренды и сравнение периодов
- [revenue_metrics.py](../core/revenue_metrics.py) — единая точка чтения метрик выручки
- [olap_constructor.py](../core/olap_constructor.py), [olap_catalog.py](../core/olap_catalog.py), [olap_client.py](../core/olap_client.py), [olap_export.py](../core/olap_export.py), [olap_saved_reports.py](../core/olap_saved_reports.py) — конструктор OLAP-отчётов (заявка, каталог полей, запросы к iiko, Excel, сохранённые отчёты)

#### Сотрудники и планы
- [employee_analysis.py](../core/employee_analysis.py) — метрики по AuthUser, word-set matching имён
- [employee_plans.py](../core/employee_plans.py) — KPI-каталог, BAR_NAME_MAPPING (имена касс vs OLAP)
- [kpi_calculator.py](../core/kpi_calculator.py) — KPI бонусы, взвешенные цели
- [plans_manager.py](../core/plans_manager.py) — CRUD планов с cross-worker portalocker
- [shifts_manager.py](../core/shifts_manager.py) — управление сменами (SQLite + WAL pragma)
- [meeting_notes.py](../core/meeting_notes.py) — заметки совещаний

#### Краны и остатки
- [taps_manager.py](../core/taps_manager.py) — CRUD кранов, atomic-write через tmp+fsync+replace
- [expiry_recommend.py](../core/expiry_recommend.py) — `classify_tier()` + `recommend()` для Shelf-Life Cockpit

#### Приёмка на РЦ ([receiving.md](receiving.md), с 2026-10-03)
- [receiving_codes.py](../core/receiving_codes.py) — разбор кода со сканера (DataMatrix ЧЗ, EAN/UPC, SSCC)
- [receiving_index.py](../core/receiving_index.py) — свой индекс «GTIN → карточки iiko» с удалёнными и архивными
- [receiving_chz.py](../core/receiving_chz.py) — название по GTIN из Честного ЗНАКа (кэш, `chz_stock.json`, `product-info` на бар-ПК)
- [receiving_store.py](../core/receiving_store.py), [receiving_photo_store.py](../core/receiving_photo_store.py) — `receiving.db` и фото накладных
- [receiving_service.py](../core/receiving_service.py), [receiving_notify.py](../core/receiving_notify.py) — обработка закрытой приёмки, Telegram бухгалтерии

#### Шедулеры и фоновые процессы
- [chz_scheduler.py](../core/chz_scheduler.py) — daemon-thread, авторефреш ЧЗ-кэша в 03:00 МСК + atomic lock-файл
- [receiving_scheduler.py](../core/receiving_scheduler.py) — индекс iiko для приёмки на РЦ в 07:30 МСК (и после старта, если устарел), подбор зависших обработок приёмок раз в 10 минут
- [open_check_scheduler.py](../core/open_check_scheduler.py) — daemon-thread, проверка открытых смен в 14:59 МСК + atomic lock-файл
- [yml_scheduler.py](../core/yml_scheduler.py) — daemon-thread, снимок пива для фидов Яндекса в 05:00 МСК (и по кнопке), повторы и тревога ([yandex-feeds.md](yandex-feeds.md))
- [yandex_maps_status.py](../core/yandex_maps_status.py) — daemon-thread, раз в 3 часа сверяет прайсы баров на Яндекс Картах с нашими файлами (публичная страница, без кабинета)
- Все фоновые задачи запускаются при импорте [app.py](../app.py); `BEER_SCHEDULERS=0` отключает их (локальные скрипты и проверки — иначе рассылки уйдут с боевыми токенами из `.env`)
- [open_check_bot.py](../core/open_check_bot.py) — логика проверки + форматирование сообщений
- [open_check_telegram.py](../core/open_check_telegram.py) — транспорт к Telegram с обходом блокировок (общий для всех ботов сайта: без токена пишет от open-check бота) + меню и команды open-check бота `/start` `/status` `/temp` `/cash` `/reviews` ([telegram-bots.md](telegram-bots.md))
- [open_check_subscribers.py](../core/open_check_subscribers.py) — хранилище самоподписавшихся чатов (`open_check_subscribers.json`, единый список + portalocker)
- [open_check_polling.py](../core/open_check_polling.py) — long-polling getUpdates (входящие команды/кнопки; webhook не доставляется из-за блокировок)

#### Конфиг и утилиты
- [venue_config.py](../core/venue_config.py) — 4 канонических бара + маппинги имён OLAP/UI
- [storage_paths.py](../core/storage_paths.py) — единый paths-helper (`PERSISTENT_DATA_DIR=/kultura`)
- [weeks_generator.py](../core/weeks_generator.py) — генератор недель для селектора
- [export_manager.py](../core/export_manager.py) — экспорт XLSX

### Frontend

```
templates/                  # Jinja2 HTML
├── dashboard.html          # дашборд /dashboard: 4 точки + Общая, 20 карточек, AI-анализ
├── employee.html           # дашборд сотрудника, KPI, бонусы
├── taps_bar.html           # управление кранами одного бара (/taps/<bar_id>)
├── stocks.html             # 6 вкладок: К заказу, К отправке, Таплист, Фасовка, Сроки годности, Меню кухни
├── suppliers.html          # справочник поставщиков /suppliers
├── expiration.html         # Shelf-Life Cockpit (отдельная страница)
├── explorer.html           # Конструктор отчётов
├── schedule.html, salary.html, bonus.html, packaging.html, draft.html
├── wiki.html               # встроенная wiki с TOC
├── pwa-widget.html         # PWA виджет выручки
└── shared/
    └── nav.html            # общая навигация (sidebar + topbar)

static/
├── js/
│   ├── dashboard/
│   │   ├── core/           # state.js (singleton), api.js, utils.js
│   │   └── modules/        # 15+ модулей: analytics, charts, trends, plans, comparison, ai_insights, ...
│   └── ...
├── css/
└── pwa/                    # manifest, service worker
```

### Данные

```
data/
├── plansdashboard.json     # Месячные планы (16 метрик × venue × period_key)
├── daily_plans.json        # Ежедневные планы (авто-генерация, Пт/Сб = weight 2x)
├── kpi_targets.json        # KPI цели по месяцам
├── taps_data.json          # Состояние 60 кранов + история (atomic-write)
├── meeting_notes.json      # Заметки совещаний
├── open_check_subscribers.json  # Самоподписавшиеся чаты open-check бота (на проде — /kultura)
├── receiving.db, receiving_photos/, receiving_index.json  # Приёмка на РЦ (на проде /kultura)
├── nomenclature_cache.json # Кэш номенклатуры iiko (24ч диск + 15 мин память)
├── olap_all_fields.json    # Справочник OLAP-полей продаж (снимок /columns 2025-10-18; конструктор читает копию в resources/)
├── beer_report.json, kegs_products.json, keg_mapping.json
├── cache/
│   ├── nomenclature__products.xml  # iiko /products XML (баркоды для ЧЗ)
│   ├── nomenclature_full.json      # OLAP nomenclature
│   ├── kitchen_report.json, store_operations_report.json
│   └── ...
└── .chz_refresh_lock_YYYY-MM-DD     # Atomic lock-файл (создаётся scheduler'ом)
   .open_check_lock_YYYY-MM-DD       # Atomic lock-файл (создаётся scheduler'ом)
   .receiving_index_lock_YYYY-MM-DD  # Утреннее обновление индекса приёмки
```

**Persistence на Selectel:** docker volume `/srv/beer/data → /app/data` + `/srv/beer/chz_debug → /app/chz_test/debug`. Логика deduplicate'нных путей реализована в [core/storage_paths.py](../core/storage_paths.py) через `PERSISTENT_DATA_DIR=/kultura`.

### Отдельные приложения и службы

- **[menu_tool/](../menu_tool/)** — standalone Flask на `127.0.0.1:5050` для печати пивных карточек A4 через Playwright (PDF-вектор для печати, PNG-растр для соцсетей). **Не деплоится** на прод — Chromium ест ~150-200 МБ. См. [menu_tool/README.md](../menu_tool/README.md).
- **[chz_test/](../chz_test/)** — ЧЗ-клиент (`chz.py` для бар-ПК с CryptoPro+Rutoken) + утилиты отладки (`probe_gtin.py`, `suggest_barcode_fixes.py`, `export_bartender_list.py`). См. [chz-stock-integration.md](chz-stock-integration.md).
- **Гостевой бот @kult_taplist_bot** — [core/taplist_polling.py](../core/taplist_polling.py) внутри сайта (long polling). [telegram_webhook.py](../telegram_webhook.py) и [telegram_bot.py](../telegram_bot.py) в корне — наследие: первый только загружается сайтом и умеет краны, второй не запускается ([telegram-bots.md](telegram-bots.md), раздел 7).

---

## Архитектурная схема

```
┌────────────────────────────────────────────────────────────────┐
│  Selectel Cloud Server (https://beerkultura.ru, 139.100.200.92)│
│                                                                │
│  Caddy (reverse proxy + TLS) --> gunicorn --workers 2          │
│                                       |                        │
│  +------------------------------------+----------------------+ │
│  |  Flask App (app.py)                                       | │
│  |  +- 11 blueprints (routes/__init__.py)                    | │
│  |  +- Шедулеры (daemon-threads):                            | │
│  |  |   * chz_scheduler — 03:00 МСК + atomic lock            | │
│  |  |   * open_check_scheduler — 14:59 МСК + atomic lock     | │
│  |  |   * receiving_scheduler — 07:30 МСК + atomic lock      | │
│  |  +- Telegram webhook handlers (open_check_bp, misc_bp)    | │
│  +------------------------------------------------------------+ │
│                                                                │
│  Docker volumes (persistent):                                  │
│   /srv/beer/data --> /app/data                                 │
│   /srv/beer/chz_debug --> /app/chz_test/debug                  │
+----------------------------------------------------------------+
                         |
   +---------------------+--------------------+
   |                                          |
   v                                          v
+----------------+              +-----------------------+
| iiko API       |              | Бар-ПК (Tailscale)    |
| - OLAP v2      |              | 100.98.149.108        |
| - cashshifts   |              | - CryptoPro + Rutoken |
| - attendance   |              | - chz.py (dispenser)  |
| - /products XML|              +----+------------------+
+----------------+                   |
                                     | SSH/SFTP
                              +------+---------------+
                              | Честный Знак API     |
                              | - dispenser/tasks    |
                              | - mods/list (КПП/бар)|
                              +----------------------+

   v (через aiogram + sync requests)
+----------------------------------------------------------------+
| Telegram                                                       |
| - @kult_taplist_bot    — гостевой: краны, подписка, отзывы     |
|   (внутри сайта, long polling, docs/telegram-bots.md)          |
| - @kultura_open_bot    — Open-check: касса 14:59, тревоги,     |
|   отзывы (внутри сайта, long polling)                          |
| - @MCPkulturabot       — ИИ-помощник владельца: сервер бота в  |
|   Амстердаме (kultura_bot/engine, long polling, Claude API,    |
|   к сайту — по MCP и /api/bot/*, docs/kultura-bot.md);         |
|   графики с мини-приложением /tg/chart шлёт сайт               |
|   (docs/tg-miniapp.md)                                         |
+----------------------------------------------------------------+
```

---

## Внешние интеграции

| Сервис | Назначение | Где конфигурируется |
|---|---|---|
| **iiko API** | Продажи (OLAP), кассовые смены, посещения сотрудников, номенклатура (баркоды через XML) | env `IIKO_SERVER/PORT/LOGIN/PASSWORD`, [core/iiko_api.py](../core/iiko_api.py) |
| **Честный Знак** | Маркировка пива/безалк/соков, сроки годности по партиям, привязка к КПП баров. Доступ — через бар-ПК с CryptoPro+Rutoken | env `REMOTE_USER/HOST/PASS`, [chz_test/chz.py](../chz_test/chz.py), [core/chz_scheduler.py](../core/chz_scheduler.py); названия новинок для приёмки — команда `product-info` ([core/receiving_chz.py](../core/receiving_chz.py)) |
| **Telegram** | Три бота — [telegram-bots.md](telegram-bots.md): гостевой @kult_taplist_bot (краны, подписка, отзывы, рассылки гостям) + Open-check @kultura_open_bot (касса в 14:59, тревоги, отзывы, сообщения владельцу) + ИИ-помощник владельца @MCPkulturabot ([kultura-bot.md](kultura-bot.md)) и его графики с мини-приложением `/tg/chart` ([tg-miniapp.md](tg-miniapp.md)) | env `TELEGRAM_BOT_TOKEN`, `TELEGRAM_OPEN_CHECK_BOT_TOKEN`, `TELEGRAM_GROUP_CHAT_ID`, `TELEGRAM_ALARM_CHAT_IDS`; бухгалтерии о разборе приёмок — `RECEIVING_NOTIFY_CHAT_IDS`; @MCPkulturabot — токен на странице `/admin/mcp`, раздел «Бот» (запасной путь `TELEGRAM_MCP_BOT_TOKEN`) |
| **Claude API (Anthropic)** | Бот @MCPkulturabot: ответы модели Claude. Запросы идут только с сервера бота в Амстердаме (сайт в России, API Anthropic оттуда недоступен); инструменты сайта бот вызывает по MCP ([kultura-bot.md](kultura-bot.md)) | ключ — страница `/admin/mcp`, раздел «Бот» (запасной путь `KULTURA_BOT_ANTHROPIC_KEY`), сервер бота берёт его у сайта; установка сервера — «Команда установки» там же; модель, усилие, дневной предел — [kultura_bot/settings.py](../kultura_bot/settings.py) |
| **Tailscale** | Mesh-сеть до бар-ПК (`100.98.149.108`) | На сервере и бар-ПК как daemon |

---

## Ключевые конвенции и инварианты

1. **Дата `to` в OLAP — EXCLUSIVE.** Везде добавляется `+1 день` перед вызовом iiko. Cashshifts — наоборот, inclusive.
2. **AuthUser, не WaiterName** — для агрегированных метрик сотрудников (waiters заполняется только для заказов с столиками).
3. **Имена сотрудников** — word-set intersection (фамилия-имя vs имя-фамилия) в [core/employee_analysis.py](../core/employee_analysis.py).
4. **BAR_NAME_MAPPING vs IIKO_NAME_TO_KEY** — кассовые смены и OLAP отдают разные имена точек («Пивная культура» vs «Кременчугская»). См. [lessons.md](lessons.md).
5. **Atomic-write для JSON** — все mutable JSON-файлы (`taps_data.json`, `plansdashboard.json`, `meeting_notes.json`, subscribers) пишутся через tmp+fsync+`os.replace`, защищены `portalocker` cross-worker и `threading.Lock` in-process.
6. **Шедулеры под `--workers 2`** — каждый daemon-thread защищён atomic lock-файлом `data/.XXX_lock_YYYY-MM-DD` (`O_CREAT|O_EXCL`), чтобы один воркер взял задачу, другой тихо вышел.
7. **Кеши OLAP** — `DASHBOARD_OLAP_CACHE` (TTL 10 мин) в [extensions.py](../extensions.py). Конструктор отчётов держит свой кэш ответов в [core/olap_client.py](../core/olap_client.py) (10 мин; ключ — вся серия запросов отчёта; до 1 000 000 значений на процесс): его ответы бывают десятки мегабайт.
8. **Без эмодзи** в коде/UI/документации (см. [.claude/CLAUDE.md](../.claude/CLAUDE.md)).

---

## Основные endpoints (резюме)

| Группа | Endpoint | Метод | Модуль |
|---|---|---|---|
| Dashboard | `/api/dashboard-analytics` | POST | [dashboard.md](dashboard.md) |
| Dashboard | `/api/plans/export` | GET (xlsx) | [venues-plans.md](venues-plans.md) |
| Dashboard | `/api/venues`, `/api/weeks` | GET | overview |
| Employee | `/api/employee-analytics`, `/api/bonus-calculate`, `/api/kpi-calculate` | POST | [employee.md](employee.md) |
| Analysis | `/api/packaging`, `/api/draft-kegs`, `/api/draft-analyze`, `/api/discount-analyze` | POST | [abc-xyz-analysis.md](abc-xyz-analysis.md), [draft.md](draft.md), [guests.md](guests.md) (§16 Акции) |
| Taps | `/api/taps/<bar>`, `/api/taps/<bar>/start|stop|replace` | GET/POST | [taps.md](taps.md) |
| Stocks | `/api/stocks/taplist|kitchen|bottles|order-board|expiry` | GET | [stocks.md](stocks.md) |
| Stocks | `/api/chz/stock|refresh|refresh/status` | GET/POST | [chz-stock-integration.md](chz-stock-integration.md) |
| Orders | `/api/orders/draft`, `/api/orders/send`, `/api/orders`, `/api/orders/<id>/received|close|cancel` | GET/POST | [orders.md](orders.md) |
| Suppliers | `/api/suppliers`, `/api/suppliers/<name>`, `/api/suppliers/<name>/aliases` | GET/PUT/DELETE/POST | [suppliers.md](suppliers.md) |
| Receiving | `/api/receiving`, `/api/receiving/<id>/scan`, `/api/receiving/<id>/close`, `/api/receiving/review`, `/api/receiving/barcodes/refresh` | GET/POST/PUT/DELETE | [receiving.md](receiving.md) |
| Expiration | `/api/expiration/board?bars=...` | GET | [expiration.md](expiration.md) |
| Explorer | `/api/explorer/columns`, `/values`, `/report`, `/export`, `/presets`, `/saved` | GET/POST/DELETE | [explorer.md](explorer.md) |
| Open-check | `/api/admin/open-check/run-now`, `/telegram/openbot/*` | POST/GET | [open-check-bot.md](open-check-bot.md) |
| Графики бота (Telegram) | `/tg/chart`, `/api/tg/charts/<id>` (только `Authorization: tma <initData>`) | GET | [tg-miniapp.md](tg-miniapp.md) |
| Сервер бота @MCPkulturabot | `/api/bot/config`, `/api/bot/link`, `/api/bot/actor/<id>`, `/api/bot/report`, вопросы со страницы `/api/bot/web/*` (только ключ сервера бота) | GET/POST | [kultura-bot.md](kultura-bot.md) |
| Страница kultura.research | `/research`, `/api/research/threads[/<id>]`, `/api/research/ask`, `/api/research/questions/<id>[/stop]` (администратор) | GET/POST/DELETE | [research-page.md](research-page.md) |

---

## Changelog

- **2026-11-09** — страница kultura.research (`/research`, blueprint `research_bp`): вопросы боту из браузера; очередь —
  `kultura_bot/web.py`, отвечает сервер бота в Амстердаме по `/api/bot/web/*` ([research-page.md](research-page.md)).
- **2026-10-19 (2)** — Бот @MCPkulturabot переехал на сервер в Амстердаме: `kultura_bot/engine/` (служба `kultura-bot`, установка и самообновление — `kultura_bot/deploy/`), к сайту — по MCP и API `/api/bot/*` (blueprint `bot_api_bp`); `app.py` бота больше не запускает, сайт к Anthropic не обращается ([kultura-bot.md](kultura-bot.md)).
- **2026-10-19** — Бот @MCPkulturabot в репозитории: папка `kultura_bot/` (Claude API, инструкции бота и агентов, настройки, графики из `core/tg_*` — в `kultura_bot/charts/`), запуск из `app.py` в одном воркере, внешняя интеграция Claude API ([kultura-bot.md](kultura-bot.md)).
- **2026-10-18** — Графики бота @MCPkulturabot: blueprint `tg_miniapp_bp` (`/tg/chart`, `/api/tg/charts/<id>`), модули `core/tg_*`, таблица `tg_charts` в `mcp.db`, PNG в Chromium ([tg-miniapp.md](tg-miniapp.md)).
- **2026-10-03** — Приёмка на РЦ: blueprint `receiving_bp`, модули `core/receiving_*`, шедулер индекса iiko, данные `receiving.db`/`receiving_photos/`/`receiving_index.json`, Telegram бухгалтерии ([receiving.md](receiving.md)).
- **2026-05-28** — Полная ревизия. Документация консолидирована в `docs/`. Добавлены: Selectel-деплой, atomic locks под gunicorn 2-workers, WAL для shifts.db, отдельные модули explorer/expiration/open-check, menu_tool как standalone. Удалены: упоминания удалённого menu-модуля и render.yaml-деплоя.
- **2026-03-27** — Создан overview.md с описанием 8 blueprints, 20+ core-модулей, render.yaml-деплоя.
