"""Общий Chromium для проверок ведомости, заказов и поставщиков."""
import os
from contextlib import contextmanager
from pathlib import Path

import pytest


@contextmanager
def browser_context(width, *, salary=False):
    pw = pytest.importorskip('playwright.sync_api')
    with pw.sync_playwright() as playwright:
        engine = ((os.environ.get('SALARY_TEST_CHROMIUM') if salary else None)
                  or os.environ.get('STOCKS_TEST_CHROMIUM') or playwright.chromium.executable_path)
        if not Path(engine).is_file():
            pytest.skip('Нет тестового Chromium')
        browser = playwright.chromium.launch(executable_path=engine, headless=True, args=['--no-sandbox'])
        try:
            context = browser.new_context(viewport={'width': width, 'height': 860}, has_touch=width < 600,
                                          service_workers='block')
            yield context
        finally:
            browser.close()


def check_notice(page, notice):
    """Проверяем именно блок выбора и доступность кнопок в обеих темах."""
    original = page.viewport_size
    mobile = original['width'] < 600
    widths = (320, 360, 390, 430) if mobile else (768, 1024, 1280, 1440)
    theme = page.evaluate("document.documentElement.getAttribute('data-theme')")
    try:
        for width in widths:
            page.set_viewport_size(dict(original, width=width))
            for mode in ('light', 'dark'):
                page.evaluate('mode => document.documentElement.dataset.theme = mode', mode)
                assert notice.is_visible()
                issues = notice.evaluate("""box => {
                    const r = box.getBoundingClientRect();
                    const controls = [...box.querySelectorAll('button')];
                    const issues = [];
                    if (box.scrollWidth > box.clientWidth + 1) issues.push('overflow');
                    if (document.documentElement.scrollWidth > innerWidth + 1) issues.push('page');
                    for (const button of controls) {
                        const b = button.getBoundingClientRect();
                        if (!b.width || !b.height || b.left < r.left - 1 || b.right > r.right + 1
                            || b.bottom > r.bottom + 1 || b.top < r.top - 1) issues.push(button.textContent);
                    }
                    return issues;
                }""")
                assert not issues, (width, mode, issues)
    finally:
        page.set_viewport_size(original)
        page.evaluate("""theme => {
            if (theme) document.documentElement.dataset.theme = theme;
            else document.documentElement.removeAttribute('data-theme');
        }""", theme)


def activate(page, control):
    if page.viewport_size['width'] < 600:
        control.tap()
    else:
        control.focus()
        page.keyboard.press('Enter')
