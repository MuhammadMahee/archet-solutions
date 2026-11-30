"""SRH-only account: exercise actual routes, reports, exports and deny-by-default."""
from contextlib import nullcontext
from copy import deepcopy
from datetime import datetime, timezone
from io import BytesIO
from types import SimpleNamespace

import pytest
from openpyxl import load_workbook

from api import index, portal, sales, store_hours as sh, store_hours_sheet as sheet
from test_portal import store, client, login, write
from test_dealer_retirement import ReadDB, DAY
from test_sales import row


@pytest.fixture
def scoped(client, store):
    user = store.add_user('AbdulMuqtadir', 'member')
    store.db('portal_users', 'PATCH', {'display_name': 'Abdul Muqtadir'}, id='eq.' + user['id'])
    assert login(client, 'abdulmuqtadir').status_code == 200
    return user


def test_exact_pages_survive_broader_grants_and_role(client, store, scoped):
    for changes in ({'role': 'member', 'page_access': None}, {'role': 'admin', 'page_access': list(portal.PAGE_OPTIONS)}, {'is_owner': True}):
        store.db('portal_users', 'PATCH', changes, id='eq.' + scoped['id'])
        user = client.get('/api/internal/me').json['user']
        assert user['page_access'] == ['sales', 'spreadsheet', 'compliance']
        assert user['dealer_access'] == ['SRH'] and user['read_only'] is True


@pytest.mark.parametrize('path', ['calling-tree','attendance/team','attendance/entry','attendance/report',
    'users','quotes','invoices','quota','quota/excel','quota/template','workforce/status','workforce/conversations',
    'cases','cases/unread','cases/recipients','cases/report','cases/report/export','store-hours/history','compliance/history'])
def test_other_read_routes_denied(client, scoped, path):
    assert client.get('/api/internal/' + path).status_code == 403


@pytest.mark.parametrize('base', ['store-hours','compliance'])
@pytest.mark.parametrize('suffix', ['refresh','review','employees','rows','schedules/preview','schedules/apply','sheet/columns'])
def test_sheet_writes_denied_even_for_srh(client, scoped, base, suffix):
    assert write(client, base + '/' + suffix, {'dealer': 'SRH'}).status_code == 403


@pytest.mark.parametrize('path', ['sales','sales/export','store-hours','store-hours/export','store-hours/sheet',
    'store-hours/sheet/export','compliance','compliance/export','compliance/sheet','compliance/sheet/export'])
@pytest.mark.parametrize('query', ['dealer=Connect','dealer=SRH&dealer=California','dealer=&dealer=ARM','store=Connect:S1'])
def test_query_tampering_denied_before_database(client, scoped, path, query):
    assert client.get('/api/internal/' + path + '?' + query).status_code == 403


def test_unknown_protected_route_is_denied(client, scoped):
    with index.app.test_request_context('/api/internal/future-sensitive-page'):
        with pytest.raises(portal.PortalError) as exc:
            portal.check_page_access(scoped)
        assert exc.value.status == 403


class MixedSales(ReadDB):
    def __init__(self):
        super().__init__()
        self.roster = [{**s, 'dealer': d, 'store': d + ' STORE', 'market': d + ' MARKET', 'filename': 'PRIVATE all dealer roster.xlsx'}
                       for s, d in zip(self.roster, ('SRH', 'Connect'))]
        self.raw = [row('srh', DAY, total_boxes=2), row('connect', DAY, total_boxes=999)]


def test_sales_rows_totals_metadata_and_excel_are_scoped(client, scoped, monkeypatch):
    monkeypatch.setattr(sales, 'connect', MixedSales)
    query = '?start=' + DAY.isoformat() + '&end=' + DAY.isoformat()
    response = client.get('/api/internal/sales' + query)
    assert response.status_code == 200
    data = response.json
    assert {r['dealer'] for r in data['rows']} == {'SRH'}
    assert data['totals']['total_boxes'] == 2
    assert [d['name'] for d in data['dealers']] == ['SRH']
    assert data['markets'] == ['SRH MARKET']
    assert data['stores'] == [{'id': 'SRH:S1', 'name': 'SRH STORE'}]
    assert data['calling_tree']['filename'] is None and data['calling_tree']['stores'] == 1
    assert data['coverage']['expected'] == data['coverage']['complete'] == 1
    assert 'Connect' not in response.text and 'PRIVATE' not in response.text
    export = client.get('/api/internal/sales/export' + query)
    assert export.status_code == 200
    book = load_workbook(BytesIO(export.data))
    values = [c.value for ws in book for cells in ws for c in cells]
    assert 'SRH' in values and not any('Connect' in str(v) or 'PRIVATE' in str(v) for v in values)


class MixedHours:
    def execute(self, sql, args=None):
        result = []
        if 'min(report_date)' in sql:
            assert 'source_id=any(%s)' in sql and args == (['srh'],)
            result = [{'day': DAY}]
        elif 'max(recorded_at)' in sql:
            assert 'dealer=any(%s)' in sql and args == (['SRH'],)
            result = [{'revision': datetime(2026, 10, 1, tzinfo=timezone.utc)}]
        elif 'store_hours_imports' in sql:
            result = [dict(source_id=s, report_date=DAY, status='complete', loaded_at=datetime(2026,10,1,tzinfo=timezone.utc)) for s in ('srh','connect')]
        elif 'sheet_settings' in sql or 'presence' in sql:
            raise AssertionError('Scoped viewer reached shared settings/presence')
        return SimpleNamespace(fetchall=lambda: deepcopy(result), fetchone=lambda: deepcopy(result[0]))


@pytest.mark.parametrize('base', ['store-hours','compliance'])
def test_hours_directory_reports_and_exports_only_srh(client, scoped, monkeypatch, base):
    roster = [dict(dealer=d, source_id=s, store_id='S1', store=d + ' STORE', market=d + ' MARKET', schedules={})
              for d, s in [('SRH','srh'), ('Connect','connect')]]
    monkeypatch.setattr(sh, 'connect', lambda: nullcontext(MixedHours()))
    monkeypatch.setattr(sh, 'roster_with_schedules', lambda conn: deepcopy(roster))
    query = '?start=' + DAY.isoformat() + '&end=' + DAY.isoformat()
    for suffix in ('', '/sheet'):
        response = client.get('/api/internal/' + base + suffix + query)
        assert response.status_code == 200
        data = response.json
        assert {r['dealer'] for r in data['rows']} == {'SRH'}
        assert {r['dealer'] for r in data['directory']} == {'SRH'}
        assert [r['id'] for r in data['dealers']] == ['SRH']
        assert data['markets'] == ['SRH MARKET']
        assert 'Connect' not in response.text
        if suffix: assert data['sheet'] == {'columns': [], 'revision': 0}
    for suffix in ('/export', '/sheet/export'):
        response = client.get('/api/internal/' + base + suffix + query)
        assert response.status_code == 200
        values = [str(c.value) for ws in load_workbook(BytesIO(response.data)) for cells in ws for c in cells]
        assert any('SRH' in v for v in values) and not any('Connect' in v for v in values)
    assert write(client, base + '/sheet/presence', {'selection': {'dealer': 'Connect'}}).json['peers'] == []
    assert client.get('/api/internal/' + base + '/sheet/updates').status_code == 200


def test_existing_member_access_unchanged(client, store):
    assert login(client, 'Member').json['user']['dealer_access'] is None
    assert portal.allowed_pages(store.member)[-2:] == ['attendance','settings']
