"""Real browser verification of the restricted account against synthetic data."""
import logging
from pathlib import Path
import sys
from threading import Thread
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from playwright.sync_api import sync_playwright, expect
from werkzeug.serving import make_server
from api import index, portal, sales, store_hours as sh
from test_portal import FakeStore



def main():
    logging.getLogger('werkzeug').setLevel(logging.ERROR)
    fake = FakeStore()
    fake.add_user('AbdulMuqtadir', 'member')
    server = make_server('127.0.0.1', 0, index.app, threaded=True)
    origin = f'http://127.0.0.1:{server.server_port}'
    with patch.object(portal, 'db', fake.db), patch.object(portal, 'auth', fake.auth), \
         patch.object(sales, 'connect', side_effect=AssertionError('Blocked user reached sales')), \
         patch.object(sh, 'connect', side_effect=AssertionError('Blocked user reached sheets')):
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch()
                page = browser.new_page(viewport={'width':1440, 'height':1000})
                errors = []
                page.on('pageerror', lambda error: errors.append(str(error)))
                page.goto(origin + '/internal')
                page.locator('#login-username').fill('AbdulMuqtadir')
                page.locator('#login-password').fill('TestPass123')
                page.get_by_role('button', name='Sign in to workspace').click()
                expect(page.locator('#workspace')).to_be_visible()
                expect(page.locator('#notice')).to_contain_text('No portal access')
                assert page.locator('[data-page]:visible').count() == 0
                assert page.locator('section[id^="page-"]:visible').count() == 0
                for path in ('/spreadsheet', '/compliance', '/internal#sales', '/internal#cases', '/ai-workforce'):
                    page.goto(origin + path)
                    expect(page.locator('#workspace')).to_be_visible()
                    expect(page.locator('#notice')).to_contain_text('No portal access')
                    assert page.locator('[data-page]:visible').count() == 0
                    assert page.locator('section[id^="page-"]:visible').count() == 0
                for path in ('sales', 'sales/export', 'store-hours/sheet', 'compliance/sheet/export', 'cases'):
                    assert page.request.get(origin + '/api/internal/' + path).status == 403
                page.locator('#logout').click()
                expect(page.locator('#login')).to_be_visible()
                assert not errors, errors
                browser.close()
                print('Browser passed: no pages or data, direct links and exports denied, sign-out available.')
        finally:
            server.shutdown()


if __name__ == '__main__':
    main()
