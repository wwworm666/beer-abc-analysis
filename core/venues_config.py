"""
Бары сети «Культура» (Санкт-Петербург) — одна таблица на весь сайт.

## Что это

SITE_BARS — единственное место, где перечислены бары и всё, что про каждый бар знает сайт:
имена (на сайте, в iiko, в кассе, в целях KPI), номер bar1…, краны, склад iiko, КПП для
Честного знака, кассы, организация на Яндекс Картах, датчики Tuya, слова для постов.
Остальные модули строят свои словари из неё (VENUES, PHYSICAL_VENUES, IIKO_NAME_TO_KEY,
taps_manager.BARS_CONFIG, taplist.BAR_NAMES, employee_plans.BAR_NAME_MAPPING, MCP...).

Новый бар = новая строка здесь + данные на сайте (планы, цели KPI, краны). Чек-лист —
docs/venues-plans.md, раздел «Как добавить бар». Тест tests/test_bar_table.py следит, чтобы
ключи баров не перечислялись в коде мимо этой таблицы.

## Поля строки

    key           ключ бара: планы, дашборд, гости, график (venue_key)
    bar_id        bar1… — краны, таплист, фиды Яндекса, доска сроков
    name          имя на сайте
    short         короткое имя: полоса выбора, контент-план, отзывы, графики
    short_staff   короткое имя у персонала: график смен, бот открытия, цели и бонусы
                  (у Варшавской владелец пишет «Варш», на сайте — «Вар»)
    iiko_name     склад iiko и разрез «Со склада» (Store.Name) в OLAP
    cash_name     группа касс iiko: кассовые смены, прайс подразделения (у Кременчугской
                  касса называется «Пивная культура»)
    kpi_name      ключ бара в целях KPI (kpi_targets.json, /goals, /bonus)
    aliases       другие написания бара на сайте (bar_key их понимает)
    cash_aliases  старые имена точек из посещаемости и касс (employee_plans.BAR_NAME_MAPPING)
    full_name, address   подписи карточек
    where         бар во фразе поста: «Пятничный таплист на Лиговском!»
    post_name     бар в строке поста «Сегодня на N кране «…»»
    taps          число кранов (страницы /taps)
    store_id      UUID склада iiko: остатки, приходы, сроки годности
    kpp           КПП бара для Честного знака; None — не задан (партий ЧЗ по бару не знаем)
    pos_ids       pointOfSaleId касс бара — резерв бота открытия, если iiko отдал неполный
                  список касс (core/open_check_bot.py); пусто — бот выучит id сам
    yandex_org_id номер организации на Яндекс Картах (из ссылки на карточку); None — нет
    tuya_devices  id датчиков температуры Tuya в баре
    opened        дата открытия нового бара (ISO) — до неё у бара нет продаж и плана;
                  None — бар работает давно
"""

# ---------------------------------------------------------------- таблица баров сайта

# Подпись всей сети — одна на сайт (ответ владельца Р6, 2026-11-01).
ALL_BARS_LABEL = 'Все бары'
ALL_BARS_HINT = 'вся сеть'

