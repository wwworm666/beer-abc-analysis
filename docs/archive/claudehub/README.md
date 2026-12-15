# ClaudeHub — архив (2026-12-15)

Решение владельца 2026-12-15: ClaudeHub убран из бота kultura.research и с сайта. Причины —
медленный, с кучей ошибок и сомнительной безопасностью. Бот возвращён на официальный ключ
OpenAI (Responses API, `kultura_bot/engine/astra.py`).

Подробности, цифры из журнала бота и что именно убрано — `docs/archive/kultura-claudehub.md`.

## Отложено, не удалено

Владелец: «пока всё в архив, не удаляй — просто деактивируй, вырежи и отложи». Поэтому файлы
перенесены сюда `git mv` с той же раскладкой, что была в репозитории (история каждого файла
сохраняется: `git log --follow docs/archive/claudehub/<путь>`). Отсюда они не работают:

- сервер бота ставит только папку `kultura_bot/` — модулей шлюза в ней нет;
- CI и автодеплой запускают `pytest tests` — тесты отсюда не собираются;
- сайт и бот их не импортируют.

`docs/archive/claudehub.zip` — тот же набор одним файлом (снимок на момент уборки).

## Что в архиве

| Путь | Что было |
|---|---|
| `kultura_bot/engine/gateway.py` | каталог четырёх моделей, адреса `api.claudehub.fun`, тарифы из каталога шлюза, ошибки внутри HTTP 200 |
| `kultura_bot/engine/gateway_client.py` | адаптер шлюза к циклу бота: Anthropic Messages потоком и Chat Completions |
| `kultura_bot/engine/gateway_stream.py` | разбор потока Anthropic через шлюз, «незавершённый поток» |
| `kultura_bot/engine/local_search.py` | локальный поиск функций `kultura_find_tools` (у шлюза не было серверного поиска) |
| `scripts/claudehub_roundtrip.py`, `scripts/claudehub_compare.py` | живая проверка и сравнение моделей через шлюз |
| `tests/test_kultura_gateway*.py`, `test_kultura_local_search.py`, `test_kultura_model_selection.py`, `test_kultura_native_stream.py`, `test_kultura_stream_diagnostics.py` | тесты шлюза, поиска, выбора модели |
| `tests/test_research_page_gateway_recovery.py` | вырезанные из `tests/test_research_page.py` тесты возобновления вопроса после сбоя шлюза |
| `docs/kultura-claudehub.md` | прежняя документация подключения (её текст есть и в `docs/archive/kultura-claudehub.md`) |

## Если когда-нибудь понадобится вернуть

Файлы одни не заработают: общий код бота с 2026-12-15 их не вызывает (выбор провайдера,
повторы шлюза, очередь продолжения вопросов, ключ ClaudeHub на `/admin/mcp` убраны). Последнее
состояние `main` с ClaudeHub в коде — коммит `30cf677` (2026-12-15, до слияния уборки): там все
общие файлы в рабочем виде (`service.py`, `agent.py`, `providers.py`, `web.py`, `credentials.py`,
страницы Research и «Доступ агентов»).

Возвращать ClaudeHub не рекомендуется. Другая модель — только через официальный ключ её
провайдера.
