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
from test_account_scope import scoped_data
from pytest import MonkeyPatch



def main():
    logging.getLogger('werkzeug').setLevel(logging.ERROR)
    fake = FakeStore()
    fake.add_user('AbdulMuqtadir', 'member')
    server = make_server('127.0.0.1', 0, index.app, threaded=True)
    origin = f'http://127.0.0.1:{server.server_port}'
    with MonkeyPatch.context() as mp, patch.object(portal, 'db', fake.db), patch.object(portal, 'auth', fake.auth):
        scoped_data.__wrapped__(mp)
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch()
                page = browser.new_page(viewport={'width':1440, 'height':1000})
                errors = []
                page.on('pageerror', lambda error: errors.append(str(error)))
                page.goto(origin + '/internal#callingtree')
                page.locator('#login-username').fill('AbdulMuqtadir')
                page.locator('#login-password').fill('TestPass123')
                page.get_by_role('button', name='Sign in to workspace').click()
                expect(page.locator('#workspace')).to_be_visible()
                expect(page.locator('#page-callingtree')).to_be_visible()
                expect(page.locator('#tree-table')).to_contain_text('GAS STATION 1')
                expect(page.locator('#tree-table')).to_contain_text('EUFLORA')
                expect(page.locator('#tree-upload')).to_be_hidden()
                for path in ('/spreadsheet', '/compliance'):
                    page.goto(origin + path)
                    expect(page.locator('#sh-table')).to_contain_text('GAS STATION 1')
                    expect(page.locator('#sh-table')).to_contain_text('EUFLORA')
                    expect(page.locator('#sheet-save')).to_be_hidden()
                    expect(page.locator('#sheet-add-row')).to_be_hidden()
                    expect(page.locator('#sheet-save-state')).to_have_text('View only')
                    assert 'SRH' not in page.locator('#sheet-dealer').inner_text()
                    assert 'SECRET' not in page.locator('#sh-table').inner_text()
                    page.locator('#sheet-filter-toggle').click()
                    page.locator('#sheet-dealer').select_option('MONSOON')
                    expect(page.locator('#sh-table')).to_contain_text('EUFLORA')
                    expect(page.locator('#sh-table')).not_to_contain_text('GAS STATION 1')
                for path in ('sales', 'sales/export', 'cases', 'store-hours/history'):
                    assert page.request.get(origin + '/api/internal/' + path).status == 403
                page.goto(origin + '/internal#callingtree')
                page.locator('#logout').click()
                expect(page.locator('#login')).to_be_visible()
                assert not errors, errors
                browser.close()
                print('Browser passed: two stores visible in Calling Tree and both read-only reports; dealer filters work; unrelated routes denied.')
        finally:
            server.shutdown()


if __name__ == '__main__':
    main()
