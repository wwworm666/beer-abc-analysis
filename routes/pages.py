from flask import Blueprint, redirect, render_template, request
from extensions import BARS, APP_VERSION

pages_bp = Blueprint('pages', __name__)


@pages_bp.route('/')
def index():
    """Главная — личная страница «Я» (`/me`).

    Редирект, а не второй `render_template`: у страницы остаётся ОДИН
    канонический адрес. Иначе одна и та же страница жила бы по двум адресам —
    подсветка активного пункта меню сравнивает href со `location.pathname` и на
    `/` погасла бы, закладки и история разъехались бы на две ветки, а любая
    правка ссылок требовала бы помнить про оба адреса.

    302, а не 301: 301 браузеры кэшируют бессрочно, и вернуть главную назад
    было бы нельзя без чистки кэша у каждого. Дашборд никуда не делся — он и
    раньше жил на `/dashboard`, ссылка в меню ведёт туда.
    """
    return redirect('/me')


@pages_bp.route('/packaging')
def packaging():
    """ABC/XYZ анализ фасовки: корзины действий, все категории, все позиции.

    app_version нужен шаблону для кэш-бастинга своих packaging.css и
    packaging.js — без него правки вёрстки не доезжают до браузеров
    (docs/lessons.md). Прежний шаблон index.html отсюда больше не рендерится:
    страница пересобрана в оформлении «Розлива» (docs/abc-xyz-analysis.md).
    """
    return render_template('packaging.html', bars=BARS, app_version=APP_VERSION)


@pages_bp.route('/kitchen')
def kitchen():
    """Кухня — ABC/XYZ и потери: клон «Фасовки» про еду (группа iiko «ЕДА»).

    Стили и разметка общие с /packaging (docs/kitchen.md): шаблон подключает
    packaging.css, а свой kitchen.js рисует ответ /api/kitchen.
    """
    return render_template('kitchen.html', bars=BARS, app_version=APP_VERSION)


@pages_bp.route('/draft')
def draft():
    """Розлив — ABC/XYZ и потери (до 2026-09-19 «Анализ проливов»): кеги, бармены
    и баланс склада на одном экране.

    app_version нужен шаблону для кэш-бастинга своих draft.css и draft.js —
    без него правки вёрстки не доезжают до браузеров (docs/lessons.md).
    """
    return render_template('draft.html', bars=BARS, app_version=APP_VERSION)


@pages_bp.route('/waiters')
def waiters_redirect():
    """Анализ по барменам слит в «Розлив» (/draft, тогда «Анализ проливов»), вкладка «По барменам».

    Обе страницы жили над одним отчётом iiko по розливу и считали одно и то же, только
    литры по-разному: /draft берёт их из проводок, а /waiters перемножал порции на объём
    из названия блюда. Теперь разрез по людям считается из тех же данных, что и по кегам.
    301 для старых ссылок и закладок — тот же приём, что у /discounts и /schedule/edit.
    """
    return redirect('/draft#bartenders', code=301)


@pages_bp.route('/discounts')
def discounts_redirect():
    """Анализ акций слит в «Маркетинг» (/guests), вкладка «Акции».

    Оставляем 301 для старых ссылок и закладок — тот же приём, что у
    /schedule/edit. Прежний режим RFM жил по ?mode=rfm; RFM-сегментация теперь
    одна и живёт на вкладке #rfm, поэтому старый режим ведём прямо на неё.
    """
    if request.args.get('mode') == 'rfm':
        return redirect('/guests#rfm', code=301)
    return redirect('/guests#promo', code=301)


def _tap_bars():
    """Бары и число кранов — из TapsManager.BARS_CONFIG (один источник на все страницы кранов)."""
    from core.taps_manager import TapsManager
    return [{'id': bar_id, 'name': config['name'], 'taps': config['taps']}
            for bar_id, config in TapsManager.BARS_CONFIG.items()]


@pages_bp.route('/taps')
def taps():
    """Главная страница управления кранами - выбор бара"""
    return render_template('taps_main.html', bars=_tap_bars(), app_version=APP_VERSION)


@pages_bp.route('/taps/untappd')
def taps_untappd():
    """Связи кег с карточками Untappd: предложения ИИ-агента, «Верно» и «Не то»
    администратора (API /api/untappd/*, core/untappd_live, docs/untappd-links.md).
    Статический путь главнее /taps/<bar_id>."""
    return render_template('taps_untappd.html', app_version=APP_VERSION)


