"""Exercise real attendance APIs/UI against session-local PostgreSQL tables."""
import logging
from datetime import date, timedelta
import os
from pathlib import Path
from openpyxl import load_workbook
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
    inactive = fake.add_user('InactiveEmployee', 'member')
    fake.db('portal_users','PATCH',{'active':False},id='eq.'+inactive['id'])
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

            def choose(control, name):
                page.locator('#'+control+'-trigger').click()
                menu = page.locator('#'+control+'-menu')
                menu.get_by_role('combobox').fill(name)
                menu.get_by_role('option', name=name+' (@'+name+')', exact=True).click()
                expect(menu).to_be_hidden()

            login('OtherAdmin')
            expect(page.locator('#attendance-person option')).to_have_count(3)
            expect(page.locator('#attendance-report-person option')).to_have_count(4)
            expect(page.locator('#attendance-person option[value="'+inactive['id']+'"]')).to_have_count(0)
            expect(page.locator('#attendance-report-person option[value="'+inactive['id']+'"]')).to_have_count(0)
            page.locator('#attendance-person-trigger').click()
            page.locator('#attendance-person-menu').get_by_role('combobox').fill('InactiveEmployee')
            expect(page.locator('#attendance-person-menu')).to_contain_text('No matches')
            page.keyboard.press('Escape')
            current_day = page.locator('#attendance-date').input_value()
            yesterday = (date.fromisoformat(current_day)-timedelta(days=1)).isoformat()
            date_popup = page.locator('#attendance-date-calendar')
            month_popup = page.locator('#attendance-month-calendar')
            page.locator('#attendance-date-trigger').click()
            expect(date_popup).to_be_visible()
            expect(date_popup.get_by_role('button', name='Next month', exact=True)).to_be_disabled()
            tomorrow = (date.fromisoformat(current_day)+timedelta(days=1)).isoformat()
            if date_popup.locator('[data-date="'+tomorrow+'"]').count():
                expect(date_popup.locator('[data-date="'+tomorrow+'"]')).to_be_disabled()
            page.screenshot(path=str(artifacts/'attendance-date-calendar-desktop.png'),full_page=True)
            page.keyboard.press('ArrowLeft')
            page.keyboard.press('Enter')
            expect(date_popup).to_be_hidden()
            expect(page.locator('#attendance-date')).to_have_value(yesterday)
            expect(page.locator('#attendance-entry-state')).to_contain_text('Not marked',timeout=20000)
            page.locator('#attendance-date-trigger').click()
            date_popup.get_by_role('button', name='Today', exact=True).click()
            expect(page.locator('#attendance-date')).to_have_value(current_day)
            expect(page.locator('#attendance-date-trigger')).to_be_focused()
            page.locator('#attendance-date-trigger').click()
            date_popup.locator('.attendance-calendar-title').click()
            expect(date_popup.locator('.attendance-calendar-grid')).to_have_class('attendance-calendar-grid is-months')
            date_popup.locator('[data-date="'+current_day[:7]+'"]').click()
            expect(date_popup.locator('[data-date="'+current_day+'"][aria-pressed=true]')).to_be_visible()
            page.keyboard.press('Escape')
            page.locator('#attendance-month-trigger').click()
            expect(month_popup).to_be_visible()
            month_popup.get_by_role('button', name='Previous year', exact=True).click()
            month_popup.locator('[data-date="'+str(int(current_day[:4])-1)+'-'+current_day[5:7]+'"]').click()
            expect(page.locator('#attendance-month')).to_have_value(str(int(current_day[:4])-1)+'-'+current_day[5:7])
            expect(page.locator('#attendance-rows tr')).to_have_count(0)
            page.locator('#attendance-month-trigger').click()
            page.screenshot(path=str(artifacts/'attendance-month-calendar-desktop.png'),full_page=True)
            month_popup.get_by_role('button', name='This month', exact=True).click()
            expect(page.locator('#attendance-month')).to_have_value(current_day[:7])
            expect(page.locator('#attendance-report-message')).to_be_empty(timeout=20000)
            expect(page.locator('#attendance-excel')).to_be_visible()
            choose('attendance-person', 'Member')
            expect(page.locator('#attendance-save')).to_be_enabled(timeout=20000)
            save('present')
            save('half_day')
            page.locator('#logout').click()
            expect(page.locator('#login')).to_be_visible()
            login('Member')
            expect(page.locator('#attendance-excel')).to_be_hidden()
            assert page.request.get(origin+'/api/internal/attendance/export').status == 403
            expect(page.locator('.nav [data-page="attendance"]')).to_be_visible()
            expect(page.locator('.attendance-entry')).to_be_visible()
            expect(page.locator('#attendance-person')).to_be_enabled()
            expect(page.locator('#attendance-person option')).to_have_count(3)
            expect(page.locator('#attendance-report-person-label')).to_be_visible()
            expect(page.locator('#attendance-rows button')).to_have_count(1)
            expect(page.locator('#page-attendance thead th:last-child')).to_be_visible()
            expect(page.locator('#attendance-rows tr')).to_have_count(1)
            expect(page.locator('#attendance-total')).to_contain_text('0.5 present days')
            choose('attendance-person', 'OtherAdmin')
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
            choose('attendance-report-person', 'OtherAdmin')
            expect(page.locator('#attendance-rows tr')).to_have_count(1,timeout=20000)
            expect(page.locator('#attendance-rows')).to_contain_text('Member')
            page.screenshot(path=str(artifacts/'attendance-member-desktop.png'),full_page=True)
            page.locator('#logout').click()
            expect(page.locator('#login')).to_be_visible()
            login('OtherAdmin')
            expect(page.locator('#attendance-person')).to_be_enabled()
            expect(page.locator('#attendance-person option')).to_have_count(3)
            expect(page.locator('#attendance-report-person-label')).to_be_visible()
            choose('attendance-person', 'Member')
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
            choose('attendance-person', 'Mahee')
            expect(page.locator('#attendance-entry-state')).to_contain_text('Not marked',timeout=20000)
            save('present')
            expect(page.locator('#attendance-rows tr')).to_have_count(3)
            choose('attendance-report-person', 'Member')
            expect(page.locator('#attendance-rows tr')).to_have_count(1,timeout=20000)
            expect(page.locator('#attendance-late-note')).to_have_text('If the employee is 15 Mins Late, only then use it.')
            page.locator('#attendance-rows button').click()
            expect(page.locator('#attendance-entry-state')).to_have_text('Saved: Absent')
            save('late')
            expect(page.locator('#attendance-entry-state')).to_have_text('Saved: Late')
            expect(page.locator('#attendance-rows .attendance-badge.late')).to_have_text('Late')
            expect(page.locator('#attendance-total')).to_contain_text('1 present days')
            page.locator('#attendance-rows button').click()
            expect(page.locator('[name="attendance-status"][value="late"]')).to_be_checked()
            expect(page.locator('#attendance-summary div').filter(has_text='Late').locator('strong')).to_have_text('1')
            expect(page.locator('#attendance-person-trigger')).to_contain_text('Member (@Member)')
            with page.expect_download() as download_info:
                page.locator('#attendance-excel').click()
            download = download_info.value
            download.save_as(artifacts/download.suggested_filename)
            book = load_workbook(artifacts/download.suggested_filename)
            assert book.sheetnames == ['Detailed', 'Summary']
            assert book['Detailed']['D5'].value == 'Late'
            assert book['Summary']['I5'].value == 1
            assert book['Detailed'].max_row == 5
            page.screenshot(path=str(artifacts/'attendance-admin-desktop.png'),full_page=True)
            page.set_viewport_size({'width':390,'height':844})
            page.locator('#attendance-report-person-trigger').click()
            expect(page.locator('#attendance-report-person-menu')).to_be_visible()
            assert page.locator('#attendance-report-person-menu').evaluate('(el) => el.getBoundingClientRect().right <= innerWidth')
            page.locator('#attendance-report-person-menu').get_by_role('combobox').press('Escape')
            page.screenshot(path=str(artifacts/'attendance-admin-mobile.png'),full_page=True)
            for control in ('attendance-date', 'attendance-month'):
                page.locator('#'+control+'-trigger').click()
                calendar = page.locator('#'+control+'-calendar')
                expect(calendar).to_be_visible()
                assert calendar.evaluate('(el) => { const r=el.getBoundingClientRect(); return r.left>=0 && r.right<=innerWidth && r.top>=0 && r.bottom<=innerHeight; }')
                page.screenshot(path=str(artifacts/(control+'-mobile.png')),full_page=True)
                page.keyboard.press('Escape')
                expect(calendar).to_be_hidden()
                expect(page.locator('#'+control+'-trigger')).to_be_focused()
            page.get_by_role('button', name='Switch to dark mode', exact=True).click()
            page.locator('#attendance-date-trigger').click()
            expect(date_popup).to_be_visible()
            page.screenshot(path=str(artifacts/'attendance-calendar-dark.png'),full_page=True)
            page.keyboard.press('Escape')
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), 'Mobile layout overflows'
            assert not errors, errors
            browser.close()
        print('PASS: member/admin permissions, persistence, all statuses, reports, edit conflict, mobile layout, and no browser errors.')
    finally:
        server.shutdown()
        database.close(); monkey.undo()


if __name__ == '__main__': main()
