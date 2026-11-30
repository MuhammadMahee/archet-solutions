"""Real browser verification of the restricted account against synthetic data."""
import logging
from contextlib import nullcontext
from copy import deepcopy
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
from test_account_scope import MixedSales, MixedHours


def main():
    logging.getLogger('werkzeug').setLevel(logging.ERROR)
    fake = FakeStore()
    fake.add_user('AbdulMuqtadir', 'member')
    roster = [dict(dealer=d, source_id=s, store_id='S1', store=d+' STORE', market=d+' MARKET', schedules={})
              for d, s in [('SRH','srh'), ('Connect','connect')]]
    server = make_server('127.0.0.1', 0, index.app, threaded=True)
    origin = f'http://127.0.0.1:{server.server_port}'
    with patch.object(portal, 'db', fake.db), patch.object(portal, 'auth', fake.auth), \
         patch.object(sales, 'connect', MixedSales), patch.object(sh, 'connect', lambda: nullcontext(MixedHours())), \
         patch.object(sh, 'roster_with_schedules', lambda conn: deepcopy(roster)):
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
                expect(page.locator('#page-sales')).to_be_visible()
                assert page.locator('[data-page]:visible').evaluate_all('(els)=>els.map(el=>el.dataset.page)') == ['sales','spreadsheet','compliance']
                expect(page.locator('#sales-dealer')).to_have_value('SRH')
                assert page.locator('#sales-dealer option').all_text_contents() == ['SRH']
                for path in ('/spreadsheet', '/compliance'):
                    page.goto(origin + path)
                    expect(page.locator('#sheet-app')).to_be_visible()
                    expect(page.locator('#sh-table tbody')).to_contain_text('SRH STORE')
                    assert 'Connect' not in page.locator('#sh-table').inner_text()
                    expect(page.locator('#sheet-dealer')).to_have_value('SRH')
                    expect(page.locator('#sheet-save')).to_be_hidden()
                    expect(page.locator('#sh-history')).to_be_hidden()
                    expect(page.locator('#sheet-add-row')).to_be_hidden()
                    assert page.locator('#sheet-value').evaluate('(el)=>el.readOnly')
                    cell = page.locator('#sh-table tbody td').nth(4)
                    cell.dblclick()
                    assert page.locator('#sh-table input').count() == 0
                    page.locator('#sheet-menu').get_by_role('button', name='Data', exact=True).click()
                    assert page.get_by_role('menuitem', name='Sync RT-POS sources').count() == 0
                    page.keyboard.press('Escape')
                    page.locator('#sheet-menu').get_by_role('button', name='View', exact=True).click()
                    assert page.get_by_role('menuitem', name='Version history').count() == 0
                    page.keyboard.press('Escape')
                assert not errors, errors
                browser.close()
                print('Browser passed: exactly three pages, SRH-only filters and rows, view-only sheets, no shared history or sync controls.')
        finally:
            server.shutdown()


if __name__ == '__main__':
    main()
