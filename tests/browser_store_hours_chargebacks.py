"""Check chargeback cutoffs through the live spreadsheet with isolated fixtures."""
from playwright.sync_api import expect
from browser_store_hours import main


def check(page):
    standalone = page.locator('#sheet-app').count() > 0
    # Keep this single-editor cutoff check independent of presence refreshes.
    page.route('**/api/internal/store-hours/sheet/presence',
               lambda route: route.fulfill(json={'peers': [], 'revision': '0'}))

    def cell(address):
        return page.locator(f'#sh-table [data-address="{address}"]')

    def edit(address, value):
        page.locator('#sh-grid-address').fill(address)
        page.locator('#sh-grid-address').press('Enter')
        page.keyboard.press('F2')
        page.get_by_label('Edit ' + address, exact=True).fill(value)
        page.keyboard.press('Enter')
        if standalone:
            page.locator('#sheet-save').evaluate('(button) => button.click()')
            expect(page.locator('#sheet-save-state')).to_have_text('All changes saved')

    for market, minute in [('RENO', 6), ('HOUSTON', 6), ('DALLAS', 11), ('NEW MEXICO', 11), ('EL PASO', 11)]:
        edit('C1', market)
        for camera, charge in [(f'10:{minute-1:02}:00', '$0'),
                               (f'10:{minute-1:02}:59', '$0'),
                               (f'10:{minute:02}:00', '-$10')]:
            edit('H1', camera)
            expect(cell('O1')).to_have_text(charge)
    print(('Standalone sheet' if standalone else 'Opening/closing form') + ' chargeback boundaries passed.')


if __name__ == '__main__':
    main(check, spreadsheet=True)