SITE_BARS = [
    {'key': 'bolshoy', 'bar_id': 'bar1',
     'name': 'Большой пр. В.О', 'short': 'ВО', 'short_staff': 'ВО',
     'iiko_name': 'Большой пр. В.О', 'cash_name': 'Большой пр. В.О',
     # «Большой пр В.О.» — цели KPI, «Большой пр. В.О.» — примеры бота, «Большой пр В.О» и
     # «Большой пр» — старые имена планов (core/revenue_metrics).
     'kpi_name': 'Большой пр В.О.',
     'aliases': ['Большой пр В.О.', 'Большой пр. В.О.', 'Большой пр В.О', 'Большой пр'],
     'cash_aliases': ['Большой пр В.О.', 'Большой', 'Большой пр', 'Большой проспект',
                      'Пивной бутик Большой', 'В.О.', 'ВО'],
     'full_name': 'Культура - Большой пр. В.О', 'address': 'Большой пр. В.О',
     'where': 'на Васильевском', 'post_name': 'Культуры',
     'taps': 24,
     'store_id': 'a4c88d1c-be9a-4366-9aca-68ddaf8be40d', 'kpp': '780145001',
     'pos_ids': ['1bad0cb6-d514-4133-8254-1c19c0ebc32a'],
     'yandex_org_id': 48832698165,                  # «Культура», Большой пр. В.О., 18
     # «Andr» (Андреевский, Васильевский остров) — так датчик назвал владелец.
     'tuya_devices': ['bf8ab757f8944e3d8axvho'],
     'opened': None},
    {'key': 'ligovskiy', 'bar_id': 'bar2',
     'name': 'Лиговский', 'short': 'Лиг', 'short_staff': 'Лиг',
     'iiko_name': 'Лиговский', 'cash_name': 'Лиговский', 'kpi_name': 'Лиговский',
     'aliases': [],
     'cash_aliases': ['Лиговка', 'Пивной бутик Лиговский'],
     'full_name': 'Культура - Лиговский', 'address': 'Лиговский пр.',
     # Бар называется «Культура Каск» (бриф, раздел бара).
     'where': 'на Лиговском', 'post_name': 'Культуры Каск',
     'taps': 24,  # с 2026-11-09; было 12
     'store_id': '91d7d070-875b-4d98-a81c-ae628eca45fd', 'kpp': '781645001',
     'pos_ids': ['842eb54e-9903-48b1-ba58-56a6235a494a'],
     'yandex_org_id': 161689116864,                 # «Каск», Лиговский пр., 271
     'tuya_devices': ['bf3e8e6edadef4fe3c6duz'],    # «lig»
     'opened': None},
    {'key': 'kremenchugskaya', 'bar_id': 'bar3',
     'name': 'Кременчугская', 'short': 'Крем', 'short_staff': 'Крем',
     'iiko_name': 'Кременчугская', 'cash_name': 'Пивная культура', 'kpi_name': 'Кременчугская',
     'aliases': [],
     'cash_aliases': ['Пивной бутик', 'Пивной бутик Кременчугская', 'Кременчуг'],
     'full_name': 'Культура - Кременчугская', 'address': 'ул. Кременчугская',
     'where': 'на Кременчугской', 'post_name': 'Культуры',
     'taps': 12,
     'store_id': '1239d270-1bbe-f64f-b7ea-5f00518ef508', 'kpp': '784201001',
     'pos_ids': ['9ad18ed4-e837-4d3f-90ba-1bcbd2749320'],
     'yandex_org_id': 31434555884,                  # «Культура», Кременчугская ул., 11 к1
     'tuya_devices': ['bf0ce7ccba0473fc0ecc0i'],    # «krem»
     'opened': None},
    {'key': 'varshavskaya', 'bar_id': 'bar4',
     'name': 'Варшавская', 'short': 'Вар', 'short_staff': 'Варш',
     'iiko_name': 'Варшавская', 'cash_name': 'Варшавская', 'kpi_name': 'Варшавская',
     'aliases': [],
     'cash_aliases': ['Варшавка', 'Пивной бутик Варшавская'],
     'full_name': 'Культура - Варшавская', 'address': 'ул. Варшавская',
     'where': 'на Варшавской', 'post_name': 'Культуры',
     'taps': 24,  # с 2026-11-09; было 12
     'store_id': '1ebd631f-2e6d-4f74-8b32-0e54d9efd97d', 'kpp': '781045001',
     # Касса №50 (2026-06-17 «пропадала» из /corporation/groups, см. docs/lessons.md).
     'pos_ids': ['f4099015-5072-4652-a10c-e5638ca1dd53'],
     'yandex_org_id': 149836365055,                 # «Культура», Варшавская ул., 6 к1
     'tuya_devices': ['bf0f60c862cdea3c6ef4ns'],    # «varsh»
     'opened': None},
    # Открыт 2026-12-11 (ответ владельца 2026-12-12: имя, короткое имя и фраза — «Марата»,
    # 12 кранов, кухня есть). Склад и касса в iiko — «Паб Культура Марата» (сверено по OLAP
    # и кассовым сменам 11.12.2026, склад — по Account.Id проводок). Пока не заданы: КПП для
    # Честного знака, датчик Tuya, касса для резерва бота открытия (бот выучит её сам).
    # См. docs/venues-plans.md, «Как добавить бар».
    {'key': 'marata', 'bar_id': 'bar5',
     'name': 'Марата', 'short': 'Марата', 'short_staff': 'Марата',
     'iiko_name': 'Паб Культура Марата', 'cash_name': 'Паб Культура Марата', 'kpi_name': 'Марата',
     'aliases': ['Культура Марата'],
     'cash_aliases': [],
     'full_name': 'Культура - Марата', 'address': 'ул. Марата',
     'where': 'на Марата', 'post_name': 'Культуры',
     'taps': 12,
     'store_id': '6ecb6650-3a37-441d-9c6d-5cfae1540eee', 'kpp': None,
     'pos_ids': [],
     'yandex_org_id': 166662899489,                 # «Культура», Социалистическая ул., 21 (YES Марата)
     'tuya_devices': [],
     'opened': '2026-12-11'},
]

