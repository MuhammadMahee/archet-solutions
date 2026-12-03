"""Exercise real attendance APIs/UI against session-local PostgreSQL tables."""
import logging
import os
from pathlib import Path
import sys
from threading import Thread

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from playwright.sync_api import sync_playwright, expect
from pytest import MonkeyPatch
from werkzeug.serving import make_server
from api import index, portal
from test_portal import FakeStore
from test_attendance import attendance_db


def main():
    logging.getLogger('werkzeug').setLevel(logging.ERROR)
    os.environ['ATTENDANCE_TEST_DB'] = '1'
    fake = FakeStore()
    fake.db('portal_users','PATCH',{'page_access':[]},id='eq.'+fake.member['id'])
    fake.db('portal_users','PATCH',{'page_access':[]},id='eq.'+fake.admin['id'])
    monkey = MonkeyPatch()
    monkey.setattr(portal,'db',fake.db); monkey.setattr(portal,'auth',fake.auth)
    database = attendance_db.__wrapped__(monkey, fake); next(database)
    server = make_server('127.0.0.1',0,index.app,threaded=True)
    origin = f'http://127.0.0.1:{server.server_port}'
    Thread(target=server.serve_forever,daemon=True).start()
    artifacts = ROOT/'test-results'; artifacts.mkdir(exist_ok=True)
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={'width':1440,'height':1100})
            errors = []; page.on('pageerror',lambda error: errors.append(str(error)))

            def login(name):
                page.goto(origin+'/internal#attendance')
                page.locator('#login-username').fill(name)
                page.locator('#login-password').fill('TestPass123')
                page.locator('#login-form button[type=submit]').click()
                expect(page.locator('#attendance-total')).to_contain_text('saved entries',timeout=20000)

            def save(status):
                page.locator('[name="attendance-status"][value="'+status+'"]').check()
                page.locator('#attendance-save').click()
                expect(page.locator('#attendance-message')).to_have_text('Attendance saved.',timeout=20000)
                expect(page.locator('#attendance-report-message')).to_be_empty(timeout=20000)

            login('OtherAdmin')
            page.locator('#attendance-person').select_option(fake.member['id'])
            expect(page.locator('#attendance-save')).to_be_enabled(timeout=20000)
            save('present')
            save('half_day')
            page.locator('#logout').click()
            expect(page.locator('#login')).to_be_visible()
            login('Member')
            expect(page.locator('.nav [data-page="attendance"]')).to_be_visible()
            expect(page.locator('.attendance-entry')).to_be_visible()
            expect(page.locator('#attendance-person')).to_be_enabled()
            expect(page.locator('#attendance-person option')).to_have_count(3)
            expect(page.locator('#attendance-report-person-label')).to_be_visible()
            expect(page.locator('#attendance-rows button')).to_have_count(1)
            expect(page.locator('#page-attendance thead th:last-child')).to_be_visible()
            expect(page.locator('#attendance-rows tr')).to_have_count(1)
            expect(page.locator('#attendance-total')).to_contain_text('0.5 present days')
            page.locator('#attendance-person').select_option(fake.admin['id'])
            expect(page.locator('#attendance-entry-state')).to_contain_text('Not marked',timeout=20000)
            save('present')
            expect(page.locator('#attendance-rows tr')).to_have_count(2)
            page.locator('#attendance-rows button[data-attendance-user="'+fake.member['id']+'"]').click()
            expect(page.locator('#attendance-entry-state')).to_have_text('Saved: Half Day',timeout=20000)
            save('weekly_off')
            save('half_day')
            page.reload()
            expect(page.locator('#attendance-total')).to_contain_text('1.5 present days',timeout=20000)
            expect(page.locator('.attendance-entry')).to_be_visible()
            page.locator('#attendance-report-person').select_option(fake.admin['id'])
            expect(page.locator('#attendance-rows tr')).to_have_count(1,timeout=20000)
            expect(page.locator('#attendance-rows')).to_contain_text('Member')
            page.screenshot(path=str(artifacts/'attendance-member-desktop.png'),full_page=True)
            page.locator('#logout').click()
            expect(page.locator('#login')).to_be_visible()
            login('OtherAdmin')
            expect(page.locator('#attendance-person')).to_be_enabled()
            expect(page.locator('#attendance-person option')).to_have_count(3)
            expect(page.locator('#attendance-report-person-label')).to_be_visible()
            page.locator('#attendance-person').select_option(fake.member['id'])
            expect(page.locator('#attendance-entry-state')).to_have_text('Saved: Half Day',timeout=20000)
            save('weekly_off')
            expect(page.locator('#attendance-rows')).to_contain_text('OtherAdmin')
            # A second editor changes the record while the admin form stays open.
            current_day = page.locator('#attendance-date').input_value()
            response = page.request.post(origin+'/api/internal/attendance',data={
                'user_id':fake.member['id'],'date':current_day,'status':'present','revision':5},
                headers={'Origin':origin,'X-Archet-Request':'1'})
            assert response.status == 200
            page.locator('[name="attendance-status"][value="absent"]').check()
            page.locator('#attendance-save').click()
            expect(page.locator('#attendance-message')).to_contain_text('Attendance changed',timeout=20000)
            page.locator('#attendance-reload').click()
            expect(page.locator('#attendance-entry-state')).to_have_text('Saved: Present',timeout=20000)
            save('absent')
            page.locator('#attendance-person').select_option(fake.owner['id'])
            expect(page.locator('#attendance-entry-state')).to_contain_text('Not marked',timeout=20000)
            save('present')
            expect(page.locator('#attendance-rows tr')).to_have_count(3)
            page.locator('#attendance-report-person').select_option(fake.member['id'])
            expect(page.locator('#attendance-rows tr')).to_have_count(1,timeout=20000)
            page.screenshot(path=str(artifacts/'attendance-admin-desktop.png'),full_page=True)
            page.set_viewport_size({'width':390,'height':844})
            page.screenshot(path=str(artifacts/'attendance-admin-mobile.png'),full_page=True)
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), 'Mobile layout overflows'
            assert not errors, errors
            browser.close()
        print('PASS: member/admin permissions, persistence, all statuses, reports, edit conflict, mobile layout, and no browser errors.')
    finally:
        server.shutdown()
        database.close(); monkey.undo()


if __name__ == '__main__': main()
