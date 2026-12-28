"""Форма ЗП в Chromium. Все ответы идут из Flask или локальных заглушек."""
from pathlib import Path
from urllib.parse import urlsplit

from flask import Flask, render_template
import pytest

from core import scope
from tests.first_cycle_browser import activate, browser_context, check_notice


@pytest.mark.parametrize('width', [390, 1280])
def test_salary_retry_and_verified_empty_period(monkeypatch, width):
    repo = Path(__file__).resolve().parents[1]
    app = Flask('salary_browser', template_folder=str(repo / 'templates'),
                static_folder=str(repo / 'static'))
    monkeypatch.setattr(scope, '_current_user_id', lambda: 7)
    scope.init_scope(app)
    app.add_url_rule('/salary', 'salary', lambda: render_template('bonus.html'))
    client = app.test_client()
    failure = {'error': 'KPI · карты лояльности iiko — нет ответа.',
               'source_status': 'unavailable', 'source': 'KPI · карты лояльности iiko'}
    hours = [{'employee_name': 'Тест', 'total_hours': 5, 'day_shifts': 0, 'total_pay': 1500,
              'roles': [{'role_name': 'бармен', 'hours': 5, 'pay': 1500}]}]
    status = {'kpi': 'failed', 'employees': hours}
    exports = []

    def handle(route):
        url = urlsplit(route.request.url)
        if url.netloc != 'salary.test':
            return route.abort()
        if url.path in ('/api/bonus-calculate', '/api/kpi-calculate'):
            if url.path == '/api/kpi-calculate' and status['kpi'] == 'failed':
                return route.fulfill(status=503, json=failure)
            body = route.request.post_data_json
            period = {'from': body['date_from'], 'to': body['date_to']}
            if url.path == '/api/kpi-calculate' and status['kpi'] == 'other_month':
                period['from'] = '2000-01-01'
            if status['kpi'] == 'legacy':
                return route.fulfill(json={'employees': [], 'period': period})
            if url.path == '/api/kpi-calculate' and status['kpi'] == 'no_targets':
                return route.fulfill(status=404, json={'source_status': 'empty', 'reason': 'no_targets',
                                                     'period': period, 'shift_revision': None})
            if url.path == '/api/kpi-calculate' and status['kpi'] == 'changed':
                return route.fulfill(json={'source_status': 'ok', 'shift_revision': 'next',
                                           'period': period, 'employees': []})
            return route.fulfill(status=404, json={'source_status': 'empty', 'source': 'Кассовые смены iiko',
                                                   'period': period, 'shift_revision': 'empty'})
        if url.path == '/api/schedule/hours-by-role':
            return route.fulfill(json={'employees': status['employees']})
        if url.path == '/api/schedule/roles':
            return route.fulfill(json=[{'name': 'бармен', 'rate_per_hour': 300}])
        if url.path == '/api/salary/export-gsheet':
            exports.append(route.request.post_data_json)
            return route.fulfill(status=503, json=failure)
        if url.path.startswith('/api/'):
            return route.fulfill(json={'months': {}, 'status': 'connected'})
        with client.get(url.path) as response:
            route.fulfill(status=response.status_code, body=response.data, content_type=response.content_type)

    with browser_context(width, salary=True) as context:
        page = context.new_page()
        page.route('**/*', handle)
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.goto('http://salary.test/salary')
        retry = page.locator('#salary-retry')
        google = page.locator('#export-gsheet-btn')
        mobile_google = page.locator('[data-export="export-gsheet-btn"]')
        retry.wait_for()
        assert 'лояльности' in page.inner_text('#salary-source-message')
        assert google.is_disabled() and mobile_google.is_disabled() and not exports
        assert not page.is_visible('#results')
        check_notice(page, page.locator('#salary-status'))
        status['kpi'] = 'legacy'
        activate(page, retry)
        page.wait_for_selector('#salary-source-message:has-text("нет подтверждённых данных")')
        assert google.is_disabled() and mobile_google.is_disabled() and not exports
        status['kpi'] = 'other_month'
        retry.click()
        page.wait_for_selector('#salary-source-message:has-text("период ответа")')
        assert google.is_disabled() and mobile_google.is_disabled() and not exports
        status['kpi'] = 'changed'
        retry.click()
        page.wait_for_selector('#salary-source-message:has-text("смены iiko изменились")')
        assert google.is_disabled() and mobile_google.is_disabled() and not exports
        status['kpi'] = 'no_targets'
        retry.click()
        page.wait_for_selector('#results.active')
        assert page.is_visible('#kpi-notice')
        assert 'Нет KPI-целей' in page.inner_text('#kpi-notice')
        assert 'Тест' in page.inner_text('#results')
        assert '1500' in ''.join(page.inner_text('#card-total-0').split())
        assert google.is_enabled() and mobile_google.is_enabled()
        if width < 600:
            page.click('#export-trigger')
            mobile_google.click()
        else:
            google.click()
        retry.wait_for()
        assert len(exports) == 1
        assert exports[0]['employees'][0]['hours_by_role'] == {'бармен': 5}
        assert page.is_visible('#results') and google.is_disabled() and mobile_google.is_disabled()
        assert 'лояльности' in page.inner_text('#salary-source-message')
        assert 'расчёт от' in page.inner_text('#salary-source-message').lower()
        status['kpi'] = 'empty'
        retry.click()
        page.wait_for_function("!document.getElementById('export-gsheet-btn').disabled")
        assert not page.is_visible('#kpi-notice')
        assert '1500' in ''.join(page.inner_text('#card-total-0').split())
        status['kpi'] = 'failed'
        page.evaluate('calcRunner.now()')
        retry.wait_for()
        assert page.is_visible('#results') and google.is_disabled()
        status.update(kpi='empty', employees=[])
        retry.click()
        page.wait_for_selector('#empty-message.active')
        assert google.is_disabled() and not page.is_visible('#results')
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
        assert not errors
