"""History search, pagination, reset, and report scope in the real spreadsheet."""
import json
from urllib.parse import urlsplit, parse_qs
from playwright.sync_api import expect
from browser_store_hours import main


def check(page):
    versions = [dict(id=str(n), transaction_id='1', recorded_at='2026-10-20T17:00:00+00:00',
                     report_date='2026-10-20', kind='review', operation='UPDATE', dealer='Connect',
                     store_id='1', store='Houston Store', market='HOUSTON',
                     employee='Jane Doe' if n <= 3 else 'Other Employee', actor_name='Mahee',
                     before_data=None, after_data={'revision': n, 'cell_overrides': {'remark': 'Manager notified'}})
                for n in range(6, 0, -1)]
    calls = []
    def history(route):
        query = parse_qs(urlsplit(route.request.url).query)
        calls.append(query)
        term = query.get('search', [''])[0].casefold()
        before = int(query.get('before', ['999'])[0])
        found = [v for v in versions if int(v['id']) < before and term in json.dumps(v).casefold()]
        route.fulfill(json={'versions': found[:2], 'next_cursor': found[1]['id'] if len(found) > 2 else None,
                            'tracking_started': '2026-10-01T00:00:00+00:00'})
    page.route('**/api/internal/store-hours/history?*', history)
    page.get_by_role('button', name='View', exact=True).click()
    page.get_by_role('menuitem', name='Report filters', exact=True).click()
    page.locator('#sheet-dealer').select_option('Connect')
    expect(page.locator('#sheet-row-count')).to_contain_text('3 rows')
    page.locator('#sheet-market').select_option('HOUSTON')
    page.locator('#sh-history').click()
    search = page.get_by_label('Search version history', exact=True)
    expect(search).to_be_focused()
    expect(page.locator('#sh-history-list .sh-version')).to_have_count(2)
    expect(page.locator('#sh-history-list')).not_to_contain_text('Jane Doe')
    search.fill('jane doe')
    search.press('Enter')
    expect(page.locator('#sh-history-list .sh-version')).to_have_count(2)
    expect(page.locator('#sh-history-list')).to_contain_text('Jane Doe')
    expect(page.locator('#sh-history-list')).not_to_contain_text('Other Employee')
    page.locator('#sh-history-more').click()
    expect(page.locator('#sh-history-list .sh-version')).to_have_count(3)
    expect(page.locator('#sh-history-more')).to_be_hidden()
    assert calls[-1]['search'] == ['jane doe'] and calls[-1]['before'] == ['2']
    search.fill('no matching entry')
    expect(page.locator('#sh-history-status')).to_have_text('No saved versions match these filters.')
    expect(page.locator('#sh-history-list .sh-version')).to_have_count(0)
    page.get_by_role('button', name='Clear search', exact=True).click()
    expect(search).to_have_value('')
    expect(page.locator('#sh-history-list .sh-version')).to_have_count(2)
    assert 'before' not in calls[-1] and 'search' not in calls[-1]
    search.fill('manager notified')
    expect(page.locator('#sh-history-list .sh-version')).to_have_count(2)
    assert calls[-1]['search'] == ['manager notified']
    page.locator('#sh-history-list summary').first.click()
    expect(page.locator('#sh-history-list')).to_contain_text('Manager notified')
    for query in calls:
        assert query['start'] == query['end'] == ['2026-10-20']
        assert query['dealer'] == ['Connect'] and query['market'] == ['HOUSTON']
    page.set_viewport_size({'width': 390, 'height': 844})
    assert page.locator('#sh-history-dialog').evaluate('(node) => node.scrollWidth <= node.clientWidth')
    page.screenshot(path='test-results/history-search-mobile.png')
    page.locator('#sh-history-close').click()
    page.get_by_role('button', name='View', exact=True).click()
    page.get_by_role('menuitem', name='Version history', exact=True).click()
    expect(search).to_have_value('')
    expect(page.locator('#sh-history-list .sh-version')).to_have_count(2)
    print('History search passed: older versions, pagination, saved values, no results, clear, scope, and mobile.')


if __name__ == '__main__':
    main(check, spreadsheet=True)