# Ключи баров в порядке сети (порядок показа везде на сайте).
PHYSICAL_VENUES = [b['key'] for b in SITE_BARS]

# Номера bar1… в том же порядке.
BAR_IDS = tuple(b['bar_id'] for b in SITE_BARS)

# ---------------------------------------------------------------- производные словари

# Маппинг: ключ -> карточка заведения (дашборд, /api/venues, гости, температура).
VENUES = {
    b['key']: {
        'key': b['key'],
        'name': b['name'],
        'full_name': b['full_name'],
        'icon': '',  # Эмодзи удалены для совместимости с Windows
        'address': b['address'],
        'taps': b['taps'],
        'order': i,
    }
    for i, b in enumerate(SITE_BARS, start=1)
}
VENUES['all'] = {
    'key': 'all',
    'name': 'Все заведения',
    'full_name': 'Все заведения (сводно)',
    'icon': '',
    'address': 'Все бары',
    # Краны всей сети — сумма по барам, а не число руками: поменяли краны бара — итог следует.
    'taps': sum(b['taps'] for b in SITE_BARS),
    'order': 0,
}

# Список ключей в порядке отображения
VENUE_KEYS_ORDERED = ['all'] + PHYSICAL_VENUES

# Маппинг: название склада в iiko (OLAP Store.Name) -> ключ в системе
IIKO_NAME_TO_KEY = {b['iiko_name']: b['key'] for b in SITE_BARS}

# Маппинг: ключ -> название склада в iiko (для 'all' запрашиваем все бары)
KEY_TO_IIKO_NAME = {**{b['key']: b['iiko_name'] for b in SITE_BARS}, 'all': None}


# ---------------------------------------------------------------- написания бара
#
# Общий выбор бара (план единого виджета, раздел 4.2): страница получает таблицу в
# настройках полосы и передаёт ключ; старые значения сводятся к ключу через bar_key().
# Номер точки графика берётся из базы смен по locations.venue_key, поэтому здесь его нет.

# Все написания «всей сети» на сайте (опись 2026-11-01): ключ дашборда, «Общая» склада и
# розлива, пустое значение раздела «Гости».
_ALL_SPELLINGS = {'', 'all', 'total', 'общая', 'все бары', 'вся сеть', 'все заведения', 'все точки'}


def _norm(text):
    return ' '.join(str(text).strip().lower().replace('ё', 'е').split())


_BAR_BY_SPELLING = {}
for _bar in SITE_BARS:
    for _spelling in [_bar['key'], _bar['name'], _bar['iiko_name'], _bar['bar_id']] + _bar['aliases']:
        _BAR_BY_SPELLING[_norm(_spelling)] = _bar['key']


def bar_key(raw):
    """Любое написание бара -> ключ ('bolshoy'…); вся сеть -> ''; неизвестное -> None.

    Понимает ключи, имена сайта и iiko и их варианты («Большой пр В.О.»), bar1… и все
    подписи всей сети («all», «Общая», «Все бары»…). Регистр и лишние пробелы не важны.
    """
    if raw is None:
        return ''
    text = _norm(raw)
    if text in _ALL_SPELLINGS:
        return ''
    return _BAR_BY_SPELLING.get(text)


def site_bar(key):
    """Строка таблицы баров по ключу или None."""
    for bar in SITE_BARS:
        if bar['key'] == key:
            return bar
    return None


def bar_by_id(bar_id):
    """Строка таблицы баров по номеру bar1… или None."""
    for bar in SITE_BARS:
        if bar['bar_id'] == bar_id:
            return bar
    return None


def bar_field(field):
    """{ключ бара: значение поля} в порядке сети — например bar_field('short')."""
    return {b['key']: b[field] for b in SITE_BARS}


def bar_id_field(field):
    """{bar1…: значение поля} в порядке сети — например bar_id_field('name')."""
    return {b['bar_id']: b[field] for b in SITE_BARS}