@pages_bp.route('/stocks')
def stocks():
    """Страница управления стоками и формирования заказов"""
    return render_template('stocks.html', bars=BARS)


@pages_bp.route('/suppliers')
def suppliers():
    """Справочник поставщиков: алиасы, сроки и дни поставки, кратность"""
    return render_template('suppliers.html')


@pages_bp.route('/employee')
def employee_dashboard():
    """Страница детального дашборда по сотруднику.

    Бар и период — общая полоса сайта (шаблон объявляет kultura_strip, сервер —
    core/scope.build_strip): своих календарей и списка баров у страницы нет, анализ считается
    сразу при выборе сотрудника и смене бара или периода (docs/employee.md).
    """
    return render_template('employee.html')


@pages_bp.route('/salary')
def salary_page():
    """Страница расчёта ЗП сотрудников (премии + штрафы + KPI + часы)"""
    from core.salary_gsheet import writes_enabled
    from core.salary_scheduler import nightly_active
    return render_template('bonus.html', google_writes=writes_enabled(),
                           google_nightly=nightly_active())


@pages_bp.route('/goals')
def goals_page():
    """Цели месяца — памятка для персонала: план выручки по дням + KPI-цели
    по каждой точке. Собирается из готовых данных (daily_plans + kpi_targets),
    ничего не считает заново. Чтобы в начале месяца скинуть смене её цифры."""
    return render_template('goals.html', app_version=APP_VERSION)


@pages_bp.route('/bonus')
def bonus_redirect():
    return redirect('/salary')


@pages_bp.route('/kpi')
def kpi_redirect():
    return redirect('/salary')


@pages_bp.route('/dashboard')
def dashboard():
    """Страница аналитического дашборда.

    Бар и период — общая полоса сайта (templates/dashboard/base.html объявляет её через
    kultura_strip, сервер — core/scope.build_strip): живые данные iiko, рабочие сутки до 06:00
    МСК; без выбора за последний час — эта неделя (ответ владельца Р2, 2026-11-01).
    """
    return render_template('dashboard.html', bars=BARS, app_version=APP_VERSION)


@pages_bp.route('/monthly-report')
def monthly_report_page():
    """Отдельная страница «Месячный отчёт» (помесячная динамика метрик за год)"""
    return render_template('monthly_report.html', app_version=APP_VERSION)


def _taps_bar_strip(bar_id):
    """Полоса «Бар и период» страницы бара: бар страницы — из адреса (/taps/bar2), как ?bar=.

    План единого виджета (docs/planning/period-widget-rollout.md, этап 6): страница «на сейчас»
    по одному бару. Бар задан путём, поэтому полоса строится здесь, а не в шаблоне: сервер сразу
    рисует её с баром страницы (без мигания и без ?bar= в адресе), а scope_strip.js делает этот
    бар общим баром сайта, как бар из ссылки (barSource 'url'). Остальное — как у
    kultura_strip(mode='now', bar_mode='single').
    """
    from core.auth_guard import current_user
    from core.scope import build_strip
    from core.venues_config import bar_key

    args = request.args.to_dict()
    args['bar'] = bar_key(bar_id) or ''
    user = current_user()
    return build_strip(user.get('id') if user else None, args, request.cookies,
                       mode='now', bar_mode='single')


@pages_bp.route('/taps/<bar_id>')
def taps_bar(bar_id):
    """Страница управления кранами конкретного бара (бар в полосе — из адреса, _taps_bar_strip)."""
    bars = _tap_bars()
    bar_info = next((bar for bar in bars if bar['id'] == bar_id), None)
    if bar_info is None:
        return "Бар не найден", 404
    return render_template('taps_bar.html',
                         bar_id=bar_id,
                         bar_name=bar_info['name'],
                         tap_count=bar_info['taps'],
                         bars=bars,
                         strip=_taps_bar_strip(bar_id),
                         app_version=APP_VERSION)


@pages_bp.route('/schedule')
def schedule():
    """График смен — единая страница: просмотр + редактирование (кисть смен и
    выходных), планы/факты, пожелания, реестр. Прежняя /schedule/edit слита сюда."""
    return render_template('schedule.html', app_version=APP_VERSION)


@pages_bp.route('/schedule/edit')
def schedule_edit():
    """Редактор слит в /schedule — оставляем редирект для старых ссылок/закладок."""
    return redirect('/schedule', code=301)


@pages_bp.route('/dashboard/widget')
def widget():
    """Страница PWA виджета выручки"""
    return render_template('widget/revenue_widget.html')
